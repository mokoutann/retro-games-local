"""Persistent troop injuries, hospital queues, garrisons, and ability research."""
from collections import Counter
import random
import time


class ArmyCare:
    def __init__(self, game, transformation_tables):
        self.game = game
        # 4.7.1 enumerates the unit names here to decide who can enter a
        # hospital. Older saves kept a zero after the last patient was admitted.
        self.injured = game.profile["injured"] = {
            kind: count for kind, count in game.profile.get("injured", {}).items() if count > 0
        }
        self.hospitals = game.profile.setdefault("hospitals", {})
        self.garrisons = game.profile.setdefault("garrisons", {})
        self.tables = transformation_tables
        self.transformations = game.profile.setdefault("transformations", {})
        self.recovered_transformations = []
        stamp = time.time_ns()//1000000
        self.update(stamp)
        for key,view in list(self.hospitals.items()):
            entity=game.entities.get(key,{})
            cfg=game.compositions.get(entity.get("type"),{}).get("componentConfigs",{})
            tag = cfg.get("Healing", {}).get("tag")
            def accepts(kind):
                return tag is not None and tag in game.troops.get(kind, {}).get("tags", ())
            # Old saves can reuse an ID even for another kind of repair bay.
            remaining = []
            stamps = []
            for unit, due in zip(view["toCollect"],view["readyAt"]):
                if accepts(unit):
                    remaining.append(unit)
                    stamps.append(due)
                else:
                    game.units[unit] = game.units.get(unit,0)+1
            view["toCollect"],view["readyAt"] = remaining,stamps
            waiting = []
            for row in view["queuedHeals"]:
                unit = row["queued"]
                if accepts(unit):
                    waiting.append(row)
                else:
                    self.injured[unit] = self.injured.get(unit,0)+1
            view["queuedHeals"] = waiting
            if view.get("activeHeal") and not accepts(view["activeHeal"]["healing"]):
                unit = view.pop("activeHeal")["healing"]
                self.injured[unit] = self.injured.get(unit,0)+1
            if not tag:
                del self.hospitals[key]
            elif not view.get("activeHeal") and waiting:
                self.start_next_heal(view, stamp)
        for key,job in list(self.transformations.items()):
            entity = game.entities.get(key,{})
            cfg = game.compositions.get(entity.get("type"),{}).get("componentConfigs",{})
            if "UnitTransformation" not in cfg:
                # The selected result and timer were fixed when the patient entered.
                if job["collectAt"] <= stamp:
                    unit = job["to"]
                    game.units[unit] = game.units.get(unit,0)+1
                    self.recovered_transformations.append(unit)
                else:
                    unit = job["from"]
                    self.injured[unit] = self.injured.get(unit,0)+1
                del self.transformations[key]

    def facility_busy(self,key):
        view=self.hospitals.get(key,{})
        return bool(self.transformations.get(key) or any(view.get(k) for k in ("activeHeal","queuedHeals","toCollect")))

    def admit_patient(self, kind, source=None):
        untreated=self.game.profile.get("last_pve",{}).get("untreated",{})
        if source in (None,"last_pve") and untreated.get(kind,0)>0:
            untreated[kind]-=1
            source="last_pve"
        origins=self.game.profile.get("injuryOrigins",{})
        for key in ((source,) if source else tuple(origins)):
            counts=origins.get(key,{})
            if counts.get(kind,0)>0:
                counts[kind]-=1
                if not counts[kind]:del counts[kind]
                if not counts:origins.pop(key)
                break
        remaining = self.injured[kind] - 1
        if remaining:
            self.injured[kind] = remaining
        else:
            del self.injured[kind]

    def note_injuries(self,source,counts):
        tagged=self.game.profile.setdefault("injuryOrigins",{}).setdefault(source,{})
        for kind,n in counts.items():
            if n:tagged[kind]=tagged.get(kind,0)+n

    def heal_from(self,source,kind):
        p=self.game
        tagged=p.profile.get("injuryOrigins",{}).get(source,{})
        if not isinstance(kind,str) or self.injured.get(kind,0)<=0 or tagged.get(kind,0)<=0:return False
        from math import ceil
        if not p.spend({"currency":ceil(p.troops[kind]["size"]*p.currency_rules["healCostPerSize"])}):return False
        self.admit_patient(kind,source)
        p.units[kind]=p.units.get(kind,0)+1
        return True

    def transform(self, cmd, data, stamp):
        key = str(data.get("entity", ""))
        building = self.game.entities.get(key, {})
        cfg = self.game.compositions.get(building.get("type"), {}).get("componentConfigs", {}).get("UnitTransformation")
        if not cfg or not building["c"].get("Construction", {}).get("isCollected", True):
            return {"applicableInjuries": {}} if cmd == "getTransformationView" else {"error":"Transformation facility unavailable"}
        tag = cfg["tag"]
        injuries = {kind: n for kind, n in self.injured.items() if n > 0 and
                    self.game.troops.get(kind, {}).get("transformationTable", {}).get(tag) in self.tables}
        job = self.transformations.get(key)
        if cmd == "getTransformationView":
            return {"applicableInjuries": injuries, **({"transformationInProgress": job} if job else {})}
        if cmd == "startTransformation":
            kind = data.get("unitName")
            if job or kind not in injuries:
                return {"error":"Transformation unavailable"}
            table = self.tables[self.game.troops[kind]["transformationTable"][tag]]
            cost = data.get("cost", {}).get("totalCost") or cfg["cost"]
            if not table or not self.game.spend(cost, data.get("costReduction")):
                return {"error":"Insufficient resources"}
            choice = random.choices(table, weights=[r["weight"] for r in table])[0]["unitType"]
            self.admit_patient(kind)
            self.transformations[key] = {"from":kind, "to":choice, "startedAt":stamp,
                                          "collectAt":stamp+max(0,int(cost.get("time",cfg["cost"]["time"])))}
        elif not job:
            return {"error":"No transformation in progress"}
        elif cmd == "hurryTransformation":
            if job["collectAt"] > stamp:
                if not self.game.spend({"currency":data.get("currency",0)}):
                    return {"error":"Insufficient Nanopods"}
                job["collectAt"] = stamp
        elif cmd == "collectTransformation":
            if job["collectAt"] > stamp:
                return {"error":"Transformation still in progress"}
            unit = self.transformations.pop(key)["to"]
            self.game.units[unit] = self.game.units.get(unit, 0)+1
            self.game.objective_event("CollectInfectedUnit",unit)
            return {"resultingType":unit}
        return {"status":"success"}

    def available(self, kind):
        reserved = sum(roster.count(kind) for roster in self.garrisons.values())
        stamp=time.time_ns()//1_000_000
        reserved+=sum(item["units"].get(kind,0) for item in self.game.profile.get("raidReserves",{}).values() if item["expires"]>stamp)
        return max(0, self.game.units.get(kind,0)-reserved)

    @staticmethod
    def start_next_heal(view, stamp):
        queued = view["queuedHeals"].pop(0)
        view["activeHeal"] = {"healing":queued["queued"], "startedAt":stamp,
                              "collectAt":stamp+queued["healTimeMs"]}

    def finish_patient(self, view, finished_at, collectible_at):
        view["toCollect"].append(view.pop("activeHeal")["healing"])
        view["readyAt"].append(collectible_at)
        if view["queuedHeals"]:
            self.start_next_heal(view, finished_at)

    def update(self, stamp):
        for view in self.hospitals.values():
            view.setdefault("queuedHeals", [])
            view.setdefault("toCollect", [])
            if "readyAt" not in view:
                # Previously saved ready patients have no individual completion time.
                view["readyAt"] = [0] * len(view["toCollect"])
            while view.get("activeHeal") and view["activeHeal"]["collectAt"]<=stamp:
                due = view["activeHeal"]["collectAt"]
                self.finish_patient(view, due, due)

    def heal(self, cmd, data, stamp):
        key = str(data.get("entity",""))
        entity = self.game.entities.get(key)
        if not entity:
            return False
        cfg = self.game.compositions[entity["type"]]["componentConfigs"]
        if "Healing" not in cfg or not entity["c"].get("Construction",{}).get("isCollected",True):
            return False
        self.update(stamp)
        view = self.hospitals.setdefault(key, {"entityId": int(key), "queuedHeals": [], "toCollect": [], "readyAt":[]})
        if cmd == "collectHealedUnits":
            still_ready = []
            timestamps = []
            for kind,due in zip(view["toCollect"],view["readyAt"]):
                if due <= stamp:
                    self.game.units[kind] = self.game.units.get(kind,0)+1
                else:
                    still_ready.append(kind)
                    timestamps.append(due)
            view["toCollect"],view["readyAt"] = still_ready,timestamps
            return True
        if cmd == "hurryHealing":
            if (not view.get("activeHeal") or stamp < view["activeHeal"]["startedAt"]
                    or not self.game.spend({"currency":data.get("currency",0)})):
                return False
            # Stock hurryHealing has no client clock. The acknowledged patient is
            # immediately collectible even if the following client timestamp lags
            # the server. Natural completions retain their individual deadlines.
            self.finish_patient(view, stamp, data.get("currentTime", 0))
            self.update(stamp)
            return True
        if cmd == "removeQueuedHealing":
            slot = int(data.get("slot",-1))
            if (not 0<=slot<len(view["queuedHeals"])
                    or view.get("activeHeal", {}).get("startedAt",0)>stamp):
                return False
            queued = view["queuedHeals"].pop(slot)
            kind = queued["queued"]
            self.injured[kind] = self.injured.get(kind,0)+1
            paid = queued.get("paid", self.game.profile.get("healCosts",{}).get(key,{}).get(kind,{}))
            self.game.wallet(paid)
            return {"refund":paid}
        kind = data.get("unitName")
        if (cfg["Healing"]["tag"] not in self.game.troops.get(kind, {}).get("tags", ())
                or self.injured.get(kind,0)<=0):
            return False
        rank = entity["c"].get("BuildingUpgrade",{}).get("level",0)
        levels = cfg.get("BuildingUpgrade",{}).get("levels",[])
        modifiers = levels[min(rank,len(levels)-1)] if levels else {}
        if view.get("activeHeal") and len(view["queuedHeals"]) >= modifiers.get("maximumHealingQueueSize", 1):
            return False
        total = data.get("cost") or {}
        total = total.get("totalCost",total)
        info = self.game.troops[kind]
        charge = total
        if not charge:
            base = info.get("healCost",{})
            percent = modifiers.get("input",100)
            # Original Wealth rounds each material and the gold price up separately.
            charge = {**base, "money":(base.get("money",0)*percent+99)//100,
                      "resources":{k:(n*percent+99)//100 for k,n in base.get("resources",{}).items()}}
        paid = self.game.payment(charge, data.get("costReduction"))
        if paid is None:
            return False
        self.game.wallet(paid, -1)
        self.admit_patient(kind)
        duration = int(total.get("time", info.get("healTime",0)*10*modifiers.get("time",100)))
        if view.get("activeHeal"):
            view["queuedHeals"].append({"queued":kind,"healTimeMs":duration,"paid":paid})
        else:
            view["activeHeal"] = {"healing":kind,"startedAt":stamp,"collectAt":stamp+duration}
        return True

    def garrison(self, data):
        key = str(data.get("id",""))
        entity = self.game.entities.get(key)
        if not entity or not entity["c"].get("Construction",{}).get("isCollected",True):
            return False
        cfg = self.game.compositions[entity["type"]]["componentConfigs"].get("Garrison")
        old = self.garrisons.get(key,[])
        new = data.get("postOrder",[])
        if not cfg or not isinstance(new,list) or len(new)>cfg["unitCount"] or old!=data.get("preOrder", old):
            return False
        if any(v>self.available(k)+old.count(k) for k,v in Counter(new).items()):
            return False
        self.garrisons[key] = list(new)
        entity["c"]["Garrison"] = {"_t":"Garrison","units":list(new)}
        for _ in (Counter(new)-Counter(old)).elements():
            self.game.objective_event("AddUnitGarrison",None)
        return True

    def research(self, cmd, data, stamp):
        kind, ability = data.get("unitType"),data.get("abilityId")
        if not self.game.units.get(kind) or ability not in self.game.abilities:
            return False
        custom = self.game.unit_customization(kind)
        if cmd=="assignUnitAbility":
            slot = int(data["slotNumber"])
            if custom["all"].get(ability)!="unlocked" or not 0<=slot<len(custom["slots"]):
                return False
            custom["slots"][slot]={"ab":ability}
            return True
        job = self.game.profile.get("research")
        if cmd=="researchAbility":
            if job or custom["all"].get(ability)!="researchable":
                return False
            info = self.game.abilities[ability]["reqs"][kind]
            if not self.game.spend(info.get("cost",{}), data.get("costReduction")):
                return False
            self.game.profile["research"]={"unitType":kind,"abilityId":ability,"startedAt":stamp,
                                           "completesAt":stamp+1000*info.get("buildTime",0)}
            return True
        if not job or job["abilityId"]!=ability or job["unitType"]!=kind:
            return False
        if job["completesAt"]>stamp and (cmd!="hurryAbilityResearch" or not self.game.spend({"currency":data.get("cost",0)})):
            return False
        custom["all"][ability]="unlocked"
        self.game.unit_customization(kind)
        del self.game.profile["research"]
        return True
