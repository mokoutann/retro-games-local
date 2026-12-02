import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solo_server as server


class TutorialMapTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        # Tests may be run against a shared depot. Leave its map aliases untouched.
        self.aliases = self.enterContext(patch.object(server, "prepare_layout_aliases"))
        self.game = server.LocalGame(self.directory)
        self.channel = server.GameChannel()
        self.request = 0

    def call(self, command, **data):
        self.request += 1
        message = dict(cmd=command, to="bn-player", req=self.request, ses="tutorial", data=data)
        return self.channel.exchange(self.game, message)[0]["data"]

    def home(self):
        return self.call("retrieveMyLandPossiblyCompressed")["u"]["player"]

    def test_roaming_marker_has_no_mission_key_on_refresh_and_after_legacy_reload(self):
        p = self.game.progress
        world = p.campaign
        mid = "p01_RTANK_050_FindRecon"
        self.call("startMission", missionId=mid)
        npc_zones = world.zones("lightReconLand")
        story = next(z for z in npc_zones.values() if z.get("missionId") == mid)
        p.profile["layout"] = "LandLayout_3"
        p.player["land"]["expansions"] = [[0, 0], [1, 0]]
        self.home()
        for land in [world.HOME, "lightReconLand", "WORLD_MAP"]:
            self.assertTrue(world.spawn(land, story["encounterId"], "random-"+land, effect={"x":2,"y":3}))
        self.request += 1
        frames = self.channel.exchange(self.game, dict(cmd="heartbeat",req=self.request,ses="tutorial",data={}))
        pushed = next(f["data"]["zone"] for f in frames if f["cmd"]=="raiderAttacked"
                      and f["data"]["zone"]["id"]=="random-"+world.HOME)
        self.assertNotIn("missionId",pushed)
        for land in [world.HOME, "lightReconLand", "WORLD_MAP"]:
            world.zones(land)["random-"+land]["missionId"] = ""
        self.game.save()
        self.game = server.LocalGame(self.directory)
        self.channel = server.GameChannel()
        home_zones = self.home()["battle"]["zones"]
        npc = self.game.profile["player_id"]+"/lightReconLand"
        away = self.call("retrievePlayerLandPossiblyCompressed",id=npc)["u"]["battle"]["zones"]
        overworld = self.call("getWorldMap",worldMapId="WORLD_MAP")["encounters"]
        for land,zones in [(world.HOME,home_zones),("lightReconLand",away),("WORLD_MAP",overworld)]:
            zone = zones["random-"+land]
            self.assertEqual((zone["x"],zone["y"],zone["encounterId"]),(2,3,story["encounterId"]))
            self.assertNotIn("missionId",zone)
        self.assertEqual(away[story["id"]]["missionId"],mid)

    def test_native_ranked_match_objectives_follow_independent_saved_counters(self):
        finish,win = "p01_PVP_010_FinishRandomPVP","p01_PVP_020_WinRandomPVP"
        p = self.game.progress
        for mid,suffix in [(finish,"finished"),(win,"won")]:
            rule = p.definitions[mid]["objectives"]["0"]["prereq"]
            self.assertEqual((rule["_t"],rule["encounterId"],rule["count"]),
                             ("DefeatEncounterPrereqConfig","local_ranked_match_"+suffix,1))
            self.call("startMission",missionId=mid)
        p.objective_event("FinishRandomPvP",None)
        frames = self.channel.exchange(self.game, dict(cmd="heartbeat",req=100,ses="tutorial",data={}))
        signals = [(f["cmd"],f["data"]["missions"][finish]) for f in frames
                   if finish in f["data"].get("missions",{})]
        self.assertEqual([name for name,_ in signals],["prereqsComplete","missionsComplete"])
        self.assertEqual(signals[0][1],["0"])
        self.game.save()
        self.game = server.LocalGame(self.directory)
        self.assertIn("errors",self.call("completeMission",missionId=win))
        self.game.progress.objective_event("WinRandomPvP",None)
        for mid in (finish,win):
            self.assertEqual(self.call("completeMission",missionId=mid)["status"],"success")

    def test_tax_objectives_accept_any_building_only_if_unrestricted(self):
        self.call("startMission", missionId=server.OPENING_BATTLE)
        self.home()
        missions = self.game.progress.definitions
        tax_rules = {mid: (key, obj["prereq"]) for mid, mission in missions.items()
                     for key, obj in mission.get("objectives", {}).items()
                     if obj["prereq"]["_t"] == "CollectTaxesPrereqConfig"}
        self.assertEqual(len(tax_rules), 6)
        for mid in tax_rules:
            self.call("startMission", missionId=mid)

        def check(shelters, depots):
            states = self.game.progress.missions
            for mid, (key, rule) in tax_rules.items():
                target = rule.get("structureType")
                collections = (shelters + depots if not target else
                               depots if target == "comp_res_supplydepot" else 0)
                if mid in states["completedMissions"]:
                    self.assertGreaterEqual(collections, rule["count"], mid)
                    continue
                entry = (states["activeMissions"] | states["finishedMissions"])[mid]
                self.assertEqual(entry["objectives"]["prereqs"][key]["currentCount"],
                                 min(collections, rule["count"]), mid)

        stamp = server.now_ms()
        self.call("collectTaxes", id=4, collectedAt=stamp)
        self.call("collectTaxes", id=4, collectedAt=stamp)
        self.game = server.LocalGame(self.directory)
        check(1, 0)
        self.call("collectTaxes", id=6, collectedAt=stamp + 1)
        self.call("collectTaxes", id=572, collectedAt=stamp + 2)
        check(2, 1)
        self.call("collectTaxes", id=3, collectedAt=stamp + 3)
        self.game = server.LocalGame(self.directory)
        check(3, 1)
        self.assertIn("p01_BUILD_150_CollectTaxes", self.game.progress.missions["finishedMissions"])

    def test_first_home_after_battle_and_barracks_in_same_session(self):
        self.assertEqual(self.home()["land"]["layout"], "LandLayout_1")
        early = self.call("swapLand",landLayout="LandLayout_3",tutorialLand=False)
        self.assertFalse(early["success"])
        self.assertEqual(self.home()["land"]["layout"],"LandLayout_1")
        self.call("startMission", missionId="p01_INTRO_010_OpeningBattleDialog")
        self.call("startMission", missionId=server.OPENING_BATTLE)
        self.assertEqual(self.game.profile["layout"], "LandLayout_1")
        home = self.home()
        base = self.game.asset("cachedInitialSwap_LandLayout_3")["player"]
        self.assertEqual(home["land"], base["land"])
        self.assertEqual(home["entities"], base["entities"])
        self.aliases.assert_called_with("LandLayout_3")
        self.call("scheduleMission", missionId=server.LAND_SETUP)
        self.call("startMission", missionId=server.LAND_SETUP)
        self.call("completeMission", missionId=server.LAND_SETUP)
        self.call("startMission", missionId="p01_NEW2INTRO_030_BuildBarracks")
        self.call("createBuildingWithMods", id=712, type="comp_milUnit_barracks", createdAt=1, x=-40, y=32)
        self.call("swapLand", landLayout="LandLayout_3", tutorialLand=False)
        self.call("startMission", missionId=server.LAND_SETUP)
        self.call("completeMission", missionId=server.LAND_SETUP)
        self.assertEqual(self.home()["entities"]["712"]["type"], "comp_milUnit_barracks")
        saved = json.loads((self.directory/"profile.json").read_bytes())
        self.assertEqual(saved["units"]["s_trooper"], 12)
        self.assertEqual(saved["world"]["player"]["land"], base["land"])

    def test_reconnect_during_opening_battle_restores_tutorial_first(self):
        self.call("startMission", missionId=server.OPENING_BATTLE)
        self.game = server.LocalGame(self.directory)
        self.channel = server.GameChannel()
        self.assertEqual(self.home()["land"]["layout"], "LandLayout_1")
        self.assertEqual(self.home()["land"]["layout"], "LandLayout_3")

    def test_boar_quest_reveals_four_attack_targets_and_restores_only_survivors(self):
        mid="p01_BOARS_010_GetBoars1"
        self.assertFalse(self.home()["tutorialComplete"])
        self.assertFalse(self.call("retrievePlayerLandPossiblyCompressed",id="boarLand")["u"])
        self.assertFalse(self.call("getWorldMap",worldMapId="frozenMap")["npcs"])
        self.game.progress.missions["completedMissions"].append("p01_NEW2INTRO_100_TutorialEnd")
        self.assertTrue(self.home()["tutorialComplete"])
        self.call("startMission",missionId=mid)
        places = self.call("getWorldMap",worldMapId="WORLD_MAP")["npcs"]
        place, = [v for v in places if v["uuid"].split("/")[-1] == "boarLand"]
        boar_icon = "bundle://Boar_avatar_icon@2x.png"
        self.assertEqual(place["iconUrl"],boar_icon)
        land=self.call("retrievePlayerLandPossiblyCompressed",id="boarLand")["u"]
        self.assertTrue(land["battle"]["canBeAttacked"])
        self.assertEqual(land["user"]["iconUrl"],boar_icon)
        zones=land["battle"]["zones"]
        self.assertTrue(all(z["attackerIconUrl"] == z["defenderIconUrl"] == boar_icon for z in zones.values()))
        expected={entry["encounterId"] for entry in self.game.progress.definitions[mid]["serverEffects"][0]["encounters"]}
        self.assertEqual({z["encounterId"] for z in zones.values()},expected)
        zone=next(iter(zones.values()))
        name=zone["encounterId"]
        battle=self.call("startBattleOnArmy",battleId=zone["id"],landUserId=land["user"]["id"],units=[])
        self.call("advanceBattle",battleId=battle["battleId"],athd=dict(self.game.profile["pve"]["enemyHealth"]),done=True)
        self.assertIn(name,self.game.profile["won_encounters"][mid])
        self.game.progress.campaign.zones("boarLand").clear()
        self.game.save()
        self.game=server.LocalGame(self.directory)
        self.assertTrue(self.home()["tutorialComplete"])
        self.assertEqual({z["encounterId"] for z in self.game.progress.campaign.zones("boarLand").values()},expected-{name})
        for zone in list(self.game.progress.campaign.zones("boarLand").values()):
            battle=self.call("startBattleOnArmy",battleId=zone["id"],units=[])
            self.call("advanceBattle",battleId=battle["battleId"],athd=dict(self.game.profile["pve"]["enemyHealth"]),done=True)
        self.assertEqual(set(self.game.profile["won_encounters"][mid]),expected)

    def test_recon_rescue_restores_the_third_boar_after_the_tank_raid(self):
        mid, npc = "p01_RTANK_050_FindRecon", "lightReconLand"
        self.game.progress.player["experience"]["level"] = 7
        self.call("startMission", missionId=mid)
        def visit():
            return self.call("retrievePlayerLandPossiblyCompressed", id=npc)["u"]
        def win(battle):
            return self.call("advanceBattle", battleId=battle["battleId"],
                             athd=dict(self.game.profile["pve"]["enemyHealth"]), done=True)
        land = visit()
        zones = sorted(land["battle"]["zones"].values(), key=lambda z:z["encounterId"])
        self.assertEqual([(z["x"], z["y"]) for z in zones], [(0,0), (15,15), (20,15)])
        key, tank = next((key,e) for key,e in land["entities"].items() if e["type"]=="deco_damaged_recon")
        point = tank["c"]["Placeable"]
        self.call("getBattleLayout", enemyId=npc, missionId="occupy", x=point["x"], y=point["y"])
        win(self.call("startBattleWithLootables", enemyId=npc, lootables=[key], units=[]))
        for z in zones[1:]:
            win(self.call("startBattleOnArmy", battleId=z["id"], units=[]))
        entry = self.game.progress.missions["activeMissions"][mid]
        self.assertEqual([r["currentCount"] for r in entry["objectives"]["prereqs"].values()], [1,2,1])
        self.assertIn("errors", self.call("completeMission", missionId=mid))
        # Recreate the position recorded by the older service before reconnect.
        old = self.game.progress.campaign.zones(npc)[zones[0]["id"]]
        old.pop("missionPositionFixed",None)
        old.update(x=12,y=-44)
        old["landBounds"].update(x=12,y=-44)
        self.game.save()
        self.game = server.LocalGame(self.directory)
        self.channel = server.GameChannel()
        last, = visit()["battle"]["zones"].values()
        self.assertEqual((last["id"],last["landBounds"]["x"],last["landBounds"]["y"]), (old["id"],0,0))
        win(self.call("startBattleOnArmy", battleId=last["id"], units=[]))
        self.assertEqual(self.call("completeMission",missionId=mid)["status"],"success")
        self.assertEqual(self.game.progress.missions["completedMissions"].count(mid),1)

    def test_unearned_upgrade_and_arena_claims_remain_playable_after_reconnect(self):
        mids = ("p01_HEALING_UpgradeHospital","p01_UPGRADE_010_Farm","p01_PVP_010_FinishRandomPVP")
        p = self.game.progress
        p.entities.clear()
        for i,mid in enumerate(mids):
            if i < 2:
                rule = p.definitions[mid]["objectives"]["0"]["prereq"]
                self.assertEqual(rule["level"],2)
                p.entities[str(i)] = {"type":rule["compositionIds"][0],"c":{"BuildingUpgrade":{"level":0}}}
            self.call("startMission",missionId=mid)
            self.assertIn("errors",self.call("completeMission",missionId=mid))
            self.assertIn("errors",self.call("syncStep",missionId=mid,objectiveId=0,stepId=99))
        wealth = p.player["resources"]["wealth"]["money"]
        # An unclaimed ready row still explicitly records zero ranked matches.
        p.missions["finishedMissions"][mids[2]] = p.missions["activeMissions"].pop(mids[2])
        self.game.save()
        self.game = server.LocalGame(self.directory)
        p = self.game.progress
        self.assertEqual(p.player["resources"]["wealth"]["money"],wealth)
        self.assertTrue(set(mids) <= p.missions["activeMissions"].keys())
        for i in range(2):
            p.entities[str(i)]["c"]["BuildingUpgrade"]["level"] = 1
        self.game.save()
        self.assertTrue(set(mids[:2]) <= p.missions["finishedMissions"].keys())
        self.assertIn(mids[2],p.missions["activeMissions"])
        p.objective_event("FinishRandomPvP",None)
        for mid in mids:
            self.assertEqual(self.call("completeMission",missionId=mid)["status"],"success")

    def test_replayed_battle_start_and_turn_after_reconnect_keep_actual_damage(self):
        mid = "n02_KRAK_020_found"
        self.game.progress.player["experience"]["level"] = 46
        self.call("startMission", missionId=mid)
        zone, = [z for z in self.game.progress.campaign.zones("OceanWorld").values() if z.get("missionId") == mid]
        body = next(str(u["id"]) for u in zone["units"] if "body" in u["unitName"])

        def packet(cmd, number, **payload):
            return self.channel.exchange(self.game, dict(cmd=cmd, req=number, ses="kraken-test",
                to="bn-player", data=dict(battleId=zone["id"], **payload)))[0]["data"]

        initial = packet("startBattleOnArmy", 10, units=[])
        hp = self.game.profile["pve"]["enemyHealth"][body]
        packet("advanceBattle", 11, athd={body:17}, done=False)
        self.channel = server.GameChannel()
        self.game = server.LocalGame(self.directory)
        self.assertEqual(packet("startBattleOnArmy", 10, units=[]), initial)
        packet("advanceBattle", 11, athd={body:17}, done=False)
        self.assertEqual(self.game.profile["pve"]["enemyHealth"][body], hp - 17)
        packet("advanceBattle", 12, athd={body:17}, done=False)
        self.assertEqual(self.game.profile["pve"]["enemyHealth"][body], hp - 34)
        result = packet("advanceBattle", 13, athd={body:hp}, done=True)
        self.assertTrue(result["rewards"])
        wealth = self.game.progress.player["resources"]["wealth"]["money"]
        self.channel = server.GameChannel()
        self.game = server.LocalGame(self.directory)
        self.assertEqual(packet("advanceBattle", 11, athd={body:17}, done=False), {})
        self.assertEqual(packet("advanceBattle", 13, athd={body:hp}, done=True), result)
        self.assertEqual(self.game.progress.player["resources"]["wealth"]["money"], wealth)
        self.assertNotIn("pve", self.game.profile)

    def test_recoil_assistance_matches_visit_cooldown_and_all_variants(self):
        world=self.game.progress.campaign
        stamp=server.now_ms()
        for npc in ("npc_1","BOARS_RecoilRidge","SAVRR_RecoilRidge","SWEAT_RecoilRidge"):
            world.npc_overrides[npc]=True
            view=world.visit(npc,stamp)
            keys=[k for k,e in view["entities"].items() if e["c"].get("Assistance",{}).get("assistable")]
            if npc=="npc_1":
                self.assertFalse(keys)
                continue
            self.assertGreaterEqual(len(keys),world.help_rules["maxAssists"])
            for key in keys[:world.help_rules["maxAssists"]]:
                self.assertNotIn("error",world.assist(npc,key,stamp))
            self.assertIn("error",world.assist(npc,keys[0],stamp))
            exhausted=world.visit(npc,stamp)
            self.assertFalse(any(e["c"].get("Assistance",{}).get("assistable") for e in exhausted["entities"].values()))
            self.assertEqual(exhausted["remainingAssists"],0)
            self.assertGreater(exhausted["lastModifiedAt"],view["lastModifiedAt"])
            reset=world.visit(npc,stamp+world.help_rules["interactionRefreshHours"]*3600000)
            self.assertTrue(reset["entities"][keys[0]]["c"]["Assistance"]["assistable"])

    def test_kraken_quest_repeat_loot_and_player_units(self):
        p=self.game.progress
        self.call("startMission",missionId=server.OPENING_BATTLE)
        self.home()
        p=self.game.progress
        p.player["experience"]["level"]=46
        for level in (40, 50, 60):
            arm = f"boss_kraken_arm_{level}"
            self.assertEqual(p.troops[arm]["deathSpawnedUnit"], arm)
            self.assertNotIn("deathSpawnedUnit", p.troops[f"boss_kraken_body_{level}"])
        self.assertNotIn("deathSpawnedUnit", p.troops["boss_kraken_body_strong"])
        self.assertNotIn("deathSpawnedUnit", p.troops["kraken_arm_player"])
        seek="n02_KRAK_010_seek";hunt="n02_KRAK_020_found"
        self.assertFalse(any(z.get("missionId")==hunt for z in self.call("getWorldMap",worldMapId="WORLD_MAP")["encounters"].values()))
        self.call("startMission",missionId=seek)
        preview=self.call("getWorldMap",worldMapId="OceanWorld")
        marker,=[z for z in preview["encounters"].values() if z.get("missionId")==hunt]
        self.assertIsNone(p.campaign.find_zone(marker["id"]))
        self.assertNotIn(hunt,p.profile["campaign"].get("missionEncounterLevels",{}))
        p.player["experience"]["level"]=32
        self.assertFalse(any(z.get("missionId")==hunt for z in self.call("getWorldMap",worldMapId="OceanWorld")["encounters"].values()))
        p.player["experience"]["level"]=46
        self.call("completeMission",missionId=seek)
        self.assertIn(seek,p.missions["completedMissions"])
        self.request+=1
        frames=self.channel.exchange(self.game,dict(cmd="startMission",req=self.request,data={"missionId":hunt}))
        pushed=[f["data"] for f in frames if f["cmd"]=="raiderAttacked" and f["data"]["worldMapId"]=="OceanWorld"]
        self.assertEqual([f["zone"]["encounterId"] for f in pushed],["kraken_3763"])
        self.assertEqual(marker,pushed[0]["zone"])
        self.assertEqual(p.missions["activeMissions"][hunt]["objectives"]["prereqs"]["1"]["currentCount"],1)
        self.assertFalse(any(f["cmd"]=="raiderAttacked" for f in self.channel.exchange(self.game,{"cmd":"heartbeat"})))
        view=self.call("getWorldMap",worldMapId="OceanWorld")
        zone,=[z for z in view["encounters"].values() if z.get("missionId")==hunt]
        self.assertEqual(zone["encounterId"],"kraken_3763")
        self.assertEqual(len(zone["units"]),6)
        fight=self.call("startBattleOnArmy",battleId=zone["id"],units=[])
        body=next(u for u in zone["units"] if "body" in u["unitName"])
        resources = p.player["resources"]
        limit = resources["resourceCapacity"]["oil"]
        resources["wealth"]["resources"]["oil"] = limit - 10
        damage = {str(body["id"]):99999}
        victory = self.call("advanceBattle",battleId=fight["battleId"],athd=damage,done=True)
        self.assertGreater(victory["rewards"]["amount"]["resources"]["oil"], 10)
        self.assertEqual(resources["wealth"]["resources"]["oil"], limit)
        again = self.call("advanceBattle",battleId=fight["battleId"],athd=damage,done=True)
        self.assertEqual(again["rewards"], victory["rewards"])
        reopened = server.LocalGame(self.directory)
        self.assertEqual(reopened.progress.player["resources"]["wealth"]["resources"]["oil"], limit)
        self.assertIn(zone["encounterId"],p.profile["won_encounters"][hunt])
        self.call("completeMission",missionId=hunt)
        self.assertIn(hunt,p.missions["completedMissions"])
        p.missions["completedMissions"].append("n01_SUPPLYRUN_060_seabattle")
        key="bossenc_kraken_40-59";stamp=server.now_ms()
        p.campaign.refresh(stamp,only=key)
        due=p.campaign.timers["OceanWorld/"+key]
        self.assertTrue(stamp+3*86400000-1000<=due<=stamp+8*86400000)
        self.assertTrue(p.campaign.refresh(due,only=key))
        self.assertTrue(any(z["encounterId"]=="kraken_3365" for z in p.campaign.zones("OceanWorld").values()))
        loot=p.loot_tables["loot_kraken"]["list"][0]
        self.assertEqual(loot["units"]["kraken_arm_player"]["percent"],5)
        for key,price in (("bs18_hover",75),("bs19_nt1",70)):
            sku=p.services.publish(dict(kind="unit",shopTemplate=key),stamp)
            item=p.services.listings[sku]
            unit,=item["rewards"]["units"]
            p.wallet({"currency":price})
            p.services.buy_listing(sku,sku,stamp)
            self.assertEqual(p.units[unit],1)
            self.assertEqual(len(p.unit_customization(unit)["slots"]),3)

    def test_renewable_raiders_three_wins_with_level_up_and_reconnect(self):
        self.call("startMission",missionId=server.OPENING_BATTLE)
        self.home()
        mid="p01_NEWINTRO_SQ2_010_RandomRaidersFight"
        key="lvl_03_to_04"
        token="MAIN_LAND/"+key
        self.call("startMission",missionId=mid)
        progress=self.game.progress
        progress.player["experience"]["level"]=2
        campaign=progress.campaign
        stamp=server.now_ms()
        self.assertFalse(campaign.refresh(stamp,only=key))
        progress.player["experience"]["level"]=4
        self.assertTrue(campaign.refresh(stamp,only=key))
        # Old wandering armies can fill every ordinary slot before a side
        # quest starts. Keep them on the map through all three quest wins.
        ordinary=set()
        limit=progress.levels["4"]["encounterLimits"]["mainLand"]["maxEncounterLimit"]
        for i in range(limit):
            zid=f"existing-scout-{i}"
            self.assertTrue(campaign.spawn(campaign.HOME,"rnd_raider_1sm_weak4",zid,table="lvl_01_to_02"))
            ordinary.add(zid)
        for n in range(3):
            due=campaign.timers[token]
            self.assertGreaterEqual(due-stamp,240000)
            self.assertLessEqual(due-stamp,480000)
            self.assertFalse(campaign.refresh(due-1,only=key))
            self.assertTrue(campaign.refresh(due,only=key))
            zone,=[z for z in progress.zones.values() if z.get("table")==key]
            self.assertTrue(ordinary.issubset(progress.zones))
            self.assertFalse(campaign.refresh(due,only=key))
            with patch("progression.now_ms",return_value=due):
                fight=self.call("startBattleOnArmy",battleId=zone["id"],units=[])
                self.call("advanceBattle",battleId=fight["battleId"],athd=dict(self.game.profile["pve"]["enemyHealth"]),done=True)
            stamp=due
            group="finishedMissions" if n==2 else "activeMissions"
            self.assertEqual(progress.missions[group][mid]["objectives"]["prereqs"]["0"]["currentCount"],n+1)
            if n==1:
                progress.player["experience"]["level"]=5
                self.game.save()
                self.game=server.LocalGame(self.directory)
                progress=self.game.progress
                campaign=progress.campaign
        self.assertFalse(campaign.refresh(campaign.timers[token],only=key))

    def test_explicit_swap_before_mission_and_pending_setup_on_reconnect(self):
        self.call("swapLand", landLayout="LandLayout_3")
        self.assertEqual(self.game.profile["layout"], "LandLayout_1")
        self.call("startMission", missionId=server.OPENING_BATTLE)
        self.call("scheduleMission", missionId=server.LAND_SETUP)
        pending = dict(self.game.progress.missions["pendingMissions"][server.LAND_SETUP])
        self.game = server.LocalGame(self.directory)
        self.channel = server.GameChannel()
        self.call("swapLand", landLayout="LandLayout_3")
        self.assertEqual(self.game.profile["layout"], "LandLayout_3")
        self.assertEqual(self.game.progress.missions["pendingMissions"][server.LAND_SETUP], pending)
