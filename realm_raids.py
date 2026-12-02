"""Friend outpost battles. The shared combat result and both players' changes commit together."""
from collections import Counter
from copy import deepcopy
import json
import secrets
import uuid

from progression import now_ms


def ready(game):
    return any("ShieldGenerator" in e["c"] and not e["c"]["ShieldGenerator"].get("on",True)
               and e["c"].get("Construction",{}).get("isCollected",True) for e in game.progress.entities.values())


def overlaps(bounds,pos,width=1,height=1):
    return (pos["x"]<bounds["x"]+bounds["width"] and bounds["x"]<pos["x"]+width and
            pos["y"]<bounds["y"]+bounds["height"] and bounds["y"]<pos["y"]+height)


def work_rate(realm,game,building):
    entity=game.progress.entities.get(str(building),{})
    pos=entity.get("c",{}).get("Placeable")
    if not pos:return 100
    cfg=game.progress.compositions[entity["type"]]["componentConfigs"].get("Placeable",{})
    w,h=cfg.get("width",1),cfg.get("height",1)
    if pos.get("flip"):w,h=h,w
    # AttackZoneManager asks for centerLocation when it applies the work multiplier.
    center_x,center_y=pos["x"]+w/2,pos["y"]+h/2
    stamp=now_ms()
    for row in realm.db.execute("SELECT zone FROM land_raids WHERE defender=? AND state='occupation' AND expires>?",(game.profile["player_id"],stamp)):
        z=json.loads(row[0])
        bounds=z["landBounds"]
        if (not z.get("parent") and stamp<z["occupyUntil"] and bounds["x"]<=center_x<bounds["x"]+bounds["width"]
                and bounds["y"]<=center_y<bounds["y"]+bounds["height"]):
            return game.progress.campaign.battle_rules["zones"][z["mode"]]["successAction"][0]["workMultiplierPercent"]
    return 100


def preview(realm,g,target,d):
    pid=g.profile["player_id"]
    realm.require_friend(pid,target)
    defender=realm.player(target)
    if not ready(g) or not ready(defender):raise ValueError("双方都需要竣工的战旗并选择「攻击好友」。")
    mode=d.get("missionId","occupation")
    if mode not in ("occupation","withdraw"):raise ValueError("请选择占领或突袭。")
    rules=g.progress.campaign.battle_rules["zones"][mode]
    if not all(type(d.get(k)) is int for k in ("x","y")):raise ValueError("请选择地图上的目标位置。")
    area={"x":d["x"],"y":d["y"],"width":rules["size"]["x"],"height":rules["size"]["y"]}
    troops=[]
    defenses=[]
    loot={}
    for key,entity in defender.progress.entities.items():
        c=entity["c"]
        if not c.get("Construction",{}).get("isCollected",True) or "Placeable" not in c:continue
        cfg=defender.progress.compositions[entity["type"]]["componentConfigs"]
        pos=c["Placeable"]
        w,h=(cfg.get("Placeable",{}).get(axis,1) for axis in ("width","height"))
        if pos.get("flip"):w,h=h,w
        if overlaps(area,pos,w,h) and "BattleReward" in cfg:loot[key]=entity["type"]
        for component in ("Garrison","DefenseStructure"):
            if component not in cfg:continue
            radius=cfg[component].get("radius",0)
            coverage={"x":pos["x"]-radius,"y":pos["y"]-radius}
            if not overlaps(area,coverage,w+2*radius,h+2*radius):continue
            if component=="Garrison":
                troops.extend((key,"garrison",kind) for kind in defender.progress.care.garrisons.get(key,()))
            elif c.get(component,{}).get("state","normal")=="normal" and cfg[component].get("unitId"):
                defenses.append((key,"defense",cfg[component]["unitId"]))
    if not loot and not troops and not defenses:raise ValueError("选区内没有可以攻击的建筑或守军。")
    for row in realm.db.execute("SELECT zone FROM land_raids WHERE defender=? AND expires>?",(target,now_ms())):
        prior=json.loads(row[0])["landBounds"]
        if overlaps(area,prior,prior["width"],prior["height"]):raise ValueError("这片区域正在交战、占领或撤军。")
    cap=rules["unitSlots"]["defender"]
    active=troops[:cap["basic"]]+defenses[:cap["buildings"]]
    units=[{"id":100+i,"unitName":kind,"level":defender.profile.get("customization",{}).get(kind,{}).get("lvl",0),"waveNumber":0}
           for i,(_,_,kind) in enumerate(active)]
    g.progress.campaign.place_on_grid(units,{"layoutId":rules["layout"]})
    return {"mode":mode,"landBounds":area,"landId":target,"units":units,"loot":loot,"sources":active,
            "hasMoreUnits":len(active)<len(troops)+len(defenses),"layoutId":rules["layout"]}


