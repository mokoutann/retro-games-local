"""Persist the original client's local base, economy and mission state."""
from fractions import Fraction
from math import ceil, isfinite
from collections import Counter
import random
import time
from campaign_world import CampaignWorld
from army_care import ArmyCare
from boss_assets import RANKED_MATCH_COUNTERS
from local_services import LocalServices


def now_ms():
    return int(time.time() * 1000)


def stale_battle(message):
    # CombatManager checks this nested type before entering combat or reading its ID.
    return {"success": False, "battle": {"type": "outOfDate", "message": message}, "message": message}


def instant_decoration(config):
    return ("Construction" not in config
            and config.get("StructureMenu", {}).get("group") in ("Decoration", "Bonus"))


# These objectives have a corresponding saved rank, battle result or arena result.
# Other objectives, e.g. panning the camera, can finish entirely inside the client.
VERIFIED_CLAIM_CONDITIONS = {
    "BuildingLevel", "FinishRandomPvP", "WinRandomPvP", "AchieveVictoryPoints",
    "DefeatEncounter", "DefeatEncounterSet", "AttackNPCBuilding",
}

# These actions have an authoritative server-side counter. Check new claims, while
# preserving ready rewards from older releases that did not record every action.
RECORDED_CLAIM_CONDITIONS = VERIFIED_CLAIM_CONDITIONS | {
    "CollectJob", "StartJob", "CollectProject", "StartProject", "CollectTaxes", "TurnIn",
    "MinResources", "Level", "BuildingAssisted", "FinishBattle", "UnitsKilled",
}

ENTITY_ACTIONS = frozenset({
    "collectConstructionWithMods","hurryConstruction","moveBuildingWithMods",
    "sellBuildingWithMods","sellResourceBuildingWithMods","startProject2","startJob",
    "collectProject","collectJob","hurryJobProduction","hurryProjectProduction",
    "collectTaxes","toggleBuilding","repairDefenseStructure","collectRepairDefenseStructure","hurryRepairDefenseStructure",
    "startBuildingUpgrade","collectBuildingUpgrade","hurryBuildingUpgrade","setShieldStatus","hurryShield",
})

HOVER_WEAPONS = {"solo_hover_cannon": "hovertank_1shot", "solo_hover_laser": "hovertank_lasershot",
                 "solo_hover_rockets": "rockets_checker"}

# These conditions are determined by the committed save, including rewards
# from the shop, commander, events and other missions. Click/kill counters
# are updated only by the matching game action.
SAVED_CONDITIONS = {
    "Level", "MinResources", "MinPopulationCapacity", "HaveLandExpansions",
    "ActiveMission", "CompleteMission", "CompleteAnyMission", "BuildingLevel",
    "HasComposition", "HaveAnyOfTheseStructures", "HaveOneOfTheseStructures", "RadialModCoverage",
}


def fresh_mission(config):
    counts, steps = {}, {}
    for key, objective in config.get("objectives", {}).items():
        kind = objective.get("prereq", {}).get("_t", "")
        counts[key] = {"_t": kind.removesuffix("Config"), "currentCount": 0}
        steps[key] = "0"
    return {"currentSteps": steps, "objectives": {"prereqs": counts}}


