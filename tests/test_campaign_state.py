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
        self.assertTrue(self.frames("beginSteamPurchase",3,productId=sku)[0]["data"]["success"])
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