def zone_view(realm,row):
    z=json.loads(row["zone"])
    aid,did=row["attacker"],row["defender"]
    return {"id":row["id"],"battleId":row["id"],"creatorId":aid,"attackerId":aid,"defenderId":did,
            **({"defeatedByUser":z["helper"]} if z.get("helper") else {}),"rejected":bool(z.get("rejected")),
            "attackerType":"user","defenderType":"user","attackerUserName":realm.name(aid),"defenderUserName":realm.name(did),
            "attackerIconUrl":realm.portrait(aid),"defenderIconUrl":realm.portrait(did),"missionType":z["mode"],
            "landBounds":z["landBounds"],**z["landBounds"],"units":z["own"],"originalUnits":z.get("originalUnits",z["own"]),
            "tributeRefreshesAt":z.get("tributeAt",0),"withdrawExpiresAt":row["expires"],"occupyExpiresAt":row["expires"],
            "occupy":{"collected":z.get("collected",{})},"landUserId":did}


def land(realm,pid):
    zones,withdraws={},{}
    for row in realm.db.execute("SELECT * FROM land_raids WHERE defender=? AND expires>?",(pid,now_ms())):
        if json.loads(row["zone"]).get("parent"):continue
        view=zone_view(realm,row)
        returning=(row["state"]=="withdraw" or row["state"]=="occupation" and now_ms()>=json.loads(row["zone"])["occupyUntil"])
        (withdraws if returning else zones)[row["id"]]=view
    return zones,withdraws


def armies(realm,pid):
    return [zone_view(realm,row) for row in realm.db.execute(
        "SELECT * FROM land_raids WHERE attacker=? AND coalesce(json_extract(zone,'$.released'),0)=0 "
        "AND (state IN ('withdraw','occupation') OR (state='battle' AND expires>?))",(pid,now_ms()))]


def changed(realm,pid):
    realm.db.execute("INSERT INTO land_revisions VALUES(?,?) ON CONFLICT(defender) DO UPDATE SET stamp=max(stamp+1,excluded.stamp)",(pid,now_ms()))


def revision(realm,pid):
    row=realm.one("SELECT stamp FROM land_revisions WHERE defender=?",pid)
    stamp=now_ms()
    due=realm.one("SELECT max(t) FROM (SELECT max(expires) t FROM land_raids WHERE defender=? AND expires<=? UNION ALL "
                  "SELECT max(CAST(json_extract(zone,'$.occupyUntil') AS INTEGER)) FROM land_raids WHERE defender=? "
                  "AND state='occupation' AND json_extract(zone,'$.occupyUntil')<=?)",pid,stamp,pid,stamp)
    return max(row[0] if row else 0,due[0] or 0)


def loot_view(realm,game,entities):
    cooldown=game.progress.campaign.battle_rules["settings"]["lootCooldownTimeSeconds"]*1000
    result=entities
    for key,until in realm.db.execute("SELECT building,ready FROM land_loot WHERE defender=? AND ready>?",(game.profile["player_id"],now_ms())):
        if key not in entities:continue
        if result is entities:result=dict(entities)
        entity=entities[key]
        reward=dict(entity["c"].get("BattleReward",{}),_t="BattleReward",lastLooted=until-cooldown)
        result[key]=dict(entity,c=dict(entity["c"],BattleReward=reward))
    return result


def queue(realm,pid,ticket,events):
    if events:
        realm.db.execute("INSERT INTO arena_mission_events(player,match,events) VALUES(?,?,?)",(pid,ticket,json.dumps(events)))


