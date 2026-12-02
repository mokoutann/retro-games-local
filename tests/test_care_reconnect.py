import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import solo_server as server


class CareReconnectTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server, "prepare_layout_aliases"))
        self.reopen()
        self.key = "83001"
        self.progress.entities[self.key] = {"type":"comp_mil_hospital","c":{"Construction":{"isCollected":True}}}
        self.progress.care.injured["s_trooper"] = 5

    def reopen(self):
        self.game = server.LocalGame(self.root)
        self.progress = self.game.progress
        self.channel = server.GameChannel()

    def send(self, cmd, req, **data):
        msg = dict(cmd=cmd,req=req,ses="care-qa",to="game",data=data)
        return self.channel.exchange(self.game,msg)[0]["data"]

    def start(self, req, stamp):
        result = self.send("startHealing",req,entity=int(self.key),currentTime=stamp,unitName="s_trooper",
                           cost={"totalCost":{"time":1000}})
        self.assertEqual(result["status"],"success")

    def test_downed_owned_units_reach_their_facilities_once(self):
        # Seed 1085 previously lost all four casualties permanently on settlement.
        kinds = ["s_trooper_gatlingGrenadier", "s_sandbags", "rb_ship_jetski_player", "s_gunner"]
        army = [{"unitType": kind, "unitId": i + 1, "tileId": i} for i, kind in enumerate(kinds)]
        army.append({"unitType": kinds[0], "unitId": 5, "tileId": 4, "spawned": True})
        army.append({"unitType": "def_blockhouse", "unitId": 6, "tileId": 5})
        for index, outcome in enumerate(("win", "lose", "retreat")):
            with self.subTest(outcome=outcome):
                p = self.progress
                for kind in kinds:
                    p.units[kind] = 2
                p.units["def_blockhouse"] = 1
                before = dict(p.care.injured)
                zid = "care-" + outcome
                encounter = next(name for name, row in p.encounters.items() if row["units"])
                self.assertTrue(p.campaign.spawn(p.campaign.HOME, encounter, zid, effect={"x":0,"y":0}))
                req = 400 + 10 * index
                self.assertEqual(self.send("startBattleOnArmy", req, battleId=zid, units=army)["battleId"], zid)
                battle = p.profile["pve"]
                battle["seed"] = 1085
                enemy_damage = dict(battle["enemyHealth"]) if outcome == "win" else {}
                self.send("advanceBattle", req + 1, battleId=zid, dthd=dict(battle["ownHealth"]),
                          athd=enemy_damage, done=False)
                self.reopen()
                finish = "cancelBattle" if outcome == "retreat" else "advanceBattle"
                first = self.send(finish, req + 2, battleId=zid, done=True)
                self.reopen()
                self.assertEqual(self.send(finish, req + 2, battleId=zid, done=True), first)
                self.assertEqual(first["killed"][self.game.profile["player_id"]], dict.fromkeys(kinds, 1))
                patients = self.send("getHealView", req + 3)["injuredUnits"]
                roster = self.send("getArmyView", req + 4)["units"]
                for kind in kinds:
                    self.assertEqual(patients.get(kind, 0), before.get(kind, 0) + 1, kind)
                    self.assertEqual(roster[kind]["available"], 1, kind)
                self.assertNotIn("def_blockhouse", patients)
                self.assertEqual(roster["def_blockhouse"]["available"], 1)

        # Repairable defenses and ships enter their own facilities just like infantry.
        facilities = (("s_trooper_gatlingGrenadier", "comp_mil_hospital"),
                      ("s_sandbags", "comp_mil_vehRepairBay"), ("rb_ship_jetski_player", "comp_mil_shipRepairBay"))
        stamp = server.now_ms() - 10000
        for i, (kind, facility) in enumerate(facilities):
            key = 84000 + i
            self.progress.entities[str(key)] = {"type":facility, "c":{}}
            started = self.send("startHealing", 500 + i, entity=key, unitName=kind, currentTime=stamp,
                                cost={"totalCost":{"time":1}})
            self.assertEqual(started["status"], "success")
        self.reopen()
        for i, (kind, _) in enumerate(facilities):
            self.assertEqual(self.send("collectHealedUnits", 510 + i, entity=84000 + i,
                                       currentTime=server.now_ms())["status"], "success")
        self.reopen()
        roster = self.send("getArmyView", 520)["units"]
        for kind, _ in facilities:
            self.assertEqual(roster[kind]["available"], 2)

    def test_construction_workers_and_mixed_hospitals_survive_reconnect(self):
        p = self.progress
        now = server.now_ms()
        p.wallet({"currency":10000, "money":1000000, "resources":{"steel":100000, "stone":100000, "iron":100000}})
        p.care.injured["s_trooper_gatlingGrenadier"] = 1
        finished = p.entities[self.key]
        finished["c"]["RequireWorkers"] = {"_t":"RequireWorkers", "currentWorkers":2}
        key = "83003"
        self.assertTrue(p.create({"id":key,"type":"comp_mil_hospital_premium","createdAt":now}))
        pop = p.player["population"]["allocatedPopulation"]
        def workers():
            entities = self.send("retrieveMyLandPossiblyCompressed",10)["u"]["player"]["entities"]
            return tuple(entities[k]["c"]["RequireWorkers"]["currentWorkers"] for k in (self.key,key))
        self.assertEqual(workers(), (2,0))
        # A pre-5.1.37 building was staffed during construction. Loading that
        # save should restore its construction UI without hiding the other hospital's patients.
        p.entities[key]["c"]["RequireWorkers"]["currentWorkers"] = 1
        self.game.save()
        self.reopen()
        self.assertEqual(workers(), (2,0))
        kind = "s_trooper_gatlingGrenadier"
        self.assertEqual(self.send("getHealView",11)["injuredUnits"][kind],1)
        quote = {"totalCost":{"time":12960000,"money":1300,"resources":{"iron":130}}}
        self.assertFalse(self.send("startHealing",12,entity=int(key),unitName=kind,cost=quote)["success"])
        self.assertFalse(self.send("hurryHealing",13,entity=int(key),currency=4)["success"])
        self.assertFalse(self.send("collectHealedUnits",14,entity=int(key),currentTime=now)["success"])
        self.assertEqual(self.progress.player["population"]["allocatedPopulation"],pop)
        self.assertEqual(self.progress.care.injured[kind],1)
        self.assertFalse(self.progress.care.hospitals)
        self.assertEqual(self.send("hurryConstruction",15,id=int(key),currency=1)["status"],"success")
        self.assertEqual(workers(),(2,0))
        for req in (16,17):
            self.assertEqual(self.send("collectConstructionWithMods",req,id=int(key))["status"],"success")
            self.assertEqual(workers(), (2,1))
            self.assertEqual(self.progress.player["population"]["allocatedPopulation"],pop+1)
        self.reopen()
        self.assertEqual(workers(), (2,1))

    def test_stock_hurry_then_collect_with_client_clock_behind_server(self):
        kind = "s_trooper_gatlingGrenadier"
        self.progress.care.injured[kind] = 1
        self.progress.units[kind] = 0
        self.progress.wallet({"currency":4,"money":1300,"resources":{"iron":130}})
        before = self.game.profile["nanopods"]
        stamp = server.now_ms()-3000
        def send(cmd,req,**fields):
            return self.send(cmd,req,entity=int(self.key),**fields)
        self.assertEqual(send("startHealing",30,unitName=kind,currentTime=stamp,
                         cost={"totalCost":{"time":12960000,"money":1300,"resources":{"iron":130}}})["status"],"success")
        self.assertNotIn(kind, self.send("getHealView", 35)["injuredUnits"])
        with patch("progression.now_ms",return_value=stamp+3335):
            self.assertEqual(send("hurryHealing",31,currency=4)["status"],"success")
        self.reopen()
        self.assertEqual(self.send("getHealView",32)["healingViews"][0]["toCollect"],[kind])
        for attempt in range(2):
            self.assertEqual(send("collectHealedUnits",33,currentTime=stamp+2444)["status"],"success")
            self.assertEqual(self.send("getArmyView",34)["units"][kind],{"available":1,"total":1})
            self.assertNotIn(kind,self.send("getHealView",35)["injuredUnits"])
            self.assertEqual(self.game.profile["nanopods"],before-4)
            self.reopen()

    def test_legacy_healed_unit_is_absent_from_hospital_even_after_repeat_clicks(self):
        kind = "s_trooper_gatlingGrenadier"
        self.progress.care.injured[kind] = 0
        self.progress.units[kind] = 1
        self.game.save()
        self.reopen()
        for req in (100, 110):
            self.assertEqual(self.send("getHealView",req)["injuredUnits"],{"s_trooper":5})
            self.assertNotIn(kind, self.game.profile["injured"])
            before = deepcopy(self.progress.player["resources"]), self.game.profile["nanopods"]
            params = dict(entity=int(self.key), unitName=kind,
                          cost={"totalCost":{"money":800,"resources":{"iron":80},"time":12960000}},
                          costReduction={"costReduction":{"iron":40}})
            self.assertFalse(self.send("startHealing",req+1,**params)["success"])
            self.assertFalse(self.send("hurryHealing",req+2,entity=int(self.key),currency=4)["success"])
            self.send("collectHealedUnits",req+3,entity=int(self.key),currentTime=server.now_ms())
            self.assertEqual(self.send("getArmyView",req+4)["units"][kind],{"available":1,"total":1})
            self.assertEqual((self.progress.player["resources"],self.game.profile["nanopods"]),before)
            self.reopen()

    def test_last_transformation_patient_disappears_from_both_ward_lists(self):
        self.progress.care.injured["s_trooper"] = 1
        key = "83002"
        self.progress.entities[key] = {"type":"comp_mil_hospital_zombies","c":{}}
        self.progress.wallet({"resources":{"currency_black":12}})
        self.assertEqual(self.send("getTransformationView",200,entity=int(key))["applicableInjuries"],{"s_trooper":1})
        self.assertEqual(self.send("startTransformation",201,entity=int(key),unitName="s_trooper")["status"],"success")
        for _ in range(2):
            self.assertEqual(self.send("getHealView",202)["injuredUnits"],{})
            self.assertEqual(self.send("getTransformationView",203,entity=int(key))["applicableInjuries"],{})
            self.reopen()

    def test_delayed_heal_collection_leaves_next_patient_until_clicked(self):
        then = server.now_ms()-10000
        self.start(1,then)
        self.start(2,then+50)
        self.reopen()
        def ready(req):
            view, = self.send("getHealView",req)["healingViews"]
            self.assertNotIn("readyAt",view)
            return view["toCollect"]
        self.assertEqual(ready(3), ["s_trooper"]*2)
        before = self.progress.units.get("s_trooper",0)
        self.assertEqual(self.send("collectHealedUnits",4,entity=int(self.key),currentTime=then+1000)["status"],"success")
        self.assertEqual(self.progress.units["s_trooper"],before+1)
        self.reopen()
        self.assertEqual(self.send("collectHealedUnits",4,entity=int(self.key),currentTime=then+1000)["status"],"success")
        self.assertEqual(ready(5), ["s_trooper"])
        self.assertEqual(self.send("collectHealedUnits",6,entity=int(self.key),currentTime=then+2000)["status"],"success")
        self.reopen()
        self.assertEqual(self.progress.units["s_trooper"],before+2)
        self.assertEqual(ready(7), [])

    def test_legacy_ready_and_mixed_facility_rows_preserve_each_patient_once(self):
        p = self.progress
        other = next(k for k,v in p.troops.items() if "VRB" in v.get("tags",()))
        stamp = server.now_ms()
        p.care.hospitals[self.key] = {"entityId":int(self.key),"toCollect":["s_trooper",other],
            "activeHeal":{"healing":other,"startedAt":stamp,"collectAt":stamp+86400000},
            "queuedHeals":[{"queued":other,"healTimeMs":40000},{"queued":"s_trooper","healTimeMs":20000}]}
        before = (p.units.get(other,0),p.care.injured.get(other,0))
        self.game.save()
        for _ in range(2):
            self.reopen()
            p = self.progress
            view, = self.send("getHealView",1)["healingViews"]
            self.assertEqual((p.units[other],p.care.injured[other]), (before[0]+1,before[1]+2))
            self.assertEqual(view["toCollect"],["s_trooper"])
            self.assertEqual(view["activeHeal"]["healing"],"s_trooper")
            self.assertEqual(view["queuedHeals"],[])
        self.assertEqual(self.send("collectHealedUnits",2,entity=int(self.key),currentTime=stamp)["status"],"success")
        self.assertEqual(p.care.hospitals[self.key]["toCollect"],[])

    def test_conversion_returns_same_unit_on_retry_and_preserves_the_next_patient(self):
        p = self.progress
        self.key = "83002"
        p.entities[self.key] = {"type":"comp_mil_hospital_zombies","c":{}}
        p.wallet({"resources":{"currency_black":12}})
        when = server.now_ms()
        def send(cmd, req, time, **data):
            with patch.object(server,"now_ms",return_value=time):
                return self.send(cmd,req,entity=int(self.key),**data)
        start = {"unitName":"s_trooper"}
        self.assertEqual(send("startTransformation",1,when,**start)["status"],"success")
        first = p.care.transformations[self.key]["to"]
        self.assertIn("error",send("collectTransformation",2,when+7999))
        self.assertEqual(send("collectTransformation",3,when+8000),{"resultingType":first})
        self.reopen()
        p = self.progress
        self.assertEqual(send("startTransformation",4,when+9000,**start)["status"],"success")
        saved = deepcopy(p.care.transformations[self.key])
        before = deepcopy(p.units)
        self.assertEqual(send("startTransformation",1,when+19000,**start)["status"],"success")
        self.assertEqual(send("collectTransformation",3,when+19000),{"resultingType":first})
        self.assertEqual(p.care.transformations[self.key],saved)
        self.assertEqual(p.units,before)
        self.assertEqual(send("collectTransformation",5,when+19000),{"resultingType":saved["to"]})
        self.assertEqual(p.player["resources"]["wealth"]["resources"]["currency_black"],2)
        self.assertEqual(p.care.injured["s_trooper"],3)

    def test_replaced_infection_facility_restores_ready_and_unfinished_patients(self):
        p = self.progress
        stamp = server.now_ms()
        kind = "s_trooper"
        outcome = p.care.tables[p.troops[kind]["transformationTable"]["ZombieCandidate"]][0]["unitType"]
        for key,due in (("83001",stamp-1),("83002",stamp+86400000)):
            p.care.transformations[key] = {"from":kind,"to":outcome,"startedAt":stamp-1000,"collectAt":due}
        before = (p.units.get(outcome,0),p.care.injured.get(kind,0))
        self.game.save()
        for _ in range(2):
            self.reopen()
            p = self.progress
            self.assertFalse(p.care.transformations)
            self.assertFalse(p.care.facility_busy("83001"))
            self.assertEqual((p.units[outcome],p.care.injured[kind]),(before[0]+1,before[1]+1))

    def test_original_unquoted_heal_cost_uses_level_and_rounds_each_resource(self):
        p = self.progress
        # Stock level-one hospital quotes 180 gold and 3 iron for the Trooper.
        p.wallet({"money":10000,"resources":{"iron":100}})
        stock = p.player["resources"]["wealth"]
        for rank,gold,iron in ((0,180,3),(1,150,3),(9,60,1)):
            p.entities[self.key]["c"]["BuildingUpgrade"] = {"level":rank}
            then = server.now_ms()-1_000_000
            before = (stock["money"],stock["resources"]["iron"])
            self.assertEqual(self.send("startHealing",100+rank,entity=int(self.key),currentTime=then,unitName="s_trooper")["status"],"success")
            self.assertEqual((before[0]-stock["money"], before[1]-stock["resources"]["iron"]),(gold,iron))
            self.assertEqual(self.send("collectHealedUnits",200+rank,entity=int(self.key),currentTime=server.now_ms())["status"],"success")
