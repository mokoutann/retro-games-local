import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solo_server as server


class CampaignStateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server, "prepare_layout_aliases"))
        self.open_game()

    def open_game(self):
        self.game = server.LocalGame(self.root)
        self.p = self.game.progress
        self.channel = server.GameChannel()

    def frames(self, cmd, req, **data):
        return self.channel.exchange(self.game, dict(cmd=cmd, req=req, ses="quest-state", to="game", data=data))

    def test_occupied_npc_receives_patrol_while_player_is_visiting(self):
        p = self.p
        npc, mid = "raiderFortress", "p01_RFORT_020_FightRaiderPatrol"
        p.campaign.npc_overrides[npc] = True
        target = p.profile["player_id"]+"/"+npc
        self.assertEqual(self.frames("retrievePlayerLandPossiblyCompressed",1,id=target)[0]["data"]["u"]["user"]["id"],target)
        frames = self.frames("startMission",2,missionId=mid)
        event, = [f["data"] for f in frames if f["cmd"] == "npcOccupy" and f["data"]["zone"].get("missionId")==mid]
        self.assertEqual(event["npcId"],npc)
        self.assertEqual(event["zone"]["encounterId"],"mis_p01_RFORT_020_FightRaiderPatrol_enc1")
        self.assertEqual(p.missions["activeMissions"][mid]["objectives"]["prereqs"]["0"]["currentCount"],1)
        self.assertFalse(any(f["cmd"]=="npcOccupy" for f in self.frames("heartbeat",3)))

    def test_raider_children_finish_dialog_survives_disconnect_until_claim(self):
        p = self.p
        mid = "p01_RTANK_020_MeetRaiderKids"
        self.frames("startMission",1,missionId=mid)
        zone, = [z for z in p.zones.values() if z.get("missionId")==mid]
        self.frames("startBattleOnArmy",2,battleId=zone["id"],units=[])
        def notices(frames):
            return [f for f in frames if f["cmd"] in ("missionsComplete","prereqsComplete")]
        self.assertFalse(notices(self.frames("advanceBattle",3,battleId=zone["id"],done=False)))
        self.assertFalse(notices(self.frames("heartbeat",4)))
        self.assertFalse(notices(self.frames("advanceBattle",5,battleId=zone["id"],done=True,athd=dict(p.profile["pve"]["enemyHealth"]))))
        self.assertIn(mid,p.missions["finishedMissions"])
        self.open_game()
        delivered = notices(self.frames("heartbeat",6))
        self.assertEqual([f["cmd"] for f in delivered],["prereqsComplete","missionsComplete"])
        self.assertIn(mid,delivered[-1]["data"]["missions"])
        self.assertFalse(notices(self.frames("heartbeat",7)))
        self.frames("completeMission",8,missionId=mid)
        saved = dict(self.p.player["experience"])
        self.open_game()
        self.frames("completeMission",9,missionId=mid)
        self.assertEqual(self.p.player["experience"], saved)
        self.assertEqual(self.p.missions["completedMissions"].count(mid), 1)

    def test_world_map_keeps_unlocked_locations_between_quests(self):
        steps = (("boarLand","p01_RTANK_050_FindRecon"), ("raptorNest","p01_RAPTR_030_GetRaptor3"),
                 ("BOARS_RecoilRidge","p01_BK2RR_054_GoHome"))
        self.p.missions["completedMissions"].extend(mid for _,mid in steps)
        self.game.save()
        self.open_game()
        view = self.frames("getWorldMap",1,worldMapId="WORLD_MAP")[0]["data"]
        places = {row["uuid"].rsplit("/",1)[-1] for row in view["npcs"]}
        self.assertTrue({npc for npc,_ in steps}.issubset(places))
        self.p.missions["completedMissions"].append("p01_BOOZE_020_BuildDistillery2")
        self.assertFalse(self.p.campaign.visible("BOARS_RecoilRidge"))
        self.assertTrue(self.p.campaign.visible("SAVRR_RecoilRidge"))

    def test_locked_map_does_not_complete_world_map_visit(self):
        mid="p02_CHEM_045_GasBuildup"
        self.frames("startMission",1,missionId=mid)
        self.assertFalse(self.p.campaign.can_open_map("frozenMap"))
        self.frames("getWorldMap",2,worldMapId="frozenMap")
        self.assertIsNone(self.channel.world_map)
        def count():
            tasks = self.p.missions["activeMissions"] | self.p.missions["finishedMissions"]
            return tasks[mid]["objectives"]["prereqs"]["0"]["currentCount"]
        self.assertEqual(count(),0)
        self.frames("getWorldMap",3,worldMapId="WORLD_MAP")
        self.assertEqual(count(),1)

    def test_resource_network_client_only_objective_accepts_step_zero_and_replay(self):
        mid = "p01_BUILD_250_TeachDepotCoverage"
        self.frames("startMission",1,missionId=mid)
        fields = dict(missionId=mid,objectiveId="0",stepId=0)
        self.assertEqual(self.frames("syncStep",2,**fields)[0]["data"]["status"],"success")
        self.assertEqual(self.frames("completeMission",3,missionId=mid)[0]["data"]["status"],"success")
        self.open_game()
        self.assertEqual(self.frames("syncStep",4,**fields)[0]["data"]["status"],"success")
        self.assertEqual(self.p.missions["completedMissions"].count(mid),1)

    def test_recorded_claim_conditions_check_each_original_objective(self):
        from progression import RECORDED_CLAIM_CONDITIONS, VERIFIED_CLAIM_CONDITIONS, fresh_mission
        kinds = RECORDED_CLAIM_CONDITIONS - VERIFIED_CLAIM_CONDITIONS
        seen = set()
        for mid, config in self.p.definitions.items():
            entry = fresh_mission(config)
            counts = entry["objectives"]["prereqs"]
            for key,obj in config.get("objectives",{}).items():
                counts[key]["currentCount"] = int(obj["prereq"].get("count",1))
            for key,obj in config.get("objectives",{}).items():
                kind = obj["prereq"]["_t"].removesuffix("PrereqConfig")
                if kind in kinds:
                    with self.subTest(mission=mid, objective=key):
                        seen.add(kind)
                        counts[key]["currentCount"] -= 1
                        self.assertTrue(self.p.missing_verified_objective(mid,entry))
                        self.assertFalse(self.p.missing_verified_objective(mid,entry,explicit=True))
                        counts[key]["currentCount"] += 1
                        self.assertFalse(self.p.missing_verified_objective(mid,entry))
        self.assertEqual(seen,kinds)

    def test_construction_shortfall_receipt_survives_reconnect(self):
        kind = "comp_mil_hospital"
        self.p.missions["completedMissions"].append("p01_BUILD_520_PVPFlag")
        cost = self.p.compositions[kind]["componentConfigs"]["StructureMenu"]["cost"]
        wealth = self.p.player["resources"]["wealth"]
        wealth["money"] = 0
        for material in cost.get("resources",{}):
            wealth["resources"][material] = 0
        self.p.profile["nanopods"] = 20000
        proposal = {"money":cost["money"],"resources":dict(cost.get("resources",{}))}
        fields = dict(id=88110,type=kind,createdAt=1,costReduction={"costReduction":proposal})
        self.assertEqual(self.frames("createBuildingWithMods",20,**fields)[0]["data"]["status"],"success")
        left = self.p.profile["nanopods"]
        self.assertLess(left,20000)
        self.open_game()
        self.assertEqual(self.frames("createBuildingWithMods",20,**fields)[0]["data"]["status"],"success")
        self.assertEqual(self.p.profile["nanopods"],left)
        self.assertEqual(self.p.entities["88110"]["type"],kind)

    def test_one_shop_reward_finishes_both_campaigns_across_reconnect(self):
        level = "P03_LEVELCAP_010_level65"
        plasma = "p03_LAB_030_CreatePlasma"
        self.p.player["experience"].update(level=64, exp=self.p.levels["64"]["nextLevelXp"]-1)
        self.p.player["resources"]["wealth"]["resources"]["plasma"] = 0
        self.p.missions["completedMissions"].append("p03_LAB_020_PlasmaRefinery")
        self.p.services.publish({"kind":"tag", "template":"promo_LEVELCAP"}, server.now_ms())
        for i, mid in enumerate((level, plasma), 1):
            self.assertEqual(self.frames("startMission", i, missionId=mid)[0]["data"]["status"], "success")
        sku = self.p.services.publish(dict(kind="gift", name="活动奖励", xp=1, resources={"plasma":1}), server.now_ms())
        delivery = self.frames("beginSteamPurchase",3,productId=sku)
        self.assertTrue(delivery[0]["data"]["success"])
        notices = [f for f in delivery if f["cmd"]=="missionsComplete"]
        self.assertEqual(len(notices),1)
        self.assertTrue({level,plasma} <= notices[0]["data"]["missions"].keys())
        self.assertFalse(any(f["cmd"]=="missionsComplete" for f in self.frames("heartbeat",31)))
        self.assertEqual(self.p.player["experience"]["level"], 65)
        self.assertEqual(self.p.player["resources"]["wealth"]["resources"]["plasma"], 1)
        self.assertTrue({level,plasma} <= self.p.missions["finishedMissions"].keys())
        self.open_game()
        ready = next(frame for frame in self.frames("heartbeat",4) if frame["cmd"]=="missionsComplete")
        self.assertTrue({level,plasma} <= ready["data"]["missions"].keys())
        self.assertTrue(self.frames("beginSteamPurchase",3,productId=sku)[0]["data"]["success"])
        self.assertEqual(self.p.player["resources"]["wealth"]["resources"]["plasma"], 1)
        for i, mid in enumerate((level,plasma), 5):
            self.assertEqual(self.frames("completeMission",i,missionId=mid)[0]["data"]["status"], "success")
        expected = dict(self.p.player["experience"])
        self.open_game()
        for i, mid in enumerate((level,plasma), 5):
            self.frames("completeMission",i,missionId=mid)
            self.assertEqual(self.p.missions["completedMissions"].count(mid), 1)
        self.assertEqual(self.p.player["experience"], expected)

    def test_old_save_repairs_only_satisfied_saved_conditions(self):
        mid = "p03_LAB_030_CreatePlasma"
        other = "p01_BUILD_020_BuildSupplyDepot"
        for i, key in enumerate((mid,other),1):
            self.assertEqual(self.frames("startMission",i,missionId=key)[0]["data"]["status"], "success")
        # 5.1.34 saved the new inventory but left the active mission at zero.
        saved = json.loads(self.game.path.read_bytes())
        stock = saved["world"]["player"]["resources"]["wealth"]["resources"]
        stock["plasma"] = 1
        self.game.path.write_text(json.dumps(saved), "utf-8")
        self.open_game()
        self.assertIn(mid, self.p.missions["finishedMissions"])
        counts = self.p.missions["activeMissions"][other]["objectives"]["prereqs"]
        self.assertEqual(counts["0"]["currentCount"],0)
        self.game.save()
        self.open_game()
        self.assertIn(mid, self.p.missions["finishedMissions"])
        self.assertIn(other, self.p.missions["activeMissions"])