def counterattack(realm,g,parent,z,d,stamp):
    pid=g.profile["player_id"]
    own_land=pid==parent["defender"]
    if not own_land:realm.require_friend(pid,parent["defender"])
    if pid==parent["attacker"] or not own_land and z.get("rejected"):
        raise ValueError("这场防守只能由基地主人出战。")
    order=d.get("_localOrder")
    if order:
        prior=realm.one("SELECT zone FROM land_raids WHERE attacker=? AND ticket=?",pid,order)
        if prior:return json.loads(prior[0])["start"]
    if parent["state"]!="occupation" or stamp>=z["occupyUntil"] or z.get("helper"):
        raise ValueError("该地点当前没有可反击的占领军。")
    if realm.one("SELECT 1 FROM land_raids WHERE state='battle' AND expires>? AND (attacker=? OR json_extract(zone,'$.parent')=?)",stamp,pid,parent["id"]):
        raise ValueError("这场反击已经有人出战。")
    own=realm.arena.formation(g,d.get("units"))
    limit=g.progress.campaign.battle_rules["zones"][z["mode"]]["unitSlots"]["attacker"]["basic"]
    if len(own)>limit:raise ValueError("超过出击名额。")
    enemies=[dict(u,id=100+i) for i,u in enumerate(z["own"]) if u["hp"]>0]
    if not enemies:raise ValueError("占领军已离开。")
    g.progress.campaign.place_on_grid(enemies,{"layoutId":z["layoutId"]})
    for u in enemies:u["tileId"]=u["gridId"]
    bid="friend-land/"+uuid.uuid4().hex
    seed=secrets.randbelow(2**31-1)
    expiry=min(z["occupyUntil"],stamp+g.progress.campaign.battle_rules["settings"]["withdrawIdleTime"]*1000)
    start={"id":bid,"battleId":bid,"baseSeed":seed,"battleXpBoost":100,"battleSpBoost":100}
    battle={"parent":parent["id"],"enemyPlayer":parent["attacker"],"own":own,"units":enemies,"originalUnits":deepcopy(own),
            "mode":z["mode"],"layoutId":z["layoutId"],"landBounds":z["landBounds"],"landId":parent["defender"],
            "orders":{},"round":1,"seed":seed,"start":start}
    with realm.db:
        realm.db.execute("INSERT INTO land_raids VALUES(?,?,?,?,?,?,?)",(bid,pid,parent["defender"],order,"battle",expiry,json.dumps(battle)))
        queue(realm,pid,bid+"/start",[("LandRaid",{"id":bid,"reserve":dict(Counter(u["unitType"] for u in own)),"expires":expiry})])
        changed(realm,parent["defender"])
    realm.arena.apply_mission_results(g)
    return start


def apply(game,delta):
    care=game.progress.care
    for key,source,kind in delta.get("losses",()):
        entity=game.progress.entities.get(key)
        if source=="defense":
            if entity and entity["type"]==kind:
                entity["c"].setdefault("DefenseStructure",{"_t":"DefenseStructure"}).update(state="damaged",startRepairAt=0)
        else:
            roster=care.garrisons.get(key,[])
            if kind in roster and game.progress.units.get(kind,0)>0:
                roster.remove(kind)
                if entity:entity["c"]["Garrison"]={"_t":"Garrison","units":list(roster)}
                game.progress.units[kind]-=1
                care.injured[kind]=care.injured.get(kind,0)+1
                care.note_injuries("garrison/"+key,{kind:1})
    for kind,n in delta.get("wounded",{}).items():
        n=min(game.progress.units.get(kind,0),n)
        game.progress.units[kind]-=n
        care.injured[kind]=care.injured.get(kind,0)+n
        if n:care.note_injuries(delta.get("source") or "army/"+delta["id"],{kind:n})
    if "reserve" in delta:
        held=game.profile.setdefault("raidReserves",{})
        stamp=now_ms()
        for key in [key for key,army in held.items() if army["expires"]<=stamp]:del held[key]
        if delta["reserve"]:held[delta["id"]]={"units":delta["reserve"],"expires":delta["expires"]}
        else:held.pop(delta["id"],None)


