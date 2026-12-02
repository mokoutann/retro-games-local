"""Friend visits and accepted help use the owner's real buildings and the stock AssistanceConfig."""
from copy import deepcopy
import json

from progression import now_ms


def rules(game, key):
    entity=game.progress.entities.get(key,{})
    return game.progress.compositions.get(entity.get("type"),{}).get("componentConfigs",{}).get("Assistance",{})


def recent(realm, visitor, owner, stamp, help_rules):
    cutoff=stamp-help_rules["interactionRefreshHours"]*3600000
    return {r["building"] for r in realm.db.execute(
        "SELECT building FROM building_help WHERE helper=? AND owner=? AND stamp>?",(visitor,owner,cutoff))}


def available(game, key, used, limit, pending):
    cfg=rules(game,key)
    comps=game.progress.entities.get(key,{}).get("c",{})
    return bool(cfg and len(used)<limit and key not in used and pending<cfg.get("interactionLimit",1)
                and comps.get("Construction",{}).get("isCollected",True)
                and comps.get("RequireWorkers",{}).get("currentWorkers",1)>0)


def settle_helper(realm, game):
    pid=game.profile["player_id"]
    cursor=game.profile.get("friendHelpCursor",0)
    rows=realm.db.execute("SELECT * FROM building_help WHERE helper=? AND id>? ORDER BY id",(pid,cursor)).fetchall()
    if rows:
        for row in rows:
            game.progress.grant(json.loads(row["reward"]),storage_limited=True)
            game.progress.objective_event("BuildingAssisted",row["kind"])
        game.profile["friendHelpCursor"]=rows[-1]["id"]
        game.save()


def offer(realm, visitor, target, key, ticket):
    pid=visitor.profile["player_id"]
    realm.require_friend(pid,target)
    if ticket:
        row=realm.one("SELECT reward,remaining FROM building_help WHERE helper=? AND ticket=?",pid,ticket)
        if row:
            settle_helper(realm,visitor)
            return {"reward":json.loads(row["reward"]),"remainingAssists":row["remaining"]}
    owner=realm.player(target)
    help_rules=owner.progress.campaign.help_rules
    stamp=now_ms()
    used=recent(realm,pid,target,stamp,help_rules)
    limit=help_rules["maxAssists"]
    waiting=realm.one("SELECT count(*) n FROM building_help WHERE owner=? AND building=? AND state='pending'",target,key)["n"]
    if not available(owner,key,used,limit,waiting) or realm.one(
            "SELECT 1 FROM building_help WHERE owner=? AND helper=? AND building=? AND state='pending'",target,pid,key):
        raise ValueError("这座建筑目前不能协助")
    entity=owner.progress.entities[key]
    reward=rules(owner,key)["rewards"]
    remaining=limit-len(used)-1
    with realm.db:
        realm.db.execute("INSERT INTO building_help(owner,helper,building,kind,stamp,reward,remaining,ticket) VALUES(?,?,?,?,?,?,?,?)",
                         (target,pid,key,entity["type"],stamp,json.dumps(reward),remaining,ticket))
    settle_helper(realm,visitor)
    return {"reward":reward,"remainingAssists":remaining}


def home_view(realm, game, world):
    rows=realm.db.execute("SELECT * FROM building_help WHERE owner=? AND state='pending' ORDER BY id",
                          (game.profile["player_id"],)).fetchall()
    if not rows:
        return world
    entities=dict(world["player"]["entities"])
    modified={}
    for row in rows:
        key=row["building"]
        if key not in entities or entities[key]["type"]!=row["kind"]:
            continue
        entity=modified.setdefault(key,deepcopy(entities[key]))
        component=entity["c"].setdefault("Assistance",{"_t":"Assistance"})
        helper=row["helper"]
        component.setdefault("AvailableAssistances",{})[helper]={"name":realm.name(helper),"icon":realm.portrait(helper)}
    entities.update(modified)
    return dict(world,player=dict(world["player"],entities=entities))


def accept(realm, owner, cmd, data):
    pid=owner.profile["player_id"]
    helper=data.get("helper")
    keys=data.get("buildingIds")
    if not isinstance(helper,str) or not isinstance(keys,list):
        raise ValueError("无效的建筑协助")
    accepted=cmd=="acceptAssistance"
    entities={}
    for key in dict.fromkeys(map(str,keys)):
        ticket=data.get("_localOrder")
        if ticket:
            cached=realm.one("SELECT response FROM building_help_replies WHERE owner=? AND ticket=? AND building=?",pid,ticket,key)
            if cached:
                payload=json.loads(cached["response"])
                if payload is not None:entities[key]=payload
                continue
        row=realm.one("SELECT * FROM building_help WHERE owner=? AND helper=? AND building=? AND state='pending' ORDER BY id LIMIT 1",
                      pid,helper,key)
        if not row:continue
        entity=owner.progress.entities.get(key)
        marker=str(row["id"])
        receipts=owner.profile.setdefault("acceptedBuildingHelp",{})
        if accepted and entity and entity["type"]==row["kind"]:
            cfg=rules(owner,key)
            effect=cfg.get("acceptanceAction",{})
            if marker not in receipts:
                reward={}
                if effect.get("_t")=="RewardAcceptanceAction":
                    reward=json.loads(row["reward"])
                    owner.progress.grant(reward,storage_limited=True)
                elif effect.get("_t")=="TimeAcceptanceAction":
                    reduction=effect["minutesAdded"]*60000
                    stamp=now_ms()
                    for component in ("Job","Project"):
                        job=entity["c"].get(component,{}).get("currentJob")
                        if job:job["completesAt"]=max(stamp,job["completesAt"]-reduction) if job["completesAt"]>stamp else job["completesAt"]
                    care=owner.progress.care
                    care.update(stamp)
                    patient=care.hospitals.get(key,{}).get("activeHeal")
                    if patient:
                        patient["collectAt"]=max(stamp,patient["collectAt"]-reduction)
                        care.update(stamp)
                receipts[marker]=reward
                owner.save()
            entities[key]={**deepcopy(entity),"r":receipts[marker]}
        with realm.db:
            if ticket:
                realm.db.execute("INSERT INTO building_help_replies VALUES(?,?,?,?)",(pid,ticket,key,json.dumps(entities.get(key))))
            realm.db.execute("UPDATE building_help SET state=? WHERE id=?",("accepted" if accepted else "rejected",row["id"]))
    return {"success":True,"entities":entities}
