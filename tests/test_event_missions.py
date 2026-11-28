"""Timed missions through the same save and request entry points as the game."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solo_server as server


class EventMissionTests(unittest.TestCase):
    mech = "p00_MECHGUN_010_attack"
    mech_tag = "promo_artillery_mech_unit"

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server, "prepare_layout_aliases"))
        self.game = server.LocalGame(self.root)
        self.game.swap_mission_land(server.LAND_SETUP)
        self.game.progress.player["experience"]["level"] = 25

    def publish(self, tag):
        p = self.game.progress
        return p.services.publish({"kind":"tag", "template":tag, "minutes":60}, server.now_ms())

    def close(self, eid):
        self.game.progress.services.action({"action":"close","id":eid}, server.now_ms())
        self.game.save()

    def command(self, cmd, mid):
        return self.game.reply(cmd, {"missionId":mid})["status"]

    def target(self, mid):
        return next(z for z in self.game.progress.zones.values() if z.get("missionId") == mid)

    def test_original_catalog_requires_active_publication(self):
        p = self.game.progress
        seasonal = {mid for mid, row in p.definitions.items() if row.get("persistenceRules")}
        start_only = {mid for mid, row in p.definitions.items() if any(
            r["prereq"]["_t"] == "ActiveTagPrereqConfig" for r in row.get("startRules", {}).values())}
        self.assertEqual((len(seasonal), len(start_only), seasonal & start_only), (121, 12, set()))
        for mid in seasonal | start_only:
            for command in ("scheduleMission", "startMission"):
                self.assertEqual(self.command(command, mid), "error", (mid, command))
        tags = {tag for mid in seasonal | start_only for name in ("persistenceRules", "startRules")
                for row in p.definitions[mid].get(name, {}).values() if row["prereq"]["_t"] == "ActiveTagPrereqConfig"
                for tag in row["prereq"]["tags"]}
        for tag in tags:
            self.publish(tag)
        accepted = set()
        for mid in seasonal | start_only:
            levels = [row["prereq"] for row in p.definitions[mid].get("startRules", {}).values()
                      if row["prereq"]["_t"] == "LevelPrereqConfig"]
            eligible = [n for n in range(1, 71) if all((n >= rule["level"]) != bool(rule.get("inverse")) for rule in levels)]
            if not eligible:
                self.assertEqual(mid, "p01_CHARITY_INVISIBLE_010")
                self.assertEqual(self.command("scheduleMission", mid), "error")
                continue
            p.player["experience"]["level"] = eligible[0]
            self.assertEqual(self.command("scheduleMission", mid), "success", mid)
            self.assertIn(mid, p.missions["pendingMissions"])
            accepted.add(mid)
        self.assertEqual(len(accepted), 132)

    def test_expiry_in_combat_and_republication_leave_distinct_mission_progress(self):
        eid = self.publish(self.mech_tag)
        self.assertEqual(self.command("startMission", self.mech), "success")
        z = self.target(self.mech)
        self.game.reply("startBattleOnArmy", {"battleId":z["id"], "units":[]})
        self.close(eid)
        self.assertEqual(self.command("completeMission", self.mech), "error")
        self.assertNotIn(z["id"], self.game.progress.zones)
        self.game = server.LocalGame(self.root)
        self.publish(self.mech_tag)
        self.assertEqual(self.command("startMission", self.mech), "success")
        self.assertEqual(self.target(self.mech)["id"], z["id"])
        def win():
            health = self.game.profile["pve"]["enemyHealth"]
            return self.game.reply("advanceBattle", {"battleId":z["id"], "done":True, "athd":dict(health)})
        result = win()
        self.assertIn("rewards", result)
        self.assertNotIn(self.mech, self.game.profile.get("won_encounters", {}))
        self.assertIn(self.mech, self.game.progress.missions["activeMissions"])
        self.assertIn(z["id"], self.game.progress.zones)
        self.game.reply("startBattleOnArmy", {"battleId":z["id"], "units":[]})
        self.assertIn("rewards", win())
        p = self.game.progress
        self.assertIn(self.mech, p.missions["finishedMissions"])
        for event in p.services.events.values():
            event["end"] = server.now_ms() - 1
        self.game.save()
        self.game = server.LocalGame(self.root)
        xp = self.game.progress.player["experience"]["exp"]
        for _ in range(2):
            self.assertEqual(self.command("completeMission", self.mech), "success")
        self.assertEqual(self.game.progress.player["experience"]["exp"] - xp, 400)

    def test_reload_cancels_offline_expiry_and_clears_only_exclusive_roaming(self):
        p = self.game.progress
        p.player["experience"]["level"] = 65
        mid = "p00_INVASION_080_RaiderInvasion"
        table = "event_Raider_Invasion_61-65_FAST"
        eid = self.publish("promo_invasion_raiders")
        self.assertEqual(self.command("startMission", mid), "success")
        w = p.campaign
        due = server.now_ms()
        token = w.HOME + "/" + table
        w.timers[token] = due
        w.refresh(due, only=table)
        self.assertTrue(any(z["table"] == table for z in p.zones.values()))
        fixed = self.publish(self.mech_tag)
        self.assertEqual(self.command("startMission", self.mech), "success")
        other = self.target(self.mech)["id"]
        p.services.events[eid]["end"] = due - 1
        self.game.save()
        self.game = server.LocalGame(self.root)
        p = self.game.progress
        self.assertNotIn(mid, p.missions["activeMissions"])
        self.assertNotIn(token, p.campaign.timers)
        self.assertFalse(any(z["table"] == table for z in p.zones.values()))
        self.assertIn(other, p.zones)
        self.close(fixed)
        self.assertNotIn(other, p.zones)

    def test_start_only_mission_survives_and_preview_follows_publication(self):
        p = self.game.progress
        mid = "p01_ANCIENTSW_010_toodeep"
        eid = self.publish("promo_ancient_sandworm_unit")
        self.assertEqual(self.command("startMission", mid), "success")
        zid = self.target(mid)["id"]
        self.close(eid)
        self.assertIn(mid, p.missions["activeMissions"])
        self.assertIn(zid, p.zones)
        self.assertEqual(self.command("startMission", mid), "success")
        first, follow = "p01_PROMO_SHAMAN_010_Standoff", "p01_PROMO_SHAMAN_020_BigFight"
        p.missions["finishedMissions"][first] = {"currentSteps":{}, "objectives":{"prereqs":{}}}
        def markers():
            return {z.get("missionId") for z in p.campaign.map_encounters("WORLD_MAP").values()}
        self.assertNotIn(follow, markers())
        rule = p.definitions[follow]["persistenceRules"]["0"]["prereq"]
        eid = self.publish(rule["tags"][0])
        self.game.reply("heartbeat", {})
        self.assertIn(follow, markers())
        self.assertIsNone(next((z for z in p.campaign.zones("WORLD_MAP").values() if z.get("missionId") == follow), None))
        self.close(eid)
        self.assertNotIn(follow, markers())

    def test_overlapping_publications_supply_one_copy_until_last_closes(self):
        p = self.game.progress
        early = self.publish(self.mech_tag)
        later = self.publish(self.mech_tag)
        other = self.publish("promo_clover_mis")
        p.services.events[later]["end"] += 60000
        def tags():
            return self.game.reply("retrieveMyLandPossiblyCompressed", {})["u"]["tags"]
        rows = tags()
        mech, = [r for r in rows["activeTags"] if self.mech_tag in r["tags"]]
        self.assertEqual(mech["expiresAt"], p.services.events[later]["end"])
        self.assertTrue(p.campaign.tag_active({"tags":[self.mech_tag, "promo_clover_mis"]}, rows))
        self.assertEqual(self.command("startMission", self.mech), "success")
        self.close(later)
        self.assertIn(self.mech, p.missions["activeMissions"])
        self.assertEqual(next(r for r in tags()["activeTags"] if self.mech_tag in r["tags"])["expiresAt"],
                         p.services.events[early]["end"])
        self.close(other)
        self.assertFalse(p.campaign.tag_active({"tags":[self.mech_tag, "promo_clover_mis"]}, tags()))
        self.close(early)
        self.assertNotIn(self.mech, p.missions["activeMissions"])

    def test_fast_invasion_publication_and_hunt_survive_level_change(self):
        p = self.game.progress
        world = p.campaign
        stamp = server.now_ms()
        expected = {"event_infected_fast":"promo_invasion_zombie14",
                    "event_raideranimals_fast":"promo_invasion_raiders_animals",
                    "event_raider_invasion_fast":"promo_invasion_raiders",
                    "event_rebel_invasion_fast":"promo_invasion_silverwolf_rebels"}
        for group, tag in expected.items():
            event = p.services.publish({"kind":"invasion","template":group}, stamp)
            p.player["experience"]["level"] = 19
            self.assertFalse(p.services.tags(stamp)["activeTags"])
            p.player["experience"]["level"] = 30
            self.assertEqual([r["tags"] for r in p.services.tags(stamp)["activeTags"]], [[tag]])
            self.close(event)
        raid = p.services.publish({"kind":"invasion","template":"event_raider_invasion_fast"}, stamp)
        mid = "p00_INVASION_010_RaiderInvasion"
        next_mid = "p00_INVASION_020_RaiderInvasion"
        self.assertEqual(self.command("startMission", next_mid), "error")
        self.assertEqual(self.command("startMission", mid), "success")
        p.player["experience"]["level"] = 31
        self.assertEqual(self.command("startMission", mid), "success")
        key = "event_Raider_Invasion_20-30_FAST"
        world.timers[world.HOME + "/" + key] = stamp
        world.refresh(stamp, only=key)
        z, = [z for z in p.zones.values() if z.get("table") == key]
        p.services.tick(stamp)
        self.assertIn(z["id"], p.zones)
        self.game.save()
        self.game = server.LocalGame(self.root)
        p = self.game.progress
        self.game.reply("startBattleOnArmy", {"battleId":z["id"], "units":[]})
        self.game.reply("advanceBattle", {"battleId":z["id"], "done":True,
                                          "athd":dict(p.profile["pve"]["enemyHealth"])})
        self.assertIn(mid, p.missions["finishedMissions"].keys() | set(p.missions["completedMissions"]))
        self.assertEqual(self.command("startMission", next_mid), "success")
        self.close(raid)
        self.assertNotIn(next_mid, p.missions["activeMissions"])

    def test_legacy_enemy_list_without_spawn_effect_recovers_after_outlevelling(self):
        p = self.game.progress
        world = p.campaign
        mid = "p00_INVASION_010_RaiderInvasion_2"
        p.player["experience"]["level"] = 40
        tag = p.definitions[mid]["persistenceRules"]["0"]["prereq"]["tags"][0]
        self.publish(tag)
        self.assertEqual(self.command("startMission", mid), "success")
        self.assertEqual(len(world.event_hunts), 12)
        p.player["experience"]["level"] = 70
        stamp = server.now_ms()
        key, = world.requested_tables(p.missions["activeMissions"], stamp)
        world.timers[world.HOME + "/" + key] = stamp
        world.refresh(stamp, only=key)
        target, = [z for z in p.zones.values() if z.get("table") == key]
        rule = p.definitions[mid]["objectives"]["0"]["prereq"]
        self.assertIn(target["encounterId"], rule["encounterIds"])
        self.game.reply("startBattleOnArmy", {"battleId":target["id"], "units":[]})
        self.game.reply("advanceBattle", {"battleId":target["id"], "done":True,
                                          "athd":dict(p.profile["pve"]["enemyHealth"])})
        self.assertIn(mid, p.missions["finishedMissions"].keys() | set(p.missions["completedMissions"]))

    def test_inverse_prerequisites_and_silverwolf_roaming(self):
        p = self.game.progress
        key = "lvl_46_to_50_outpost_without_SW"
        rule = p.campaign.tables[key]["prereqs"]["0"]
        p.player["experience"]["level"] = 48
        self.assertTrue(p.campaign.table_eligible(key, set()))
        p.missions["completedMissions"].append(rule["missionId"])
        self.assertFalse(p.campaign.table_eligible(key, set()))
        for mission in p.definitions.values():
            for row in mission.get("startRules", {}).values():
                inverse = row["prereq"]
                if inverse.get("inverse"):
                    self.assertNotEqual(p.campaign.rule(inverse), p.campaign.rule(dict(inverse, inverse=False)))

    def test_old_level_61_save_retires_non_counting_roaming_target(self):
        p = self.game.progress
        p.player["experience"]["level"] = 70
        mid = "p00_INVASION_080_RaiderInvasion"
        old = "event_Raider_Invasion_61-100_FAST"
        current = "event_Raider_Invasion_61-65_FAST"
        self.publish("promo_invasion_raiders")
        self.assertEqual(self.command("startMission", mid), "success")
        world = p.campaign
        wrong = world.tables[old]["encounters"][0]["encounterId"]
        self.assertTrue(world.spawn(world.HOME, wrong, "previous-release-target", table=old))
        world.timers[world.HOME + "/" + old] = server.now_ms()
        self.game.save()
        self.game = server.LocalGame(self.root)
        p = self.game.progress
        self.game.reply("heartbeat", {})
        self.assertNotIn("previous-release-target", p.zones)
        self.assertNotIn(world.HOME + "/" + old, p.campaign.timers)
        stamp = server.now_ms()
        p.campaign.timers[world.HOME + "/" + current] = stamp
        p.campaign.refresh(stamp, only=current)
        zone, = [z for z in p.zones.values() if z.get("table") == current]
        self.assertIn(zone["encounterId"], p.definitions[mid]["objectives"]["0"]["prereq"]["encounterIds"])
