"""Exercise original level-70 experience fields through rewards and saved commands."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solo_server as server


class PrestigeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server, "prepare_layout_aliases"))
        self.open()
        self.resources["resourceCapacity"]["star"] = 60

    def open(self):
        self.game = server.LocalGame(self.root)
        self.progress = self.game.progress
        self.xp = self.progress.player["experience"]
        self.resources = self.progress.player["resources"]
        self.stock = self.resources["wealth"]["resources"]

    def test_level_69_to_prestige_then_ordinary_repeat_rewards(self):
        self.xp.update(level=69, exp=338799)
        pods = self.game.profile["nanopods"]
        self.progress.grant({"XP":1})
        self.assertEqual((self.xp["level"], self.xp["exp"]), (70, 0))
        self.assertEqual(self.game.profile["nanopods"], pods+10)
        self.progress.grant({"XP":347399})
        self.assertFalse(self.xp["hasEarnedPrestigeForThisLevelCap"])
        self.assertEqual(self.stock["star"], 0)
        self.progress.grant({"XP":1})
        self.assertTrue(self.xp["hasEarnedPrestigeForThisLevelCap"])
        self.assertEqual((self.stock["star"], self.xp["ppBucket"]), (15, 0))
        self.progress.grant({"XP":199999})
        self.assertEqual((self.stock["star"], self.xp["ppBucket"]), (15, 199999))
        self.progress.grant({"XP":400004})
        self.game.save()
        self.open()
        self.assertEqual((self.stock["star"], self.xp["ppBucket"], self.xp["exp"]), (60, 3, 347400))

    def test_crossing_into_max_level_with_one_large_award(self):
        self.xp.update(level=69, exp=338799)
        self.progress.grant({"XP":547403})
        self.assertEqual((self.xp["level"],self.stock["star"],self.xp["ppBucket"]), (70,45,4))
        self.game.save()
        self.open()
        self.assertEqual((self.stock["star"],self.xp["ppBucket"]), (45,4))
        self.progress.grant({"XP":1})
        self.assertEqual((self.stock["star"],self.xp["ppBucket"]), (45,5))

    def test_native_boar_battle_first_bar_then_reopen_and_regular_xp(self):
        self.xp.update(level=70, exp=347399)
        self.progress.grant({"XP":100})
        self.assertEqual((self.stock["star"],self.xp["ppBucket"]), (15,198))
        self.game.save()
        self.open()
        self.progress.grant({"XP":100})
        self.assertEqual((self.stock["star"],self.xp["ppBucket"]), (15,298))

    def test_full_stars_keep_one_cycle_and_spending_reopens_earning(self):
        self.xp.update(level=70,exp=347400,ppBucket=0,hasEarnedPrestigeForThisLevelCap=True)
        self.stock["star"] = 190
        self.progress.grant({"XP":900000})
        self.assertEqual((self.stock["star"],self.xp["ppBucket"]), (205,200000))
        self.game.save()
        self.open()
        self.assertTrue(self.progress.spend({"resources":{"star":25}}))
        self.progress.grant({"XP":0,"amount":{"money":8}})
        self.assertEqual((self.stock["star"],self.xp["ppBucket"]), (195,0))
        self.stock["star"] = 59
        self.resources["resourceCapacity"]["star"] = 6
        self.progress.grant({"XP":999999})
        self.assertEqual((self.stock["star"],self.xp["ppBucket"]), (60,199999))

    def test_legacy_xp_repaired_once_and_simulation_preserves_reward_stock(self):
        self.xp.update(level=70, exp=747417, ppBucket=0)
        self.game.save()
        for _ in range(2):
            self.open()
            self.assertEqual((self.stock["star"],self.xp["ppBucket"],self.xp["exp"]), (45,17,347400))
        self.resources["resourceCapacity"]["wood"] = 100
        self.stock.update(wood=2, gear=5)
        stamp = self.resources["resourcesUpdatedAt"] + 1
        for data in ({"resourcesDelta":{"star":15,"gear":1,"wood":3}},
                     {"resources":{"star":0,"gear":0,"wood":8}}):
            self.assertTrue(self.progress.mutate("updateSimulation", dict(data,resourcesUpdatedAt=stamp)))
            stamp += 1
        self.assertEqual((self.stock["star"],self.stock["gear"],self.stock["wood"]), (45,5,8))

    def test_sea_monster_quest_pays_crossing_bonus_once_across_reconnect(self):
        mission = "n02_KRAK_020_found"
        self.xp.update(level=70,exp=347399)
        self.progress.missions["finishedMissions"][mission] = {}
        self.game.save()
        request = {"cmd":"completeMission","data":{"missionId":mission},"to":"game",
                   "ses":"prestige-reconnect","req":1}
        for _ in range(2):
            self.open()
            reply = server.GameChannel().exchange(self.game, request)[0]["data"]
            self.assertEqual(reply["status"],"success")
            self.assertEqual((self.stock["star"],self.xp["ppBucket"],self.xp["exp"]), (15,7998,347400))