def request(realm,g,cmd,d):
    pid=g.profile["player_id"]
    stamp=now_ms()
    target=d.get("enemyId")
    if cmd in ("getBattleLayout","startBattleWithLootables") and isinstance(target,str) and target!=pid and realm.name(target):
        ticket=d.get("_localOrder")
        if cmd=="startBattleWithLootables" and ticket:
            prior=realm.one("SELECT zone FROM land_raids WHERE attacker=? AND ticket=?",pid,ticket)
            if prior:return json.loads(prior[0])["start"]
        if cmd=="getBattleLayout":
            z=preview(realm,g,target,d)
            g.profile["friendRaidPreview"]={"landId":target,"missionId":z["mode"],"x":d["x"],"y":d["y"]}
            g.save()
            return {"units":z["units"],"hasMoreUnits":z["hasMoreUnits"]}
        selected=g.profile.get("friendRaidPreview",{})
        if selected.get("landId")!=target:raise ValueError("请重新选择要攻击的好友建筑。")
        z=preview(realm,g,target,selected)
        formation=realm.arena.formation(g,d.get("units"))
        rules=g.progress.campaign.battle_rules["zones"][z["mode"]]
        if len(formation)>rules["unitSlots"]["attacker"]["basic"]:raise ValueError("超过本次战斗的出击名额。")
        if realm.one("SELECT 1 FROM land_raids WHERE attacker=? AND state='battle' AND expires>?",pid,stamp):
            raise ValueError("请先结束正在进行的基地战斗。")
        bid="friend-land/"+uuid.uuid4().hex
        seed=secrets.randbelow(2**31-1)
        z.update(own=formation,originalUnits=deepcopy(formation),round=1,seed=seed,orders={})
        for u in z["units"]:
            stats=g.progress.troops[u["unitName"]]["stats"][u["level"]]
            u.update(hp=stats["hp"],armor=stats.get("armorHp",0))
        chosen={str(e.get("id") if isinstance(e,dict) else e) for e in d.get("lootables",[])}
        z["loot"]={key:kind for key,kind in z["loot"].items() if key in chosen}
        z["start"]={"id":bid,"battleId":bid,"baseSeed":seed,"battleXpBoost":100,"battleSpBoost":100}
        expires=stamp+g.progress.campaign.battle_rules["settings"]["withdrawIdleTime"]*1000
        with realm.db:
            realm.db.execute("INSERT INTO land_raids VALUES(?,?,?,?,?,?,?)",
                             (bid,pid,target,ticket,"battle",expires,json.dumps(z)))
            changed(realm,target)
            queue(realm,pid,bid+"/start",[("LandRaid",{"id":bid,"reserve":dict(Counter(u["unitType"] for u in formation)),"expires":expires})])
        realm.arena.apply_mission_results(g)
        return z["start"]
    if cmd not in ("getBattleState","startBattleOnArmy","acceptFriendAssist","rejectHelpWithBattle",
                   "advanceBattle","cancelBattle","collectOccupyRewards","collectLootRewards",
                   "withdrawOccupiedArmy","hurryWithdraw","disbandArmy","hurryCoolDown","healArmyUnit"):return None
    bid=d.get("battleId") or d.get("armyId") or d.get("withdrawId")
    if cmd=="collectLootRewards" and not bid and realm.name(str(d.get("landUserId",""))):
        row=next((r for r in realm.db.execute("SELECT * FROM land_raids WHERE attacker=? AND defender=? ORDER BY rowid DESC",
                     (pid,d["landUserId"])) if str(d.get("id","")) in json.loads(r["zone"]).get("loot",{})),None)
    else:
        if not isinstance(bid,str):return None
        row=realm.one("SELECT * FROM land_raids WHERE id=?",bid)
        if row is None:return None
    if not row:raise ValueError("无法读取这场基地战斗。")
    bid=row["id"]
    if d.get("landUserId") not in (None,"",row["defender"]):raise ValueError("战场所属地图已变化。")
    z=json.loads(row["zone"])
    if cmd=="startBattleOnArmy":return counterattack(realm,g,row,z,d,stamp)
    if pid not in (row["attacker"],row["defender"]):raise ValueError("无法读取这场基地战斗。")
    if cmd in ("acceptFriendAssist","rejectHelpWithBattle"):
        if pid!=row["defender"]:raise ValueError("只能由基地主人决定。")
        order=d.get("_localOrder")
        if order and order in z["orders"]:return z["orders"][order]
        if not z.get("helper") or row["state"]!="occupation" or stamp>=z["occupyUntil"]:
            raise ValueError("当前没有待确认的援助。")
        z.pop("helper")
        z["rejected"]=cmd=="rejectHelpWithBattle"
        state="occupation" if z["rejected"] else "finished"
        result={"status":"success","id":bid}
        with realm.db:store(realm,row,z,state,row["expires"] if z["rejected"] else stamp,order,result)
        return result
    if cmd=="getBattleState":
        if row["state"]!="battle" or row["expires"]<=stamp:raise ValueError("这场基地战斗已经结束。")
        players={}
        for role,player,units in (("attacker",row["attacker"],z["own"]),("defender",z.get("enemyPlayer",row["defender"]),z["units"])):
            players[role]={"user":{"id":player,"type":"user","username":realm.name(player),"iconUrl":realm.portrait(player),"level":realm.level(player)},
                           "layout":{"units":{str(u["id"]):u for u in units},"currentWave":0,"waveRound":z["round"],"collapseCount":0}}
        return {"state":dict(z["start"],round=z["round"],players=players,layoutId=z["layoutId"],missionType=z["mode"])}
    if pid!=row["attacker"]:raise ValueError("只有出击者可以执行这个命令。")
    order=d.get("_localOrder")
    if order and order in z["orders"]:return z["orders"][order]
    if z.get("released") and cmd not in ("cancelBattle","advanceBattle"):
        raise ValueError("出击部队已经返回。")
    if cmd in ("advanceBattle","cancelBattle"):
        if row["state"]!="battle":
            if "result" in z:return z["result"]
            raise ValueError("这场基地战斗已失效。")
        if row["expires"]<=stamp:raise ValueError("这场基地战斗已过期，部队已经返回。")
        return turn(realm,g,row,z,cmd,d,order,stamp)
    if cmd=="healArmyUnit":
        kind=d.get("unitName")
        src="army/"+bid
        if (not isinstance(kind,str) or row["state"] not in ("withdraw","occupation") or row["expires"]<=stamp or
                not g.profile.get("injuryOrigins",{}).get(src,{}).get(kind)):
            raise ValueError("这支部队没有该伤兵。")
        from math import ceil
        price=ceil(g.progress.troops[kind]["size"]*g.progress.currency_rules["healCostPerSize"])
        if g.profile["nanopods"]<price:raise ValueError("能量球不足。")
        soldier=next((u for u in z["own"] if u["unitType"]==kind and u["hp"]==0),None)
        if not soldier:raise ValueError("未找到该伤兵。")
        soldier["hp"]=g.progress.troops[kind]["stats"][soldier["level"]]["hp"]
        result={"status":"success"}
        count=sum(u["unitType"]==kind and u["hp"]>0 for u in z["own"])
        held=dict(Counter(u["unitType"] for u in z["own"] if u["hp"]>0))
        with realm.db:
            store(realm,row,z,row["state"],row["expires"],order,result)
            queue(realm,pid,f"{bid}/heal/{kind}/{count}",[("HealDeployed",{"source":src,"kind":kind}),
                   ("LandRaid",{"id":bid,"reserve":held,"expires":row["expires"]})])
        realm.arena.apply_mission_results(g)
        return result
    return occupation(realm,g,row,z,cmd,d,order,stamp)


