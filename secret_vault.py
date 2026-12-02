"""The first Secret Vault's documented level brackets, units and Nanopod prices."""
from random import SystemRandom


# The four featured slots run from jackpot to rare, followed by the ordinary draw pool.
BRACKETS = (
    (19, ("s_boar_player_adult","veh_flametank_light","veh_recon_heavy","s_sandworm_player_baby",
          "s_bazooka","s_flame","s_minigunner")),
    (29, ("s_sandworm_player_adult","s_boar_player_adult","veh_mlrs_heavy","veh_tank_medium",
          "s_saboteur","s_sniper_super","veh_flametank_light","s_commando")),
    (44, ("s_spiderwasp_spitter_player","s_sandworm_player_adult","s_boar_player_adult","veh_tank_super",
          "s_hitman","s_juggernaut","s_saboteur","s_sniper_super")),
    (70, ("veh_mammoth_player_tank","s_spiderwasp_spitter_player","s_sandworm_player_adult","s_boar_player_adult",
          "veh_artillery_super","veh_tank_basilisk","s_bounty_hunter","veh_tank_mega")),
)


def active(services,stamp):
    if services.g.player["experience"]["level"]<10:return None
    return max((e for e in services.events.values() if e["kind"]=="vault" and services.active(e,stamp)),
               key=lambda e:(e["start"],e["id"]),default=None)


def contents(services,event,url):
    view={"hasEnded":True,"hasParticipated":False,"endTime":0,"pendingRewards":[],
          "pickOptions":{},"tiersWon":{},"winnableUnits":{},"recentWinners":{}}
    if not event:return view
    level=services.g.player["experience"]["level"]
    maximum,pool=next((b for b in BRACKETS if level<=b[0]),BRACKETS[-1])
    minimum={19:10,29:20,44:30,70:45}[maximum]
    price=30 if maximum<=29 else 60
    view.update(hasEnded=False,hasParticipated=bool(event.get("draws")),endTime=event["end"],
                eventName=event["name"],bracketName=f"{minimum}–{maximum} 级",maxLevelForBracket=maximum,
                backgroundImage=url+"/MB_CardLogo.png",tiersWon=event.get("tiersWon",{}),
                winnableUnits={f"tier{4-i}Reward":unit for i,unit in enumerate(pool[:4])},
                pickOptions={"A":{"cost":price*3,"basePicks":3,"freePicks":0},
                             "B":{"cost":price*10,"basePicks":10,"freePicks":1}})
    return view


def pick(game,data,stamp,url,displayed):
    s=game.progress.services
    ticket=data.get("_localOrder")
    if not ticket:
        raise ValueError("抽取请求缺少订单编号，请重新打开活动")
    receipts=s.state.setdefault("vaultOrders",{})
    if ticket in receipts:return receipts[ticket]
    e=active(s,stamp)
    if not e or e["id"]!=displayed:raise ValueError("本期秘密金库已变更，请重新打开")
    view=contents(s,e,url)
    opt=view["pickOptions"].get(data.get("pickOption"))
    if not opt:raise ValueError("抽取档位无效")
    pool=next(p for level,p in BRACKETS if level==view["maxLevelForBracket"])
    if any(unit not in game.progress.troops for unit in pool):raise ValueError("该档奖池资源未准备好")
    if not game.progress.spend({"currency":opt["cost"]}):raise ValueError("能量球不足")
    # Original roll probabilities were server-side. These weights are the local host policy.
    rng=SystemRandom()
    def draw():
        slot=rng.choices(range(5),weights=(1,4,10,20,65))[0]
        unit=pool[slot] if slot<4 else rng.choice(pool[4:])
        if slot<4:
            tiers=e.setdefault("tiersWon",{})
            name=f"tier{4-slot}Reward"
            tiers[name]=tiers.get(name,0)+1
        game.progress.grant({"units":{unit:1}})
        return unit
    result={"rolled":[draw() for _ in range(opt["basePicks"])],"free":[draw() for _ in range(opt["freePicks"])]}
    e["draws"]=e.get("draws",0)+sum(map(len,result.values()))
    receipts[ticket]=result
    game.save()
    return result
