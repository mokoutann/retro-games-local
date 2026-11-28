"""Publish the historical early strikes and exercise the original game commands."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solo_server as server
from boss_assets import historical


class EarlyStrikeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server, "prepare_layout_aliases"))
        self.game = server.LocalGame(self.root)

    def test_rosters_and_native_effects_by_player_level(self):
        progress = self.game.progress
        services = progress.services
        for template, period in historical("early-strikes").items():
            cfg = services.bosses[template]
            number = template.split("_", 1)[0][4:]
            for level in range(1, 71):
                progress.player["experience"]["level"] = level
                rows = services.matches.boss(template, cfg, 0)
                self.assertTrue(rows, (template, level))
                units = set()
                for row in rows:
                    key = row["encounterId"]
                    self.assertTrue(key.startswith("early_bs"+number+"_"))
                    army = progress.encounters[key]
                    self.assertEqual(army["name"], period["name"])
                    self.assertNotIn("envStatEff", army)
                    self.assertNotIn("bgImage", army)
                    units.update(slot["unitId"] for slot in army["units"])
                if number == "1":
                    self.assertFalse(any(u.startswith("air_biplane") for u in units))
                    self.assertEqual("s_arctic_trooper_rebel" in units, level >= 51)
                    self.assertNotIn("s_trooper_veteran", units)
                    self.assertEqual("s_trooper_veteran_rebel" in units, level >= 21)
                if number == "2":
                    self.assertFalse(any(u.startswith("air_spiderwasp") for u in units))
                    self.assertEqual("s_raider_boomboom_55" in units, level >= 46)
                if number == "7":
                    self.assertEqual("veh_laser_turret_trap" in units, level >= 61)
                if number in ("3","7"):
                    self.assertIn("def_natural_rocks_med", units)
                    self.assertIn("def_sandbag", units)
                    self.assertNotIn("sw_guy_assaultrifle_player", units)
                    self.assertEqual("def_cannontower" in units, number == "3" and 26 <= level <= 30)
        self.assertTrue(any(a.get("envStatEff") for k,a in progress.encounters.items()
                            if k.startswith("boss13_event_SW3")))

    def test_started_round_survives_level_change_and_reload(self):
        for key in historical("early-strikes"):
            p = self.game.progress
            p.player["experience"]["level"] = 25
            eid = p.services.publish({"kind":"boss","template":key}, server.now_ms())
            args = {"coopBossEventId":eid}
            preview = self.game.reply("getCoopBossEventEncounter", args)
            fight = self.game.reply("startCoopBossEventEncounter",
                                    dict(args, encounterId=preview["encounterId"], units=[]))
            rules = p.services.bosses[key].get("waveProgressMultipliers", [])
            weights = next((r["multipliers"] for r in rules
                            if r.get("minLevel",1) <= 25 <= r.get("maxLevel",100)), [1])
            expected = sum(int(p.troops[u["unitName"]]["stats"][u["level"]].get("pv",0)
                               * weights[min(u["waveNumber"], len(weights)-1)])
                           for u in preview["encounterUnits"])
            p.player["experience"]["level"] = 61
            self.game.save()
            self.game = server.LocalGame(self.root)
            self.assertEqual(self.game.reply("getCoopBossEventEncounter", args), preview)
            report = dict(battleId=fight["battleId"], done=True,
                          athd=dict(self.game.profile["pve"]["enemyHealth"]))
            result = self.game.reply("advanceBattle", report)
            self.assertEqual(result["bossPoints"], expected)
            self.assertGreater(result["bossPoints"], 0)
            self.assertTrue(result["rewards"])
            self.assertEqual(self.game.reply("advanceBattle", report), result)
            next_round = self.game.reply("getCoopBossEventEncounter", args)
            self.assertNotEqual(next_round["encounterId"], preview["encounterId"])

    def test_exit_history_survives_another_launch(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from play import record_client_exit
        with patch("play.state_directory", return_value=self.root), redirect_stderr(StringIO()):
            record_client_exit("2026-11-28T00:55:00+08:00", -1073741819)
            record_client_exit("2026-11-28T01:00:00+08:00", 0)
        lines = (self.root/"client-exits.log").read_text("utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("exit=0xC0000005", lines[0])
        self.assertIn("exit=0x00000000", lines[1])
