"""Native invasion and asynchronous guild competitions, backed by the participating saves."""
from collections import Counter
from copy import deepcopy
import json
from datetime import datetime, timedelta, timezone

from progression import now_ms


def invasion_template(name):
    for token,config in (("infected","invasionEvent9"),("zombie","invasionEvent9"),
                         ("raideranimals","invasionEvent8"),("raider","invasionEvent2"),
                         ("rebel","invasionEvent3"),("wolf","invasionEvent1"),("wolves","invasionEvent1")):
        if token in name.lower():return config
    return None


def edition(profile,event):
    return next((k for k,v in profile.get("sharedPublications",{}).items() if v==event["id"]),event["id"])


def rank_groups(rows):
    rank=0
    previous=None
    for index,row in enumerate(sorted(rows,key=lambda r:(-r["score"],r["displayName"])),1):
        if row["score"]!=previous:rank=index
        row["rank"]=rank
        row["formattedScore"]=str(row["score"])
        previous=row["score"]
        yield row


def bonus(config,stamp):
    window=config.get("timedBonus",{})
    if not window:return 1,0
    here=datetime.fromtimestamp(stamp/1000,timezone(timedelta(hours=window["tz"])))
    for hour in window["hours"]:
        start=here.replace(hour=hour,minute=0,second=0,microsecond=0)
        end=start+timedelta(hours=window["duration"])
        if start<=here<end:return window["multiplier"],int(end.timestamp()*1000)
    return 1,0


def tier_for_rank(rows, rank):
    # Some shipped tables encode third through fifth as minRank=5, maxRank=3.
    for row in rows:
        low,high=sorted((row["minRank"],row["maxRank"]))
        if low<=rank<=high:
            return row
    return {}


def active_arena(game,stamp):
    s=game.progress.services
    return next((e for e in sorted(s.events.values(),key=lambda e:(e["start"],e["id"]),reverse=True)
                 if e["kind"]=="minigvg" and s.active(e,stamp)),None)


def attack_value(realm,game,event,defenders,stamp):
    config=game.progress.services.guild_configs[event["template"]]
    pid=game.profile["player_id"]
    level=game.progress.player["experience"]["level"]
    bracket=next((r["value"] for r in config["attackerLevelBuckets"] if r["minLevel"]<=level<=r["maxLevel"]),1)
    defense=sum(game.progress.troops[u["unitType"]]["stats"][u["level"]].get("pv",0) for u in defenders)
    group=realm.guild_info(realm.membership(pid)) or {}
    role=next((m["role"] for m in group.get("members",[]) if m["playerId"]==pid),"Member")
    base=config["base"]+bracket*config["attackerLevelMod"]+defense*config["defensePVMod"]/config["defenseDivisor"]
    return max(1,round(base*config.get("leaderMultiplier",{}).get(role,1)*bonus(config,stamp)[0]))


def match_points(realm,game,event,match,stamp):
    config=game.progress.services.guild_configs[event["template"]]
    pid=game.profile["player_id"]
    won=match["winner"]==pid
    if pid!=match["attacker"]:
        return (20 if won else -20),0
    other=next(k for k in match["sides"] if k!=pid)
    score=attack_value(realm,game,event,match["sides"][other],stamp)
    if not won:
        losses=event.get("arenaLosses",0)+1
        rows=config.get("attackerLossDivisor",[])
        divisor=next((r["value"] for r in rows if r["lossCount"]==losses),0 if rows else 1)
        return (-round(score/divisor) if divisor else 0),0
    survivors=sum(u["hp"]>0 for u in match["sides"][pid])
    star=next((r for r in config.get("attackerStarBonus",()) if r["remainingUnitsMin"]<=survivors<=r["remainingUnitsMax"]),{})
    return round(score*star.get("value",100)/100),star.get("count",0)


def scoreboard(realm,game,event):
    key=edition(game.profile,event)
    players=[]
    guilds=Counter()
    names={}
    for member in realm.roster():
        pid=member["id"]
        path=realm.home.path if pid==realm.home_id else realm.root/"players"/pid/"profile.json"
        if not path.is_file():continue
        stamp=path.stat().st_mtime_ns
        saved=realm.competition_cache.get(pid)
        if not saved or saved[0]!=stamp:
            obj=json.loads(path.read_bytes())
            scores={edition(obj,e):(e.get("competitionScore",0),e.get("competitionGuild",""),e.get("competitionGuildName",""),e.get("competitionWeight",100))
                    for e in obj.get("services",{}).get("events",{}).values() if e.get("competitionScore") or e.get("competitionPlayed")}
            saved=realm.competition_cache[pid]=(stamp,scores)
        score,gid,gname,weight=saved[1].get(key,(0,"","",100))
        if key not in saved[1]:continue
        players.append({"player":pid,"username":member["name"],"displayName":member["name"],"score":score,"guildId":gid})
        if gid:
            guilds[gid]+=round(score*weight/100)
            names[gid]=gname
    people=list(rank_groups(players))
    groups=list(rank_groups([{"guildId":k,"guildName":names[k],"displayName":names[k],"score":v} for k,v in guilds.items()]))
    pid=game.profile["player_id"]
    gid=next((r["guildId"] for r in people if r["player"]==pid),realm.membership(pid))
    people=list(rank_groups([r for r in people if r["guildId"]==str(gid or "")]))
    mine=next((r for r in people if r["player"]==pid),{})
    team=next((g for g in groups if g["guildId"]==str(gid or "")), {})
    return {"playerLeaderboard":people,"guildLeaderboard":groups,"playerScore":mine,"guildScore":team}