def store(realm,row,z,state,expires,order,result):
    if order:z["orders"][order]=result
    realm.db.execute("UPDATE land_raids SET zone=?,state=?,expires=? WHERE id=?",(json.dumps(z),state,expires,row["id"]))
    changed(realm,row["defender"])


def turn(realm,g,row,z,cmd,d,order,stamp):
    for units,prefix in ((z["units"],"at"),(z["own"],"dt")):
        for suffix,field in (("hd","hp"),("ad","armor")):
            values=d.get(prefix+suffix) or {}
            if not isinstance(values,dict) or any(type(v) is not int or v<0 for v in values.values()):
                raise ValueError("回合伤害无效。")
            for u in units:u[field]=max(0,u[field]-values.get(str(u["id"]),0))
    z["round"]+=1
    if cmd=="advanceBattle" and not d.get("done"):
        with realm.db:store(realm,row,z,"battle",row["expires"],order,{})
        return {}
    bid=row["id"]
    won=cmd=="advanceBattle" and not any(u["hp"]>0 for u in z["units"]) and any(u["hp"]>0 for u in z["own"])
    if z.get("parent"):
        parent=realm.one("SELECT * FROM land_raids WHERE id=?",z["parent"])
        prior=json.loads(parent["zone"])
        still_occupied=parent["state"]=="occupation" and stamp<prior["occupyUntil"]
        wounded=dict(Counter(u["unitType"] for u in z["own"] if u["hp"]==0))
        result={"landRewards":{},"killed":{row["attacker"]:wounded},"rewards":{},"spDistribution":{},"zone":z["landBounds"]}
        z["result"]=result
        with realm.db:
            store(realm,row,z,"finished",stamp,order,result)
            queue(realm,row["attacker"],bid+"/return",[("LandRaid",{"id":bid,"reserve":{},"expires":stamp,"wounded":wounded})])
            if won and still_occupied:
                owner=parent["defender"]==row["attacker"]
                if not owner:prior["helper"]=row["attacker"]
                if not prior.get("released"):
                    queue(realm,parent["attacker"],parent["id"]+"/relieved",
                          [("LandRaid",{"id":parent["id"],"reserve":{},"expires":stamp})])
                    prior["released"]=True
                store(realm,parent,prior,"finished" if owner else "occupation",stamp if owner else parent["expires"],None,result)
        realm.arena.apply_mission_results(g)
        realm.arena.apply_mission_results(realm.player(parent["attacker"]))
        return result
    defender=realm.player(row["defender"])
    losses=[]
    for u,src in zip(z["units"],z["sources"]):
        if u["hp"]>0:continue
        key,source,kind=src
        if source=="defense":
            e=defender.progress.entities.get(key)
            if not e or defender.progress.compositions[e["type"]]["componentConfigs"].get("DefenseStructure",{}).get("unitId")!=kind:continue
            kind=e["type"]
        losses.append([key,source,kind])
    rules=g.progress.campaign.battle_rules["zones"][z["mode"]]
    action=rules["successAction"][0]
    occupy=won and not z["hasMoreUnits"] and action["_t"]=="Occupy"
    wounded=dict(Counter(u["unitType"] for u in z["own"] if u["hp"]==0))
    alive=dict(Counter(u["unitType"] for u in z["own"] if u["hp"]>0))
    state="occupation" if occupy else "withdraw" if alive and won else "finished"
    if state=="occupation":duration=action["durationHour"]*3600+rules["returnType"]["duration"]
    else:duration=rules["returnType"]["duration"] if state=="withdraw" else 0
    expiry=stamp+duration*1000
    z.update(tributeAt=stamp+action.get("tributeIntervalHour",0)*3600000,won=won,wonAt=stamp,
             occupyUntil=stamp+action.get("durationHour",0)*3600000)
    reward=rules["combatRewards"] if won else {}
    result={"landRewards":{},"killed":{row["attacker"]:wounded},"rewards":reward,"spDistribution":{},"zone":z["landBounds"]}
    z["result"]=result
    with realm.db:
        store(realm,row,z,state,expiry,order,result)
        queue(realm,row["defender"],bid+"/defense",[("LandRaid",{"losses":losses})])
        events=[("LandRaid",{"id":bid,"reserve":alive if state!="finished" else {},"expires":expiry,"wounded":wounded})]
        if reward:events.append(("ArenaReward",reward))
        queue(realm,row["attacker"],bid+"/result",events)
    realm.arena.apply_mission_results(defender)
    realm.arena.apply_mission_results(g)
    return result


