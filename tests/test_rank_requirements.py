"""Check display ranks, account levels and production buildings against the original tables."""
import tempfile
import unittest
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solo_server as server


class RankRequirementsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server, "prepare_layout_aliases"))
        self.game = server.LocalGame(self.root)
        self.p = self.game.progress

    def test_all_player_research_abilities_at_the_first_eligible_display_rank(self):
        found = set()
        for kind, unit in self.p.troops.items():
            if unit.get("side") != "Player":
                continue
            for weapon in unit.get("weapons", {}).values():
                for name in weapon.get("abilities", []):
                    req = self.p.abilities[name].get("reqs", {}).get(kind)
                    if not req:
                        continue
                    with self.subTest(unit=kind, ability=name):
                        rank = next(iter(req["prereq"].values()))["level"]
                        entry = self.p.unit_customization(kind)
                        if rank > 1:
                            entry["lvl"] = rank - 2
                            self.assertEqual(self.p.unit_customization(kind)["all"][name], "locked")
                        entry["lvl"] = rank - 1
                        self.assertEqual(self.p.unit_customization(kind)["all"][name], "researchable")
                        found.add((kind,name))
        self.assertEqual((len(found),len({u for u,_ in found})),(98,71))

    def test_experimental_shell_research_payment_timer_and_restart(self):
        kind, name = "veh_artillery_mech", "art_mechShell_unstable"
        self.p.units[kind] = 1
        stamp = server.now_ms()
        order = {"unitType":kind,"abilityId":name,"currentTime":stamp}
        self.p.wallet({"money":50000,"resources":{"bars":25,"gear":24}})
        before = self.p.player["resources"]["wealth"]["money"]
        self.assertFalse(self.p.mutate("researchAbility",order))
        self.assertEqual(self.p.player["resources"]["wealth"]["money"],before)
        self.assertNotIn("research",self.p.profile)
        self.p.wallet({"resources":{"gear":1}})
        self.assertEqual(self.game.reply("researchAbility",order)["status"],"success")
        self.assertFalse(self.p.mutate("researchAbility",order))
        self.game = server.LocalGame(self.root)
        view = self.game.reply("getArmyView",{})["customization"]
        finish = stamp + 1440000
        self.assertEqual(view["abResearch"]["completesAt"],finish)
        self.assertEqual(self.game.progress.player["resources"]["wealth"]["money"],before-50000)
        self.assertFalse(self.game.progress.mutate("collectAbilityResearch",dict(order,currentTime=finish-1)))
        self.assertEqual(self.game.reply("collectAbilityResearch",dict(order,currentTime=finish))["status"],"success")
        view = server.LocalGame(self.root).reply("getArmyView",{})["customization"]
        self.assertNotIn("abResearch",view)
        self.assertEqual(view["map"][kind]["all"][name],"unlocked")
        self.assertIn({"ab":name},view["map"][kind]["slots"])

    def test_all_rank_promotions_respect_the_destination_commanders_level(self):
        p = self.p
        p.wallet({"currency":10000000,"money":1000000000,"resources":{k:100000000 for k in p.services.resources}})
        checked = set()
        for kind, unit in p.troops.items():
            if unit.get("side") != "Player":
                continue
            p.units[kind] = 1
            for index, target in enumerate(unit["stats"]):
                if not target.get("prereqsForLevel"):
                    continue
                with self.subTest(unit=kind,rank=index+1):
                    required = target["prereqsForLevel"]["prereq"]["level"]
                    p.player["experience"]["level"] = required-1
                    entry = p.unit_customization(kind)
                    entry.update(lvl=index-1,sp=unit["stats"][index-1]["levelCutoff"])
                    order = {"unitType":kind,"currentTime":100000}
                    money = p.player["resources"]["wealth"]["money"]
                    self.assertFalse(p.mutate("unitLevelUp",order))
                    self.assertNotIn("promotion",p.profile)
                    self.assertEqual(p.player["resources"]["wealth"]["money"],money)
                    p.player["experience"]["level"] = required
                    self.assertTrue(p.mutate("unitLevelUp",order))
                    finish = p.profile["promotion"]["completesAt"]
                    self.assertTrue(p.mutate("collectUnitLevelUp",dict(order,currentTime=finish)))
                    self.assertEqual(entry["lvl"],index)
                    checked.add((kind,index))
        self.assertEqual((len(checked),len({u for u,_ in checked})),(491,93))

    def test_training_gates_on_the_selected_building_and_preserves_fixed_academy(self):
        p = self.p
        p.player["experience"]["level"] = 70
        p.wallet({"currency":10000000,"money":1000000000,"resources":{k:100000000 for k in p.services.resources}})
        gated = 0
        fixed = 0
        for building, composition in p.compositions.items():
            config = composition["componentConfigs"]
            for unit in config.get("ProjectList",{}).get("jobs",[]):
                info = p.troops[unit]
                required = info.get("buildingLevel",1)
                if required <= 1:
                    continue
                with self.subTest(building=building,unit=unit):
                    for rule in info.get("prereq",{}).values():
                        if rule["_t"] in ("HasCompositionPrereqConfig","HaveAnyOfTheseStructuresPrereqConfig"):
                            name = rule.get("compositionName") or rule["buildings"][0]
                            p.entities[name] = {"type":name,"c":{}}
                        if rule["_t"] == "CompleteMissionPrereqConfig":
                            p.missions["completedMissions"].append(rule["missionId"])
                    for rule in info.get("visibilityPrereq",{}).values():
                        p.services.publish({"kind":"tag","template":rule["tags"][0]},server.now_ms())
                    state = {"Project":{"_t":"Project"}}
                    p.entities["81234"] = {"type":building,"c":state}
                    order = {"id":81234,"startedAt":1,"projectId":unit}
                    if "BuildingUpgrade" in config:
                        state["BuildingUpgrade"] = {"level":required-2,"upgradeCompletesAt":server.now_ms()+3600000}
                        self.assertFalse(p.mutate("startProject2",order))
                        self.assertNotIn("currentJob",state["Project"])
                        state["BuildingUpgrade"].update(level=required-1,upgradeCompletesAt=0)
                        gated += 1
                    else:
                        self.assertEqual(building,"comp_milUnit_prestige")
                        fixed += 1
                    self.assertTrue(p.mutate("startProject2",order))
                    self.assertTrue(p.mutate("collectProject",{"id":81234}))
        self.assertEqual((gated,fixed),(100,2))
