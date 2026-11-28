"""Matchmaking, player-owned formations and turn history for the shared host."""
from collections import Counter, defaultdict, deque
import json
import random
import secrets
import time
import uuid

from progression import now_ms


class Arena:
    def __init__(self,realm):
        self.r=realm
        self.rules=realm.home.asset("BattleConfig")["settings"]
        self.waiting={}
        self.invites={}
        self.notifications=defaultdict(lambda:deque(maxlen=128))
        self.active={}
        for row in realm.db.execute("SELECT data FROM matches"):
            match=json.loads(row["data"])
            if not match["finished"]:
                participants=match["sides"] if match["mode"]=="live" else [match["attacker"]]
                for pid in participants:self.active[pid]=match["id"]

    def push(self,pid,cmd,data):
        self.notifications[pid].append((cmd,data))

    def drain(self,pid):
        return list(self.notifications.pop(pid,()))

    def opponent(self,pid):
        return {"playerID":pid,"playerName":self.r.name(pid),"playerLevel":self.r.level(pid),
                "playerGuildName":(self.r.guild_info(self.r.membership(pid)) or {}).get("name",""),
                "playerIcon":self.r.portrait(pid),"clientVersion":"4.7.1","miniGVGScore":0}

    def formation(self,g,units):
        if not isinstance(units,list) or not 1<=len(units)<=15:
            raise ValueError("请部署 1 至 15 个已拥有的单位")
        out=[];counts=Counter();ids=set();tiles=set()
        for i,u in enumerate(units):
            kind=u["unitType"];uid=int(u.get("unitId",i+1));tile=int(u.get("tileId",u.get("gridId",i)))
            counts[kind]+=1
            if (kind not in g.progress.troops or counts[kind]>g.progress.care.available(kind)
                    or uid in ids or tile in tiles or not 0<=tile<15):
                raise ValueError("阵型单位、数量或格位无效")
            ids.add(uid);tiles.add(tile)
            level=g.progress.unit_customization(kind)["lvl"]
            stats=g.progress.troops[kind]["stats"][level]
            out.append({"unitType":kind,"unitName":kind,"unitId":uid,"id":uid,"tileId":tile,"gridId":tile,
                        "level":level,"hp":stats["hp"],"armor":stats.get("armorHp",0)})
        error = g.progress.deployment_error(out)
        if error:
            raise ValueError(error)
        return out

    def defense(self,g):
        row=self.r.one("SELECT formation FROM defenses WHERE player=?",g.profile["player_id"])
        if row:
            try:return self.formation(g,json.loads(row["formation"]))
            except ValueError:pass
        for k in g.progress.units:
            n=g.progress.care.available(k)
            if n and k in g.progress.troops:
                tags = g.progress.troops[k].get("tags", ())
                count = min(3, n, *(g.progress.deploy_limits.get(tag, 3) for tag in tags))
                return self.formation(g,[{"unitType":k,"unitId":i+1,"tileId":i} for i in range(count)])
        return []

    def get(self,mid):
        row=self.r.one("SELECT data FROM matches WHERE id=?",mid)
        return json.loads(row["data"]) if row else None

    def save(self,m):
        self.r.db.execute("INSERT OR REPLACE INTO matches VALUES(?,?)",(m["id"],json.dumps(m,separators=(",",":"))))

    def view(self,m):
        players={}
        for pid,units in m["sides"].items():
            layout={str(u["unitId"]):dict(u,id=u["unitId"],unitName=u["unitType"]) for u in units}
            players[pid]={"id":pid,"user":{"id":pid,"uuid":pid,"username":self.r.name(pid),"level":self.r.level(pid),"iconUrl":self.r.portrait(pid)},
                          "layout":{"units":layout},"units":units}
        scene={"id":m["id"],"battleId":m["id"],"baseSeed":m["seed"],"battleSpBoost":100,"players":players}
        return {**scene,"scene":scene,"turn":m["turn"],"stateCount":m["revision"],"round":m["revision"]//2+1}

    def create(self,a,b,units_a,units_b,mode,ranked=False):
        if a==b or not units_a or not units_b:raise ValueError("双方均需部署部队")
        if a in self.active or mode=="live" and b in self.active:raise ValueError("玩家正在战斗")
        m={"id":uuid.uuid4().hex,"sides":{a:units_a,b:units_b},"turn":a,"seed":secrets.randbelow(2**30),
           "revision":1 if mode=="live" else 0,"finished":False,"mode":mode,"ranked":ranked,
           "attacker":a,"winner":"","last":now_ms(),"log":[]}
        with self.r.db:self.save(m)
        self.active[a]=m["id"]
        if mode=="live":
            self.active[b]=m["id"]
            view=self.view(m)
            for pid in (a,b):self.push(pid,"pvpGameStarted",{"view":view,"scene":view,**view})
        return m

    def apply_mission_results(self, game):
        cursor = game.profile.get("arenaMissionCursor", 0)
        rows = self.r.db.execute("SELECT id,events FROM arena_mission_events WHERE player=? AND id>? ORDER BY id",
                                 (game.profile["player_id"], cursor)).fetchall()
        if rows:
            for row in rows:
                for event, value in json.loads(row["events"]):
                    game.progress.objective_event(event, value)
            game.profile["arenaMissionCursor"] = rows[-1]["id"]
            game.save()

    def finish(self,m,winner):
        if m["finished"]:return
        games = {pid:self.r.player(pid) for pid in m["sides"]}
        opponents = {pid:self.opponent(pid) for pid in m["sides"]}
        m["finished"]=True;m["winner"]=winner
        with self.r.db:
            self.save(m)
            for pid in m["sides"]:
                other=next(k for k in m["sides"] if k!=pid)
                awarded=self.rules["pvpVictoryPointsWin" if winner==pid else "pvpVictoryPointsDefeat"] if m.get("ranked") else 0
                _,reset=self.period()
                if awarded:self.r.db.execute("INSERT INTO victory_scores VALUES(?,?,?) ON CONFLICT(player,reset) "
                    "DO UPDATE SET points=points+excluded.points",(pid,reset,awarded))
                row={"match":m["id"],"mode":m["mode"],"opponent":opponents[other],"winner":winner,"youWon":winner==pid,
                     "victoryPoints":awarded,"rewards":{"SP":0,"XP":0,"amount":{}},"miniGVGPoints":0,"miniGVGStars":0}
                self.r.db.execute("INSERT OR IGNORE INTO results(player,data,match) VALUES(?,?,?)",(pid,json.dumps(row),m["id"]))
                events = []
                if m.get("ranked"):
                    events.append(("FinishRandomPvP", None))
                    if pid == winner:
                        events.append(("WinRandomPvP", None))
                    events.append(("AchieveVictoryPoints", self.daily(games[pid])["points"]))
                elif m["mode"] == "async" and winner == pid == m["attacker"]:
                    events.append(("DefeatEncounter", "AsyncPvPEncounter"))
                if events:
                    self.r.db.execute("INSERT OR IGNORE INTO arena_mission_events(player,match,events) VALUES(?,?,?)",
                                      (pid, m["id"], json.dumps(events)))
                if self.active.get(pid)==m["id"]:self.active.pop(pid)
                if m["mode"]=="live":
                    self.push(pid,"pvpGameFinished",{"battleId":m["id"],"youWon":winner==pid,
                        "reward":{"SP":0,"XP":0,"amount":{}},"victoryPoints":awarded,"rewardsResetAt":reset})
        for game in games.values():
            self.apply_mission_results(game)

    def period(self):
        length=self.rules["pvpVictoryPointsRefreshHours"]*3600000
        start=now_ms()//length*length
        return start,start+length

    def daily(self,g):
        _,reset=self.period()
        pid=g.profile["player_id"]
        row=self.r.one("SELECT points FROM victory_scores WHERE player=? AND reset=?",pid,reset)
        refs=self.rules["pvpVictoryPointsRewardRefs"]
        claims=g.profile.get("victoryPrizes",{})
        return {"resetAt":reset,"points":min(row["points"] if row else 0,len(refs)*self.rules["pvpVictoryPointsPerSlot"]),
                "rewardsCollected":[claims.get("reset")==reset and str(i) in claims for i in range(len(refs))]}

    def prize(self,g,slot):
        refs=self.rules["pvpVictoryPointsRewardRefs"]
        daily=self.daily(g)
        if type(slot)!=int or not 0<=slot<len(refs) or daily["points"]<(slot+1)*self.rules["pvpVictoryPointsPerSlot"]:
            raise ValueError("尚未达到该档胜利点数")
        receipts=g.profile.setdefault("victoryPrizes",{})
        if receipts.get("reset")!=daily["resetAt"]:
            receipts.clear();receipts["reset"]=daily["resetAt"]
        if str(slot) not in receipts:
            rewards={"amount":{"resources":{}},"XP":0,"units":{}}
            rng=random.Random(f'{g.profile["player_id"]}/{daily["resetAt"]}/{slot}')
            for bundle in g.progress.roll_loot(refs[slot],rng):
                rewards["XP"]+=bundle.get("XP",0)
                for key,value in bundle.get("amount",{}).items():
                    if key=="resources":
                        for k,v in value.items():rewards["amount"][key][k]=rewards["amount"][key].get(k,0)+v
                    else:rewards["amount"][key]=rewards["amount"].get(key,0)+value
                for k,v in bundle.get("units",{}).items():rewards["units"][k]=rewards["units"].get(k,0)+v
            g.progress.grant(rewards, storage_limited=True)
            receipts[str(slot)]=rewards
            g.save()
        return {"rewards":receipts[str(slot)],"victoryPoints":self.daily(g)}

    def match_for(self,pid,d):
        m=self.get(d.get("battleId") or self.active.get(pid,""))
        if not m or pid not in m["sides"]:raise ValueError("没有这场对战")
        return m

    def move(self,m,pid,cmd,d):
        if m["finished"]:return {"finished":True,"winner":m["winner"]}
        if m["turn"]!=pid or int(d.get("stateCount",m["revision"]))!=m["revision"]:
            raise ValueError("请等待自己的回合或重新同步战斗状态")
        other=next(k for k in m["sides"] if k!=pid)
        if cmd=="advanceBattle":
            unit=next((u for u in m["sides"][pid] if u["unitId"]==int(d.get("unitId",-1)) and u["hp"]>0),None)
            if not unit:raise ValueError("出手单位无效")
            damages=d.get("thd",{})
            if not isinstance(damages,dict):raise ValueError("伤害格式无效")
            targets={str(u["unitId"]):u for u in m["sides"][other]}
            if any(k not in targets or type(v)!=int or not 0<=v<=1000000 for k,v in damages.items()):
                raise ValueError("伤害目标或数值无效")
            for k,v in damages.items():targets[k]["hp"]=max(0,targets[k]["hp"]-v)
        previous=m["revision"]
        m["revision"]+=1;m["turn"]=other;m["last"]=now_ms()
        m.pop("timer",None)
        packet={"battleId":m["id"],"stateCount":previous,"turn":other,"turnSeed":m["seed"]+m["revision"],
                "attackData":dict(d,skip=cmd!="advanceBattle",**({"pass":True} if cmd!="advanceBattle" else {}))}
        m["log"].append(packet)
        for player in m["sides"]:self.push(player,"pvpPlayerTurnUpdate",packet)
        if len(m["log"])>=500 or not any(u["hp"]>0 for u in m["sides"][other]):
            self.finish(m,pid)
        else:
            with self.r.db:self.save(m)
        return {"stateCount":m["revision"],"finished":m["finished"],"winner":m["winner"]}

    def native(self,g,cmd,d,route):
        pid=g.profile["player_id"]
        if cmd=="getPvPInfo":return {"canMatchAt":0,"victoryPoints":self.daily(g)}
        if cmd=="collectPvPRewards":return self.prize(g,d.get("slot"))
        if cmd=="findMatches":
            return {"opponents":[self.opponent(r["id"]) for r in self.r.roster() if r["id"]!=pid],
                    "miniGVGScores":{},"victoryPoints":0,"rewards":[]}
        if cmd=="getDefenseFormation":return {"Entry":self.defense(g)}
        if cmd=="setDefenseFormation":
            units=self.formation(g,d["units"])
            with self.r.db:self.r.db.execute("INSERT OR REPLACE INTO defenses VALUES(?,?)",(pid,json.dumps(units)))
            return {"Entry":units}
        if cmd=="setupCombatAgainstPlayer":
            enemy=str(d["playerID"])
            if enemy==pid:raise ValueError("请选择其他玩家")
            units=self.defense(self.r.player(enemy))
            if not units:raise ValueError("对方尚未部署部队")
            return {"Entry":units}
        if cmd=="startCombatAgainstPlayer":
            enemy=str(d["enemyId"]);units=self.defense(self.r.player(enemy))
            m=self.create(pid,enemy,self.formation(g,d["units"]),units,"async")
            return dict(self.view(m),battleXpBoost=100)
        if cmd=="getAsyncResults":
            with self.r.db:
                rows=self.r.db.execute("SELECT id,data FROM results WHERE player=? AND id>COALESCE("
                    "(SELECT last FROM async_cursors WHERE player=?),0) ORDER BY id LIMIT 20",(pid,pid)).fetchall()
                if rows:self.r.db.execute("INSERT OR REPLACE INTO async_cursors VALUES(?,?)",(pid,rows[-1]["id"]))
            rows=[row for row in rows if json.loads(row["data"]).get("mode")=="async"]
            return {"results":[json.loads(row["data"]) for row in rows]}
        if cmd in ("getMatch","startInvitePvP"):
            units=self.formation(g,d["units"])
            target=str(d.get("otherPlayer","")) if cmd=="startInvitePvP" else ""
            if target and (not self.r.name(target) or target==pid):raise ValueError("邀请目标无效")
            if pid in self.active:
                raise ValueError("上一次对战仍在进行，请在玩家大厅查看或退出")
            stamp=time.monotonic()
            self.waiting={p:v for p,v in self.waiting.items() if stamp-v[2]<180}
            for p,(roster,wants,_) in list(self.waiting.items()):
                if p==pid or target and p!=target or wants and wants!=pid:continue
                self.waiting.pop(p);self.waiting.pop(pid,None)
                return self.view(self.create(p,pid,roster,units,"live",ranked=not (target or wants)))
            self.waiting[pid]=(units,target,stamp)
            return {"waiting":True}
        if cmd in ("invitePlayerToPvP","acceptPvPInvite","rejectPvPInvite","cancelPvPInvite","cancelMatching"):
            other=str(d.get("otherPlayer",""))
            if cmd=="cancelMatching":
                self.waiting.pop(pid,None)
                return {"success":True}
            if not self.r.name(other) or other==pid:raise ValueError("玩家不存在")
            if cmd=="invitePlayerToPvP":self.invites[(pid,other)]=now_ms()+180000
            elif cmd in ("acceptPvPInvite","rejectPvPInvite") and self.invites.pop((other,pid),0)<now_ms():
                raise ValueError("邀请已失效")
            elif cmd=="cancelPvPInvite":
                self.waiting.pop(pid,None);self.invites.pop((pid,other),None)
                if pid in self.active:
                    m=self.match_for(pid,{})
                    if other in m["sides"]:self.finish(m,other)
            event={"invitePlayerToPvP":"pvpInvite","acceptPvPInvite":"pvpInviteAccept","rejectPvPInvite":"pvpInviteReject",
                   "cancelPvPInvite":"pvpInviteCancel"}[cmd]
            self.push(other,event,{"otherPlayer":pid,"id":pid,"username":self.r.name(pid),"iconUrl":self.r.portrait(pid),"level":self.r.level(pid)})
            return {"success":True}
        is_pvp="bn-pvp" in route or "bn-async" in route or (
            bool(d.get("battleId")) and self.active.get(pid)==d.get("battleId"))
        if cmd in ("waitingForMatch","verifyState","opponentIdle","startAttackTimer"):
            if pid not in self.active:return {"waiting":pid in self.waiting}
            m=self.match_for(pid,d);v=self.view(m)
            if cmd=="startAttackTimer" and m["turn"]==pid and not m.get("timer"):
                count=int(d.get("stateCount",m["revision"]))
                # The stock client counts the start notification before requesting its first timer.
                if not m["log"] and count in (1,2):m["revision"]=count
                if count==m["revision"]:
                    for p in m["sides"]:self.push(p,"pvpStartAttackTimer",{"battleId":m["id"],"stateCount":count})
                    m["revision"]+=1
                    m["timer"]=True
                    with self.r.db:self.save(m)
            if cmd=="opponentIdle" and m["turn"]!=pid and now_ms()-m["last"]>=120000:self.finish(m,pid)
            return {"view":v,"scene":v,"turn":m["turn"],"turns":m["log"],"stateCount":m["revision"]}
        if is_pvp and cmd in ("advanceBattle","pass","attackTimeOut","cancelBattle","endBattle","finishBattle"):
            m=self.match_for(pid,d);other=next(k for k in m["sides"] if k!=pid)
            if cmd=="cancelBattle":self.finish(m,other)
            elif m["mode"]=="async":
                if pid!=m["attacker"]:raise ValueError("不是这场进攻的玩家")
                if not m["finished"]:
                    for owner,key in ((other,"athd"),(pid,"dthd")):
                        for u in m["sides"][owner]:
                            v=d.get(key,{}).get(str(u["unitId"]),0)
                            if type(v)!=int or v<0:raise ValueError("伤害无效")
                            u["hp"]=max(0,u["hp"]-v)
                    if d.get("done") or cmd in ("endBattle","finishBattle"):
                        self.finish(m,pid if not any(u["hp"] for u in m["sides"][other]) else other)
                    else:
                        with self.r.db:self.save(m)
            else:return self.move(m,pid,cmd,d)
            return {"finished":m["finished"],"winner":m["winner"],"rewards":{"SP":0,"XP":0,"amount":{}}}
        return None
