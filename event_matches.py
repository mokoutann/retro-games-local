"""Resolve stock invasion and Boss Strike formations for a particular campaign."""
import re

_band=re.compile(r"_(\d+)-(\d+)_")
_raiders="boss8_event_raiders2"
_families={"boss0":_raiders,"boss1":"boss9_event_rebels_tank","boss2":_raiders,"boss3":"boss13_event_SW3",
           "boss4":"boss4_event_ZOMBIES","boss5":"boss5_event_animal-raiders","boss6":"boss6_event_rebels_air",
           "boss7":"boss13_event_SW3"}

def family(name):
    return re.sub(r"_\d+(?:-|_to_)\d+","",name).lower().replace("raider_animals","raideranimals")

class EventMatches:
    def __init__(self,game):
        self.game=game
        self.families={}
        self.limits={}
        for key,table in game.campaign.tables.items():
            if key.startswith("event_") and table["encounters"]:
                self.families.setdefault(family(key),[]).append(key)
                band=re.search(r"_(\d+)(?:-|_to_)(\d+)",key)
                bounds=table.get("levels",{})
                self.limits[key]=(bounds.get("min",int(band[1]) if band else 1),bounds.get("max",int(band[2]) if band else 100))
        self.waves={}
        for key in game.encounters:
            band=_band.search(key) if key.lower().startswith("boss") else None
            if band:self.waves.setdefault(key[:band.start()],[]).append((int(band[1]),int(band[2]),key))

    def invasion(self,template):
        level=self.game.player["experience"]["level"]
        eligible=[k for k in self.families.get(family(template),[])
                  if self.limits[k][0]<=level<=self.limits[k][1]]
        return max(eligible,key=lambda k:(self.limits[k][0],-self.limits[k][1])) if eligible else None

    def labels(self):
        out={}
        for group,keys in self.families.items():
            title=next((v for k,v in (("infected","感染者突袭"),("zombie","感染者入侵"),("raideranimals","进袭者与野兽"),
                ("rebelair","叛军空袭"),("rebel_invasion","叛军入侵"),("raider_invasion","进袭者入侵"),
                ("arena","竞技场挑战"),("bigfoot","大脚怪入侵"),("frontier","边境遭遇"),("animal","野兽出没")) if k in group),group)
            low=min(self.limits[k][0] for k in keys)
            style=" · 快速刷新" if group.endswith("_fast") else " · 含首领" if group.endswith("_with_boss") else ""
            out[group]=f"{title}{style}（随玩家等级，{low} 级起）"
        return out

    def boss(self,template,config,tier):
        level=self.game.player["experience"]["level"]
        def eligible(row):
            return row.get("minLevel",1)<=level<=row.get("maxLevel",100) and row["encounterId"] in self.game.encounters
        pool=[r for r in config["tierInfo"][tier].get("encounters",[]) if eligible(r)]
        if pool:return pool
        pool=[r for r in config["globalEventEncounters"] if eligible(r)]
        if pool and any(not r["encounterId"].startswith("boss0_event_raiders_") for r in pool):return pool
        number=template.split("_",1)[0]
        if number=="boss0":
            own=[r for r in pool if (b:=_band.search(r["encounterId"])) and int(b[1])<=level<=int(b[2])]
            if own:return own
        # The early templates reuse one level 50–60 placeholder for every player.
        # Fill missing brackets from a shipped wave set for the event's faction.
        waves=self.waves.get(_families.get(number,_raiders),[])
        if not waves:return pool
        nearest=min(max(lo-level,0,level-hi) for lo,hi,_ in waves)
        return [{"encounterId":k} for lo,hi,k in waves if max(lo-level,0,level-hi)==nearest]
