"""Accounts, operator changes and shared state for one Battle Nations host."""
from collections import OrderedDict
from copy import deepcopy
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
import unicodedata
import uuid
from copy import copy

from local_services import bounded
from progression import now_ms
import realm_friends
import realm_mail
import realm_assistance
import realm_competition
import realm_raids


def label(value, maximum=32):
    if not isinstance(value,str):
        raise ValueError("请输入文字")
    value=unicodedata.normalize("NFC",value.strip())
    if not 1<=len(value)<=maximum or not value.isprintable():
        raise ValueError(f"文字长度须为 1 至 {maximum} 个可见字符")
    return value


class Realm:
    def __init__(self, home):
        self.home=home
        self.lock=home.lock
        self.root=home.path.parent
        self.games=OrderedDict()
        self.competition_cache={}
        self.guild_rules = home.asset("GuildConfig")
        self.sessions={}
        self.last_seen={}
        self.channels={}
        self.db=sqlite3.connect(self.root/"community.sqlite3",check_same_thread=False)
        self.db.row_factory=sqlite3.Row
        with self.db:
            self.db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS players(id TEXT PRIMARY KEY,name TEXT NOT NULL,login TEXT UNIQUE,salt BLOB,digest BLOB);
                CREATE TABLE IF NOT EXISTS guilds(id INTEGER PRIMARY KEY,name TEXT COLLATE NOCASE UNIQUE,tag TEXT COLLATE NOCASE UNIQUE,
                    owner TEXT NOT NULL,description TEXT NOT NULL,motto TEXT NOT NULL DEFAULT '',open INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS members(player TEXT PRIMARY KEY,guild INTEGER,joined INTEGER);
                CREATE TABLE IF NOT EXISTS requests(guild INTEGER,player TEXT,PRIMARY KEY(guild,player));
                CREATE TABLE IF NOT EXISTS guild_invites(guild INTEGER,player TEXT,sender TEXT,message TEXT,stamp INTEGER,PRIMARY KEY(guild,player));
                CREATE TABLE IF NOT EXISTS guild_ranks(player TEXT PRIMARY KEY, rank TEXT, title TEXT);
                CREATE TABLE IF NOT EXISTS guild_charges(id INTEGER PRIMARY KEY, player TEXT, ticket TEXT, guild INTEGER,
                    kind TEXT, gold INTEGER, UNIQUE(player,ticket));
                CREATE INDEX IF NOT EXISTS guild_charges_fund ON guild_charges(guild,kind);
                CREATE TABLE IF NOT EXISTS guild_charge_reductions(charge INTEGER PRIMARY KEY, paid_gold INTEGER NOT NULL, pods INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS friends(a TEXT,b TEXT,sender TEXT,state TEXT,PRIMARY KEY(a,b));
                CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,room TEXT,player TEXT,body TEXT,stamp INTEGER);
                CREATE INDEX IF NOT EXISTS message_room ON messages(room,id);
                CREATE TABLE IF NOT EXISTS mail(id INTEGER PRIMARY KEY,sender TEXT NOT NULL,recipient TEXT NOT NULL,
                    body TEXT NOT NULL,stamp INTEGER NOT NULL,ticket TEXT,UNIQUE(sender,ticket));
                CREATE INDEX IF NOT EXISTS mail_inbox ON mail(recipient,sender,id);
                CREATE TABLE IF NOT EXISTS mail_cursors(player TEXT,peer TEXT,seen INTEGER,hidden INTEGER,PRIMARY KEY(player,peer));
                CREATE TABLE IF NOT EXISTS building_help(id INTEGER PRIMARY KEY,owner TEXT,helper TEXT,building TEXT,
                    kind TEXT,stamp INTEGER,reward TEXT,remaining INTEGER,ticket TEXT,state TEXT DEFAULT 'pending',UNIQUE(helper,ticket));
                CREATE TABLE IF NOT EXISTS building_help_replies(owner TEXT,ticket TEXT,building TEXT,response TEXT,
                    PRIMARY KEY(owner,ticket,building));
                CREATE INDEX IF NOT EXISTS building_help_owner ON building_help(owner,state,building);
                CREATE TABLE IF NOT EXISTS publications(id TEXT PRIMARY KEY,data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS migrations(name TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS defenses(player TEXT PRIMARY KEY,formation TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS matches(id TEXT PRIMARY KEY,data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS results(id INTEGER PRIMARY KEY,player TEXT,data TEXT NOT NULL,match TEXT,UNIQUE(player,match));
                CREATE TABLE IF NOT EXISTS arena_mission_events(id INTEGER PRIMARY KEY,player TEXT NOT NULL,match TEXT NOT NULL,events TEXT NOT NULL,UNIQUE(player,match));
                CREATE TABLE IF NOT EXISTS arena_entries(player TEXT NOT NULL,ticket TEXT NOT NULL,match TEXT NOT NULL,PRIMARY KEY(player,ticket));
                CREATE TABLE IF NOT EXISTS land_raids(id TEXT PRIMARY KEY,attacker TEXT NOT NULL,defender TEXT NOT NULL,
                    ticket TEXT,state TEXT NOT NULL,expires INTEGER NOT NULL,zone TEXT NOT NULL,UNIQUE(attacker,ticket));
                CREATE INDEX IF NOT EXISTS land_raid_visit ON land_raids(defender,expires);
                CREATE TABLE IF NOT EXISTS land_loot(defender TEXT NOT NULL,building TEXT NOT NULL,ready INTEGER NOT NULL,PRIMARY KEY(defender,building));
                CREATE TABLE IF NOT EXISTS land_revisions(defender TEXT PRIMARY KEY,stamp INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS async_cursors(player TEXT PRIMARY KEY,last INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS victory_scores(player TEXT,reset INTEGER,points INTEGER,PRIMARY KEY(player,reset));
                CREATE TABLE IF NOT EXISTS arena_clocks(player TEXT PRIMARY KEY,reset INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS async_ratings(player TEXT PRIMARY KEY,rating INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS async_defenses_taken(player TEXT PRIMARY KEY,fights INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS async_recent_attacks ON matches(json_extract(data,'$.attacker'),json_extract(data,'$.mode'));
                CREATE TABLE IF NOT EXISTS live_friend_rewards(player TEXT,other TEXT,stamp INTEGER NOT NULL,PRIMARY KEY(player,other));
            """)
            self.home_id=home.profile["player_id"]
            self.db.execute("INSERT OR IGNORE INTO players(id,name) VALUES(?,?)",(self.home_id,"本机指挥官"))
            if not self.one("SELECT 1 FROM migrations WHERE name='async-ratings'"):
                self.db.execute("INSERT OR REPLACE INTO async_ratings SELECT json_extract(data,'$.attacker') a, "
                    "sum(CASE WHEN json_extract(data,'$.winner')=json_extract(data,'$.attacker') THEN 1 ELSE -1 END) "
                    "FROM matches WHERE json_extract(data,'$.mode')='async' AND json_extract(data,'$.finished')=1 "
                    "AND coalesce(json_extract(data,'$.retreated'),0)=0 GROUP BY a")
                self.db.execute("INSERT INTO migrations VALUES('async-ratings')")
            if not self.one("SELECT 1 FROM migrations WHERE name='solo-chat'"):
                self.db.executemany("INSERT INTO messages(room,player,body,stamp) VALUES('world',?,?,?)",
                    [(self.home_id,m["message"],m["timestamp"]) for m in home.progress.services.messages])
                self.db.execute("INSERT INTO migrations VALUES('solo-chat')")
        from realm_pvp import Arena
        self.arena=Arena(self)
        home.realm=self
        realm_assistance.settle_helper(self,home)
        self.arena.apply_mission_results(home)
        self.settle_guild_charges(home)
        self.apply_publications(home)

    def one(self,sql,*params):
        return self.db.execute(sql,params).fetchone()

    def require_available_name(self,name):
        if self.one("SELECT id FROM players WHERE login=?",label(name,30).casefold()):
            raise ValueError("服务器上已有同名指挥官，请选择其他名称")

    def authenticate(self, action, name, password):
        name=label(name,30)
        if not isinstance(password,str) or not 6<=len(password)<=128:
            raise ValueError("密码须为 6 至 128 个字符")
        login=name.casefold()
        row=self.one("SELECT * FROM players WHERE login=?",login)
        home_account=self.home.profile.get("account")
        if not row and home_account and home_account["name"].casefold()==login:
            row={"id":self.home_id,"salt":bytes.fromhex(home_account["salt"]),"digest":bytes.fromhex(home_account["verifier"])}
        salt=secrets.token_bytes(16) if not row else row["salt"]
        digest=hashlib.scrypt(password.encode(),salt=salt,n=16384,r=8,p=1)
        if action=="register":
            if row or self.one("SELECT COUNT(*) AS n FROM players")["n"]>=256:
                raise ValueError("名称已使用或服务器账号名额已满")
            pid=str(secrets.randbelow(90000000)+10000000)
            while self.one("SELECT 1 FROM players WHERE id=?",pid):
                pid=str(secrets.randbelow(90000000)+10000000)
            with self.db:
                self.db.execute("INSERT INTO players VALUES(?,?,?,?,?)",(pid,name,login,salt,digest))
        elif action=="login" and row and hmac.compare_digest(digest,row["digest"]):
            pid=row["id"]
        else:
            raise ValueError("账号或密码错误")
        self.reset_defenses_on_login(pid)
        self.prune()
        token=secrets.token_urlsafe(32)
        self.sessions[token]=(pid,time.monotonic()+43200)
        return token,pid

    def reset_defenses_on_login(self,pid):
        with self.db:self.db.execute("DELETE FROM async_defenses_taken WHERE player=?",(pid,))

    def prune(self):
        now=time.monotonic()
        for token,(_,expiry) in list(self.sessions.items()):
            if expiry<=now:
                self.logout(token)

    def logout(self,token):
        self.sessions.pop(token,None)
        self.channels.pop(token,None)

    def identity(self,token):
        self.prune()
        if token not in self.sessions:
            raise PermissionError("请登录服务器账号")
        return self.sessions[token][0]

    def player(self,pid):
        from solo_server import LocalGame
        if pid==self.home_id:
            game=self.home
        else:
            row=self.one("SELECT id,name FROM players WHERE id=?",pid)
            if not row:
                raise ValueError("玩家不存在")
            game=self.games.pop(pid,None)
            if game is None:
                game=LocalGame(self.root/"players"/pid,(pid,row["name"]))
                game.realm=self
                game.lock=self.lock
            self.games[pid]=game
            if len(self.games)>4:
                self.games.popitem(last=False)
        realm_assistance.settle_helper(self,game)
        self.settle_guild_charges(game)
        self.arena.apply_mission_results(game)
        self.apply_publications(game)
        return game

    def apply_publications(self,game):
        seen=game.profile.get("sharedPublications",{})
        stamp=now_ms()
        for row in self.db.execute("SELECT id,data FROM publications"):
            data=json.loads(row["data"])
            if data.get("closed"):
                eid=seen.get(row["id"])
                sv=game.progress.services
                item=sv.events.get(eid) or sv.listings.get(eid)
                if item and not item.get("closed"):
                    sv.action({"action":"close","id":eid},stamp)
                    game.save()
                continue
            if row["id"] in seen:
                continue
            if data["start"]+data["minutes"]*60000<=stamp:
                continue
            eid=game.progress.services.publish(data,stamp)
            seen=game.profile.setdefault("sharedPublications",{})
            seen[row["id"]]=eid
            game.progress.services.tick(stamp)
            game.save()

    def publication_calendar(self, stamp):
        calendar = {"events": [], "listings": []}
        services = self.home.progress.services
        bindings = self.home.profile.get("sharedPublications", {})
        for record in self.db.execute("SELECT id,data FROM publications ORDER BY rowid DESC"):
            publication_id = record["id"]
            data = json.loads(record["data"])
            local_id = bindings.get(publication_id)
            item = services.listings.get(local_id) or services.events.get(local_id)
            if item is None:
                # An expired publication may predate the current home save.
                shadow = copy(services)
                shadow.events, shadow.listings = {}, {}
                local_id = shadow.publish(data, data["start"])
                item = shadow.listings.get(local_id) or shadow.events[local_id]
            row = {key:item[key] for key in ("kind", "name", "start", "end", "rewards")}
            row.update(id=publication_id, publicationId=publication_id, closed=bool(data.get("closed")))
            row["active"] = services.active(row, stamp)
            if "nativeSlot" in item:
                row.update({key:item[key] for key in ("price", "original", "limit")})
                row.update(minLevel=item.get("minLevel",1), maxLevel=item.get("maxLevel",1000),
                           contents=services.contents(item))
                calendar["listings"].append(row)
            else:
                row["template"] = item["template"]
                calendar["events"].append(row)
        return calendar

    def news(self,stamp):
        calendar=self.publication_calendar(stamp)
        return sorted(({"id":row["id"],"title":row["name"],"timestamp":row["start"],
                        "contents":row.get("contents","") or row["name"]} for rows in calendar.values()
                       for row in rows if row["active"]),key=lambda item:(item["timestamp"],item["id"]),reverse=True)

    def roster(self):
        return [{"id":r["id"],"name":self.name(r["id"]),"home":r["id"]==self.home_id}
                for r in self.db.execute("SELECT id FROM players ORDER BY rowid")]

    def name(self,pid):
        if pid==self.home_id:
            return self.home.profile.get("account",{}).get("name","本机指挥官")
        row=self.one("SELECT name FROM players WHERE id=?",pid)
        return row["name"] if row else ""

    def inspect(self,pid):
        game=self.player(pid)
        sv=game.progress.services
        return {"id":pid,"name":self.name(pid),"state":sv.catalog(now_ms()),
                "inventory":game.progress.player["resources"]["wealth"]["resources"],
                "army":game.progress.units,"layout":game.profile["layout"],
                "bossTables":[k for k in game.progress.campaign.tables
                              if k.startswith("lvl_") and "boss" in k or k.startswith("rndenc_AncientRuins")],
                "history":list(game.profile.get("operatorActions",{}).values())[-12:]}

    def admin(self,data):
        target=data.get("player")
        rid=str(uuid.UUID(data["requestId"]))
        operation=data.get("action")
        stamp=now_ms()
        if target=="all":
            if operation=="close":
                record=self.one("SELECT data FROM publications WHERE id=?",data["id"])
                if not record:raise ValueError("全服活动不存在")
                event=json.loads(record["data"]);event["closed"]=True
                with self.db:self.db.execute("UPDATE publications SET data=? WHERE id=?",(json.dumps(event),data["id"]))
                for game in (self.home,*self.games.values()):self.apply_publications(game)
                return {"message":"已结束全服活动"}
            if operation!="publish":
                raise ValueError("全服操作只支持发布活动")
            payload=dict(data.get("event",{}))
            existing=self.one("SELECT data FROM publications WHERE id=?",rid)
            if existing:
                prior=json.loads(existing["data"])
                if any(prior.get(k)!=v for k,v in payload.items()):
                    raise ValueError("操作号已使用")
            else:
                payload.setdefault("start",stamp)
                payload.setdefault("minutes",1440)
                # Validate on an independent copy before persisting the publication.
                sv=self.home.progress.services
                shadow=copy(sv)
                shadow.events={};shadow.listings={}
                shadow.publish(payload,stamp)
                with self.db:
                    self.db.execute("INSERT INTO publications VALUES(?,?)",(rid,json.dumps(payload)))
            self.apply_publications(self.home)
            for g in list(self.games.values()):
                self.apply_publications(g)
            return {"message":"已发布，全服账号进入时领取各自的活动进度"}
        g=self.player(target)
        log=g.profile.setdefault("operatorActions",{})
        signature=hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        if rid in log:
            if log[rid]["signature"]!=signature:
                raise ValueError("操作号已用于其他调整")
            return log[rid]
        p=g.progress
        if operation=="adjust":
            delta=bounded(data.get("delta"),-10000000,10000000)
            field=data.get("field")
            if field=="nano":amount={"currency":abs(delta)}
            elif field=="gold":amount={"money":abs(delta)}
            elif field in p.services.resources:amount={"resources":{field:abs(delta)}}
            else:raise ValueError("物资类型无效")
            if delta<0 and not p.spend(amount):raise ValueError("扣除数量超过现有余额")
            if delta>0:p.wallet(amount)
            message=f"{field} {delta:+d}"
        elif operation=="unit":
            kind=data.get("unit")
            delta=bounded(data.get("delta"),-1000,1000)
            if kind not in p.services.unit_names or delta<0 and -delta>p.care.available(kind):
                raise ValueError("单位无效或可用部队不足")
            p.units[kind]=p.units.get(kind,0)+delta
            message=f"{p.services.unit_names[kind]} {delta:+d}"
        elif operation=="boss":
            key=data.get("table","")
            if key not in p.campaign.tables or not ("boss" in key and key.startswith("lvl_") or key.startswith("rndenc_AncientRuins")):
                raise ValueError("请选择自然 Boss 遭遇表")
            message=p.campaign.refresh_boss(key,stamp)
        elif operation=="publish":
            eid=p.services.publish(data.get("event",{}),stamp)
            p.services.tick(stamp)
            message="活动已发布 "+eid
        elif operation=="close":
            p.services.action({"action":"close","id":data["id"]},stamp)
            message="已结束指定玩家的活动"
        else:
            raise ValueError("未知管理操作")
        log[rid]={"stamp":stamp,"message":message,"signature":signature}
        g.save()
        return log[rid]

    def membership(self,pid):
        row=self.one("SELECT guild FROM members WHERE player=?",pid)
        return row["guild"] if row else None

    def guild_info(self,gid):
        g=self.one("SELECT * FROM guilds WHERE id=?",gid)
        if not g:return None
        members=[{"uuid":m["player"],"playerId":m["player"],"username":self.name(m["player"]),
                  "role":"Leader" if m["player"]==g["owner"] else m["rank"] or "Member",
                  "title":m["title"] or "", "joined":m["joined"],"playerLevel":self.level(m["player"]),"iconUrl":self.portrait(m["player"])}
                 for m in self.db.execute("SELECT m.*,r.rank,r.title FROM members m LEFT JOIN guild_ranks r USING(player) WHERE guild=? ORDER BY joined",(gid,))]
        donated = self.one("SELECT COALESCE(SUM(gold),0) AS total FROM guild_charges WHERE guild=? AND kind='donateGoldToGuild'",gid)["total"]
        levels = self.guild_rules["guildLevelProperties"]
        level = max(int(k) for k,v in levels.items() if donated >= v["xpRequirement"])
        capacity = levels[str(level)]["memberCap"]
        return {"guildId":str(gid),"name":g["name"],"tag":g["tag"],"guildLevel":level,"message":g["motto"],
                "experience":donated,"desc":g["description"],"isOpen":bool(g["open"]),"maxMemberCount":capacity,"isFull":len(members)>=capacity,
                "members":members,"memberCount":len(members),"joinRequests":[dict(playerId=r["player"],username=self.name(r["player"]))
                  for r in self.db.execute("SELECT player FROM requests WHERE guild=?",(gid,))]}

    def level(self,pid):
        game=self.home if pid==self.home_id else self.games.get(pid)
        if game:return game.progress.player["experience"]["level"]
        from solo_server import read_json
        path=self.root/"players"/pid/"profile.json"
        return read_json(path)["world"]["player"]["experience"]["level"] if path.is_file() else 1

    def portrait(self, pid):
        from solo_server import player_icon_url, read_json
        game = self.home if pid == self.home_id else self.games.get(pid)
        if game:
            return game.portrait_url()
        path = self.root / "players" / pid / "profile.json"
        return player_icon_url(read_json(path) if path.is_file() else {})

    def guild_view(self,pid,gid=None):
        gid=self.membership(pid) if gid is None else gid
        info=self.guild_info(gid)
        pending = self.one("SELECT g.id,g.name FROM requests r JOIN guilds g ON g.id=r.guild WHERE r.player=? ORDER BY r.rowid DESC LIMIT 1",pid)
        invites = [dict(guildId=str(r["guild"]),guildName=r["name"],senderUsername=self.name(r["sender"]),
                        senderIconUrl=self.portrait(r["sender"]),message=r["message"],isOpen=bool(r["open"]))
                   for r in self.db.execute("SELECT i.*,g.name,g.open FROM guild_invites i JOIN guilds g ON i.guild=g.id WHERE i.player=?",(pid,))]
        return {"hasGuild":bool(info),"playerGuild":{"guildInfo":[info] if info else [],
            "pendingJoinRequest":[{"guildId":str(pending["id"]),"guildName":pending["name"],"playerId":pid}] if pending else [],
            "invites":invites,"chatFullScreenUpdateRate":3,"chatOffScreenUpdateRate":10},
            "gameGuild":{"guildId":str(gid),"guildLevel":info["guildLevel"],"experience":info["experience"],
                         "wealth":{"money":info["experience"]},"members":{m["playerId"]:{"title":m["title"] or m["role"]} for m in info["members"]}} if info else {}}

    def settle_guild_charges(self, game):
        # The charge and guild change commit together in SQLite. Its sequence and the
        # matching wallet balance commit together in the player save, even after a restart.
        last = game.profile.get("lastGuildCharge", 0)
        due = self.one("""SELECT MAX(id) AS last,SUM(COALESCE(paid_gold,gold)) AS amount,COALESCE(SUM(pods),0) AS pods
                          FROM guild_charges LEFT JOIN guild_charge_reductions ON charge=id
                          WHERE player=? AND id>?""",
                       game.profile["player_id"], last)
        if due["last"] is not None:
            debit = {"money":due["amount"], "currency":due["pods"]}
            game.progress.wallet(debit, -1)
            game.profile["lastGuildCharge"] = due["last"]
            try:
                game.save()
            except OSError:
                game.progress.wallet(debit)
                game.profile["lastGuildCharge"] = last
                raise

    def paid_guild_action(self, game, cmd, d):
        pid = game.profile["player_id"]
        ticket = d.get("_localOrder") or str(uuid.uuid4())
        self.settle_guild_charges(game)
        receipt = self.one("SELECT kind,gold FROM guild_charges WHERE player=? AND ticket=?",pid,ticket)
        if receipt:
            if receipt["kind"] != cmd or (cmd == "donateGoldToGuild" and receipt["gold"] != d.get("gold")):
                raise ValueError("请求和已保存的公会交易不一致")
            return self.guild_view(pid)
        gid = self.membership(pid)
        if cmd == "createBNGuild":
            cost = self.guild_rules["guildCreateMoneyCost"]
            if gid or self.level(pid) < self.guild_rules["guildCreateMinimumLevel"]:
                raise ValueError("创建条件未满足或已加入公会")
            name, tag = label(d.get("name"),40), label(d.get("tag"),8)
        else:
            cost = d.get("gold")
            if not gid or type(cost) is not int or cost not in self.guild_rules["guildDonationProperties"]["money"]:
                raise ValueError("公会或捐赠金额无效")
        debit = game.progress.payment({"money":cost}, d.get("costReduction"))
        if debit is None:
            raise ValueError("金币或补差的能量球不足")
        with self.db:
            if cmd == "createBNGuild":
                gid = self.create_guild(pid,name,tag,d)
            receipt = self.db.execute("INSERT INTO guild_charges(player,ticket,guild,kind,gold) VALUES(?,?,?,?,?)",
                            (pid,ticket,gid,cmd,cost))
            if debit["currency"]:
                self.db.execute("INSERT INTO guild_charge_reductions VALUES(?,?,?)",
                                (receipt.lastrowid, debit["money"], debit["currency"]))
        self.settle_guild_charges(game)
        return self.guild_view(pid)

    def create_guild(self, pid, name, tag, d):
        next_id = self.one("SELECT MAX(n)+1 AS id FROM (SELECT COALESCE(MAX(id),0) AS n FROM guilds UNION ALL SELECT COALESCE(MAX(guild),0) FROM guild_charges)")["id"]
        cur=self.db.execute("INSERT INTO guilds(id,name,tag,owner,description,open) VALUES(?,?,?,?,?,?)",
                            (next_id,name,tag,pid,str(d.get("desc",""))[:240],int(bool(d.get("startOpen",True)))))
        self.db.execute("INSERT INTO members VALUES(?,?,?)",(pid,cur.lastrowid,now_ms()))
        self.db.execute("DELETE FROM requests WHERE player=?",(pid,))
        self.db.execute("DELETE FROM guild_invites WHERE player=?",(pid,))
        return cur.lastrowid

    def guild_action(self,pid,cmd,d):
        gid=self.membership(pid)
        def rank(player):
            row = self.one("SELECT g.owner,r.rank FROM members m JOIN guilds g ON g.id=m.guild "
                           "LEFT JOIN guild_ranks r USING(player) WHERE m.guild=? AND m.player=?",gid,player)
            return ("Leader" if row["owner"] == player else row["rank"] or "Member") if row else None
        leadership = ("Officer", "ViceLeader", "Leader")
        with self.db:
            if cmd=="createGuild":
                if gid:raise ValueError("请先退出当前公会")
                name,tag=label(d.get("name"),40),label(d.get("tag"),8)
                self.create_guild(pid,name,tag,d)
            elif cmd=="leaveGuild":
                self.db.execute("DELETE FROM members WHERE player=?",(pid,))
                self.db.execute("DELETE FROM guild_ranks WHERE player=?",(pid,))
                if gid and self.one("SELECT owner FROM guilds WHERE id=?",gid)["owner"]==pid:
                    next_member=self.one("SELECT player FROM members WHERE guild=? ORDER BY joined,player LIMIT 1",gid)
                    if next_member:self.db.execute("UPDATE guilds SET owner=? WHERE id=?",(next_member["player"],gid))
                    else:
                        self.db.execute("DELETE FROM guilds WHERE id=?",(gid,))
                        self.db.execute("DELETE FROM requests WHERE guild=?",(gid,))
                        self.db.execute("DELETE FROM guild_invites WHERE guild=?",(gid,))
                        self.db.execute("DELETE FROM messages WHERE room=?",("guild/"+str(gid),))
            elif cmd in ("tryJoinGuild","acceptRequestToJoinGuild"):
                dest=d.get("guildId") if cmd=="tryJoinGuild" else gid
                group=self.guild_info(dest)
                if not group or group["isFull"]:raise ValueError("公会不存在或已满")
                entrant=pid if cmd=="tryJoinGuild" else d.get("playerId")
                if self.membership(entrant):raise ValueError("玩家已经加入公会")
                if cmd=="acceptRequestToJoinGuild":
                    if rank(pid) not in leadership or not self.one(
                        "SELECT 1 FROM requests WHERE guild=? AND player=?",dest,entrant):raise ValueError("没有可批准的申请")
                elif not group["isOpen"] and not self.one("SELECT 1 FROM guild_invites WHERE guild=? AND player=?",dest,pid):
                    self.db.execute("INSERT OR IGNORE INTO requests VALUES(?,?)",(dest,pid))
                    return {"pending":True,**self.guild_view(pid)}
                self.db.execute("INSERT INTO members VALUES(?,?,?)",(entrant,dest,now_ms()))
                self.db.execute("DELETE FROM requests WHERE player=?",(entrant,))
                self.db.execute("DELETE FROM guild_invites WHERE player=?",(entrant,))
            elif cmd=="editGuild":
                if not gid or rank(pid) not in ("Leader","ViceLeader"):
                    raise ValueError("需要公会管理权限")
                if not isinstance(d.get("desc"),str) or type(d.get("isOpen")) not in (int,bool) or d["isOpen"] not in (0,1):
                    raise ValueError("公会设置无效")
                self.db.execute("UPDATE guilds SET tag=?,description=?,open=? WHERE id=?",
                                (label(d.get("tag"),8),d["desc"][:240],int(d["isOpen"]),gid))
            elif cmd=="setGuildMessage":
                if rank(pid) not in leadership:raise ValueError("需要公会管理权限")
                self.db.execute("UPDATE guilds SET motto=? WHERE id=?",(label(d.get("message"),240),gid))
            elif cmd == "rejectGuildInvite":
                self.db.execute("DELETE FROM guild_invites WHERE guild=? AND player=?",(d.get("guildId"),pid))
            else:
                group = self.guild_info(gid)
                actor = rank(pid)
                if not group or actor not in leadership:
                    raise ValueError("需要公会管理权限")
                target = d.get("playerId")
                if not isinstance(target,str) or target == pid or not self.name(target):
                    raise ValueError("请选择其他有效玩家")
                if cmd == "sendGuildInvite":
                    if self.membership(target):
                        raise ValueError("玩家已经加入公会")
                    self.db.execute("INSERT OR REPLACE INTO guild_invites VALUES(?,?,?,?,?)",
                                    (gid,target,pid,str(d.get("message",""))[:240],now_ms()))
                elif cmd == "rejectRequestToJoinGuild":
                    self.db.execute("DELETE FROM requests WHERE guild=? AND player=?",(gid,target))
                elif self.membership(target) != gid:
                    raise ValueError("玩家不在本公会")
                elif rank(target) in leadership and leadership.index(rank(target)) >= leadership.index(actor):
                    raise ValueError("权限不足以管理该成员")
                elif cmd == "kickGuildMember":
                    self.db.execute("DELETE FROM members WHERE player=?",(target,))
                    self.db.execute("DELETE FROM guild_ranks WHERE player=?",(target,))
                elif actor == "Officer" or (cmd == "changeGuildLeader" and actor != "Leader"):
                    raise ValueError("需要更高的公会权限")
                elif cmd == "changeGuildLeader":
                    self.db.execute("UPDATE guilds SET owner=? WHERE id=?",(target,gid))
                    self.db.execute("DELETE FROM guild_ranks WHERE player IN (?,?)",(pid,target))
                elif cmd == "setGuildMemberToTitle":
                    title=d.get("memberTitle")
                    if title not in ("AttackLeader","DefenseLeader","Member",""):
                        raise ValueError("未知的公会头衔")
                    limits=self.guild_rules["guildLevelProperties"][str(group["guildLevel"])]
                    if title in ("AttackLeader","DefenseLeader"):
                        cap=limits["atkLeaderCap" if title=="AttackLeader" else "defLeaderCap"]
                        if sum(m["title"]==title and m["playerId"]!=target for m in group["members"])>=cap:
                            raise ValueError("这个头衔的名额已满")
                    self.db.execute("INSERT INTO guild_ranks(player,title) VALUES(?,?) ON CONFLICT(player) DO UPDATE SET title=excluded.title",
                                    (target,title if title != "Member" else ""))
                else:
                    new_rank={"promoteToOfficer":"Officer","promoteToViceLeader":"ViceLeader","demoteToMember":"Member"}[cmd]
                    if new_rank != "Member":
                        cap = 1 if new_rank == "ViceLeader" else self.guild_rules["guildLevelProperties"][str(group["guildLevel"])]["officerCap"]
                        if sum(m["role"] == new_rank and m["playerId"] != target for m in group["members"]) >= cap:
                            raise ValueError("这个职务的名额已满")
                    self.db.execute("INSERT INTO guild_ranks(player,rank) VALUES(?,?) ON CONFLICT(player) DO UPDATE SET rank=excluded.rank",(target,new_rank))
        return self.guild_view(pid)

    def require_friend(self, visitor, target):
        a, b = sorted((visitor, target))
        if not self.one("SELECT 1 FROM friends WHERE a=? AND b=? AND state='friends'", a, b):
            raise ValueError("目前只能访问已互加好友的玩家基地")

    def friend_land(self, visitor, target):
        self.require_friend(visitor,target)
        game = self.player(target)
        # The OpponentLand scene consumes map entities, not the owner's full home snapshot.
        visible = {"Placeable", "Construction", "ResourceTile", "BuildingUpgrade", "RequireWorkers",
                   "RadialModBuffable", "DefenseStructure", "Garrison","ShieldGenerator","BattleReward"}
        entities = {key: {"type": entity["type"], "c": {k: deepcopy(v) for k,v in entity["c"].items() if k in visible}}
                    for key,entity in game.progress.entities.items()}
        help_rules=game.progress.campaign.help_rules
        used=realm_assistance.recent(self,visitor,target,now_ms(),help_rules)
        pending={r["building"]:r for r in self.db.execute(
            "SELECT building,count(*) n,max(helper=?) mine FROM building_help WHERE owner=? AND state='pending' GROUP BY building",
            (visitor,target))}
        for key,entity in entities.items():
            if realm_assistance.rules(game,key):
                row=pending.get(key)
                can=realm_assistance.available(game,key,used,help_rules["maxAssists"],row["n"] if row else 0)
                entity["c"]["Assistance"]={"_t":"Assistance","assistable":bool(can and not (row and row["mine"]))}
        zones,withdraws=realm_raids.land(self,target)
        entities=realm_raids.loot_view(self,game,entities)
        return {"user": {"type":"user", "id":target, "username":self.name(target),
                         "level":game.progress.player["experience"]["level"], "iconUrl":game.portrait_url()},
                "land":deepcopy(game.progress.player["land"]), "entities":entities,
                "battle":{"canBeAttacked":realm_raids.ready(game) and realm_raids.ready(self.player(visitor)),"zones":zones,"withdraws":withdraws}, "remainingAssists":max(0,help_rules["maxAssists"]-len(used)),
                "lastModifiedAt":max(game.path.stat().st_mtime_ns//1_000_000,realm_raids.revision(self,target))}

    def chat(self,pid,room,message=None,cursor=0,*,count_only=False):
        if room=="guild":
            gid=self.membership(pid)
            if not gid:raise ValueError("请先加入公会")
            room="guild/"+str(gid)
        elif room!="world":raise ValueError("聊天频道无效")
        if message is not None:
            with self.db:
                self.db.execute("INSERT INTO messages(room,player,body,stamp) VALUES(?,?,?,?)",
                                (room,pid,label(message,500),now_ms()))
        cursor = max(0,int(cursor or 0))
        if count_only:
            return self.one("SELECT COUNT(*) FROM messages WHERE room=? AND id>?",room,cursor)[0]
        # First open shows recent history. While catching up, advance from the last delivered ID.
        if cursor:
            rows=self.db.execute("SELECT * FROM messages WHERE room=? AND id>? ORDER BY id LIMIT 100",(room,cursor)).fetchall()
        else:
            rows=reversed(self.db.execute("SELECT * FROM messages WHERE room=? ORDER BY id DESC LIMIT 100",(room,)).fetchall())
        rows=list(rows)
        portraits = {pid: self.portrait(pid) for pid in {r["player"] for r in rows}}
        messages=[{"id":r["id"],"playerId":r["player"],"username":self.name(r["player"]),"iconUrl":portraits[r["player"]],"message":r["body"],
                   "timestamp":r["stamp"],"chatType":0} for r in rows]
        return {"lastShownMessageId":messages[-1]["id"] if messages else int(cursor or 0),"messages":messages}

    def native(self,g,cmd,d,route=""):
        pid=g.profile["player_id"]
        try:
            result=realm_raids.request(self,g,cmd,d)
            if result is not None:return result
            if cmd=="assistBuilding" and isinstance(d.get("helpee"),str) and self.name(d["helpee"]):
                return realm_assistance.offer(self,g,d["helpee"],str(d.get("id","")),d.get("_localOrder"))
            if cmd in ("acceptAssistance","rejectAssistance"):
                return realm_assistance.accept(self,g,cmd,d)
            if cmd in realm_mail.COMMANDS:
                return realm_mail.handle(self,pid,cmd,d)
            if "bn-invasion" in route or "bn-minigvg" in route:
                competition=realm_competition.native(self,g,cmd,d,route)
                if competition is not None:return competition
            if cmd in realm_friends.COMMANDS:
                return realm_friends.handle(self,pid,cmd,d)
            if cmd in ("sendGuildChatMessage","getGuildChatMessages","getGuildChatMessagesCount"):
                if cmd == "getGuildChatMessagesCount":
                    count=self.chat(pid,"guild" if self.membership(pid) else "world",
                                    cursor=d.get("lastShownMessageId",0),count_only=True)
                    return {"guildChatMessagesCount":count}
                feed=self.chat(pid,"guild" if self.membership(pid) else "world",
                               d.get("message") if cmd=="sendGuildChatMessage" else None,d.get("lastShownMessageId",0))
                return {"guildChatMessages":feed,"guildChatMessagesCount":len(feed["messages"])}
            if cmd in ("createBNGuild","donateGoldToGuild"):
                return self.paid_guild_action(g,cmd,d)
            if cmd in ("createGuild","leaveGuild","tryJoinGuild","acceptRequestToJoinGuild","setGuildMessage","editGuild",
                       "sendGuildInvite","rejectGuildInvite","rejectRequestToJoinGuild","kickGuildMember",
                       "changeGuildLeader","setGuildMemberToTitle","promoteToOfficer","promoteToViceLeader","demoteToMember"):
                return self.guild_action(pid,cmd,d)
            if cmd=="getCurrentPlayerGuild":return self.guild_view(pid)
            if cmd in ("getNonMemberGuild","getNonMemberPlayerGuild"):
                return self.guild_view(pid,d.get("guildId") or self.membership(d.get("playerId")) or -1)
            if cmd in ("findGuild","getRandomGuilds"):
                query=str(d.get("guildName","")).casefold()
                groups=[self.guild_info(r["id"]) for r in self.db.execute("SELECT id,name FROM guilds ORDER BY id")
                        if query in r["name"].casefold()]
                return {"guilds":groups,"gameGuild":{"guildInfo":groups},"playerGuild":{"guildInfo":groups}}
            return self.arena.native(g,cmd,d,route)
        except (ValueError,TypeError,KeyError,sqlite3.IntegrityError) as exc:
            return {"success":False,"error":"名称、标签或成员已存在" if isinstance(exc,sqlite3.IntegrityError) else str(exc)}
