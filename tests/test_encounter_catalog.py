"""Exercise the mission definitions shipped with the selected 4.7.1 depot."""
from collections import Counter
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solo_server as server


class MissionCatalogTests(unittest.TestCase):
    def setUp(self):
        self.directory=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server,"prepare_layout_aliases"))
        self.game=server.LocalGame(self.directory)
        self.p=self.game.progress
        self.world=self.p.campaign
        self.p.profile["layout"]="LandLayout_3"
        self.p.player["land"]["expansions"]=self.game.asset("LandLayout_3")["initialExpansions"]

    def supply_buildings(self):
        # These encounters legitimately need a specific structure to occupy.
        anchors=set()
        for army in self.world.armies.values():
            for kind in army.get("placement",{}).get("compositionName","").split(","):
                anchors.add(kind.strip().casefold())
        for i,kind in enumerate(k for k in self.p.compositions if k.casefold() in anchors):
            self.p.entities[str(80000+i)]={"type":kind,"c":{"Construction":{"isCollected":True},
                                          "Placeable":{"x":i%8*6,"y":i//8*6}}}

    def test_stock_encounter_grids_and_legacy_wounded_units(self):
        for name, encounter in self.world.armies.items():
            units = self.world.encounter_units(encounter)
            self.assertEqual(len(units),sum(u["unitId"] in self.p.troops for u in encounter["units"]),name)
            layout = self.world.battle_rules["layouts"][encounter.get("layoutId","equal_5x3")]
            side = "defender" if encounter.get("isPlayerAttacker",True) else "attacker"
            cells = sum(layout["baseGrids"][side],[])
            self.assertTrue(all(cells[u["gridId"]]=="S" for u in units),name)
            self.assertEqual(len(units),len({(u["waveNumber"],u["gridId"]) for u in units}),name)
        units = [{"unitName":"s_raptor","id":101,"gridId":0,"hp":7},{"id":102,"gridId":1}]
        self.world.place_on_grid(units,{"layoutId":"equal_3x3"})
        self.assertEqual(units[0],{"unitName":"s_raptor","id":101,"gridId":2,"hp":7,"waveNumber":0})
        self.assertEqual(units[1]["gridId"],1)

    def test_three_tronk_iron_deposits_keep_victory_across_visits(self):
        mid, npc = "p01_TRONK_040_AttackIron", "TronkBase"
        p, world = self.p, self.world
        p.missions["completedMissions"].extend(("p01_TRONK_010_AttackRaiders","p01_TRONK_030_AttackTronk"))
        self.game.reply("startMission",{"missionId":mid})
        enemy = p.profile["player_id"]+"/"+npc
        visit = self.game.reply("retrievePlayerLandPossiblyCompressed",{"id":enemy})["u"]
        mines = [(k,e["c"]["Placeable"]) for k,e in visit["entities"].items() if e["type"]=="comp_resNode_iron"]
        self.assertEqual(len(mines),3)
        for i,(mine,loc) in enumerate(mines,1):
            query = {"enemyId":enemy,"x":loc["x"],"y":loc["y"]}
            self.game.reply("getBattleLayout",query)
            deployed = set(world.state["raid"]["defenderSources"].values())
            raid = self.game.reply("startBattleWithLootables",{"enemyId":enemy,"units":[],"lootables":[{"id":mine}]})
            self.game.reply("advanceBattle",{"battleId":raid["battleId"],"athd":dict(p.profile["pve"]["enemyHealth"]),"done":True})
            self.game.reply("getBattleLayout",query)
            self.assertTrue(deployed.isdisjoint(world.state["raid"]["defenderSources"].values()))
            current = self.game.reply("retrievePlayerLandPossiblyCompressed",{"id":enemy})["u"]["entities"]
            self.assertGreater(current[mine]["c"]["BattleReward"]["lastLooted"],0)
            for entity_id,entity in current.items():
                original = world.npc_entities(npc)[entity_id]["c"].get("Garrison",{}).get("units")
                if original is not None:
                    defeated = world.state["raidDefenders"][npc]
                    self.assertEqual(entity["c"]["Garrison"]["units"],[unit for index,unit in enumerate(original)
                        if f"{entity_id}/garrison/{index}" not in defeated])
            reply = self.game.reply("completeMission",{"missionId":mid})
            if i < 3:
                self.assertIn("errors",reply)
            else:
                self.assertEqual(reply["status"],"success")
        self.assertEqual(p.missions["completedMissions"].count(mid),1)

    def test_every_mission_building_raid_can_visit_attack_and_count_the_target(self):
        from boss_assets import with_history
        flags=with_history("NPCs",{"peaceful":{"isAttackable":False,"zoneIds":["occupy"]},
                                   "depot":{"zoneIds":["occupy"]},"village":{}})
        self.assertFalse(flags["peaceful"]["isAttackable"])
        self.assertTrue(flags["depot"]["isAttackable"])
        self.assertFalse(flags["village"].get("isAttackable",False))
        objectives=0
        for mid,mission in self.p.definitions.items():
            targets=[(key,o["prereq"]) for key,o in mission.get("objectives",{}).items()
                     if o.get("prereq",{}).get("_t")=="AttackNPCBuildingPrereqConfig"]
            if not targets:
                continue
            self.p.missions["activeMissions"].clear()
            self.world.state.pop("looted",None)
            self.game.reply("startMission",{"missionId":mid})
            # Follow only the portals that this save can actually reach from
            # the outpost. A direct visit by ID would skip a locked region.
            pending=["WORLD_MAP"]
            regions=set()
            reachable=set()
            while pending:
                region=pending.pop()
                if region in regions:
                    continue
                regions.add(region)
                response=self.game.reply("getWorldMap",{"worldMapId":region})
                locations={r["uuid"].rsplit("/",1)[-1] for r in response["npcs"]}
                reachable.update(locations)
                pending.extend(locations.intersection(self.world.maps)-regions)
            for key,rule in targets:
                npc=rule["npcId"]
                self.assertIn(npc,reachable,(mid,key,npc))
                self.assertTrue(self.world.targeted(npc),(mid,key,npc))
                enemy=self.game.profile["player_id"]+"/"+npc
                visit=self.game.reply("retrievePlayerLandPossiblyCompressed",{"id":enemy})["u"]
                self.assertTrue(visit["battle"]["canBeAttacked"],(mid,key,npc))
                entities=self.world.npc_entities(npc)
                eid,entity=next((eid,e) for eid,e in entities.items() if e["type"]==rule["compositionName"])
                loc=entity["c"]["Placeable"]
                layout=self.game.reply("getBattleLayout",{"enemyId":enemy,"x":loc["x"],"y":loc["y"],"missionId":"occupy"})
                self.assertIn("units",layout,(mid,key))
                fight=self.game.reply("startBattleWithLootables",{"enemyId":enemy,"units":[],"lootables":[eid]})
                self.game.reply("advanceBattle",{"battleId":fight["battleId"],"athd":dict(self.game.profile["pve"]["enemyHealth"]),"done":True})
                progress=self.p.missions["activeMissions"].get(mid) or self.p.missions["finishedMissions"].get(mid)
                self.assertTrue(mid in self.p.missions["completedMissions"] or progress["objectives"]["prereqs"][key]["currentCount"]>=1,(mid,key))
                objectives+=1
        self.assertEqual(objectives,30)

    def test_nested_quest_opens_only_its_route_and_allows_return(self):
        mid="p02_WOLFATTACK_030_FightDoug"
        def locations(region):
            view=self.game.reply("getWorldMap",{"worldMapId":region})
            return {r["uuid"].rsplit("/",1)[-1] for r in view["npcs"]}
        self.assertNotIn("frontierMap",locations("WORLD_MAP"))
        self.game.reply("startMission",{"missionId":mid})
        self.assertIn("frontierMap",locations("WORLD_MAP"))
        self.assertNotIn("frozenMap",locations("WORLD_MAP"))
        self.assertTrue({"NewHaven","WORLD_MAP"}.issubset(locations("frontierMap")))
        self.p.missions["activeMissions"].pop(mid)
        self.assertNotIn("frontierMap",locations("WORLD_MAP"))

    def test_all_scripted_placements_and_all_quest_tables(self):
        self.supply_buildings()
        total=0
        for mid,mission in self.p.definitions.items():
            effects=mission.get("serverEffects",[])
            for e in effects:
                if e["_t"]=="SpawnEncountersEffect":
                    table=self.world.tables[e["encounterTable"]]
                    self.assertTrue(table["encounters"],mid)
                    self.assertTrue(all(self.world.encounter_units(self.world.armies[r["encounterId"]])
                                        for r in table["encounters"]),mid)
            groups=[e for e in effects if e["_t"] in ("EncounterArmyEffect","NPCOccupyEffect","NPCOccupySetEffect","SpawnMultipleEncounters")]
            if not groups:
                continue
            total+=1
            edges={1,70}
            for e in groups:
                for r in e.get("encounters",[]):
                    for field in ("minLevel","maxLevel"):
                        if field in r:
                            edges.add(r[field])
            for level in edges:
                self.p.zones.clear()
                self.world.remote.clear()
                self.world.state.pop("missionEncounterLevels",None)
                self.p.player["experience"]["level"]=level
                self.world.apply_mission(mid)
                actual=Counter((land,z["encounterId"]) for land,zones in
                               [(self.world.HOME,self.p.zones),*self.world.remote.items()] for z in zones.values())
                expected=Counter()
                for e in groups:
                    land=e.get("landNPCId") or e.get("npcId") or e.get("worldMapId") or self.world.HOME
                    all_rows=e.get("encounters",[e])
                    rows=[r for r in all_rows if r.get("minLevel",0)<=level<=r.get("maxLevel",100)]
                    if not rows and all(level>r.get("maxLevel",100) for r in all_rows):
                        upper=max(r["maxLevel"] for r in all_rows)
                        rows=[r for r in all_rows if r["maxLevel"]==upper]
                    for r in rows:
                        if ("x" in r or "y" in r) and any(
                                (s.get("x",0),s.get("y",0))==(r.get("x",0),r.get("y",0)) and
                                s.get("minLevel",0)>r.get("minLevel",0) for s in rows):
                            continue
                        expected[land,r["encounterId"]]+=1
                self.assertEqual(actual,expected,(mid,level))
        self.assertGreater(total,480)

    def test_every_requested_table_spawns_at_its_timer_and_respects_level(self):
        self.supply_buildings()
        count=0
        for mid,mission in self.p.definitions.items():
            for effect in mission.get("serverEffects",[]):
                if effect["_t"]!="SpawnEncountersEffect":
                    continue
                key=effect["encounterTable"]
                table=self.world.tables[key]
                required = {name for o in mission.get("objectives", {}).values()
                            if o["prereq"]["_t"] in ("DefeatEncounterSetPrereqConfig", "DefeatEncounterPrereqConfig")
                            for name in o["prereq"].get("encounterIds", [o["prereq"].get("encounterId")])}
                if required:
                    self.assertTrue(required.intersection(r["encounterId"] for r in table["encounters"]), (mid, key, required))
                limits=table.get("levels",{})
                for level in {max(1,limits.get("min",1)),70}:
                    self.p.missions["activeMissions"]={mid:{}}
                    self.p.player["experience"]["level"]=level
                    self.p.zones.clear()
                    self.world.remote.clear()
                    self.world.timers.clear()
                    self.world.refresh(10000,only=key)
                    self.assertTrue(self.world.timers,(mid,key,level))
                    self.world.refresh(max(self.world.timers.values())+1,only=key)
                    self.assertTrue(any(z.get("table")==key for zones in [self.p.zones,*self.world.remote.values()]
                                        for z in zones.values()),(mid,key,level))
                count+=1
        self.assertEqual(count,29)

    def test_same_army_twice_survives_reverse_order_victory_and_reconnect(self):
        self.supply_buildings()
        mid="p03_ASYLUM_020_DefeatRebels"
        self.game.reply("startMission",{"missionId":mid})
        targets=[z for z in self.p.zones.values() if z.get("missionId")==mid]
        self.assertEqual(len(targets),2)
        self.assertNotEqual(targets[0]["landBounds"],targets[1]["landBounds"])
        for index in (1,0):
            fight=self.game.reply("startBattleOnArmy",{"battleId":targets[index]["id"],"units":[]})
            self.game.reply("advanceBattle",{"battleId":fight["battleId"],"athd":dict(self.game.profile["pve"]["enemyHealth"]),"done":True})
            if index:
                self.game=server.LocalGame(self.directory)
                self.p=self.game.progress
                self.assertEqual([z["id"] for z in self.p.zones.values() if z.get("missionId")==mid],[targets[0]["id"]])
        self.assertIn(mid,self.p.missions["finishedMissions"])

    def test_missing_anchor_retries_and_grenadier_world_map_remains_after_level_up(self):
        anchored="p01_NEW2INTRO_060_PillboxFight"
        self.game.reply("startMission",{"missionId":anchored})
        self.assertIn(anchored,self.world.pending_placements)
        self.supply_buildings()
        self.world.refresh(server.now_ms())
        self.assertTrue(any(z.get("missionId")==anchored for z in self.p.zones.values()))
        mid="p01_NEWINTRO_SQ1_020_GrenadierFight"
        self.p.player["experience"]["level"]=5
        self.game.reply("startMission",{"missionId":mid})
        self.p.player["experience"]["level"]=70
        self.game.save()
        self.game=server.LocalGame(self.directory)
        targets=self.game.reply("getWorldMap",{"worldMapId":"WORLD_MAP"})["encounters"]
        target,=[z for z in targets.values() if z.get("missionId")==mid]
        self.assertEqual((target["x"],target["y"]),(-15,37))
        fight=self.game.reply("startBattleOnArmy",{"battleId":target["id"],"units":[]})
        self.game.reply("advanceBattle",{"battleId":fight["battleId"],"athd":dict(self.game.profile["pve"]["enemyHealth"]),"done":True})
        self.assertIn(mid,self.game.progress.missions["finishedMissions"])

    def test_suitors_can_finish_fifty_without_duplicate_targets_on_reload(self):
        self.supply_buildings()
        self.p.player["experience"]["level"]=25
        mid=self.world.SUITORS
        self.game.reply("startMission",{"missionId":mid})
        for n in range(50):
            self.world.refresh(server.now_ms(),only="absent")
            target,=[z for z in self.p.zones.values() if z.get("missionId")==mid]
            fight=self.game.reply("startBattleOnArmy",{"battleId":target["id"],"units":[]})
            self.game.reply("advanceBattle",{"battleId":fight["battleId"],"athd":dict(self.game.profile["pve"]["enemyHealth"]),"done":True})
            if n==23:
                self.p.player["experience"]["level"]=35
                self.game.save()
                self.game=server.LocalGame(self.directory)
                self.p=self.game.progress
                self.world=self.p.campaign
        self.assertIn(mid,self.p.missions["finishedMissions"])
        self.world.refresh(server.now_ms(),only="absent")
        self.assertFalse(any(z.get("missionId")==mid for z in self.p.zones.values()))
