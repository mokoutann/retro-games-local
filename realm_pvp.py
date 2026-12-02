"""Matchmaking, player-owned formations and turn history for the shared host."""
from collections import Counter, defaultdict, deque
import json
import random
import secrets
import time
import uuid

from progression import now_ms
from realm_competition import active_arena, attack_value, edition, match_points
import realm_raids


class Arena:
    def __init__(self,realm):
        self.r=realm
        self.rules=realm.home.asset("BattleConfig")["settings"]
        self.async_rules=realm.home.asset("AsyncPVPConfig")
        self.waiting={}
        self.invites={}
        self.notifications=defaultdict(lambda:deque(maxlen=128))
        self.active={}
        for row in realm.db.execute("SELECT data FROM matches WHERE json_extract(data,'$.finished')=0"):
            match=json.loads(row["data"])
            if not match["finished"]:
                participants=match["sides"] if match["mode"]=="live" else [match["attacker"]]
                for pid in participants:self.active[pid]=match["id"]

    def push(self,pid,cmd,data):
        self.notifications[pid].append((cmd,data))

    def drain(self,pid):
        return list(self.notifications.pop(pid,()))

    def opponent(self,pid,points=0):
        return {"playerID":pid,"playerName":self.r.name(pid),"playerLevel":self.r.level(pid),
                "playerGuildName":(self.r.guild_info(self.r.membership(pid)) or {}).get("name",""),
                "playerIcon":self.r.portrait(pid),"clientVersion":"4.7.1","miniGVGScore":points}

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
            # Older hosts allowed more than five or more than two of a type. Keep valid slots in order.
            army=[]
            for slot in json.loads(row["formation"]):
                if len(army)==5:break
                try:army=self.async_formation(g,[*army,slot])
                except (KeyError,ValueError,TypeError):continue
            if army:return army
        for k in g.progress.units:
            n=g.progress.care.available(k)
            if n and k in g.progress.troops:
                tags = g.progress.troops[k].get("tags", ())
                count = min(2, n, *(g.progress.deploy_limits.get(tag, 2) for tag in tags))
                if count:return self.async_formation(g,[{"unitType":k,"unitId":i+1,"tileId":i} for i in range(count)])
        return []

    def async_formation(self,g,units):
        formation=self.formation(g,units)
        if len(formation)>5 or max(Counter(u["unitType"] for u in formation).values())>2:
            raise ValueError("异步竞技场每方最多部署五个单位，同类最多两个")
        return formation

    def protected_defenses(self,attacker):
        last=self.r.one("SELECT data FROM matches WHERE json_extract(data,'$.attacker')=? AND json_extract(data,'$.mode')='async' ORDER BY rowid DESC LIMIT 1",attacker)
        match=json.loads(last[0]) if last else {}
        repeat=set(match.get("sides",{})) if match.get("winner")==attacker else set()
        blocked=set()
        minimum=min(rule["value"] for rule in self.async_rules["defenseCount"])
        for player,count in self.r.db.execute("SELECT player,fights FROM async_defenses_taken WHERE fights>=?",(minimum,)):
            if player in repeat or player==attacker:continue
            level=self.r.level(player)
            limit=next((b["value"] for b in self.async_rules["defenseCount"] if b["minLevel"]<=level<=b["maxLevel"]),None)
            if limit is not None and count>=limit:blocked.add(player)
        return blocked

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

    def create(self,a,b,units_a,units_b,mode,ranked=False,*,ticket=None,energy=0):
        if a==b or not units_a or not units_b:raise ValueError("双方均需部署部队")
        if a in self.active or mode=="live" and b in self.active:raise ValueError("玩家正在战斗")
        if mode=="live":
            for pid,units in ((a,units_a),(b,units_b)):
                if len(units)>7:raise ValueError("实时对战最多派出七个单位")
                self.formation(self.r.player(pid),units)
        m={"id":uuid.uuid4().hex,"sides":{a:units_a,b:units_b},"turn":a,"seed":secrets.randbelow(2**30),
           "revision":1 if mode=="live" else 0,"finished":False,"mode":mode,"ranked":ranked,
           "attacker":a,"winner":"","last":now_ms(),"log":[]}
        with self.r.db:
            self.save(m)
            if mode=="live":
                for pid,units in m["sides"].items():
                    realm_raids.queue(self.r,pid,"arena-start/"+m["id"],[("LandRaid",{
                        "id":"arena/"+m["id"],"reserve":dict(Counter(u["unitType"] for u in units)),"expires":2**53-1})])
            if energy:
                self.r.db.execute("INSERT INTO async_defenses_taken VALUES(?,1) ON CONFLICT(player) DO UPDATE SET fights=fights+1",(b,))
                self.r.db.execute("INSERT INTO arena_mission_events(player,match,events) VALUES(?,?,?)",
                                  (a,"entry/"+m["id"],json.dumps([["ArenaEntryEnergy",energy]])))
            if ticket:
                self.r.db.execute("INSERT INTO arena_entries(player,ticket,match) VALUES(?,?,?)",(a,ticket,m["id"]))
        self.active[a]=m["id"]
        if mode=="live":
            self.active[b]=m["id"]
            for pid in (a,b):self.r.player(pid)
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
                    if event=="LandRaid":
                        realm_raids.apply(game,value)
                    elif event=="HealDeployed":
                        game.progress.care.heal_from(value["source"],value["kind"])
                    elif event=="ArenaInjuries":
                        game.profile["lastInjuredMatch"]=value["id"]
                        realm_raids.apply(game,value)
                    elif event=="ArenaEntryEnergy":
                        game.progress.wallet({"resources":{"pvp_energy":value}},sign=-1)
                    elif event=="ArenaReward":
                        game.progress.grant(value,storage_limited=True)
                    elif event=="ArenaSP":
                        for kind,earned in value.items():
                            game.progress.unit_customization(kind)["sp"]+=earned
                    elif event=="ArenaMatchBan":
                        game.profile["arenaCanMatchAt"]=max(game.profile.get("arenaCanMatchAt",0),value)
                    elif event=="MiniGvGScore":
                        contest=game.progress.services.events.get(value["id"])
                        if contest:
                            contest["competitionScore"]=max(0,contest.get("competitionScore",0)+value["points"])
                            contest["competitionPlayed"]=True
                            if "lostAttack" in value:
                                contest["arenaLosses"]=contest.get("arenaLosses",0)+1 if value["lostAttack"] else 0
                    else:game.progress.objective_event(event, value)
            game.profile["arenaMissionCursor"] = rows[-1]["id"]
            game.save()

    def async_reward(self,match,player,level):
        cfg=self.async_rules
        won=match["winner"]==player
        attacker=match["attacker"]==player
        amount={"resources":{}}
        reward={"XP":0,"SP":0,"amount":amount}
        def bracket(name):
            return next(row["value"] for row in cfg[name] if row["minLevel"]<=level<=row["maxLevel"])
        if attacker and won:
            # Local settlement uses the two level-specific gold values as an inclusive range.
            rng=random.Random(match["id"]+"/"+player)
            amount["money"]=rng.randint(*sorted((bracket("X"),bracket("Y"))))
            reward["XP"]=bracket("XP")
            for _ in range(bracket("chances")):
                rows=cfg["energyRewards"]
                row=rng.choices(rows,weights=[item["percent"] for item in rows])[0]
                for key,count in row["wealth"].get("resources",{}).items():
                    amount["resources"][key]=amount["resources"].get(key,0)+count
        elif attacker and not match.get("retreated"):
            amount["money"]=cfg["loseGold"]
            reward["XP"]=cfg["loseXP"]
        elif won:
            amount["money"]=bracket("X")
        return reward

    def live_reward(self,m,g,other,stamp):
        pid=g.profile["player_id"]
        if m["ranked"]:
            shares={}
            if m["winner"]==pid:
                army_value=sum(g.progress.troops[u["unitType"]]["stats"][u["level"]].get("pv",0) for u in m["sides"][other])
                weights={}
                for u in m["sides"][pid]:
                    kind=u["unitType"]
                    weight=4 if u["hp"] and u.get("dealt") else 2 if u["hp"] and u.get("hit") else 1
                    weights[kind]=max(weight,weights.get(kind,0))
                total=sum(weights.values())
                for kind,weight in weights.items():
                    c=g.progress.unit_customization(kind)
                    cap=g.progress.troops[kind]["stats"][c["lvl"]].get("levelCutoff",0)
                    shares[kind]=max(0,min(cap-c["sp"],(army_value*weight+total-1)//total))
            return {"SP":sum(shares.values()),"XP":0,"amount":{}},shares
        cfg=self.rules["pvp"]
        previous=self.r.one("SELECT stamp FROM live_friend_rewards WHERE player=? AND other=?",pid,other)
        if previous and stamp-previous[0]<cfg["friendRewardsTimeoutHours"]*3600000:
            return {"SP":0,"XP":0,"amount":{}},{}
        count=self.r.one("SELECT COUNT(*) FROM live_friend_rewards WHERE player=? AND stamp>?",pid,stamp-cfg["friendFightCountResetTimeHours"]*3600000)[0]+1
        ref=next(t["rewardTable"] for t in cfg["rewardTableConfig"] if t["minFights"]<=count<=t.get("maxFights",count))
        reward=self.roll_reward(g,ref,m["id"]+"/"+pid)
        self.r.db.execute("INSERT OR REPLACE INTO live_friend_rewards VALUES(?,?,?)",(pid,other,stamp))
        return reward,{}

    def finish(self,m,winner):
        if m["finished"]:return
        games = {pid:self.r.player(pid) for pid in m["sides"]}
        opponents = {pid:self.opponent(pid) for pid in m["sides"]}
        m["finished"]=True;m["winner"]=winner
        with self.r.db:
            self.save(m)
            if m["mode"]=="async" and not m.get("retreated"):
                self.r.db.execute("INSERT INTO async_ratings VALUES(?,?) ON CONFLICT(player) DO UPDATE SET rating=rating+excluded.rating",
                                  (m["attacker"],1 if m["winner"]==m["attacker"] else -1))
            for pid in m["sides"]:
                other=next(k for k in m["sides"] if k!=pid)
                awarded=self.rules["pvpVictoryPointsWin" if winner==pid else "pvpVictoryPointsDefeat"] if m.get("ranked") else 0
                _,reset=self.period(pid,start=bool(awarded))
                if awarded:self.r.db.execute("INSERT INTO victory_scores VALUES(?,?,?) ON CONFLICT(player,reset) "
                    "DO UPDATE SET points=points+excluded.points",(pid,reset,awarded))
                row={"match":m["id"],"mode":m["mode"],"opponent":opponents[other],"winner":winner,"youWon":winner==pid,
                     "victoryPoints":awarded,"rewards":{"SP":0,"XP":0,"amount":{}},"miniGVGPoints":0,"miniGVGStars":0}
                events = []
                if m["mode"]=="live":
                    stamp=now_ms()
                    if m.get("ranked") and m.get("idlePlayer")==pid:
                        events.append(("ArenaMatchBan",stamp+1000*self.rules["pvpDebuffTime"]))
                    row["rewards"],shares=self.live_reward(m,games[pid],other,stamp)
                    events.append(("ArenaReward",row["rewards"]))
                    if shares:events.append(("ArenaSP",shares))
                    events.append(("LandRaid",{"id":"arena/"+m["id"],"reserve":dict(Counter(u["unitType"] for u in m["sides"][pid])),
                                              "expires":stamp+self.rules["pvpCoolDownTime"]*1000}))
                if m.get("ranked"):
                    events.append(("FinishRandomPvP", None))
                    if pid == winner:
                        events.append(("WinRandomPvP", None))
                    events.append(("AchieveVictoryPoints", self.daily(games[pid])["points"]))
                elif m["mode"]=="async":
                    if pid==m["attacker"]:
                        wounded=dict(Counter(u["unitType"] for u in m["sides"][pid] if u["hp"]<=0))
                        events.append(("ArenaInjuries",{"id":m["id"],"source":"pvp/"+m["id"],"wounded":wounded}))
                    row["rewards"]=self.async_reward(m,pid,games[pid].progress.player["experience"]["level"])
                    if pid==m["attacker"] and not m.get("retreated"):
                        progress=games[pid].progress
                        points=sum(progress.troops[u["unitType"]]["stats"][u["level"]].get("rewards",{}).get("SP",0)
                                   for u in m["sides"][other] if not u["hp"])
                        deployed=[u["unitType"] for u in m["sides"][pid]]
                        share,extra=divmod(points,len(deployed))
                        earned={}
                        for kind in set(deployed):
                            c=progress.unit_customization(kind)
                            cap=progress.troops[kind]["stats"][c["lvl"]].get("levelCutoff",0)
                            earned[kind]=max(0,min(cap-c["sp"],share*deployed.count(kind)+deployed[:extra].count(kind)))
                        row["rewards"]["SP"]=sum(earned.values())
                        if any(earned.values()):events.append(("ArenaSP",earned))
                    events.append(("ArenaReward",row["rewards"]))
                    if winner==pid==m["attacker"]:
                        events.append(("DefeatEncounter","AsyncPvPEncounter"))
                    stamp=now_ms()
                    contest=active_arena(games[pid],stamp)
                    other_contest=active_arena(games[other],stamp)
                    if (contest and other_contest and self.r.membership(pid) and self.r.membership(other)
                            and self.r.membership(pid)!=self.r.membership(other)
                            and edition(games[pid].profile,contest)==edition(games[other].profile,other_contest)):
                        points,stars=match_points(self.r,games[pid],contest,m,stamp)
                        delta={"id":contest["id"],"points":points}
                        if pid==m["attacker"]:delta["lostAttack"]=winner!=pid
                        events.append(("MiniGvGScore",delta))
                        row.update(miniGVGPoints=points,miniGVGStars=stars)
                self.r.db.execute("INSERT OR IGNORE INTO results(player,data,match) VALUES(?,?,?)",(pid,json.dumps(row),m["id"]))
                if events:
                    self.r.db.execute("INSERT OR IGNORE INTO arena_mission_events(player,match,events) VALUES(?,?,?)",
                                      (pid, m["id"], json.dumps(events)))
                if self.active.get(pid)==m["id"]:self.active.pop(pid)
                if m["mode"]=="live":
                    self.push(pid,"pvpGameFinished",{"battleId":m["id"],"youWon":winner==pid,
                        "reward":row["rewards"],"victoryPoints":awarded,"rewardsResetAt":reset})
        for game in games.values():
            self.apply_mission_results(game)

    def period(self,pid,*,start=False):
        length=self.rules["pvpVictoryPointsRefreshHours"]*3600000
        stamp=now_ms()
        row=self.r.one("SELECT reset FROM arena_clocks WHERE player=?",pid)
        if not row:
            row=self.r.one("SELECT max(reset) FROM victory_scores WHERE player=? AND reset>?",pid,stamp)
        if row and row[0] and row[0]>stamp:return row[0]-length,row[0]
        if not start:return 0,0
        self.r.db.execute("INSERT OR REPLACE INTO arena_clocks VALUES(?,?)",(pid,stamp+length))
        return stamp,stamp+length

    def daily(self,g):
        pid=g.profile["player_id"]
        _,reset=self.period(pid)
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
            rewards=self.roll_reward(g,refs[slot],f'{g.profile["player_id"]}/{daily["resetAt"]}/{slot}')
            g.progress.grant(rewards, storage_limited=True)
            receipts[str(slot)]=rewards
            g.save()
        return {"rewards":receipts[str(slot)],"victoryPoints":self.daily(g)}

    def roll_reward(self,g,ref,seed):
        rewards={"amount":{"resources":{}},"XP":0,"SP":0,"units":{}}
        for bundle in g.progress.roll_loot(ref,random.Random(seed)):
            rewards["XP"]+=bundle.get("XP",0)
            for key,value in bundle.get("amount",{}).items():
                if key=="resources":
                    for k,v in value.items():rewards["amount"][key][k]=rewards["amount"][key].get(k,0)+v
                else:rewards["amount"][key]=rewards["amount"].get(key,0)+value
            for k,v in bundle.get("units",{}).items():rewards["units"][k]=rewards["units"].get(k,0)+v
        return rewards

    def match_for(self,pid,d):
        m=self.get(d.get("battleId") or self.active.get(pid,""))
        if not m or pid not in m["sides"]:raise ValueError("没有这场对战")
        return m

    def move(self,m,pid,cmd,d):
        if m["finished"]:return {"finished":True,"winner":m["winner"]}
        if m["turn"]!=pid or int(d.get("stateCount",m["revision"]))!=m["revision"]:
            raise ValueError("请等待自己的回合或重新同步战斗状态")
        other=next(k for k in m["sides"] if k!=pid)
        if cmd=="attackTimeOut":
            if now_ms()-m.get("timerAt",m["last"])<self.rules["pvpAttackIdleTime"]*1000:
                raise ValueError("本回合的出手时间尚未结束")
            misses=m.setdefault("misses",{})
            misses[pid]=misses.get(pid,0)+1
            if misses[pid]>=self.rules["pvp"]["timeoutsBeforeDrop"]:
                m["idlePlayer"]=pid
                self.finish(m,other)
                return {"stateCount":m["revision"],"finished":True,"winner":other}
        else:m.setdefault("misses",{}).pop(pid,None)
        if cmd=="advanceBattle":
            unit=next((u for u in m["sides"][pid] if u["unitId"]==int(d.get("unitId",-1)) and u["hp"]>0),None)
            if not unit:raise ValueError("出手单位无效")
            damages=d.get("thd",{})
            if not isinstance(damages,dict):raise ValueError("伤害格式无效")
            targets={str(u["unitId"]):u for u in m["sides"][other]}
            if any(k not in targets or type(v)!=int or not 0<=v<=1000000 for k,v in damages.items()):
                raise ValueError("伤害目标或数值无效")
            for k,v in damages.items():
                if targets[k]["hp"]>0 and v:
                    targets[k]["hit"]=unit["dealt"]=True
                targets[k]["hp"]=max(0,targets[k]["hp"]-v)
        previous=m["revision"]
        m["revision"]+=1;m["turn"]=other;m["last"]=now_ms()
        m.pop("timer",None)
        m.pop("timerAt",None)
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
        can_match=g.profile.get("arenaCanMatchAt",0)
        if cmd=="getPvPInfo":return {"canMatchAt":can_match if can_match>now_ms() else 0,"victoryPoints":self.daily(g)}
        if cmd=="collectPvPRewards":return self.prize(g,d.get("slot"))
        if cmd=="findMatches":
            protected=self.protected_defenses(pid)
            peers=[r["id"] for r in self.r.roster() if r["id"]!=pid and r["id"] not in protected]
            # There is no original matchmaking service. Rank locally from completed attacks, including older saves.
            ranks=dict(self.r.db.execute("SELECT player,rating FROM async_ratings"))
            level=g.progress.player["experience"]["level"]
            peers.sort(key=lambda other:(abs(self.r.level(other)-level),abs(ranks.get(other,0)-ranks.get(pid,0))))
            scores={}
            stamp=now_ms()
            contest=active_arena(g,stamp)
            guild=self.r.membership(pid)
            if contest and guild:
                for other in peers:
                    other_guild=self.r.membership(other)
                    if not other_guild or other_guild==guild:continue
                    foe=self.r.player(other)
                    live=active_arena(foe,stamp)
                    if live and edition(foe.profile,live)==edition(g.profile,contest):
                        defenders=self.defense(foe)
                        if defenders:scores[other]=attack_value(self.r,g,contest,defenders,stamp)
            return {"opponents":[self.opponent(other,scores.get(other,0)) for other in peers],
                    "miniGVGScores":scores,"victoryPoints":self.daily(g)["points"]}
        if cmd=="getDefenseFormation":return {"Entry":self.defense(g)}
        if cmd=="setDefenseFormation":
            units=self.async_formation(g,d["units"])
            with self.r.db:self.r.db.execute("INSERT OR REPLACE INTO defenses VALUES(?,?)",(pid,json.dumps(units)))
            return {"Entry":units}
        if cmd=="setupCombatAgainstPlayer":
            enemy=str(d["playerID"])
            if enemy==pid:raise ValueError("请选择其他玩家")
            if enemy in self.protected_defenses(pid):raise ValueError("对方本次离线防守次数已满")
            units=self.defense(self.r.player(enemy))
            if not units:raise ValueError("对方尚未部署部队")
            return {"Entry":units}
        if cmd=="startCombatAgainstPlayer":
            ticket=d.get("_localOrder")
            if ticket:
                saved=self.r.one("SELECT match FROM arena_entries WHERE player=? AND ticket=?",pid,ticket)
                if saved:
                    self.apply_mission_results(g)
                    return dict(self.view(self.get(saved["match"])),battleXpBoost=100)
            enemy=str(d["enemyId"])
            if enemy in self.protected_defenses(pid):raise ValueError("对方本次离线防守次数已满")
            units=self.defense(self.r.player(enemy))
            formation=self.async_formation(g,d["units"])
            cost=self.async_rules["fightCost"]
            if g.progress.player["resources"]["wealth"]["resources"].get("pvp_energy",0)<cost:
                raise ValueError("竞技场能量不足")
            m=self.create(pid,enemy,formation,units,"async",ticket=ticket,energy=cost)
            self.apply_mission_results(g)
            return dict(self.view(m),battleXpBoost=100)
        if cmd=="getAsyncResults":
            with self.r.db:
                rows=self.r.db.execute("SELECT id,data FROM results WHERE player=? AND id>COALESCE("
                    "(SELECT last FROM async_cursors WHERE player=?),0) AND json_extract(data,'$.mode')='async' "
                    "ORDER BY id LIMIT 20",(pid,pid)).fetchall()
                if rows:self.r.db.execute("INSERT OR REPLACE INTO async_cursors VALUES(?,?)",(pid,rows[-1]["id"]))
            reports=[]
            for row in rows:
                report=json.loads(row["data"])
                # The stored winner is an account ID. The original AsyncResult model consumes a BOOL.
                if isinstance(report.get("winner"),str):
                    report["winner"]=report["winner"]==pid
                reports.append(report)
            return {"results":reports}
        if cmd in ("getMatch","startInvitePvP"):
            if cmd=="getMatch" and can_match>now_ms():raise ValueError("随机对战的等待时间尚未结束")
            units=self.formation(g,d["units"])
            if len(units)>7:raise ValueError("实时对战最多派出七个单位")
            target=str(d.get("otherPlayer","")) if cmd=="startInvitePvP" else ""
            if target and (not self.r.name(target) or target==pid):raise ValueError("邀请目标无效")
            if pid in self.active:
                raise ValueError("上一次对战仍在进行，请在玩家大厅查看或退出")
            if cmd=="getMatch":
                with self.r.db:self.period(pid,start=True)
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
                    m["timerAt"]=now_ms()
                    with self.r.db:self.save(m)
            if cmd=="opponentIdle" and m["mode"]=="live" and m["turn"]!=pid and now_ms()-m.get("timerAt",m["last"])>=self.rules["pvp"]["dropAfterIdle"]*1000:
                m["idlePlayer"]=m["turn"]
                self.finish(m,pid)
            return {"view":v,"scene":v,"turn":m["turn"],"turns":m["log"],"stateCount":m["revision"]}
        if is_pvp and cmd in ("advanceBattle","pass","attackTimeOut","cancelBattle","endBattle","finishBattle"):
            m=self.match_for(pid,d);other=next(k for k in m["sides"] if k!=pid)
            if m["mode"]=="async" and pid!=m["attacker"]:raise ValueError("不是这场进攻的玩家")
            if cmd=="cancelBattle":
                m["retreated"]=True
                self.finish(m,other)
            elif m["mode"]=="async":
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
            result=self.r.one("SELECT data FROM results WHERE player=? AND match=?",pid,m["id"]) if m["finished"] else None
            return {"finished":m["finished"],"winner":m["winner"],"rewards":json.loads(result["data"])["rewards"] if result else {}}
        return None
