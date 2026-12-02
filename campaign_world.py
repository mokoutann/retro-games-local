"""World-map visits, mission occupations and persistent encounter schedules."""
import random
import re
import time
import uuid
from collections import Counter, deque
from copy import copy, deepcopy
from functools import lru_cache
from itertools import chain


class CampaignWorld:
    HOME = "MAIN_LAND"
    SUITORS = "p01_SUITORS_010_DuelistInvasion"

    def __init__(self, game, asset):
        self.game = game
        self.layout = lru_cache(maxsize=16)(asset)
        self.npcs = asset("NPCs")
        self.maps = next(x["config"]["worldMapNames"] for x in asset("Managers")
                         if isinstance(x, dict) and x.get("name") == "WorldMapManager")
        regular, navy = asset("BattleEncounters"), asset("NavalEncounters")
        self.armies = {**regular["armies"], **navy["armies"]}
        self.tables = {**regular["tables"], **navy["tables"]}
        # A few named event brackets omit the levels object in the 4.7.1
        # depot. Keep their declared band when a mission requests the table.
        for key,table in self.tables.items():
            band=re.search(r"(?:^|_)(\d+)-(\d+)(?:_|$)",key)
            if key.startswith("event_") and band and not table.get("levels"):
                table={**table,"levels":{"min":int(band[1]),"max":int(band[2])}}
                self.tables[key]=table
        self.state = game.profile.setdefault("campaign", {})
        self.remote = self.state.setdefault("zones", {})
        self.timers = self.state.setdefault("nextSpawn", {})
        self.npc_overrides = self.state.setdefault("npcVisible", {})
        self.pending_placements = set()
        self.routes,self.return_to=self.map_routes()
        self.mission_locations=lru_cache(maxsize=256)(self.mission_locations)
        by_enemy = {}
        for key, table in self.tables.items():
            if key.startswith("event_"):
                for row in table["encounters"]:
                    if row.get("spawnPercent", 0) > 0:
                        by_enemy.setdefault(row["encounterId"], set()).add(key)
        self.event_hunts = {}
        for mid, mission in game.definitions.items():
            if mission.get("serverEffects") or not any(row["prereq"]["_t"] == "ActiveTagPrereqConfig"
                    for group in ("startRules", "persistenceRules") for row in mission.get(group, {}).values()):
                continue
            for index, objective in mission.get("objectives", {}).items():
                rule = objective["prereq"]
                if rule["_t"] not in ("DefeatEncounterSetPrereqConfig", "DefeatEncounterPrereqConfig"):
                    continue
                enemies = rule.get("encounterIds", [rule.get("encounterId")])
                keys = {k for enemy in enemies for k in by_enemy.get(enemy, ())}
                if keys:
                    coverage = {}
                    for key in keys:
                        rows = self.tables[key]["encounters"]
                        coverage[key] = (sum(row["spawnPercent"] for row in rows if row["encounterId"] in enemies)
                                         / sum(row["spawnPercent"] for row in rows))
                    self.event_hunts.setdefault(mid, {})[index] = coverage
        self.map_followups = {}
        for mid, mission in game.definitions.items():
            if not mission.get("forceStart") or mission.get("delayInSec"):
                continue
            for effect in mission.get("serverEffects", []):
                region = effect.get("worldMapId")
                if region in self.maps and effect["_t"] in ("SpawnMultipleEncounters", "EncounterArmyEffect"):
                    self.map_followups.setdefault(region, set()).add(mid)
        self.battle_rules = asset("BattleConfig")
        self.help_rules = asset("AssistanceInfo")
        settled = set(game.missions["completedMissions"]) | game.missions["finishedMissions"].keys()
        for zones in (game.zones,*self.remote.values()):
            for zone in list(zones.values()):
                mid = zone.get("missionId")
                # 4.7.1 tests for an object, so even an empty string selects
                # the mission border and portrait. Migrate existing occupations.
                if not mid:
                    zone.pop("missionId", None)
                key = self.story_finish_objective(zone)
                active = game.missions["activeMissions"].get(mid, {})
                count = active.get("objectives", {}).get("prereqs", {}).get(key, {}).get("currentCount", 0)
                if key is not None and (mid in settled or count >= 1):
                    self.remove_encounter(zone, time.time_ns() // 1_000_000, won=False)
                    continue
                formation = self.armies.get(zone.get("encounterId"), {})
                if formation and zone.get("units"):
                    self.place_on_grid(zone["units"], formation)
                icon=formation.get("icon")
                if icon:
                    zone.update(defenderIconUrl=icon,attackerIconUrl=icon)

    def zones(self, land):
        return self.game.zones if land == self.HOME else self.remote.setdefault(land, {})

    def find_zone(self, zid):
        raid=self.state.get("raid",{})
        if raid.get("id")==zid:
            return raid
        for zones in (self.game.zones, *self.remote.values()):
            if zid in zones:
                return zones[zid]
        return None

    def rule(self, rule, *, completed=None):
        value = self._rule_value(rule, completed)
        return value is not None and value != bool(rule.get("inverse"))

    def _rule_value(self, rule, completed):
        missions = self.game.missions
        active = missions["activeMissions"].keys() | missions["finishedMissions"].keys()
        if completed is None:
            completed = missions["completedMissions"]
        kind = rule.get("_t")
        if kind == "LevelPrereqConfig":
            return self.game.player["experience"]["level"] >= rule.get("level", 0)
        if kind == "CompleteAnyMissionPrereqConfig":
            return bool(set(rule["missionIds"]).intersection(completed))
        if kind == "SingleEntityPrereqConfig":
            return not any(entity["type"] == rule["entityId"] for entity in self.game.entities.values())
        if kind in ("HasCompositionPrereqConfig", "HaveAnyOfTheseStructuresPrereqConfig"):
            names = rule.get("buildings", [rule.get("compositionName")])
            return sum(entity["type"] in names and entity["c"].get("Construction", {}).get("isCollected", True)
                       for entity in self.game.entities.values()) >= rule.get("count", 1)
        if kind == "MissionStatusPrereqConfig":
            if any(mid in completed for mid in rule.get("incompleteMissionIds", ())):
                return False
            milestones = rule.get("completeMissionIds", ())
            visiting = rule.get("activeMissionIds", ())
            return (not milestones and not visiting
                    or bool(milestones) and all(mid in completed for mid in milestones)
                    or bool(active.intersection(visiting)))
        if kind == "ActiveMissionPrereqConfig":
            return bool(active.intersection(rule.get("missionIds", []))) == rule.get("missionActive", True)
        if kind == "CompleteMissionPrereqConfig":
            return rule["missionId"] in completed
        if kind == "ActiveTagPrereqConfig":
            data=self.game.world.get("tags",{})
            return self.tag_active(rule, data)
        return None

    def tag_active(self, rule, data):
        level = self.game.player["experience"]["level"]
        active = {tag for row in data.get("activeTags", []) if level >= row.get("minLevel", 1) for tag in row["tags"]}
        return bool(rule["tags"]) and active.issuperset(rule["tags"])

    def mission_event_open(self, mission, *, starting=False):
        if any(not self.rule(row["prereq"]) for row in mission.get("persistenceRules", {}).values()):
            return False
        # Start-only promotions continue after acceptance. Other start rules
        # include local UI events which the Windows client observes itself.
        if not starting:
            return True
        rules = [row["prereq"] for row in mission.get("startRules", {}).values()]
        if not mission.get("persistenceRules") and not any(r["_t"] == "ActiveTagPrereqConfig" for r in rules):
            return True
        return all(self.rule(r) for r in rules if r["_t"] in ("ActiveTagPrereqConfig", "LevelPrereqConfig"))

    def requested_tables(self, mission_ids, stamp):
        explicit = {e["encounterTable"] for mid in mission_ids for e in self.game.definitions[mid].get("serverEffects", [])
                    if e["_t"] == "SpawnEncountersEffect"}
        requested = dict.fromkeys(explicit)
        hunts = self.event_hunts.keys() & mission_ids
        if not hunts:
            return requested
        service = self.game.services
        level = self.game.player["experience"]["level"]
        published = {service.matches.invasion(e["template"]) for e in service.events.values()
                     if e["kind"] in ("infected", "invasion") and service.active(e, stamp)}
        for mid in sorted(hunts):
            entry = self.game.missions["activeMissions"].get(mid, {})
            progress = entry.get("objectives", {}).get("prereqs", {})
            for index, coverage in self.event_hunts[mid].items():
                objective = self.game.definitions[mid]["objectives"][index]["prereq"]
                if progress.get(index, {}).get("currentCount", 0) >= objective.get("count", 1):
                    continue
                if coverage.keys() & explicit or any(key in published or self.table_eligible(key, explicit) for key in coverage):
                    continue
                # Some legacy promotions supply only a list of required enemies.
                # If the live tables cannot supply any, use the closest earlier
                # stock bracket that actually contains one of those enemies.
                available = [k for k in coverage if service.matches.limits[k][0] <= level]
                if available:
                    key = min(available, key=lambda k:(max(0, level - service.matches.limits[k][1]),
                                                       -service.matches.limits[k][0], -coverage[k], k))
                    targets = objective.get("encounterIds", [objective.get("encounterId")])
                    requested.setdefault(key, set()).update(targets)
        return requested

    def table_eligible(self, key, requested):
        table = self.tables[key]
        limits = table.get("levels", {})
        if key not in requested and (not limits or key.startswith("event") and not table.get("prereqs")):
            return False
        level = self.game.player["experience"]["level"]
        in_band = limits.get("min", 0) <= level <= limits.get("max", 100)
        # An accepted mission names its target table. Its upper acceptance
        # level does not change the kill IDs still required in the save.
        quest_table = key in requested and level >= limits.get("min", 0)
        return bool(table["encounters"] and (in_band or quest_table)
                    and (key in requested or all(self.rule(r) for r in table.get("prereqs", {}).values())))

    def cancel_expired_missions(self, stamp):
        groups = self.game.missions
        pending, active = groups["pendingMissions"], groups["activeMissions"]
        expired = {mid for mid in pending.keys() | active.keys() if mid in self.game.definitions
                   and not self.mission_event_open(self.game.definitions[mid], starting=mid not in active)}
        if not expired:
            return False
        old_requests = self.requested_tables(active, stamp)
        for mid in expired:
            pending.pop(mid, None)
            active.pop(mid, None)
            self.pending_placements.discard(mid)
            self.state.get("resolvedMissionZones", {}).pop(mid, None)
            self.state.get("missionEncounterLevels", {}).pop(mid, None)
            self.game.profile.get("won_encounters", {}).pop(mid, None)
        requested = self.requested_tables(active, stamp)
        retired = {key for key in old_requests.keys() - requested.keys() if not self.table_eligible(key, requested)}
        for token in list(self.timers):
            if token.rsplit("/", 1)[-1] in retired:
                del self.timers[token]
        battle = self.game.profile.get("pve", {})
        for zones in (self.game.zones, *self.remote.values()):
            for zid, zone in list(zones.items()):
                mid = zone.get("missionId")
                if mid not in expired and (mid or zone.get("table") not in retired):
                    continue
                if battle.get("zone") == zid and "expiredEncounter" not in battle:
                    # Keep the board already dealt to a player, across a relog
                    # too. Finishing it must not remove a newly published target.
                    battle["expiredEncounter"] = zone
                    battle["expiredMissionIds"] = sorted(expired)
                del zones[zid]
                self.map_changed(zone.get("landId", self.HOME))
        return True

    def map_routes(self):
        # Find the shortest path from the outpost to each destination using
        # the actual portal objects. Reverse links are for returning home.
        routes={"WORLD_MAP":()}
        return_to={}
        queue=deque(["WORLD_MAP"])
        while queue:
            region=queue.popleft()
            for building in self.layout(region)["buildings"]:
                components=self.game.compositions.get(building["type"],{}).get("componentConfigs",{})
                npc=components.get("WorldMapObject",{}).get("npcId")
                if not npc or npc in routes:
                    continue
                if npc in self.maps:
                    routes[npc]=(*routes[region],npc)
                    return_to[npc]=region
                    queue.append(npc)
                else:
                    routes[npc]=routes[region]
        return routes,return_to

    def mission_locations(self,mid):
        mission=self.game.definitions.get(mid,{})
        targets=set()
        for effect in mission.get("serverEffects",[]):
            if effect["_t"] in ("NPCOccupyEffect","NPCOccupySetEffect","SpawnMultipleEncounters","EncounterArmyEffect"):
                targets.update(effect.get(k) for k in ("landNPCId","npcId","worldMapId"))
            elif effect["_t"]=="SpawnEncountersEffect":
                targets.update(self.table_lands(self.tables.get(effect.get("encounterTable"),{})))
        for objective in mission.get("objectives",{}).values():
            rule=objective.get("prereq",{})
            targets.update((objective.get("npcId"),rule.get("opponentId"),rule.get("npcId")))
        targets.discard(None)
        return targets.union(*(self.routes.get(npc,()) for npc in targets))

    def targeted(self,npc):
        active = self.game.missions["activeMissions"]
        if npc in self.maps:
            # Entering a region can finish its travel objective before the same
            # request serializes that region and before the client claims it.
            active = active.keys() | self.game.missions["finishedMissions"].keys()
        return any(npc in self.mission_locations(mid) for mid in active)

    def visible(self, npc):
        config = self.npcs.get(npc, {})
        if not config:
            return False
        if self.targeted(npc):
            return True
        rules=config.get("spawnPrereqs", {})
        if any(mid in self.game.missions["completedMissions"] for rule in rules.values()
               for mid in rule.get("incompleteMissionIds", [])):
            return False
        if npc in self.npc_overrides:
            return self.npc_overrides[npc]
        return all(self.rule(r) for r in rules.values())

    def map_encounters(self, region):
        zones = self.zones(region)
        finished = self.game.missions["finishedMissions"]
        if not finished or region not in self.map_followups:
            return zones
        completed = set(self.game.missions["completedMissions"])
        ready = completed.union(finished)
        preview = None
        for mid in sorted(self.map_followups[region]):
            if mid in completed or mid in finished or mid in self.game.missions["activeMissions"]:
                continue
            if not self.mission_event_open(self.game.definitions[mid], starting=True):
                continue
            rules = [row.get("prereq", {}) for row in self.game.definitions[mid].get("startRules", {}).values()]
            required = {r["missionId"] for r in rules if r.get("_t") == "CompleteMissionPrereqConfig" and not r.get("inverse")}
            if not required.intersection(finished) or not required.issubset(ready):
                continue
            if not all(self.rule(r, completed=ready) for r in rules):
                continue
            # WorldMapManager loads encounter markers from its map response. A forced
            # follow-up accepted over the same map never causes another map request.
            # Render its initial markers without making the battle playable early.
            if preview is None:
                preview = copy(self)
                preview.remote = {**self.remote, region: deepcopy(zones)}
                preview.state = {**self.state, "missionEncounterLevels": deepcopy(self.state.get("missionEncounterLevels", {}))}
                preview.pending_placements = set()
            preview.apply_mission(mid, restoring=True, only_map=region)
        return preview.remote[region] if preview else zones

    def can_open_map(self, name):
        # WORLD_MAP is both the initial region and a late-game return portal.
        # Only the portal object on another map uses the latter prerequisite.
        return name in self.maps and (name=="WORLD_MAP" or name not in self.npcs or self.visible(name))

    def map_view(self, name):
        if not self.can_open_map(name):
            return {"encounters": {}, "npcs": []}
        entries = {}
        seen = set()
        for building in self.layout(name)["buildings"]:
            cfg = self.game.compositions.get(building["type"], {}).get("componentConfigs", {})
            npc = cfg.get("WorldMapObject", {}).get("npcId")
            if (not npc or npc == "player" or npc in seen or
                    (npc != self.return_to.get(name) and not self.visible(npc))):
                continue
            seen.add(npc)
            data = self.npcs[npc]
            position=(building["x"],building["y"])
            score=(self.targeted(npc),all(self.rule(r) for r in data.get("spawnPrereqs",{}).values()),
                   self.npc_overrides.get(npc,False))
            if position in entries and entries[position][0]>=score:
                continue
            entries[position]=(score,{"uuid": self.game.profile["player_id"] + "/" + npc, "name": data.get("name", npc),
                "iconUrl": data.get("icon", ""), "level": data.get("level", 1), "isNPC": True,
                "isAlly": data.get("isAlly", False)})
        return {"encounters": self.map_encounters(name), "npcs": [entry for _,entry in entries.values()]}

    @lru_cache(maxsize=8)
    def npc_entities(self, npc):
        layout = self.layout(self.npcs[npc]["landLayout"])
        entities = {}
        for i, building in enumerate(layout.get("buildings", []), 1):
            kind = building["type"]
            cfg = self.game.compositions.get(kind, {}).get("componentConfigs", {})
            comps = {"Placeable": {"_t": "Placeable", "x": building["x"], "y": building["y"],
                                   "flip": int(bool(building.get("flip")))}}
            if "Construction" in cfg:
                comps["Construction"] = {"_t": "Construction", "isCollected": True, "createdAt": 0, "completesAt": 0}
            for name in ("BattleReward", "ResourceTile", "DefenseStructure", "BuildingUpgrade","Assistance","Garrison"):
                if name in cfg:
                    comps[name] = {"_t": name}
            if "RequireWorkers" in cfg:
                comps["RequireWorkers"] = {"_t":"RequireWorkers","currentWorkers":cfg["RequireWorkers"].get("workers",0)}
            for component in building.get("components",[]):
                comps[component["_t"]]=deepcopy(component)
            entities[str(i)] = {"type": kind, "c": comps}
        return entities

    def assists(self,npc,stamp):
        history=self.state.get("assists",{}).get(npc,{})
        cutoff=stamp-3600000*self.help_rules["interactionRefreshHours"]
        return {k:t for k,t in history.items() if t>cutoff}

    def can_assist(self,npc,key,recent):
        entity=self.npc_entities(npc).get(key,{})
        comps=entity.get("c",{})
        return bool(self.npcs[npc].get("isHelpable") and "Assistance" in comps
                    and comps["Assistance"].get("assistable",True)
                    and comps.get("Construction",{}).get("isCollected",True)
                    and ("RequireWorkers" not in comps or comps["RequireWorkers"]["currentWorkers"]>0)
                    and key not in recent and len(recent)<self.help_rules["maxAssists"])

    def assist(self,npc,key,stamp):
        if not self.visible(npc) or not self.npcs.get(npc,{}).get("isHelpable"):
            return {"error":"This base cannot receive assistance"}
        recent=self.assists(npc,stamp)
        entity=self.npc_entities(npc).get(key,{})
        cfg=self.game.compositions.get(entity.get("type"),{}).get("componentConfigs",{}).get("Assistance")
        if not cfg or not self.can_assist(npc,key,recent):
            return {"error":"Assistance unavailable"}
        recent[key]=stamp
        self.state.setdefault("assists",{})[npc]=recent
        self.map_changed(npc)
        reward=cfg.get("rewards",{})
        self.game.grant(reward, storage_limited=True)
        self.game.objective_event("BuildingAssisted",entity["type"])
        return {"reward":reward,"remainingAssists":self.help_rules["maxAssists"]-len(recent)}

    @staticmethod
    def defense_state(entity, key, defeated, stamp):
        if defeated.get(key+"/defense",0)>stamp:
            return "damaged"
        return entity["c"].get("DefenseStructure",{}).get("state","normal")

    def raid_preview(self,npc,request):
        if not self.visible(npc) or not self.npcs.get(npc,{}).get("isAttackable"):
            return {}
        mode=request.get("missionId")
        if mode not in ("occupy","occupation"):
            mode="occupy"
        config=self.battle_rules["zones"][mode]
        slots=config.get("unitSlots",{}).get("defender",{})
        x,y=int(request.get("x",0)),int(request.get("y",0))
        size=config.get("size",{"x":6,"y":6})
        layout=self.layout(self.npcs[npc]["landLayout"])
        troops=[]
        defenses=[]
        stamp = time.time_ns()//1_000_000
        defeated = self.state.get("raidDefenders",{}).get(npc,{})
        for entity_id,entity in self.npc_entities(npc).items():
            pos=entity["c"]["Placeable"]
            cfg=self.game.compositions[entity["type"]]["componentConfigs"]
            for comp in ("Garrison","DefenseStructure"):
                info=cfg.get(comp,{})
                radius=info.get("radius",0)
                if abs(pos["x"]-x)>radius+size["x"] or abs(pos["y"]-y)>radius+size["y"]:
                    continue
                if comp=="Garrison":
                    troops.extend((f"{entity_id}/garrison/{i}",unit)
                                  for i,unit in enumerate(entity["c"].get(comp,{}).get("units",[])))
                elif info.get("unitId") and self.defense_state(entity,entity_id,defeated,stamp)=="normal":
                    defenses.append((entity_id+"/defense", info["unitId"]))
        troops.extend((f"militia/{i}",unit) for i,unit in enumerate(layout.get("militias",[])))
        def available(entries):
            return [(key,unit) for key,unit in entries if isinstance(unit,str) and unit in self.game.troops
                    and defeated.get(key,0)<=stamp]
        troops,defenses=available(troops),available(defenses)
        defenders=troops[:slots.get("basic",8)]+defenses[:slots.get("buildings",2)]
        units=[{"id":100+i,"unitName":unit,"level":0,"waveNumber":0} for i,(_,unit) in enumerate(defenders)]
        self.place_on_grid(units, {"layoutId":config["layout"]})
        previous=self.state.get("raid",{})
        battle=self.game.profile.get("pve")
        if previous and battle and battle.get("zone")==previous["id"]:
            # Saves from before raids carried their own snapshot still reference this preview.
            battle.setdefault("raidEncounter",previous)
        self.state["raid"]={"id":"raid-"+uuid.uuid4().hex,"npcRaid":True,"units":units,"landId":npc,"mode":mode,
            "defenderSources":{str(u["id"]):key for u,(key,_) in zip(units,defenders)},
            "encounterId":"","missionId":"","landBounds":{"x":x,"y":y,"width":size["x"],"height":size["y"]}}
        return {"units":units, "hasMoreUnits":len(troops)+len(defenses)>len(defenders)}

    def record_raid_casualties(self,zone,health,stamp):
        sources = zone.get("defenderSources",{})
        losses = [sources[key] for key,hp in health.items() if hp == 0 and key in sources]
        if losses:
            npc = zone["landId"]
            until = stamp + self.battle_rules["settings"]["lootCooldownTimeSeconds"]*1000
            defeated = self.state.setdefault("raidDefenders",{}).setdefault(npc,{})
            defeated.update(dict.fromkeys(losses,until))
            self.map_changed(npc)

    def raid_loot(self,zone,keys,stamp):
        npc=zone["landId"]
        history=self.state.setdefault("looted",{}).setdefault(npc,{})
        cooldown=self.battle_rules["settings"]["lootCooldownTimeSeconds"]*1000
        bundles=[self.battle_rules["zones"][zone["mode"]].get("combatRewards",{})]
        for key in dict.fromkeys(keys):
            entity=self.npc_entities(npc).get(key,{})
            config=self.game.compositions.get(entity.get("type"),{}).get("componentConfigs",{})
            reward=config.get("BattleReward")
            if not reward:continue
            bounds=zone["landBounds"]
            pos=entity["c"]["Placeable"]
            w,h=(config.get("Placeable",{}).get(axis,1) for axis in ("width","height"))
            if pos.get("flip"):w,h=h,w
            inside=(pos["x"]<bounds["x"]+bounds["width"] and bounds["x"]<pos["x"]+w and
                    pos["y"]<bounds["y"]+bounds["height"] and bounds["y"]<pos["y"]+h)
            if inside and history.get(key,0)<=stamp:
                history[key]=stamp+cooldown
                bundles.append(reward.get("rewards",{}))
                self.game.objective_event("AttackNPCBuilding",(npc,entity["type"]))
        return bundles

    def visit(self, npc, stamp=None):
        data = self.npcs[npc]
        name = data["landLayout"]
        stamp = int(time.time()*1000) if stamp is None else stamp
        recent=self.assists(npc,stamp)
        entities=dict(self.npc_entities(npc))
        looted = self.state.get("looted",{}).get(npc,{})
        defeated = self.state.get("raidDefenders",{}).get(npc,{})
        cooldown = self.battle_rules["settings"]["lootCooldownTimeSeconds"]*1000
        for key,entity in entities.items():
            comps=entity["c"]
            if "DefenseStructure" in comps:
                defense=dict(comps["DefenseStructure"],state=self.defense_state(entity,key,defeated,stamp))
                comps=dict(comps,DefenseStructure=defense)
                entities[key]=dict(entity,c=comps)
            if defeated and "units" in comps.get("Garrison",{}):
                survivors = [unit for i,unit in enumerate(comps["Garrison"]["units"])
                             if defeated.get(f"{key}/garrison/{i}",0)<=stamp]
                comps = dict(comps,Garrison=dict(comps["Garrison"],units=survivors))
                entities[key]=dict(entity,c=comps)
            if key in looted and "BattleReward" in comps:
                comps=dict(comps,BattleReward=dict(comps["BattleReward"],lastLooted=looted[key]-cooldown))
                entities[key]=dict(entity,c=comps)
            if "Assistance" in comps:
                assistance=dict(comps["Assistance"],assistable=self.can_assist(npc,key,recent))
                entities[key]=dict(entity,c=dict(comps,Assistance=assistance))
        return {"user": {"id": self.game.profile["player_id"] + "/" + npc, "type": "npc",
                         "username": data.get("name", npc), "iconUrl": data.get("icon", ""), "level": data.get("level", 1)},
                "land": {"layout": name, "expansions": self.layout(name).get("initialExpansions", [])},
                "battle": {"canBeAttacked": data.get("isAttackable", False), "zones": self.zones(npc), "withdraws": {}},
                "remainingAssists": max(0,self.help_rules["maxAssists"]-len(recent)) if data.get("isHelpable") else 0,
                "lastModifiedAt": max(self.state.get("revision",1),max((t for t in defeated.values() if t<=stamp),default=0)),
                "entities": entities}

    def place_on_grid(self, units, encounter):
        layout = self.battle_rules["layouts"][encounter.get("layoutId", "equal_5x3")]
        side = "defender" if encounter.get("isPlayerAttacker", True) else "attacker"
        cells = [i for i, cell in enumerate(chain.from_iterable(layout["baseGrids"][side])) if cell == "S"]
        occupied = {}
        unplaced = []
        for unit in units:
            used = occupied.setdefault(unit.get("waveNumber", 0), set())
            tile = unit.get("gridId")
            if tile in cells and tile not in used:
                used.add(tile)
            else:
                unplaced.append(unit)
        for unit in unplaced:
            wave = unit.get("waveNumber", 0)
            while len(occupied.setdefault(wave, set())) == len(cells):
                wave += 1
            tile = next(i for i in cells if i not in occupied[wave])
            occupied[wave].add(tile)
            unit.update(gridId=tile, waveNumber=wave)

    def encounter_units(self, encounter):
        units = []
        for i,u in enumerate(encounter.get("units", [])):
            kind = u.get("unitId")
            if kind not in self.game.troops:
                continue
            units.append({**u, "id": 100+i, "unitName": kind, "waveNumber": u.get("waveNumber", 0),
                          "level": min(max(0,int(u.get("level",0))), len(self.game.troops[kind]["stats"])-1)})
        self.place_on_grid(units, encounter)
        return units

    def map_changed(self, land):
        if land != self.HOME:
            self.state["revision"] = max(self.state.get("revision", 0)+1, time.time_ns()//1_000_000)

    @classmethod
    def table_lands(cls, table):
        return table.get("npcIds") or [table.get("npcId") or table.get("worldMapId") or cls.HOME]

    def spawn_from_table(self, land, table_key, zid, rng, *, roaming=False, targets=None):
        candidates = [row for row in self.tables[table_key]["encounters"]
                      if row.get("spawnPercent", 0) > 0 and row["encounterId"] in self.armies
                      and (targets is None or row["encounterId"] in targets)]
        while candidates:
            selected = rng.choices(candidates, weights=[row["spawnPercent"] for row in candidates])[0]
            name = selected["encounterId"]
            if self.spawn(land, name, zid, table=table_key if roaming else ""):
                return self.zones(land)[zid]
            # A trap, orchard or sufficiently large free plot may be absent.
            # A retry with the same map and seed cannot place this formation.
            candidates = [row for row in candidates if row["encounterId"] != name]
        return None

    @staticmethod
    def free_mission_position(x, y, width, height, others):
        def fits(px, py):
            return all(px+width <= z["x"] or py+height <= z["y"] or
                       z["x"]+z["width"] <= px or z["y"]+z["height"] <= py for z in others)
        if fits(x, y):
            return x, y
        # Beyond every occupied rectangle on the right there is a free point.
        limit = max(z["x"]+z["width"] for z in others) - x
        for radius in range(1, limit+1):
            horizontal = ((dx,dy) for dx in range(-radius,radius+1) for dy in (-radius,radius))
            vertical = ((dx,dy) for dy in range(-radius+1,radius) for dx in (-radius,radius))
            for dx, dy in chain(horizontal,vertical):
                if fits(x+dx, y+dy):
                    return x+dx, y+dy

    def spawn(self, land, name, zid, mid="", table="", effect=None):
        if name not in self.armies or land not in (self.HOME, *self.maps) and land not in self.npcs:
            return False
        zones = self.zones(land)
        if zid in zones:
            return False
        encounter = self.armies[name]
        placement = encounter.get("placement", {})
        effect = effect or {}
        entities = self.game.entities if land == self.HOME else (self.npc_entities(land) if land in self.npcs else {})
        width = int(encounter.get("occupationSize", {}).get("x", 3))
        height = int(encounter.get("occupationSize", {}).get("y", 3))
        if "x" in effect or "y" in effect:
            x, y = effect.get("x", 0), effect.get("y", 0)
        elif placement.get("_t") == "BNPlacementBuilding":
            anchors = [kind.strip().casefold() for kind in placement.get("compositionName","").split(",") if kind.strip()]
            by_type = {e["type"].casefold():e for e in entities.values() if "Placeable" in e["c"]}
            anchor = next((by_type[k] for k in anchors if k in by_type), None)
            if not anchors:
                anchor=next((e for e in entities.values() if "Construction" in e["c"] and "Placeable" in e["c"]),None)
            if not anchor:
                return False
            pos = anchor["c"]["Placeable"]
            x, y = pos["x"], pos["y"]
        elif placement.get("pos"):
            x, y = placement["pos"]["x"], placement["pos"]["y"]
        else:
            plots = (self.game.player["land"]["expansions"] if land == self.HOME else
                     self.layout(self.npcs[land]["landLayout"] if land in self.npcs else land).get("initialExpansions", []))
            if not plots:
                return False
            occupied = [(z["x"], z["y"], z["width"], z["height"]) for z in zones.values()]
            candidates = [(px*12+dx, py*12+dy) for px, py in plots
                          for dx in range(0, max(1, 13-width), 2) for dy in range(0, max(1, 13-height), 2)]
            rng = random.Random(zid)
            rng.shuffle(candidates)
            if land==self.HOME and self.game.profile.get("defenseLocations"):
                owned={tuple(plot) for plot in plots}
                hints=[(px,py) for px,py in self.game.profile["defenseLocations"]
                       if all((x//12,y//12) in owned for x in range(px,px+width) for y in range(py,py+height))]
                rng.shuffle(hints)
                candidates=hints+candidates
            pos = next(((x,y) for x,y in candidates if all(x+width<=a or y+height<=b or a+w<=x or b+h<=y
                                                            for a,b,w,h in occupied)), None)
            if pos is None:
                return False
            x,y = pos
        if mid:
            # Some stock missions explicitly repeat a formation or a position.
            # Keep the intended area, but give every clickable target its own footprint.
            x,y = self.free_mission_position(x,y,width,height,zones.values())
        bounds = {"x": x, "y": y, "width": width, "height": height}
        units = self.encounter_units(encounter)
        if not units:
            return False
        defenses = {k: {} for k,e in entities.items() if ("DefenseStructure" in e["c"] or "Garrison" in e["c"])
                    and e["c"].get("Construction", {}).get("isCollected", True)}
        zones[zid] = {"id": zid, "table": table, "landId": land, "encounterId": name,
            "missionType": "occupy", "creatorId": name, "defenderId": name, "defenderType": "encounterArmy",
            "defenderUserName": encounter.get("name",name), "defenderIconUrl": encounter.get("icon",""),
            "defenderLevel": encounter.get("level",1), "attackerUserName": encounter.get("name",name),
            "attackerIconUrl": encounter.get("icon",""), "landBounds": bounds, **bounds,
            "layoutId": encounter.get("layoutId","equal_5x3"), "units": units, "d": {"m": defenses}}
        if mid:
            zones[zid]["missionId"] = mid
        self.map_changed(land)
        return True

    def mission_choices(self, mid, index, effect, level):
        if "encounterId" in effect:
            return [effect]
        choices=effect.get("encounters",[])
        if not any("minLevel" in row or "maxLevel" in row for row in choices):
            return choices
        # Keep a selected wave stable on reconnect. Old saves have the actual
        # formations and victories, which identify the original bracket.
        levels=self.state.setdefault("missionEncounterLevels",{}).setdefault(mid,{})
        slot=str(index)
        if slot not in levels:
            old=set(self.game.profile.get("won_encounters",{}).get(mid,[]))
            for zones in (self.game.zones,*self.remote.values()):
                old.update(z["encounterId"] for z in zones.values() if z.get("missionId")==mid)
            matching=[r for r in choices if r["encounterId"] in old]
            eligible=[r for r in choices if r.get("minLevel",0)<=level]
            if not matching and not eligible:
                self.pending_placements.add(mid)
                return []
            candidates={level}
            for r in matching or eligible:
                candidates.add(min(max(level,r.get("minLevel",0)),r.get("maxLevel",100)))
            def rank(n):
                rows=matching or eligible
                return (sum(r.get("minLevel",0)<=n<=r.get("maxLevel",100) for r in rows) if matching else
                        any(r.get("minLevel",0)<=n<=r.get("maxLevel",100) for r in rows),-abs(n-level))
            levels[slot]=max(candidates,key=rank)
        chosen=levels[slot]
        rows=[r for r in choices if r.get("minLevel",0)<=chosen<=r.get("maxLevel",100)]
        # A naval mission overlaps two level brackets on the very same four
        # coordinates. Use the newly unlocked bracket for each location.
        lower={}
        for r in rows:
            if "x" in r or "y" in r:
                pos=(r.get("x",0),r.get("y",0))
                lower[pos]=max(lower.get(pos,0),r.get("minLevel",0))
        return [r for r in rows if ("x" not in r and "y" not in r) or
                lower[r.get("x",0),r.get("y",0)]==r.get("minLevel",0)]

    def apply_mission(self, mid, restoring=False, only_map=None):
        level = self.game.player["experience"]["level"]
        self.pending_placements.discard(mid)
        changed=False
        occurrences=Counter()
        resolved=self.state.get("resolvedMissionZones",{}).get(mid,{})
        legacy=Counter(self.game.profile.get("won_encounters",{}).get(mid,[]))
        legacy.subtract(name for name in resolved.values() if name)
        effects = self.game.definitions[mid].get("serverEffects", [])
        positioned_npcs = {effect.get("landNPCId") for effect in effects if effect["_t"] == "NPCOccupyEffect"
                           and ("x" in effect or "y" in effect)}
        for index,effect in enumerate(effects):
            kind = effect["_t"]
            land = effect.get("landNPCId") or effect.get("npcId") or effect.get("worldMapId") or self.HOME
            if only_map and (land != only_map or kind not in ("EncounterArmyEffect", "SpawnMultipleEncounters")):
                continue
            if kind in ("SpawnNPCEffect","DespawnNPCEffect"):
                if not restoring:
                    self.npc_overrides.update(dict.fromkeys(effect["npcIds"],kind=="SpawnNPCEffect"))
            elif kind in ("DespawnEncounterEffect","NPCRemoveOccupationEffect","DespawnEncountersByMissionEffect"):
                if not restoring:
                    zones = self.zones(land)
                    for zid,zone in list(zones.items()):
                        if (zone["encounterId"] == effect.get("encounterId")
                                or effect.get("missionId") and zone.get("missionId") == effect["missionId"]):
                            if zone.get("missionId"):
                                self.state.setdefault("resolvedMissionZones",{}).setdefault(zone["missionId"],{})[zid]=None
                            del zones[zid]
                            self.map_changed(land)
            elif kind in ("EncounterArmyEffect","NPCOccupyEffect","SpawnMultipleEncounters","NPCOccupySetEffect"):
                choices = self.mission_choices(mid,index,effect,level)
                positioned=(kind == "NPCOccupyEffect" and land in positioned_npcs or
                            any("x" in item or "y" in item for item in choices))
                for item in choices:
                    name = item["encounterId"]
                    prefix = "outpost" if land==self.HOME else land
                    base=prefix+"-"+mid+"-"+name
                    occurrences[base]+=1
                    zid=base if occurrences[base]==1 else f"{base}-{occurrences[base]}"
                    if zid in resolved:
                        continue
                    if legacy[name]>0:
                        legacy[name]-=1
                        continue
                    location={**effect,**item}
                    at_origin = (positioned and "x" not in item and "y" not in item and
                                 self.armies.get(name,{}).get("placement",{}).get("_t")=="BNPlacementRandom")
                    if at_origin:
                        location.update(x=0,y=0)
                    zones=self.zones(land)
                    if zid in zones:
                        old=zones[zid]
                        if restoring and at_origin and not old.get("missionPositionFixed"):
                            others = [zone for key,zone in zones.items() if key != zid]
                            x,y = self.free_mission_position(0,0,old["width"],old["height"],others)
                            old.update(x=x,y=y,missionPositionFixed=True)
                            old["landBounds"].update(x=x,y=y)
                            self.map_changed(land)
                            changed=True
                        continue
                    if self.spawn(land,name,zid,mid=mid,effect=location):
                        if at_origin:
                            zones[zid]["missionPositionFixed"]=True
                        changed=True
                    else:
                        self.pending_placements.add(mid)
        if not only_map and mid == self.SUITORS:
            changed=self.suitor_reinforcements(mid,level) or changed
        return changed

    def suitor_reinforcements(self, mid, level):
        # The archived Suitors page describes 50 successive attacks. The
        # depot only supplies the opening spawn and the list of eligible
        # formations. Offer one more on the next visit while it is needed.
        entry=self.game.missions["activeMissions"].get(mid)
        if not entry or any(z.get("missionId")==mid for z in self.game.zones.values()):
            return False
        rule=self.game.definitions[mid]["objectives"]["0"]["prereq"]
        wins=entry["objectives"]["prereqs"]["0"]["currentCount"]
        if not 0<wins<rule["count"]:
            return False
        bands={}
        for name in rule["encounterIds"]:
            band=re.search(r"_(\d+)-(\d+)_",name)
            if band and name in self.armies:
                bands.setdefault((int(band[1]),int(band[2])),[]).append(name)
        eligible=[b for b in bands if b[0]<=level]
        if not eligible:
            self.pending_placements.add(mid)
            return False
        names=bands[max(eligible)]
        spawned=self.spawn(self.HOME,names[wins%len(names)],f"suitor-{mid}-{wins+1}",mid=mid)
        if not spawned:
            self.pending_placements.add(mid)
        return spawned

    def story_finish_objective(self, zone):
        name = zone.get("encounterId")
        if not self.armies.get(name, {}).get("despawnOnFinish"):
            return None
        mission = self.game.definitions.get(zone.get("missionId"), {})
        for key, obj in mission.get("objectives", {}).items():
            rule = obj.get("prereq", {})
            if rule.get("_t") == "FinishBattlePrereqConfig" and rule.get("encounterId") == name:
                return key
        return None

    def remove_encounter(self, zone, stamp, *, won):
        self.zones(zone.get("landId", self.HOME)).pop(zone["id"], None)
        if zone.get("missionId"):
            resolved = self.state.setdefault("resolvedMissionZones", {}).setdefault(zone["missionId"], {})
            resolved[zone["id"]] = zone["encounterId"] if won else None
            if zone["missionId"]==self.SUITORS:
                self.pending_placements.add(self.SUITORS)
        self.map_changed(zone.get("landId",self.HOME))
        key = zone.get("table")
        if key not in self.tables:
            return
        table = self.tables[key]
        if table["maxEncounters"] == 1:
            timer = table["spawnIntervalMinutes"]
            delay = random.uniform(timer["min"],timer["max"]) * 60000
            self.timers[zone["landId"]+"/"+key] = stamp + max(1000,round(delay))

    def refresh_boss(self,key,stamp):
        table=self.tables[key]
        land=table.get("npcId") or table.get("worldMapId") or self.HOME
        if any(z.get("table")==key for z in self.zones(land).values()):
            return "地图上已有该组 Boss"
        token=land+"/"+key
        previous=self.timers.get(token)
        self.timers[token]=stamp
        self.refresh(stamp,only=key)
        if any(z.get("table")==key for z in self.zones(land).values()):
            return "已刷新 "+key
        if previous is None:self.timers.pop(token,None)
        else:self.timers[token]=previous
        raise ValueError("当前基地、等级、前置任务或地图空位不满足这组 Boss 的条件")

    def refresh(self, stamp, only=None):
        if self.game.profile["layout"] != "LandLayout_3":
            return False
        level = self.game.player["experience"]["level"]
        active = self.game.missions["activeMissions"]
        requested = self.requested_tables(active, stamp)
        changed = False
        for mid in sorted(self.pending_placements.intersection(active)):
            changed = self.apply_mission(mid,restoring=True) or changed
        self.pending_placements.intersection_update(active)
        eligible=[]
        managed=self.game.services.managed_tables(stamp)
        for key, table in self.tables.items():
            if only and key!=only:continue
            if key in managed and key not in requested:continue
            if not self.table_eligible(key, requested):
                continue
            lands = self.table_lands(table)
            for land in lands:
                if land in self.npcs and not self.visible(land):
                    continue
                token = land + "/" + key
                due = self.timers.get(token)
                if due is not None and due>stamp:
                    continue
                eligible.append((due if due is not None else stamp, land, key))
        # Give the oldest waiting table the next free slot, including a long-due boss.
        for _,land,key in sorted(eligible):
            token=land+"/"+key
            due=self.timers.get(token)
            table=self.tables[key]
            interval=table["spawnIntervalMinutes"]
            rng=random.Random(self.game.profile["player_id"]+token+str(due if due is not None else stamp))
            next_due=stamp+max(1000,round(60000*rng.uniform(interval["min"],interval["max"])))
            if due is None:
                self.timers[token]=next_due
                changed=True
                continue
            occupants=self.zones(land).values()
            in_table=sum(z.get("table")==key for z in occupants)
            if in_table>=table["maxEncounters"]:
                continue
            local_limit=self.game.levels[str(level)].get("encounterLimits",{}).get("mainLand",{}).get("maxEncounterLimit")
            # At a full outpost, reserve one target for each active mission
            # table. Existing armies stay put and other tables keep their cap.
            needs_quest_target=key in requested and in_table==0
            if (land==self.HOME and local_limit and not needs_quest_target and
                    sum(bool(z.get("table")) for z in occupants)>=local_limit):
                continue
            if self.spawn_from_table(land, key, f"roam-{token}-{due}", rng, roaming=True, targets=requested.get(key)):
                self.timers[token]=next_due
                changed=True
        return changed