class Progress:
    def __init__(self, profile, read_asset):
        self.profile = profile
        if "world" not in profile:
            profile["world"] = read_asset("cachedInitialSwap_" + profile["layout"])
        self.world = profile["world"]
        self.player = self.world["player"]
        self.missions = self.world["mission"]
        self.units = profile.setdefault("units", {})
        profile.setdefault("nanopods", 0)
        self.definitions = read_asset("Missions")
        # A ready entry with an explicitly unfinished saved counter can still
        # be repaired before collection. Old ready tokens without counters
        # cannot establish that the player did not earn the reward.
        finished = self.missions["finishedMissions"]
        for mid, entry in list(finished.items()):
            if (mid in self.definitions and mid not in self.missions["completedMissions"]
                    and self.missing_verified_objective(mid, entry, explicit=True)):
                self.missions["activeMissions"].setdefault(mid, entry)
                del finished[mid]
        self.state_missions = {mid for mid, mission in self.definitions.items()
            if any(o.get("prereq", {}).get("_t", "").removesuffix("PrereqConfig") in SAVED_CONDITIONS
                   for o in mission.get("objectives", {}).values())}
        self.compositions = read_asset("Compositions")
        self.levels = read_asset("Levels")
        self.prestige = read_asset("PrestigeConfig")
        self.simulated_resources = {
            row["componentConfigs"]["ResourceProducer"]["outputType"]
            for row in self.compositions.values() if "ResourceProducer" in row["componentConfigs"]
        }
        # Earlier services left all post-cap XP in exp without awarding prestige.
        experience = self.player["experience"]
        if experience["level"] == len(self.levels):
            threshold = self.levels[str(experience["level"])]["nextLevelXp"]
            if experience["exp"] > threshold or (experience["exp"] == threshold
                    and not experience.get("hasEarnedPrestigeForThisLevelCap")):
                self.settle_prestige(experience, migrating=True)
        self.currency_costs = read_asset("currencyCosts")
        self.currency_rules = next(row["config"]
            for row in read_asset("Managers") if isinstance(row, dict) and row["name"] == "CurrencyManager")
        self.hurry_resources_per_pod = self.currency_rules["hurryResourcesPerCost"]
        self.expansion_costs = read_asset("ExpandLandCosts")
        self.initial_plots = read_asset(profile["layout"]).get("initialExpansions", [])
        self.troops = read_asset("BattleUnits")
        self.abilities = read_asset("BattleAbilities")
        for kind, custom in profile.get("customization", {}).items():
            if kind == "veh_hovertank" or kind.startswith("veh_hovertank_rebel_"):
                for slot in custom.get("slots", []):
                    if slot.get("ab") in HOVER_WEAPONS:
                        slot["ab"] = HOVER_WEAPONS[slot["ab"]]
                known = custom.get("all", {})
                for old, current in HOVER_WEAPONS.items():
                    if old in known:
                        known[current] = known.pop(old)
        self.jobs = read_asset("JobInfo")["jobs"]
        economy = read_asset("Economy")
        self.production_families = {job: family for family, row in economy["families"].items()
                                    for job in row["jobs"]}
        self.production_limits = economy["familySettingsByLevel"]
        self.entities = self.player["entities"]
        repaired_decoration = False
        # Older local saves created depots without their serialized component.
        for entity in self.entities.values():
            config = self.compositions.get(entity["type"], {}).get("componentConfigs", {})
            job = entity["c"].get("Job", {}).get("currentJob")
            if job:
                rewards = self.production_rewards(job)
                if rewards is not None:
                    job["rewards"] = rewards
            construction = entity["c"].get("Construction")
            if (construction and instant_decoration(config) and
                    construction.get("completesAt") in (0, construction.get("createdAt"))):
                del entity["c"]["Construction"]
                repaired_decoration = True
            if "Depot" in config:
                entity["c"].setdefault("Depot", {"_t": "Depot"}).setdefault("haulersAssigned", 0)
            if "ShieldGenerator" in config:
                entity["c"].setdefault("ShieldGenerator", {"_t":"ShieldGenerator","on":True,"lastTurnedOffAt":0})
        self.care = ArmyCare(self, read_asset("TransformationTables"))
        settings = read_asset("BattleConfig")["settings"]
        self.healing_tags = {row["componentConfigs"]["Healing"]["tag"] for row in self.compositions.values()
                             if "Healing" in row["componentConfigs"]}
        self.deploy_limits = {tag: row["deployLimit"] for tag, row in settings["unitTagMetaData"].items()
                              if "deployLimit" in row}
        self.loot_tables = read_asset("RewardTables")["rewardsMap"]
        self.zones = self.player["battle"]["zones"]
        self.campaign = CampaignWorld(self, read_asset)
        self.encounters = self.campaign.armies
        self.services = LocalServices(self,read_asset)
        self.services.sync_mission_tags(now_ms())
        for unit in self.care.recovered_transformations:
            self.objective_event("CollectInfectedUnit",unit)
        # Early hosts accepted production and healing even while the same
        # building was saved as uncollected. Only an actual job/upgrade is
        # evidence of use. An elapsed timer alone must still offer the ribbon.
        for key,entity in list(self.entities.items()):
            c=entity["c"]
            built=c.get("Construction")
            if built is None:
                continue
            if "isCollected" not in built:
                # Initial-layout buildings have no running timer. An existing
                # future or elapsed construction timer still requires collection.
                built["isCollected"]=not bool(built.get("completesAt"))
            if built["isCollected"]:
                if built.get("completesAt"):
                    built["completesAt"]=0
                continue
            heal=self.care.hospitals.get(key,{})
            upgrade=c.get("BuildingUpgrade",{})
            in_use=(any(heal.get(stage) for stage in ("activeHeal","queuedHeals","toCollect")) or
                    any(c.get(kind,{}).get("currentJob") for kind in ("Job","Project")) or
                    upgrade.get("level",0)>0 or upgrade.get("upgradeCompletesAt") or self.care.garrisons.get(key))
            if in_use:
                built["completesAt"] = 0
                self.mutate("collectConstructionWithMods",{"id":key})
            elif "RequireWorkers" in c:
                # 4.7.1 uses staffed facilities to open the treatment menu on tap.
                # These workers were never charged to allocatedPopulation until collection.
                c["RequireWorkers"]["currentWorkers"] = 0
        for mid in list(self.missions["activeMissions"]):
            self.campaign.apply_mission(mid, restoring=True)
        # Recover existing tasks even when the player's building is already at its cap.
        for mid in list(self.missions["activeMissions"]):
            if any(o.get("prereq", {}).get("_t") == "BuildingLevelPrereqConfig"
                   for o in self.definitions.get(mid, {}).get("objectives", {}).values()):
                self.objective_event("BuildingLevelsRestored", None, mission_id=mid)
        if repaired_decoration:
            self.objective_event("DecorationsRestored", None)

    def place_encounters(self, mid):
        self.campaign.apply_mission(mid)

    def missing_resource_price(self, resource, missing):
        config = self.currency_costs
        if resource == "money":
            base, curves = config["money"], config["moneyCurves"]
        else:
            base = config["resources"].get(resource)
            curves = config["resourcesWithCurves"].get(resource, ())
        if not base:
            return None
        level = self.player["experience"]["level"]
        factor = 1
        for name in curves:
            curve = config["curves"][name]
            if curve["start"] <= level <= curve["end"]:
                factor += Fraction(str(curve["constant"])) + level * Fraction(str(curve["slope"]))
                break
        return ceil(missing / (Fraction(str(base)) * factor))

    def payment(self, amount, confirmation=None):
        """Quote the actual inventory debit, including an explicitly approved shortfall."""
        wealth = self.player["resources"]["wealth"]
        stock = amount.get("resources", {})
        if not isinstance(stock, dict) or {"money", "currency", "z2points"}.intersection(stock):
            return None
        required = {**stock, "money":amount.get("money", 0)}
        required["currency"] = amount.get("currency", 0)
        # Original mission tolls use both JSON integers and decimal strings.
        for key, value in required.items():
            if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 18:
                required[key] = int(value)
            elif type(value) is not int or value < 0:
                return None
        pods = required.pop("currency")
        approved = {} if confirmation is None else confirmation
        if not isinstance(approved, dict):
            return None
        approved = approved.get("costReduction", approved)
        if isinstance(approved, dict) and isinstance(approved.get("resources"), dict):
            stock_approval = approved["resources"]
            other = {k:v for k,v in approved.items() if k != "resources"}
            if other.keys() & stock_approval.keys() or {"money","z2points","currency"} & stock_approval.keys():
                return None
            approved = {**other, **stock_approval}
        if not isinstance(approved, dict) or any(type(n) is not int or n < 0 for n in approved.values()):
            return None
        missing = {}
        for key, needed in required.items():
            owned = wealth["money"] if key == "money" else wealth["resources"].get(key, 0)
            if needed > owned:
                missing[key] = needed - owned
        # Production may credit materials between the client quote and this request.
        # Use the cheaper current shortfall, within the quantities the player confirmed.
        if (any(n and (k not in required or n > required[k]) for k,n in approved.items())
                or any(n > approved.get(k, 0) for k,n in missing.items())):
            return None
        for key, count in missing.items():
            cost = self.missing_resource_price(key, count)
            if cost is None:
                return None
            pods += cost
        if pods > self.profile["nanopods"]:
            return None
        return {"money":required["money"] - missing.get("money", 0), "currency":pods,
                "resources":{k:required[k] - missing.get(k, 0) for k in stock}}

    def spend(self, amount, confirmation=None):
        debit = self.payment(amount, confirmation)
        if debit is None:
            return False
        self.wallet(debit, -1)
        return True

    def wallet(self, amount, sign=1, *, storage_limited=False):
        resources = self.player["resources"]
        wealth = resources["wealth"]
        stock = wealth["resources"]
        wealth["money"] += sign * int(amount.get("money", 0))
        self.profile["nanopods"] += sign * int(amount.get("currency", 0))
        for name, value in amount.get("resources", {}).items():
            held = stock.get(name, 0)
            delta = sign * int(value)
            if storage_limited and delta > 0 and name in resources["resourceCapacity"]:
                # Missions, bundles and level awards may have already taken this stock over capacity.
                delta = min(delta, max(0, resources["resourceCapacity"][name] - held))
            stock[name] = held + delta

    def grant(self, rewards, *, storage_limited=False):
        rewards = rewards.get("totalRewards", rewards.get("totalReward", rewards))
        self.wallet(rewards.get("amount", rewards), storage_limited=storage_limited)
        for name, count in rewards.get("units", {}).items():
            self.units[name] = self.units.get(name, 0) + int(count)
        xp = int(rewards.get("XP", rewards.get("xp", 0)))
        experience = self.player["experience"]
        if not xp and experience["level"] < len(self.levels):
            return
        experience["exp"] += xp
        while experience["level"] < len(self.levels):
            needed = self.levels[str(experience["level"])]["nextLevelXp"]
            if experience["exp"] < needed:
                break
            experience["exp"] -= needed
            experience["level"] += 1
            experience["hasEarnedPrestigeForThisLevelCap"] = False
            level = self.levels[str(experience["level"])]
            self.wallet(level.get("awards", {}).get("amount", {}))
            population = self.player["population"]
            previous_limit = self.levels[str(experience["level"] - 1)]["populationLimit"]
            population["populationLimit"] = population.get("populationLimit", previous_limit) + level["populationLimit"] - previous_limit
        if experience["level"] == len(self.levels):
            self.settle_prestige(experience)

    def settle_prestige(self, experience, *, migrating=False):
        threshold = self.levels[str(experience["level"])]["nextLevelXp"]
        if experience["exp"] < threshold:
            return
        resources = self.player["resources"]
        stock = resources["wealth"]["resources"]
        stars = stock.get("star", 0)
        award = self.prestige["rewards"]["amount"]["resources"]["star"]
        stop_at = self.prestige["starsCap"]
        cost = self.prestige["xpRequired"]
        # The original wallet ignores the soft cap for these awards. Stars are
        # subject to the standard ten-times-storage hard cap for special items.
        storage_limit = 10 * resources["resourceCapacity"].get("star", 0)
        overflow = experience["exp"] - threshold
        bucket = experience.get("ppBucket", 0) + overflow
        experience["exp"] = threshold
        if not experience.get("hasEarnedPrestigeForThisLevelCap"):
            experience["hasEarnedPrestigeForThisLevelCap"] = True
            stars += min(award, max(0, storage_limit - stars))
            # 4.7.1 applies the zero-XP star reward before resetting ordinary
            # XP. Its nested award sees the first grant's overflow a second time.
            # Pre-prestige saves only retain aggregate XP across unknown grants.
            if not migrating:
                bucket += overflow
        cycles = bucket // cost
        if stars >= stop_at:
            cycles = 0
        elif storage_limit >= stop_at:
            cycles = min(cycles, (stop_at - stars + award - 1) // award)
        stars += min(cycles * award, max(0, storage_limit - stars))
        bucket -= cycles * cost
        if stars >= stop_at:
            bucket = min(bucket, cost)
        stock["star"] = stars
        experience["ppBucket"] = bucket

    def missing_verified_objective(self, mid, entry, *, explicit=False):
        counts = entry.get("objectives", {}).get("prereqs", {})
        checked = VERIFIED_CLAIM_CONDITIONS if explicit else RECORDED_CLAIM_CONDITIONS
        for key, objective in self.definitions[mid].get("objectives", {}).items():
            rule = objective["prereq"]
            saved = counts.get(key, {})
            if (rule["_t"].removesuffix("PrereqConfig") in checked
                    and (not explicit or "currentCount" in saved)
                    and saved.get("currentCount", 0) < int(rule.get("count", 1))):
                return True
        return False

    def mission_command(self, cmd, data):
        mid = data.get("missionId")
        if mid not in self.definitions:
            return False
        already_claimed = mid in self.missions["completedMissions"]
        if already_claimed and cmd != "syncStep":
            return cmd in ("scheduleMission", "startMission", "completeMission")
        config = self.definitions[mid]
        active, finished = self.missions["activeMissions"], self.missions["finishedMissions"]
        pending = self.missions["pendingMissions"]
        if (not already_claimed and mid not in finished and
                not self.campaign.mission_event_open(config, starting=mid not in active and cmd in ("scheduleMission", "startMission"))):
            return False
        if cmd == "scheduleMission":
            if mid in active or mid in finished or mid in pending:
                return True
            pending[mid] = {"canStartAt": data.get("currentTime", now_ms()) + 1000 * config.get("delayInSec", 0)}
        elif cmd == "startMission":
            if mid in active or mid in finished:
                return True
            pending.pop(mid, None)
            active[mid] = fresh_mission(config)
            self.place_encounters(mid)
            self.objective_event("MissionStarted", mid)
        elif cmd == "syncStep":
            key = str(data.get("objectiveId", ""))
            item = config.get("objectives", {}).get(key)
            step = str(data.get("stepId", ""))
            if item is None or step not in {str(i) for i in range(len(item.get("steps", []))+1)}:
                return False
            if mid in finished or already_claimed:
                return True
            if mid not in active:
                return False
            active[mid]["currentSteps"][key] = str(max(int(step),int(active[mid]["currentSteps"].get(key,0))))
        elif cmd == "completeMission":
            if mid not in active and mid not in finished:
                return False
            if mid in active and self.missing_verified_objective(mid, active[mid]):
                return False
            self.grant(config.get("rewards", {}))
            for group in (pending, active, finished):
                group.pop(mid, None)
            self.missions["completedMissions"].append(mid)
            self.objective_event("MissionCompleted", mid)
        else:
            return False
        return True

    def objective_event(self, event, value, *, mission_id=None, exclude=()):
        if event in RANKED_MATCH_COUNTERS:
            event, value = "DefeatEncounter", RANKED_MATCH_COUNTERS[event]
        active = self.missions["activeMissions"]
        changed = False
        for mid, entry in list(active.items()):
            if mid not in active or mid in exclude or (mission_id is not None and mid != mission_id):
                continue
            if event == "SavedState" and mid not in self.state_missions:
                continue
            objectives = self.definitions[mid].get("objectives", {})
            counts = entry["objectives"]["prereqs"]
            for key, item in objectives.items():
                rule = item.get("prereq", {})
                kind = rule.get("_t", "").removesuffix("PrereqConfig")
                if event == "SavedState" and kind not in SAVED_CONDITIONS:
                    continue
                fields = {"CreateStructure": "structureType", "CompleteStructure": "structureType",
                          "HasComposition": "compositionName", "CollectTaxes": "structureType",
                          "CollectJob": "jobId", "StartJob": "jobId", "StartProject": "projectId",
                          "CollectProject": "projectId", "MoveBuilding": "structureType",
                          "EnterOpponentLand": "opponentId", "EnterState": "state", "UnitsKilled": "unitId",
                          "EnterStructure": "structureType", "CollectStructure": "structureType",
                          "BuildingAssisted":"compositionId"}
                count = counts.setdefault(key, {"currentCount": 0})
                previous = count["currentCount"]
                built = lambda e: e["c"].get("Construction", {}).get("isCollected", True)
                if kind == "HaveOneOfTheseStructures":
                    count["currentCount"] = int(any(sum(e["type"]==name and built(e) for e in self.entities.values()) >= n
                                                     for name,n in rule["buildingCounts"].items()))
                elif kind in ("HasComposition", "HaveAnyOfTheseStructures"):
                    names = rule.get("buildings", [rule.get("compositionName")])
                    count["currentCount"] = sum(e["type"] in names and built(e) for e in self.entities.values())
                elif kind == "RadialModCoverage":
                    sources = {key for key, entity in self.entities.items()
                               if entity["type"] == rule["compositionName"] and built(entity)}
                    count["currentCount"] = sum(
                        built(entity) and any(str(mod) in sources for mod in
                            entity["c"].get("RadialModBuffable", {}).get("appliedMods", ()))
                        for entity in self.entities.values())
                elif kind == "BuildingLevel":
                    count["currentCount"] = int(any(e["type"] in rule["compositionIds"] and built(e)
                        and e["c"].get("BuildingUpgrade", {}).get("level", -1) + 1 >= rule["level"]
                        for e in self.entities.values()))
                elif kind == "MinPopulationCapacity":
                    count["currentCount"] = int(self.player["population"].get("currentPopulation",0)>=rule["capacity"])
                elif kind == "MinResources":
                    count["currentCount"] = int(self.player["resources"]["wealth"]["resources"].get(rule["resource"],0)>=rule["quantity"])
                elif kind in ("ActiveMission","CompleteMission"):
                    count["currentCount"] = int(self.campaign.rule(rule))
                elif kind == "CompleteAnyMission":
                    count["currentCount"] = int(bool(set(rule["missionIds"]).intersection(self.missions["completedMissions"])))
                elif kind == "Level":
                    count["currentCount"] = int(self.player["experience"]["level"] >= int(rule.get("level",0)))
                elif kind == "HaveLandExpansions":
                    count["currentCount"] = sum(p not in self.initial_plots for p in self.player["land"]["expansions"])
                elif event == "DefeatEncounter" and (
                    kind == "DefeatEncounter" and rule.get("encounterId") == value
                    or kind == "DefeatEncounterSet" and value in rule.get("encounterIds", [])
                ):
                    count["currentCount"] += 1
                elif kind == "FinishBattle" and event=="FinishBattle" and rule.get("encounterId")==value:
                    count["currentCount"] += 1
                elif kind == "TurnIn" and event == "TurnIn" and value == (mid,key):
                    count["currentCount"] = 1
                elif kind == "AttackNPCBuilding" and event==kind and value==(rule["npcId"],rule["compositionName"]):
                    count["currentCount"] += 1
                elif kind == event and (kind in fields and rule.get(fields[kind])==value or
                        kind in ("CollectTaxes","BuildingAssisted") and not rule.get(fields[kind]) or
                        kind in ("AddUnitGarrison","UnitLevelUpStarted","UnitLevelupCollected","CollectInfectedUnit","FinishRandomPvP","WinRandomPvP")):
                    count["currentCount"] += 1
                elif kind==event=="AchieveVictoryPoints":
                    count["currentCount"]=max(previous,int(value>=rule["victoryPoints"]))
                changed |= previous != count["currentCount"]
            if objectives and all(counts.get(k, {}).get("currentCount", 0) >= int(o.get("prereq", {}).get("count", 1))
                                  for k, o in objectives.items()):
                self.missions["finishedMissions"][mid] = active.pop(mid)
                changed = True
                # Scripted endings are presented by the client before it acknowledges the reward.
                if self.definitions[mid].get("forceCollect") and not self.definitions[mid].get("finishScript"):
                    self.mission_command("completeMission", {"missionId": mid})
        return changed

    def create(self, data, swap_cost=None):
        if type(data.get("id")) not in (str,int) or not str(data["id"]):
            return False
        created = data.get("createdAt")
        if isinstance(created, str) and created.isascii() and created.isdecimal():
            created = int(created)
        if type(created) is not int or created < 0:
            return False
        key = str(data["id"])
        kind = data.get("type", data.get("buildingType"))
        if key in self.entities or not isinstance(kind,str) or kind not in self.compositions:
            return False
        cfg = self.compositions[kind]["componentConfigs"]
        menu_rules = cfg.get("StructureMenu", {}).get("prereq", {}).values()
        if (any(r.get("_t") == "SingleEntityPrereqConfig" and r["entityId"] == kind for r in menu_rules)
                and not all(self.campaign.rule(rule) for rule in menu_rules)):
            return False
        duration = cfg.get("Construction", {}).get("buildTime", 0)
        cost = cfg.get("StructureMenu", {}).get("cost", {})
        if "Expansion" in cfg:
            if not all(type(data.get(field)) is int for field in ("expansionX","expansionY")):
                return False
            plot = [data["expansionX"], data["expansionY"]]
            owned = self.player["land"]["expansions"]
            pending = self.profile.setdefault("expanding", {})
            index = sum(p not in self.initial_plots for p in owned) + len(pending)
            if plot in owned or plot in pending.values() or index >= len(self.expansion_costs):
                return False
            price = self.expansion_costs[index]
            fast = kind == "LandExpandFast"
            cost = price["currencyCost" if fast else "moneyCost"]
            duration = 0 if fast else price["buildTime"]
        comps = {"Placeable": {"_t": "Placeable", "x": data.get("x", 0), "y": data.get("y", 0),
                              "flip": int(data.get("flip", 0))}}
        duration_ms = round(duration * 10 * data.get("timeMultiplierPercent", 100))
        if swap_cost is not None and "time" in swap_cost:
            duration_ms = int(swap_cost["time"])
        if duration_ms or not instant_decoration(cfg):
            comps["Construction"] = {"_t": "Construction", "createdAt": created,
                                     "isCollected": False, "completesAt": created + duration_ms}
        properties = {"BuildingUpgrade": {"level": 0, "upgradeCompletesAt": 0},
                      "BattleReward": {}, "RadialModBuffable": {"appliedMods": []},
                      "RequireWorkers": {"currentWorkers": 0 if "Construction" in comps else
                                         cfg.get("RequireWorkers", {}).get("workers", 0)},
                      "Taxes": {"lastCollectedAt": created, "timeTillReady": 0, "permanentlyOff": 0},
                      "DefenseStructure": {"state": "normal", "startRepairAt": 0},
                      "ShieldGenerator": {"on":True,"lastTurnedOffAt":0},
                      "Expansion": {}, "Job": {}, "Project": {}, "Depot": {"haulersAssigned": 0}}
        for name, props in properties.items():
            if name in cfg:
                comps[name] = {"_t": name, **props}
        if "resourceId" in data:
            tile = self.entities.get(str(data["resourceId"]), {}).get("c", {})
            if "ResourceTile" not in tile or tile["ResourceTile"].get("isUsed"):
                return False
        if not self.spend(swap_cost if swap_cost is not None else cost, data.get("costReduction")):
            return False
        if "Expansion" in cfg:
            pending[key] = plot
        if "resourceId" in data:
            pos = tile["Placeable"]
            comps["Placeable"].update(x=pos["x"], y=pos["y"])
            tile["ResourceTile"]["isUsed"] = True
            self.profile.setdefault("resource_tiles", {})[key] = str(data["resourceId"])
            if "ResourceProducer" in cfg:
                comps["ResourceProducer"] = {"_t": "ResourceProducer", "replaceEntityId": data["resourceId"]}
        self.entities[key] = {"type": kind, "c": comps}
        self.update_building_mods(key, data)
        self.objective_event("CreateStructure", kind)
        return True

    def swap_building(self, data):
        old_id,new_id=str(data.get("oldId","")),str(data.get("newId",""))
        old=self.entities.get(old_id)
        kind=data.get("swapWith")
        if not old or new_id in self.entities or kind not in self.compositions or not new_id:
            return False
        if self.care.facility_busy(old_id) or any(old["c"].get(c,{}).get("currentJob") for c in ("Job","Project")):
            return False
        pos=old["c"]["Placeable"]
        cost=data.get("cost",{}).get("totalCost")
        if not self.create({"id":new_id,"type":kind,"x":pos["x"],"y":pos["y"],"flip":pos.get("flip",0),
                            "createdAt":now_ms(),"costReduction":data.get("costReduction")},swap_cost=cost):
            return False
        new=self.entities[new_id]
        if old["c"].get("Construction",{}).get("isCollected",True):
            self.adjust_capacity(old,self.compositions[old["type"]]["componentConfigs"],-1)
        tiles=self.profile.get("resource_tiles",{})
        if old_id in tiles:
            tiles[new_id]=tiles.pop(old_id)
            new["c"]["ResourceProducer"]={"_t":"ResourceProducer","replaceEntityId":int(tiles[new_id])}
        self.remove_building_mod(old_id)
        self.care.garrisons.pop(old_id,None)
        self.care.hospitals.pop(old_id,None)
        del self.entities[old_id]
        self.objective_event("BuildingRemoved", old["type"])
        return True

    def deployment_error(self, units):
        counts = Counter()
        selected = set()
        for unit in units:
            tags = self.troops.get(unit["unitType"], {}).get("tags", ())
            counts.update(tags)
            if not unit.get("spawned"):
                selected.update(tags)
        for tag, maximum in self.deploy_limits.items():
            if tag in selected and counts[tag] > maximum:
                return f"此类单位最多可部署 {maximum} 个。"
        return ""

    def start_battle(self, zone, data):
        error = self.deployment_error(data.get("units", []))
        if error:
            return stale_battle(error)
        troops = zone["units"]
        health = {}
        for troop in troops:
            stats = self.troops[troop["unitName"]]["stats"][troop["level"]]
            health[str(troop["id"])] = int(troop.get("hp", stats["hp"]))
        seed = now_ms() % 2147483647
        self.profile["pve"] = {"zone": zone["id"], "units": data.get("units", []),
                               "enemyHealth": health, "seed": seed,"round":1,
                               "battleXpBoost":self.services.multiplier("xp",now_ms()),
                               "battleSpBoost":self.services.multiplier("sp",now_ms())}
        if zone.get("bossStrike"):
            self.profile["pve"]["bossEncounter"]=zone
        elif zone.get("npcRaid"):
            self.profile["pve"]["raidEncounter"]=zone
        own = {}
        for unit in data.get("units",[]):
            kind = unit["unitType"]
            if kind in self.troops:
                rank = self.profile.get("customization",{}).get(kind,{}).get("lvl",0)
                own[str(unit["unitId"])] = int(self.troops[kind]["stats"][rank]["hp"])
        self.profile["pve"]["ownHealth"] = own
        battle=self.profile["pve"]
        self.battle_units(battle,zone)
        return {"id": zone["id"], "battleId": zone["id"], "baseSeed": seed,
                "battleXpBoost":battle["battleXpBoost"], "battleSpBoost":battle["battleSpBoost"],
                "bsPointPercent":100}

    def battle_zone(self,battle):
        return (battle.get("expiredEncounter") or battle.get("bossEncounter") or battle.get("raidEncounter")
                or self.campaign.find_zone(battle["zone"]))

    def battle_units(self,battle,zone):
        if "unitLayouts" in battle:
            return battle["unitLayouts"]
        layouts={}
        for side,rows,health in (("own",battle["units"],battle.get("ownHealth",{})),("enemy",zone["units"],battle["enemyHealth"])):
            layout=layouts[side]={}
            for row in rows:
                kind=row.get("unitType") or row.get("unitName")
                if kind not in self.troops:continue
                uid=row["unitId"] if side=="own" else row["id"]
                rank=row.get("level",self.profile.get("customization",{}).get(kind,{}).get("lvl",0) if side=="own" else 0)
                stats=self.troops[kind]["stats"][rank]
                tile=row.get("tileId",row.get("gridId",0))
                weapons={name:{"weaponAmmo":w.get("stats",{}).get("ammo",0),"reloadTime":0}
                         for name,w in self.troops[kind].get("weapons",{}).items()}
                layout[str(uid)]={**row,"id":uid,"unitType":kind,"unitName":kind,"level":rank,"tileId":tile,"gridId":tile,
                                  "hp":health.get(str(uid),stats["hp"]),"armor":row.get("armor",stats.get("armorHp",0)),
                                  "waveNumber":row.get("waveNumber",0),"weapons":weapons}
        battle["unitLayouts"]=layouts
        return layouts

    def battle_state(self,data,user):
        battle=self.profile.get("pve")
        if not battle or str(data.get("battleId",""))!=battle["zone"]:
            return stale_battle("这场战斗已经结束或不属于当前账号。")
        zone=self.battle_zone(battle)
        if not zone:
            return stale_battle("地图上的战场已经失效。")
        owner=self.profile["player_id"]
        land=zone.get("landId","")
        if data.get("landUserId") not in (None,"",owner,land,owner+"/"+land):
            return stale_battle("这场战斗不属于该地图。")
        layouts=self.battle_units(battle,zone)
        encounter=self.campaign.armies.get(zone.get("encounterId"),{})
        attacking=encounter.get("isPlayerAttacker",True)
        own_role,enemy_role=("attacker","defender") if attacking else ("defender","attacker")
        enemy={"id":zone.get("defenderId") or zone.get("landId") or zone.get("encounterId"),
               "type":"npc" if zone.get("npcRaid") else "encounterArmy",
               "username":zone.get("defenderUserName") or zone.get("landId") or zone.get("encounterId"),
               "level":zone.get("defenderLevel",1),"iconUrl":zone.get("defenderIconUrl","")}
        players={}
        for side,role,identity in (("own",own_role,user),("enemy",enemy_role,enemy)):
            units=layouts[side]
            wave=min((u["waveNumber"] for u in units.values() if u["hp"]>0),default=0)
            players[role]={"user":identity,"layout":{"currentWave":wave,"collapseCount":0,"waveRound":battle.get("round",1),
                                                    "units":units}}
        mode=zone.get("mode") or zone.get("missionType","occupy")
        config=self.campaign.battle_rules["zones"].get(mode,{})
        state={"id":battle["zone"],"round":battle.get("round",1),"baseSeed":battle["seed"],
               "battleXpBoost":battle.get("battleXpBoost",100),"battleSpBoost":battle.get("battleSpBoost",100),
               "players":players,"layoutId":zone.get("layoutId") or encounter.get("layoutId") or config.get("layout","equal_5x3"),
               "missionType":mode,"rewards":config.get("combatRewards",{})}
        if zone.get("bossStrike"):state["bossEventId"]=zone["localEvent"]
        return {"state":state}

    def heal_battle_unit(self,data):
        battle=self.profile.get("pve")
        if not battle or str(data.get("battleId",""))!=battle["zone"]:return False
        zone=self.battle_zone(battle)
        key=str(data.get("unitId",""))
        if not zone:return False
        unit=self.battle_units(battle,zone)["own"].get(key)
        if not unit or unit["hp"]<=0:return False
        stats=self.troops[unit["unitName"]]["stats"][unit["level"]]
        amount=self.campaign.battle_rules["settings"]["healHPPerCurrency"]
        hp=min(amount,max(0,stats["hp"]-unit["hp"]))
        armor=min(amount-hp,max(0,stats.get("armorHp",0)-unit["armor"]))
        if not (hp or armor) or not self.spend({"currency":1}):return False
        unit["hp"]+=hp
        unit["armor"]+=armor
        battle["ownHealth"][key]=unit["hp"]
        return True

    def roll_loot(self, name, rng, visited=()):
        table = self.loot_tables.get(name, {})
        if name in visited or not table:
            return
        level = self.player["experience"]["level"]

        def roll(rule):
            if rng.randrange(100) >= rule.get("percent", 0):
                return 0
            bounds = rule["range"]
            return rng.randint(bounds["min"], bounds["max"])

        for entry in table["list"]:
            limits = entry["levels"]
            if not limits["min"] <= level <= limits["max"]:
                continue
            if table["_t"]=="RewardListPickSomeConfig":
                candidates = [(None,k,entry[k]) for k in ("money","currency","XP") if k in entry]
                candidates.extend((group,k,r) for group in ("resources","units") for k,r in entry.get(group,{}).items())
                choices = [(group,k,r) for group,k,r in candidates if r.get("chance",0)>0]
                if choices:
                    group,k,r = rng.choices(choices,weights=[v[2]["chance"] for v in choices])[0]
                    count = rng.randint(r["range"]["min"],r["range"]["max"])
                    if group=="units" or k=="XP":
                        yield {group:{k:count}} if group else {k:count}
                    else:
                        yield {"amount":{group:{k:count}} if group else {k:count}}
                if "rewardsRef" in entry:
                    count=entry["rewardsRefCount"]["range"]
                    for _ in range(rng.randint(count["min"],count["max"])):
                        yield from self.roll_loot(entry["rewardsRef"],rng,(*visited,name))
                continue
            amount = {k: roll(entry[k]) for k in ("money", "currency") if k in entry}
            amount["resources"] = {k: roll(v) for k, v in entry.get("resources", {}).items()}
            yield {"amount": amount, "XP": roll(entry.get("XP", {})),
                   "units": {k: roll(v) for k, v in entry.get("units", {}).items()}}
            if "rewardsRef" in entry:
                for _ in range(roll(entry["rewardsRefCount"])):
                    yield from self.roll_loot(entry["rewardsRef"], rng, (*visited, name))

    def battle_rewards(self, zone, battle):
        encounter = self.encounters.get(zone["encounterId"],{})
        bundles = [encounter.get("rewards", {}), self.services.won(zone,now_ms())]
        if zone.get("npcRaid"):
            bundles.extend(self.campaign.raid_loot(zone,battle.get("lootables",[]),now_ms()))
        for unit in zone["units"]:
            if battle["enemyHealth"][str(unit["id"])] > 0:
                continue
            stats = self.troops[unit["unitName"]]["stats"][unit["level"]]
            bundles.append(stats.get("rewards", {}))
        bundles.extend(self.roll_loot(encounter.get("rewardsRef"), random.Random(battle["seed"])))
        rewards = {"amount": {"resources": {}}, "units": {}, "XP": 0, "SP": 0}
        for bundle in bundles:
            for k in ("XP", "SP"):
                rewards[k] += int(bundle.get(k, 0))
            amount = bundle.get("amount", {})
            for k in ("currency", "money"):
                if amount.get(k):
                    rewards["amount"][k] = rewards["amount"].get(k, 0) + int(amount[k])
            for src, dst in ((amount.get("resources", {}), rewards["amount"]["resources"]),
                             (bundle.get("units", {}), rewards["units"])):
                for k, v in src.items():
                    if v:
                        dst[k] = dst.get(k, 0) + int(v)
        for stat in ("XP","SP"):
            rewards[stat] = rewards[stat] * self.services.multiplier(stat.lower(),now_ms()) // 100
        return rewards

    def unit_customization(self, kind):
        entry = self.profile.setdefault("customization", {}).setdefault(kind,
            {"ut": kind, "lvl": 0, "sp": 0, "slots": [], "all": {}})
        stats = self.troops[kind]["stats"][entry["lvl"]]
        for weapon in self.troops[kind].get("weapons", {}).values():
            for ability in weapon.get("abilities", []):
                req = self.abilities.get(ability, {}).get("reqs", {}).get(kind, {})
                prereqs = req.get("prereq", {})
                if entry["all"].get(ability) != "unlocked":
                    if not req:
                        entry["all"][ability] = "unlocked"
                    elif prereqs and all(r.get("_t") == "UnitLevelPrereqConfig"
                                         and entry["lvl"] + 1 >= r["level"] for r in prereqs.values()):
                        entry["all"][ability] = "researchable"
                    else:
                        entry["all"][ability] = "locked"
                if (entry["all"][ability] == "unlocked" and len(entry["slots"]) < stats.get("abilitySlots", 0)
                        and all(slot["ab"] != ability for slot in entry["slots"])):
                    entry["slots"].append({"ab": ability})
        return entry

    def promotion(self, cmd, data):
        kind = data.get("unitType")
        if kind not in self.troops or not self.units.get(kind):
            return False
        entry = self.unit_customization(kind)
        job = self.profile.get("promotion")
        ranks = self.troops[kind]["stats"]
        stats = ranks[entry["lvl"]]
        stamp = data.get("currentTime", now_ms())
        if cmd.lower() == "unitlevelup":
            if job or entry["lvl"] + 1 >= len(ranks) or entry["sp"] < stats["levelCutoff"]:
                return False
            target_rules = ranks[entry["lvl"] + 1].get("prereqsForLevel", {})
            if not all(self.campaign.rule(rule) for rule in target_rules.values()):
                return False
            if not self.spend(stats.get("levelUpCost", {}), data.get("costReduction")):
                return False
            self.profile["promotion"] = {"unitType": kind, "startedAt": stamp,
                                         "completesAt": stamp + 1000 * stats.get("levelUpTime", 0)}
            self.objective_event("UnitLevelUpStarted",kind)
            return True
        if not job or job["unitType"] != kind:
            return False
        if cmd == "hurryUnitLevelUp" and stamp < job["completesAt"]:
            if not self.spend({"currency": int(data.get("cost", 0))}):
                return False
        elif stamp < job["completesAt"]:
            return False
        entry.update(lvl=entry["lvl"] + 1, sp=0)
        self.unit_customization(kind)
        self.grant(stats.get("levelUpRewards", {}))
        self.profile.pop("promotion")
        self.objective_event("UnitLevelupCollected",kind)
        return True

    def battle_turn(self, cmd, data):
        battle = self.profile.get("pve")
        zid = str(data.get("battleId", ""))
        if not battle or zid != battle["zone"]:
            last = self.profile.get("last_pve", {})
            if zid == last.get("zone") and last.get("result"):
                return last["result"]
            return stale_battle("这场战斗已经失效，请回到地图重新选择敌军。")
        expired = battle.get("expiredMissionIds", ())
        zone = self.battle_zone(battle)
        if not zone:
            self.profile.pop("pve")
            return stale_battle("地图上的敌军已离开，请回到地图重新选择目标。")
        health = battle["enemyHealth"]
        own = battle.get("ownHealth",{})
        deltas=("atad","athd","atsd","dtad","dthd","dtsd")
        if any(not isinstance(data.get(k) or {},dict) or
               any(type(v) is not int or v<0 for v in (data.get(k) or {}).values()) for k in deltas):
            return stale_battle("回合数据无效。")
        layouts=self.battle_units(battle,zone)
        for unit,damage in (data.get("dthd") or {}).items():
            if unit in own:
                own[unit] = max(0,own[unit]-int(damage))
        capture = self.abilities.get(data.get("attackerAbility"), {}).get("stats", {})
        target_tile = data.get("attackerTargetTileId")
        for unit, damage in (data.get("athd") or {}).items():
            if unit in health:
                before = health[unit]
                health[unit] = max(0, before - int(damage))
                if before and not health[unit] and capture.get("capture"):
                    target = next((u for u in zone["units"] if str(u["id"]) == unit), None)
                    if (target and target["gridId"] == target_tile and
                            set(self.troops[target["unitName"]]["tags"]).intersection(capture["targets"])):
                        battle.setdefault("captured", []).append(unit)
        if cmd=="advanceBattle":
            for side,prefix,hp,actor in (("own","dt",own,"attacker"),("enemy","at",health,"defender")):
                for key,u in layouts[side].items():
                    u["hp"]=hp.get(key,u["hp"])
                    u["armor"]=max(0,u["armor"]-(data.get(prefix+"ad") or {}).get(key,0))
                    if key in (data.get(prefix+"sd") or {}):
                        u["suppressed"]=bool(data[prefix+"sd"][key])
                    for name,w in u["weapons"].items():
                        if w["reloadTime"]>0:
                            w["reloadTime"]-=1
                            if not w["reloadTime"]:
                                w["weaponAmmo"]=self.troops[u["unitName"]]["weapons"][name]["stats"].get("ammo",0)
                unit=layouts[side].get(str(data.get(actor+"UnitId","")))
                slot=data.get(actor+"Weapon")
                ability=self.abilities.get(data.get(actor+"Ability"),{}).get("stats",{})
                if unit and slot in unit["weapons"] and ability:
                    weapon=unit["weapons"][slot]
                    weapon["weaponAmmo"]=max(0,weapon["weaponAmmo"]-ability.get("ammoRequired",0))
                    if not weapon["weaponAmmo"]:
                        weapon["reloadTime"]=self.troops[unit["unitName"]]["weapons"][slot]["stats"].get("reloadTime",0)
            battle["round"]=battle.get("round",1)+1
        if cmd == "advanceBattle" and not data.get("done"):
            return {}
        rewards, distribution = {}, {}
        casualties = {}
        for u in battle["units"]:
            kind = u["unitType"]
            if u.get("spawned") or own.get(str(u["unitId"])) != 0 or self.care.available(kind) == 0:
                continue
            # Map defenses are buildings. Only roster units treated by a facility move to its patient list.
            if self.healing_tags.isdisjoint(self.troops.get(kind, {}).get("tags", ())):
                continue
            self.units[kind] -= 1
            casualties[kind] = casualties.get(kind, 0) + 1
            self.care.injured[kind] = self.care.injured.get(kind, 0) + 1
        captured = set(battle.get("captured", ()))
        if zone.get("npcRaid"):
            self.campaign.record_raid_casualties(zone,health,now_ms())
        protected_lost = (any(u.get("mustNotDie") and health[str(u["id"])]==0 and str(u["id"]) not in captured
                              for u in zone["units"])
                          or any(u.get("mustNotDie") and own.get(str(u["unitId"]))==0 for u in battle["units"]))
        remaining = [unit for unit in zone["units"] if health[str(unit["id"])] > 0
                     and not self.troops[unit["unitName"]].get("unimportant")]
        if cmd == "advanceBattle" and (health or zone.get("npcRaid")) and not remaining and not protected_lost:
            name, mid = zone["encounterId"], zone.get("missionId")
            rewards = self.battle_rewards(zone, battle)
            self.grant(rewards, storage_limited=not zone.get("bossStrike"))
            own_types = {u["unitType"] for u in battle["units"] if not u.get("spawned")
                         and self.units.get(u["unitType"], 0) > 0}
            participating = [u["unitType"] for u in battle["units"] if not u.get("spawned") and u["unitType"] in own_types]
            per_unit, extra = divmod(rewards["SP"], max(1,len(participating)))
            for kind in sorted(own_types):
                entry = self.unit_customization(kind)
                cutoff = self.troops[kind]["stats"][entry["lvl"]].get("levelCutoff", 0)
                share = per_unit * participating.count(kind) + participating[:extra].count(kind)
                earned = max(0, min(share, cutoff - entry["sp"]))
                entry["sp"] += earned
                distribution[kind] = earned
            if mid and mid not in expired:
                self.profile.setdefault("won_encounters", {}).setdefault(mid, []).append(name)
            if zone.get("npcRaid"):
                if self.campaign.state.get("raid",{}).get("id")==zid:
                    self.campaign.state.pop("raid")
            elif not zone.get("bossStrike") and not expired:
                self.campaign.remove_encounter(zone, now_ms(), won=True)
            self.objective_event("DefeatEncounter", name, exclude=expired)
        elif cmd == "advanceBattle" and not expired and self.campaign.story_finish_objective(zone) is not None:
            self.campaign.remove_encounter(zone, now_ms(), won=False)
        for u in zone["units"]:
            if health[str(u["id"])]==0:
                self.objective_event("UnitsKilled",u["unitName"], exclude=expired)
        if cmd=="advanceBattle":
            self.objective_event("FinishBattle",zone["encounterId"], exclude=expired)
        points=self.services.score(zone,health,now_ms())
        if zone.get("bossStrike"):
            event=self.services.events[zone["localEvent"]]
            event["round"]=int(zid.rsplit("-",1)[-1])+1
        result = {"landRewards": {}, "killed": {self.profile["player_id"]: casualties}, "rewards": rewards,
                  "spDistribution": distribution, "bossPoints":points, "zone": zone["landBounds"]}
        self.profile["last_pve"] = {"zone": zid, "result": result,"untreated":dict(casualties)}
        self.profile.pop("pve")
        return result

    def production_rewards(self, job):
        # JobData stores the resolved Rewards. The start request wraps those
        # same values with an accounting breakdown. Stock tutorial orders only
        # carry their recipe ID and the original 100% rates.
        if "rewards" in job:
            value = job["rewards"]
            if isinstance(value, dict):
                return value.get("totalRewards", value.get("totalReward", value))
            return None
        return self.jobs.get(job.get("jobId"), {}).get("rewards")

    def record_job_supply(self, name, data, stamp):
        family = self.production_families.get(name)
        value = data.get("familySupply")
        if family is None or type(value) not in (int, float) or not isfinite(value) or value < 0:
            return
        demand = self.world["jobDemands"]
        previous = demand["lastUpdatedAt"]
        if stamp < previous:
            return
        hours = (stamp - previous) / 3_600_000
        supply = demand["supply"]
        settings = self.production_limits[str(self.player["experience"]["level"])]
        for other, held in supply.items():
            recovery = settings.get(other, {}).get("decreaseSupplyPerHour", 0)
            supply[other] = max(0, held - hours * recovery)
        # The client sends the family's absolute supply after applying this order.
        supply[family] = value
        demand["lastUpdatedAt"] = stamp

    def activity(self, cmd, data, entity, work_rate=100):
        extra = 0
        project = "Project" in cmd
        component = "Project" if project else "Job"
        state = entity["c"].get(component)
        if state is None:
            return False
        job = state.get("currentJob")
        if cmd in ("startProject2", "startJob"):
            if job or not entity["c"].get("Construction",{}).get("isCollected",True):
                return False
            name = data["projectId" if project else "jobId"]
            info = (self.troops if project else self.jobs).get(name)
            if not info:
                return False
            facility = self.compositions[entity["type"]]["componentConfigs"]
            if name not in facility.get(component + "List", {}).get("jobs", ()):
                return False
            # Facilities with no upgrade component have a single fixed tier.
            if ("BuildingUpgrade" in facility and
                    entity["c"].get("BuildingUpgrade", {}).get("level", 0) + 1 < info.get("buildingLevel", 1)):
                return False
            if not all(self.campaign.rule(rule) for rule in info.get("prereq", {}).values()):
                return False
            if project:
                visible = info.get("visibilityPrereq", {})
                if visible:
                    tags = self.services.tags(now_ms())
                    if not all(self.campaign.tag_active(rule, tags) for rule in visible.values()):
                        return False
            else:
                rewards = self.production_rewards(data)
                if not isinstance(rewards, dict):
                    return False
            total = data.get("cost", {}).get("totalCost", {})
            start = data["startedAt" if project else "createdAt"]
            duration = total.get("time", info.get("buildTime", 0) * 1000)
            if project:
                zone_quote=(data.get("cost",{}).get("multipliers") or {}).get("zone") or {}
                if not isinstance(zone_quote,dict):return False
                quoted=zone_quote.get("time") or 100
                if type(quoted) not in (int,float) or not isfinite(quoted) or quoted<=0:return False
                if work_rate!=100 or quoted!=100:duration=round(duration*10000/(work_rate*quoted))
            if not self.spend(total or info.get("cost", {}), data.get("costReduction")):
                return False
            state["currentJob"] = {"_t": component + "Data", "jobId": name,
                                    "startedAt": start, "completesAt": start + duration}
            if project:
                state["currentJob"]["space"] = info.get("size", 1)
            else:
                state["currentJob"]["rewards"] = rewards
                envelope = data.get("rewards") or {}
                breakdown = envelope.get("multipliers")
                promos = breakdown.get("promos") if isinstance(breakdown, dict) else None
                quoted = promos.get("xp") if isinstance(promos,dict) else None
                if "id" in data:
                    self.profile.setdefault("jobXpRates", {})[str(data["id"])] = {
                        "quoted":quoted if type(quoted) is int and quoted >= 100 else 100,
                        "started":self.services.multiplier("xp",now_ms())}
                self.record_job_supply(name, data, start)
            self.objective_event("Start" + component, name)
        elif not job:
            return False
        elif cmd.startswith("hurry"):
            if job["completesAt"] <= now_ms():
                return False
            if not self.spend({"currency": data.get("currency", 0)}):
                return False
            job["completesAt"] = data.get("completesAt", now_ms())
        else:
            if job["completesAt"] > now_ms():
                return False
            name = job["jobId"]
            if project:
                self.units[name] = self.units.get(name, 0) + 1
            else:
                rewards = self.production_rewards(job)
                if not isinstance(rewards, dict):
                    return False
                rates = self.profile.get("jobXpRates", {}).pop(str(data.get("id")),None)
                if rates:
                    quoted = rates["quoted"]
                    applied = max(quoted,rates["started"],self.services.multiplier("xp",now_ms()))
                    xp = int(rewards.get("XP",rewards.get("xp",0)))
                    extra = xp * (applied - quoted) // quoted
                    if extra:
                        rewards = dict(rewards,XP=xp+extra)
                self.grant(rewards, storage_limited=True)
            state.pop("currentJob")
            self.objective_event("Collect" + component, name)
        return {"localExtraJobXP":extra} if extra else True

    def mutate(self, cmd, data, *, work_rate=100):
        if cmd=="validDefLocs":
            rows=data.get("locs")
            if not isinstance(rows,list) or any(not isinstance(row,list) or len(row)!=2 or
                    any(type(v) is not int for v in row) for row in rows):
                return False
            self.profile["defenseLocations"]=[list(point) for point in dict.fromkeys(tuple(row) for row in rows)]
            return True
        if cmd=="healGarrisonUnit":
            key=str(data.get("garrisonId",""))
            kind=data.get("unitName")
            entity=self.entities.get(key)
            if not entity or not self.care.heal_from("garrison/"+key,kind):return False
            roster=self.care.garrisons.setdefault(key,[])
            cap=self.compositions[entity["type"]]["componentConfigs"]["Garrison"]["unitCount"]
            if len(roster)<cap:
                roster.append(kind)
                entity["c"]["Garrison"]={"_t":"Garrison","units":list(roster)}
            return True
        if cmd=="healPvPUnit":
            return self.care.heal_from("pvp/"+str(self.profile.get("lastInjuredMatch","")),data.get("unitType"))
        if cmd=="forceReloadAmmo":
            battle=self.profile.get("pve")
            if not battle or str(data.get("battleId",""))!=battle["zone"]:return False
            zone=self.battle_zone(battle)
            unit=self.battle_units(battle,zone)["own"].get(str(data.get("unitId",""))) if zone else None
            slot=data.get("weaponId")
            if not unit or unit["hp"]<=0 or not isinstance(slot,str) or slot not in unit["weapons"]:return False
            weapon=unit["weapons"][slot]
            stats=self.troops[unit["unitName"]]["weapons"][slot]["stats"]
            if weapon["reloadTime"] or weapon["weaponAmmo"]>=stats.get("ammo",0) or stats.get("reloadTime",0)<=0:
                return False
            weapon["reloadTime"]=stats["reloadTime"]
            return True
        if cmd=="healBattleUnit":
            return self.heal_battle_unit(data)
        if cmd=="healLastBattleUnit":
            kind=data.get("unitType")
            untreated=self.profile.get("last_pve",{}).get("untreated",{})
            if not isinstance(kind,str) or not untreated.get(kind) or self.care.injured.get(kind,0)<=0:
                return False
            cost=ceil(self.troops[kind]["size"]*self.currency_rules["healCostPerSize"])
            if not self.spend({"currency":cost}):return False
            self.care.admit_patient(kind,"last_pve")
            self.units[kind]=self.units.get(kind,0)+1
            return True
        if cmd=="assignHauler":
            raw=data.get("haulerId")
            if type(raw) not in (str,int) or not str(raw).isdecimal():return False
            hauler=self.entities.get(str(raw),{}).get("c",{}).get("Hauler")
            dest=data.get("depotId")
            if hauler is None or type(dest) not in (str,int) or not str(dest).isdecimal():return False
            old=str(hauler.get("depotEntityId") or 0)
            key=str(dest)
            if old==key:return True
            new_entity=self.entities.get(key,{})
            depot=new_entity.get("c",{}).get("Depot")
            if key!="0":
                cfg=self.compositions.get(new_entity.get("type"),{}).get("componentConfigs",{}).get("Depot",{})
                if (depot is None or not new_entity["c"].get("Construction",{}).get("isCollected",True)
                        or len(depot.get("haulerEntityIds",[]))>=cfg.get("maxHaulers",0)):return False
            previous=self.entities.get(old,{}).get("c",{}).get("Depot")
            if previous is not None:
                previous["haulerEntityIds"]=[v for v in previous.get("haulerEntityIds",[]) if str(v)!=str(raw)]
            if key!="0":
                roster=depot.setdefault("haulerEntityIds",[])
                if not any(str(v)==str(raw) for v in roster):roster.append(int(raw))
            hauler["depotEntityId"]=int(key)
            return True
        if cmd in ("purchaseResourcesForItem","purchaseEnergy"):
            if cmd=="purchaseEnergy":
                current=self.player["resources"]["wealth"]["resources"].get("pvp_energy",0)
                capacity=self.player["resources"]["resourceCapacity"].get("pvp_energy",0)
                quantity=data.get("amount")
                if type(quantity) is not int or quantity<=0 or current>=capacity:return False
                requested={"pvp_energy":min(capacity-current,quantity)}
            else:
                requested=data.get("purchases")
                if not isinstance(requested,dict) or not requested:return False
            price=0
            amount={"resources":{}}
            for resource,qty in requested.items():
                if type(qty) is not int or not 0<qty<=2**31-1:return False
                cost=self.missing_resource_price(resource,qty)
                if cost is None:return False
                price+=cost
                if resource=="money":amount["money"]=qty
                else:amount["resources"][resource]=qty
            if not self.spend({"currency":price}):return False
            self.wallet(amount)
            return True
        if cmd=="retireGarrisonUnit":
            key=str(data.get("garrisonId",""))
            kind=data.get("unitName")
            old=self.care.garrisons.get(key,[])
            if kind not in old or self.units.get(kind,0)<=0:return False
            remaining=list(old)
            remaining.remove(kind)
            if not self.care.garrison({"id":key,"preOrder":old,"postOrder":remaining}):return False
            self.units[kind]-=1
            return True
        if cmd=="swapBuilding":
            return self.swap_building(data)
        if cmd in ("researchAbility","collectAbilityResearch","hurryAbilityResearch","assignUnitAbility"):
            return self.care.research(cmd,data,data.get("currentTime",now_ms()))
        if cmd in ("startHealing","collectHealedUnits","removeQueuedHealing","hurryHealing"):
            return self.care.heal(cmd,data,data.get("currentTime",now_ms()))
        if cmd=="setGarrisonUnits":
            return self.care.garrison(data)
        if cmd=="turnInCost":
            mid, key = data.get("missionId"), str(data.get("prereqId"))
            mission = self.missions["activeMissions"].get(mid)
            if not mission or key not in mission["objectives"]["prereqs"] or mission["objectives"]["prereqs"][key]["currentCount"]:
                return False
            rule = self.definitions[mid]["objectives"][key]["prereq"]
            toll = rule.get("toll",{})
            if rule["_t"]!="TurnInPrereqConfig" or any(self.care.available(k)<int(v) for k,v in toll.get("units",{}).items()):
                return False
            if not self.spend(toll.get("amount",{}), data.get("costReduction")):
                return False
            for k,v in toll.get("units",{}).items():
                self.units[k]-=int(v)
            self.objective_event("TurnIn",(mid,key))
            return True
        if cmd.lower() == "unitlevelup" or cmd in ("collectUnitLevelUp", "hurryUnitLevelUp"):
            return self.promotion(cmd, data)
        if cmd in ("scheduleMission", "startMission", "completeMission", "syncStep"):
            return self.mission_command(cmd, data)
        if cmd in ("createBuildingWithMods", "createResourceBuildingWithMods", "createLandExpansionWithMods"):
            return self.create(data)
        if cmd == "updateSimulation":
            old = self.player["resources"]
            stamp = data.get("resourcesUpdatedAt", 0)
            if stamp <= old.get("resourcesUpdatedAt", 0):
                return type(stamp) is int and stamp > 0
            delta = data.get("resourcesDelta")
            if isinstance(delta,dict):
                # A snapshot in the same packet may predate a server-issued gift.
                changes = delta.get("resources",delta)
            elif isinstance(data.get("resources"), dict):
                stock = old["wealth"]["resources"]
                changes = {k: int(v) - stock.get(k, 0) for k, v in data["resources"].items()
                           if k in self.simulated_resources}
            else:
                changes = {}
            if not isinstance(changes, dict):
                return False
            self.wallet({"resources":{k:v for k,v in changes.items() if k in self.simulated_resources}},
                        storage_limited=True)
            old["resourcesUpdatedAt"] = stamp
            return True
        if cmd not in ENTITY_ACTIONS:
            return None
        key = str(data.get("id", ""))
        entity = self.entities.get(key)
        if not entity:
            return False
        comps, kind = entity["c"], entity["type"]
        cfg = self.compositions[kind]["componentConfigs"]
        if (not comps.get("Construction", {}).get("isCollected", True) and cmd in
                ("toggleBuilding", "collectTaxes", "repairDefenseStructure", "collectRepairDefenseStructure",
                 "hurryRepairDefenseStructure","setShieldStatus","hurryShield")):
            return False
        if cmd == "collectConstructionWithMods":
            built = comps.get("Construction")
            if built is None:
                if not instant_decoration(cfg):
                    return False
                self.update_building_mods(key, data)
                self.objective_event("DecorationUpdated", kind)
                return True
            if built.get("isCollected"):
                return True
            if built.get("completesAt", 0) > now_ms():
                return False
            built.update(isCollected=True, completesAt=0)
            if "Expansion" in cfg:
                plot = self.profile.get("expanding", {}).pop(key, None)
                if plot is not None:
                    self.player["land"]["expansions"].append(plot)
                    del self.entities[key]
            else:
                if "RequireWorkers" in cfg:
                    workers = comps.setdefault("RequireWorkers", {"_t":"RequireWorkers"})
                    workers["currentWorkers"] = cfg["RequireWorkers"].get("workers", 0)
                self.adjust_capacity(entity, cfg, 1)
                self.update_building_mods(key, data)
            self.objective_event("CompleteStructure", kind)
            self.objective_event("CollectStructure", kind)
        elif cmd == "hurryConstruction":
            built = comps.get("Construction")
            if not built or built["completesAt"] <= now_ms() or built["isCollected"]:
                return False
            if not self.spend({"currency": data.get("currency", 0)}):
                return False
            built["completesAt"] = now_ms()
        elif cmd == "moveBuildingWithMods":
            comps["Placeable"].update({k: data[k] for k in ("x", "y", "flip")})
            self.update_building_mods(key, data)
            self.objective_event("MoveBuilding", kind)
        elif cmd in ("sellBuildingWithMods", "sellResourceBuildingWithMods"):
            if self.care.facility_busy(key) or any(comps.get(c,{}).get("currentJob") for c in ("Job","Project")):
                return False
            self.remove_building_mod(key)
            self.care.garrisons.pop(key,None)
            self.care.hospitals.pop(key,None)
            self.wallet(cfg.get("Sellable", {}).get("amount", {}), storage_limited=True)
            if comps.get("Construction", {}).get("isCollected"):
                self.adjust_capacity(entity, cfg, -1)
            tile = self.profile.get("resource_tiles", {}).pop(key, None)
            if tile in self.entities:
                self.entities[tile]["c"]["ResourceTile"]["isUsed"] = False
            del self.entities[key]
            self.objective_event("BuildingRemoved", kind)
        elif cmd in ("startProject2", "startJob", "collectProject", "collectJob", "hurryJobProduction", "hurryProjectProduction"):
            return self.activity(cmd, data, entity, work_rate)
        elif cmd == "collectTaxes":
            taxes = comps.get("Taxes")
            collected = data.get("collectedAt")
            if taxes is None or type(collected) is not int or collected <= 0:
                return False
            if collected <= taxes.get("lastCollectedAt", 0):
                return True
            taxes["lastCollectedAt"] = collected
            self.grant(data.get("rewards") or cfg["Taxes"].get("rewards", {}), storage_limited=True)
            self.objective_event("CollectTaxes", kind)
        elif cmd == "toggleBuilding" and "RequireWorkers" in comps:
            workers = comps["RequireWorkers"]
            stamp = data.get("toggleAt",now_ms())
            if stamp<=workers.get("toggleAt",0):
                return False
            old = workers.get("currentWorkers",0)
            staffing = cfg["RequireWorkers"]
            full = staffing.get("workers", 0)
            minimum = staffing.get("minWorkers", 0)
            if not staffing.get("canToggle") or minimum >= full:
                return False
            new = minimum if old == full else full
            workers.update(currentWorkers=new,toggleAt=stamp)
            self.player["population"]["allocatedPopulation"]=max(0,self.player["population"].get("allocatedPopulation",0)+new-old)
        elif cmd in ("setShieldStatus","hurryShield") and "ShieldGenerator" in cfg:
            shield=comps["ShieldGenerator"]
            stamp=now_ms()
            enabled=data.get("status") if cmd=="setShieldStatus" else True
            if type(enabled) not in (bool,int) or enabled not in (0,1):
                return False
            if bool(shield.get("on",True))==bool(enabled):
                return cmd=="setShieldStatus"
            remaining=shield.get("lastTurnedOffAt",0)+cfg["ShieldGenerator"]["cooldown"]*1000-stamp
            if enabled and remaining>0:
                step=self.currency_rules["hurrySecPerCost"]*1000
                price=(remaining+step-1)//step
                if cmd!="hurryShield" or data.get("currency")!=price or not self.spend({"currency":price}):
                    return False
            elif cmd=="hurryShield":
                return False
            shield.update(on=bool(enabled),lastTurnedOffAt=0 if enabled else stamp)
        elif cmd in ("repairDefenseStructure","collectRepairDefenseStructure","hurryRepairDefenseStructure") and "DefenseStructure" in cfg:
            state = comps.setdefault("DefenseStructure",{"_t":"DefenseStructure"})
            stamp=now_ms()
            duration=cfg["DefenseStructure"].get("repairTime",0)*1000
            if cmd=="repairDefenseStructure":
                if state.get("state")!="damaged":return False
                state.update(state="repairing",startRepairAt=stamp)
            elif state.get("state")!="repairing":
                return False
            elif cmd=="hurryRepairDefenseStructure":
                price=data.get("currency")
                if (state["startRepairAt"]+duration<=stamp or type(price) is not int or price<=0
                        or not self.spend({"currency":price})):
                    return False
                state["startRepairAt"]=stamp-duration
            else:
                if state["startRepairAt"]+duration>stamp:return False
                state.update(state="normal",startRepairAt=0)
        elif cmd in ("startBuildingUpgrade", "collectBuildingUpgrade","hurryBuildingUpgrade"):
            upgrade = comps.get("BuildingUpgrade")
            levels = cfg.get("BuildingUpgrade", {}).get("levels", [])
            if not upgrade or not 0 <= upgrade.get("level", -1) < len(levels) - 1:
                return False
            level = upgrade["level"]
            if cmd.startswith("start"):
                if not comps.get("Construction",{}).get("isCollected",True) or upgrade["upgradeCompletesAt"]:
                    return False
                target = levels[level]
                if not self.spend(target.get("upgradeCost", {}), data.get("costReduction")):
                    return False
                upgrade["upgradeCompletesAt"] = data["startedAt"] + target["upgradeTime"] * 1000
            elif cmd=="hurryBuildingUpgrade":
                if upgrade["upgradeCompletesAt"]<=now_ms() or not self.spend({"currency":data.get("currency",0)}):
                    return False
                upgrade["upgradeCompletesAt"]=data.get("completesAt",now_ms())
            else:
                if not 0 < upgrade["upgradeCompletesAt"] <= now_ms():
                    return False
                upgrade.update(level=level + 1, upgradeCompletesAt=0)
                self.objective_event("BuildingUpgrade",kind)
        else:
            return False
        return True

    def update_building_mods(self, key, data):
        def change(first, second, add):
            for target_id, source_id in ((first, second), (second, first)):
                target = self.entities.get(str(target_id), {}).get("c", {}).get("RadialModBuffable")
                source = self.entities.get(str(source_id))
                if target is None or not source or not str(source_id).isdecimal() or "RadialMod" not in self.compositions[source["type"]]["componentConfigs"]:
                    continue
                mods = target.setdefault("appliedMods", [])
                mods[:] = [item for item in mods if str(item) != str(source_id)]
                if add:
                    mods.append(int(source_id))
        removed = data.get("modsRemoved")
        for entity_id, others in removed.items() if isinstance(removed, dict) else ():
            for other in others if isinstance(others, list) else ():
                change(entity_id, other, False)
        added = data.get("modsApplied")
        for other in added if isinstance(added, list) else ():
            change(key, other, True)

    def remove_building_mod(self, key):
        if "RadialMod" in self.compositions[self.entities[key]["type"]]["componentConfigs"]:
            for entity in self.entities.values():
                buff = entity["c"].get("RadialModBuffable")
                if buff:
                    buff["appliedMods"] = [item for item in buff.get("appliedMods", ()) if str(item) != key]

    def assign_haulers(self, data):
        entity = self.entities.get(str(data.get("id")))
        if not entity or "Depot" not in entity["c"]:
            raise ValueError("找不到这个资源储备库")
        if not entity["c"].get("Construction", {}).get("isCollected", True):
            raise ValueError("资源储备库尚未建成")
        maximum = self.compositions[entity["type"]]["componentConfigs"]["Depot"]["maxHaulers"]
        count = data.get("numHauler")
        if type(count) is not int or not 0 <= count <= maximum:
            raise ValueError("搬运车数量超出范围")
        depot = entity["c"]["Depot"]
        delta = count - depot["haulersAssigned"]
        population = self.player["population"]
        if delta > 0 and delta > population["currentPopulation"] - population["allocatedPopulation"]:
            raise ValueError("空闲人口不足")
        depot["haulersAssigned"] = count
        population["allocatedPopulation"] = max(0, population["allocatedPopulation"] + delta)
        return delta != 0

    def hurry_resources(self, data):
        key = str(data.get("id"))
        entity = self.entities.get(key)
        if not entity or not entity["c"].get("Construction", {}).get("isCollected", True):
            return False
        producer = self.compositions[entity["type"]]["componentConfigs"].get("ResourceProducer")
        if not producer:
            return False
        kind = producer["outputType"]
        amounts = data.get("resources")
        if not isinstance(amounts, dict) or set(amounts) != {kind}:
            return False
        produced, price, stamp = amounts[kind], data.get("currency"), data.get("updatedAt")
        if any(type(v) is not int or v <= 0 for v in (produced, price, stamp)):
            return False
        # Both values are rounded from the same hourly production rate by the client.
        per_pod = self.hurry_resources_per_pod
        if not (price - 1) * per_pod <= produced <= price * per_pod:
            return False
        receipts = self.profile.setdefault("resourceHurries", {})
        previous = receipts.get(key)
        if previous and stamp <= previous["stamp"]:
            return previous == {"stamp": stamp, "price": price, "produced": produced}
        stock = self.player["resources"]
        if produced + stock["wealth"]["resources"].get(kind, 0) > stock["resourceCapacity"].get(kind, 0):
            return False
        if not self.spend({"currency": price}):
            return False
        self.wallet({"resources": amounts})
        stock["resourcesUpdatedAt"] = max(stamp, stock.get("resourcesUpdatedAt", 0))
        receipts[key] = {"stamp": stamp, "price": price, "produced": produced}
        self.objective_event("ResourcesHurried", kind)
        return True

    def adjust_capacity(self, entity, config, sign):
        population = self.player["population"]
        workers = entity["c"].get("RequireWorkers", {}).get("currentWorkers", 0)
        haulers = entity["c"].get("Depot", {}).get("haulersAssigned", 0)
        population["allocatedPopulation"] = max(0, population["allocatedPopulation"] +
            sign * (workers + haulers))
        population["currentPopulation"] += sign * config.get("PopulationCapacity", {}).get("contribution", 0)
        stock = self.player["resources"]["resourceCapacity"]
        for name, amount in config.get("ResourceCapacity", {}).get("contribution", {}).get("resources", {}).items():
            stock[name] = max(0, stock.get(name, 0) + sign * amount)