def result(realm,game,e,board=None):
    board=scoreboard(realm,game,e) if board is None else board
    mine,team=board["playerScore"],board["guildScore"]
    rank=team.get("rank",0)
    config=game.progress.services.competitions[e["rankConfig"]]
    award=deepcopy(tier_for_rank(config["rankRewards"],rank).get("rewards",{}))
    if award and "winningPlayerCount" in config:
        peers=[p for p in board["playerLeaderboard"] if p["guildId"]==team["guildId"]]
        within=1+sum(p["score"]>mine["score"] for p in peers)
        count=max(1,min(config["winningPlayerCount"],len(peers)))
        amount=award.get("amount",{})
        if "currency" in amount:
            amount["currency"]=amount["currency"]//count if within<=config["winningPlayerCount"] else 0
    fixed={}
    if mine and mine["rank"]<=config.get("winningFixedCount",100):
        fixed=deepcopy(tier_for_rank(config.get("fixedRewards",()),rank).get("rewards",{}))
    return {"eventId":e["rankConfig"],"playerRank":mine.get("rank",0),"guildRank":rank,
            "playerReward":fixed,"guildReward":award}


def next_tier(board,config):
    group=board.get("guildScore",{})
    ranks=[min(r["minRank"],r["maxRank"]) for r in config["rankRewards"]]
    current=group.get("rank",len(board.get("guildLeaderboard",()))+1)
    start=max((r for r in ranks if r<=current),default=current)
    target=start-1
    contenders=[g for g in board.get("guildLeaderboard",()) if g["rank"]<=target]
    if not contenders:
        return {"rankOfNextTier":0,"pointsToNextTier":0}
    ahead=contenders[-1]
    return {"rankOfNextTier":ahead["rank"],"pointsToNextTier":max(0,ahead["score"]-group.get("score",0))}


def native(realm,game,cmd,data,route):
    mini="bn-minigvg" in route
    if not mini and "bn-invasion" not in route:return None
    s=game.progress.services
    stamp=now_ms()
    items=sorted((e for e in s.events.values() if e.get("rankConfig") and (e["kind"]=="minigvg")==mini
                  and e["start"]<=stamp),key=lambda e:(e["start"],e["id"]),reverse=True)
    current=next((e for e in items if s.active(e,stamp)),None)
    # The original config lookup is keyed by template. Present one outstanding edition per template.
    ended={}
    for e in items:
        if not s.active(e,stamp) and (e.get("competitionScore") or e.get("competitionPlayed")) and not e.get("competitionClaim"):
            ended[e["rankConfig"]]=e
    if cmd=="getEvents":
        response={"completedEvents":[result(realm,game,e) for e in ended.values()]}
        if current:
            response["currentEvent"]={"eventId":current["rankConfig"],"endTime":current["end"],
                                      "hasParticipated":bool(current.get("competitionScore") or current.get("competitionPlayed"))}
            if mini:
                multiplier,end=bonus(s.guild_configs[current["rankConfig"]],stamp)
                response["currentEvent"].update(bonusEndTime=min(end,current["end"]),bonusMultiplier=multiplier)
        return response
    template=data.get("eventId") or data.get("invasionEventId") or data.get("miniGvGEventId")
    if cmd in ("getInvasionLeaderboardInfo","getMiniGvGLeaderboardInfo"):
        e=next((e for e in items if e["rankConfig"]==template),None)
        if not e:raise ValueError("找不到该期活动")
        return scoreboard(realm,game,e)
    if cmd=="getNextTierInfo" and mini:
        board=scoreboard(realm,game,current) if current else {}
        return next_tier(board,s.guild_configs[current["rankConfig"]]) if current else {"pointsToNextTier":0,"rankOfNextTier":0}
    if cmd in ("collect","collectReward"):
        ticket=data.get("_localOrder")
        if ticket:
            for item in items:
                claim=item.get("competitionClaim",{})
                if claim.get("ticket")==ticket:return claim["response"]
        e=ended.get(template)
        if not e:raise ValueError("该期活动尚未结束或奖励已领取")
        summary=result(realm,game,e)
        game.progress.grant(summary["playerReward"])
        game.progress.grant(summary["guildReward"])
        response={**summary,"success":True,"rewards":summary["guildReward"]}
        e["competitionClaim"]={"ticket":ticket,"response":response}
        game.save()
        return response
    return None