def occupation(realm,g,row,z,cmd,d,order,stamp):
    bid=row["id"]
    rules=g.progress.campaign.battle_rules["zones"][z["mode"]]
    return_time=rules["returnType"]["duration"]*1000
    if cmd in ("collectOccupyRewards","collectLootRewards"):
        key=str(d.get("id",""))
        if not z.get("won") or key not in z["loot"]:raise ValueError("此处没有可领取的战利品。")
        tribute=cmd=="collectOccupyRewards"
        if tribute:
            if row["state"]!="occupation" or stamp>=row["expires"]-return_time or stamp<z["tributeAt"]:
                raise ValueError("贡品尚未到期或占领已结束。")
        elif z["mode"]=="occupation" or stamp>=row["expires"]:raise ValueError("本次突袭没有待收战利品。")
        interval=rules["successAction"][0].get("tributeIntervalHour",0)*3600000
        cycle=(stamp-z["tributeAt"])//interval+1 if tribute else 1
        if z.setdefault("collected",{}).get(key,0)>=cycle:raise ValueError("已领取本档奖励。")
        cooldown=g.progress.campaign.battle_rules["settings"]["lootCooldownTimeSeconds"]*1000
        if not tribute and realm.one("SELECT 1 FROM land_loot WHERE defender=? AND building=? AND ready>?",row["defender"],key,stamp):
            raise ValueError("这座建筑的掠夺奖励仍在冷却。")
        cfg=g.progress.compositions[z["loot"][key]]["componentConfigs"]["BattleReward"]
        reward=deepcopy(cfg.get("rewards",{}))
        factor=rules["successAction"][0].get("tributeMultiplierPercent",100)/100 if tribute else rules.get("pillageMult",1)
        for k,v in list(reward.get("amount",{}).items()):
            reward["amount"][k]={n:int(i*factor) for n,i in v.items()} if isinstance(v,dict) else int(v*factor)
        result={"status":"success","collected":True,"reward":reward}
        z["collected"][key]=cycle
        with realm.db:
            store(realm,row,z,row["state"],row["expires"],order,result)
            if not tribute:realm.db.execute("INSERT OR REPLACE INTO land_loot VALUES(?,?,?)",(row["defender"],key,stamp+cooldown))
            queue(realm,row["attacker"],f"{bid}/{key}/{cycle}",[("ArenaReward",reward)])
        realm.arena.apply_mission_results(g)
        return result
    if cmd=="disbandArmy":
        if row["state"] not in ("withdraw","occupation") or row["expires"]>stamp:raise ValueError("部队尚未返回。")
        expiry=stamp
    elif row["state"]=="battle" or row["expires"]<=stamp:raise ValueError("这支部队没有正在进行的占领或撤军。")
    elif cmd=="withdrawOccupiedArmy":
        if row["state"]!="occupation":raise ValueError("部队已经开始撤回。")
        expiry=min(row["expires"],stamp+return_time)
    elif row["state"]=="withdraw" or stamp>=row["expires"]-return_time:
        step=g.progress.currency_rules["hurrySecPerCost"]*1000
        price=(row["expires"]-stamp+step-1)//step
        if d.get("currency")!=price or g.profile["nanopods"]<price:raise ValueError("撤军费用或余额已变化。")
        expiry=stamp
    else:raise ValueError("请先撤军。")
    held=dict(Counter(u["unitType"] for u in z["own"] if u["hp"]>0)) if expiry>stamp else {}
    newstate="withdraw" if held else "finished"
    result={"withdrawId":bid,"id":bid,"collected":not held,"army":dict(zone_view(realm,row),withdrawExpiresAt=expiry)}
    events=[("LandRaid",{"id":bid,"reserve":held,"expires":expiry})]
    if cmd in ("hurryWithdraw","hurryCoolDown"):events.append(("ArenaReward",{"amount":{"currency":-price}}))
    with realm.db:
        store(realm,row,z,newstate,expiry,order,result)
        queue(realm,row["attacker"],bid+"/"+newstate,events)
    realm.arena.apply_mission_results(g)
    return result
