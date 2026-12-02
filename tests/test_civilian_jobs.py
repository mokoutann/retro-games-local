"""Civilian production across the Windows request, tutorial layouts and reconnect."""
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solo_server as server


class CivilianJobTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server, "prepare_layout_aliases"))
        self.serial = 0
        self.reopen()

    def reopen(self):
        self.game = server.LocalGame(self.root)
        self.channel = server.GameChannel()

    def send(self, cmd, **data):
        self.serial += 1
        request = dict(cmd=cmd, req=self.serial, ses="civilian-test", to="game", data=data)
        return self.channel.exchange(self.game, request)[0]["data"]

    def test_stock_tutorial_crops_advance_once(self):
        build = "p01_INTRO_040_BuildShelter"
        plant = "p01_INTRO_050_PlantArtichoke"
        collect = "p01_INTRO_060_CollectCrop"
        self.game.progress.missions["completedMissions"].append("p01_INTRO_020_OpeningBattle")
        self.assertEqual(self.send("startMission", missionId=build)["status"], "success")
        self.assertEqual(self.game.profile["layout"], "npc_3")
        self.assertEqual(self.send("startMission", missionId=plant)["status"], "success")
        p = self.game.progress
        job_name = "job_farm_10"
        farms = {k:e["c"]["Job"] for k,e in p.entities.items() if e["type"] == "comp_civJob_farm"}
        free = next(k for k,v in farms.items() if not v.get("currentJob"))
        ready = [k for k,v in farms.items() if v.get("currentJob", {}).get("jobId") == job_name]
        self.assertEqual(len(ready), 3)
        self.assertFalse(self.send("startJob", id=free, jobId=job_name, createdAt=1)["success"])
        self.assertEqual(self.send("startJob", id=free, jobId="job_farm_tutorial_01", createdAt=1)["status"], "success")
        self.assertEqual(self.send("startMission", missionId=collect)["status"], "success")
        for k in ready:
            self.reopen()
            land = self.send("retrieveMyLandPossiblyCompressed")["u"]
            self.assertEqual(land["player"]["entities"][k]["c"]["Job"]["currentJob"]["rewards"],
                             self.game.progress.jobs[job_name]["rewards"])
            self.assertEqual(self.send("collectJob", id=k)["status"], "success")
            money = self.game.progress.player["resources"]["wealth"]["money"]
            self.assertFalse(self.send("collectJob", id=k)["success"])
            self.assertEqual(self.game.progress.player["resources"]["wealth"]["money"], money)
        self.reopen()
        missions = self.game.progress.missions
        self.assertTrue(collect in missions["finishedMissions"] or collect in missions["completedMissions"])

    def test_job_gates_and_resolved_rewards_survive_reconnect(self):
        p = self.game.progress
        stamp = server.now_ms() - 4 * 3_600_000
        p.wallet({"money":20000})
        p.player["experience"]["level"] = 1
        entities = p.entities
        entities["81001"] = {"type":"comp_civJob_farm","c":{"Job":{}}}
        ice = next(k for k,v in p.compositions.items() if
                   "job_ice_30" in v["componentConfigs"].get("JobList", {}).get("jobs", []))
        entities["81002"] = {"type":ice,"c":{"Job":{},"BuildingUpgrade":{"level":4}}}
        for key,job in [("81001","job_ice_30"),("81002","job_ice_30"),("81001","job_farm_tutorial_01")]:
            self.assertFalse(self.send("startJob", id=key, jobId=job, createdAt=stamp)["success"])
        demand = p.world["jobDemands"]
        other = "Tools"
        p.player["experience"]["level"] = 70
        demand.update(lastUpdatedAt=stamp-1_800_000, supply={other:10000})
        bonus = deepcopy(demand["bonusJobs"])
        resolved = {"amount":{"money":333},"XP":0}
        params = dict(id="81001", jobId="job_farm_10", createdAt=stamp, familySupply=87,
                      rewards={"totalRewards":resolved, "multipliers":{"upgrade":12}})
        self.assertEqual(self.send("startJob", **params)["status"], "success")
        self.assertEqual(demand["supply"]["Food"], 87)
        self.assertEqual(demand["supply"][other], max(0, 10000-p.production_limits["70"][other]["decreaseSupplyPerHour"]/2))
        after = deepcopy(demand)
        self.assertFalse(self.send("startJob", **{**params,"familySupply":200})["success"])
        self.assertEqual(demand, after)
        entities["81002"]["c"]["BuildingUpgrade"]["level"] = 5
        self.assertEqual(self.send("startJob", id="81002", jobId="job_ice_30", createdAt=stamp)["status"], "success")
        # Older local versions persisted the request envelope instead of JobData's Rewards.
        entities["81001"]["c"]["Job"]["currentJob"]["rewards"] = params["rewards"]
        self.game.save()
        self.reopen()
        world = self.send("retrieveMyLandPossiblyCompressed")["u"]
        self.assertEqual(world["jobDemands"], after)
        self.assertEqual(world["jobDemands"]["bonusJobs"], bonus)
        order = world["player"]["entities"]["81001"]["c"]["Job"]["currentJob"]
        self.assertEqual(order["rewards"], resolved)
        before = world["player"]["resources"]["wealth"]["money"]
        self.assertEqual(self.send("collectJob", id="81001")["status"], "success")
        self.reopen()
        self.assertEqual(self.game.progress.player["resources"]["wealth"]["money"], before+333)
        self.assertFalse(self.send("collectJob", id="81001")["success"])

    def test_legacy_farm_cannot_replace_the_modern_base(self):
        self.game.swap_mission_land(server.LAND_SETUP)
        self.game.progress.wallet({"money":524})
        before = deepcopy(self.game.progress.player)
        self.assertFalse(self.send("startMission", missionId="p01_INTRO_040_BuildShelter")["success"])
        self.assertEqual(self.game.profile["layout"], "LandLayout_3")
        self.assertEqual(self.game.progress.player["entities"], before["entities"])
        self.assertEqual(self.game.progress.player["resources"], before["resources"])

    def test_old_request_cannot_buy_or_collect_the_next_order(self):
        p = self.game.progress
        p.wallet({"money":1000})
        p.entities["81111"] = {"type":"comp_civJob_farm","c":{"Job":{}}}
        fields = dict(id=81111, jobId="job_farm_10", createdAt=1)
        self.assertEqual(self.send("startJob", **fields)["status"], "success")
        self.assertEqual(self.send("collectJob", id=81111)["status"], "success")
        self.reopen()
        self.serial = 0
        wealth = self.game.progress.player["resources"]["wealth"]
        money = wealth["money"]
        self.assertEqual(self.send("startJob", **fields)["status"], "success")
        self.assertEqual(wealth["money"],money)
        state = self.game.progress.entities["81111"]["c"]["Job"]
        self.assertNotIn("currentJob",state)
        self.serial = 2
        self.assertEqual(self.send("startJob", **{**fields,"createdAt":100})["status"], "success")
        self.serial = 1
        self.assertEqual(self.send("collectJob", id=81111)["status"], "success")
        self.assertEqual(state["currentJob"]["startedAt"],100)
        self.serial = 3
        self.assertEqual(self.send("collectJob", id=81111)["status"], "success")
        self.assertNotIn("currentJob",state)

    def test_collect_job_pays_only_the_unquoted_xp_boost(self):
        for i,(already_quoted,activate_later) in enumerate(((False,False),(True,False),(False,True))):
            with self.subTest(quoted=already_quoted,later=activate_later):
                p = self.game.progress
                key = str(83000+i)
                p.entities[key] = {"type":"comp_civJob_farm","c":{"Job":{}}}
                p.wallet({"money":1000})
                p.services.boosts.clear()
                boost = {"id":"test","exclusionId":"xp","multipliers":{"xp":200},"expiresAt":server.now_ms()+86400000}
                if not activate_later:
                    p.services.boosts["xp"] = boost
                quote = 200 if already_quoted else 100
                rewards = {"totalRewards":{"XP":quote//10}, "multipliers":{"promos":{"xp":quote}}}
                start = self.send("startJob",id=key,jobId="job_farm_10",createdAt=1,rewards=rewards)
                self.assertEqual(start["status"],"success")
                if activate_later:
                    p.services.boosts["xp"] = boost
                self.game.save()
                self.reopen()
                base = self.game.progress.player["experience"]["exp"]
                self.serial += 1
                request = dict(cmd="collectJob",req=self.serial,ses="civilian-test",to="game",data={"id":key})
                frames = self.channel.exchange(self.game,request)
                self.assertEqual(self.game.progress.player["experience"]["exp"],base+20)
                self.assertEqual([f["data"]["bundle"]["XP"] for f in frames if f["cmd"]=="bundleAwarded"],
                                 [] if already_quoted else [10])
                self.reopen()
                self.assertFalse(any(f["cmd"]=="bundleAwarded" for f in self.channel.exchange(self.game,request)))
                self.assertEqual(self.game.progress.player["experience"]["exp"],base+20)

    def test_authored_turn_in_with_decimal_text_matches_inventory(self):
        mid = "p02_WOLFHUNT_070_ResourceTurnIn"
        p = self.game.progress
        wealth = p.player["resources"]["wealth"]["resources"]
        wealth.update(steel=5999, concrete=8000)
        self.assertEqual(self.send("startMission",missionId=mid)["status"], "success")
        self.assertFalse(self.send("turnInCost",missionId=mid,prereqId="0")["success"])
        self.assertFalse(self.send("completeMission",missionId=mid)["success"])
        self.assertEqual(wealth["steel"],5999)
        wealth["steel"] += 1
        self.assertEqual(self.send("turnInCost",missionId=mid,prereqId="0")["status"], "success")
        self.reopen()
        self.assertFalse(self.send("turnInCost",missionId=mid,prereqId="0")["success"])
        self.assertFalse(self.send("completeMission",missionId=mid)["success"])
        self.assertEqual(self.send("turnInCost",missionId=mid,prereqId="1")["status"], "success")
        self.reopen()
        wealth = self.game.progress.player["resources"]["wealth"]["resources"]
        self.assertEqual((wealth["steel"],wealth["concrete"]),(0,0))
        self.assertEqual(self.send("completeMission",missionId=mid)["status"],"success")
