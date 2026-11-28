"""Check the 4.7.1 battle animation files consumed by the Windows renderer."""
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from boss_assets import HISTORY, historical, sync_cached_asset, with_history
from client_paths import client_directory


class HistoricalAnimationTests(unittest.TestCase):
    def test_all_encounter_and_unit_portraits_resolve_to_game_images(self):
        assets = client_directory() / "assets"
        def table(name):
            return with_history(name,json.loads((assets/(name+".json")).read_bytes()))
        def image_exists(reference):
            name = reference.removeprefix("bundle://")
            return any((folder/file).is_file() for folder in (HISTORY,assets)
                       for file in (name,name+"@2x.png",name+".png"))
        encounters = [v for name in ("BattleEncounters","BSEncounters","NavalEncounters")
                      for v in table(name)["armies"].values()]
        icons = {v["icon"] for v in encounters}
        self.assertEqual(len(encounters),5377 + 574)
        self.assertEqual(len(icons),105)
        for icon in icons:
            self.assertTrue(image_exists(icon),icon)
        units = table("BattleUnits")
        for kind,unit in units.items():
            for field in ("icon","backIcon"):
                if icon := unit.get(field):
                    self.assertTrue(image_exists(icon),(kind,field,icon))
        donor = units["veh_tank_heavy"]
        for field in ("icon","frontIdleAnimation","backIdleAnimation","backIcon"):
            self.assertEqual(units["veh_flametank_heavy"][field], donor[field])

    def test_old_mission_and_reward_cache_cannot_hide_new_configuration(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            assets=root/"assets"
            cache=root/"Z2/cache/remoteData"
            (cache/"_resumeCache").mkdir(parents=True)
            unrelated=cache/"Compositions.json"
            unrelated.write_bytes(b"original")
            for name in ("Missions.json","RewardTables.json"):
                for folder in (cache,cache/"_resumeCache"):
                    (folder/name).write_bytes(b"old")
                sync_cached_asset(assets,name,b"merged")
                sync_cached_asset(assets,name,b"merged")
                self.assertTrue(all((folder/name).read_bytes()==b"merged" for folder in (cache,cache/"_resumeCache")))
            sync_cached_asset(assets,"BattleUnits.json",b"units")
            self.assertFalse((cache/"BattleUnits.json").exists())
            self.assertEqual(unrelated.read_bytes(),b"original")

    def test_historical_entries_use_native_combat_field_types(self):
        for ability in historical("BattleAbilities").values():
            area = ability["stats"].get("damageArea")
            if area is not None:
                self.assertIsInstance(area["data"], list)
                for cell in area["data"]:
                    self.assertIn("pos", cell)
        for unit in historical("BattleUnits").values():
            for rank in unit["stats"]:
                if "prereqsForLevel" in rank:
                    level = rank["prereqsForLevel"]["prereq"]
                    self.assertEqual(level["_t"], "LevelPrereqConfig")
                    self.assertIsInstance(level["level"], int)
                for field in ("armorDamageMods", "damageMods"):
                    self.assertNotIn("Depthcharge", rank[field])
                resources = rank.get("levelUpCost", {}).get("resources", {})
                self.assertFalse(set(resources) & {"gears", "widgets", "laurels"})

    def test_clips_fit_legacy_buffers_and_all_weapon_cues_resolve(self):
        clips = {}
        groups = historical("AnimationPacks")["animationPacks"]
        for pack in groups:
            metadata = json.loads((HISTORY / (pack+"_Metadata.json")).read_bytes())
            texture = (HISTORY / (pack+"_0.z2raw")).read_bytes()
            _, width, height, texture_format = struct.unpack_from("<4I",texture)
            self.assertEqual((texture_format,len(texture)),(4,16+width*height*2))
            data = (HISTORY / (pack+"_Timeline.bin")).read_bytes()
            version, flags, clip_count, vertex_total = struct.unpack_from("<HBHH",data)
            self.assertEqual((version,flags,clip_count),(8,0,len(metadata["animationNames"])))
            offset, vertices = 7, 0
            for expected in metadata["animationNames"]:
                raw_name, atlas, count, alpha, reserved = struct.unpack_from("<256sHHBB",data,offset)
                name = raw_name.rstrip(b"\0").decode("ascii")
                self.assertEqual((name,atlas,reserved),(expected,0,0))
                self.assertIn(alpha,(0,1))
                self.assertNotIn(name,clips)
                vertices += count
                self.assertEqual(count%4,0)
                offset += 262 + count*(12 if alpha else 8)
                left,right,top,bottom,frames = struct.unpack_from("<4hH",data,offset)
                self.assertGreater(right,left)
                self.assertGreater(bottom,top)
                offset += 10
                for _ in range(frames):
                    length,flags = struct.unpack_from("<HB",data,offset)
                    self.assertEqual((length%6,flags),(0,0))
                    indices = struct.unpack_from(f"<{length}H",data,offset+3)
                    if indices:  # The submerged tentacle has fully transparent frames.
                        self.assertLess(max(indices),count)
                    offset += 3+length*2
                duration, = struct.unpack_from("<I",data,offset)
                sequence = struct.unpack_from(f"<{duration}H",data,offset+4)
                self.assertLess(max(sequence),frames)
                offset += 4+duration*2
                clips[name] = duration
            self.assertEqual((offset,vertices),(len(data),vertex_total))
        # 4.8's summoned units and scripted opponents also reuse 4.7.1 clips.
        # Read their real frame counts from the original timeline index.
        native_counts={}
        assets=client_directory()/"assets"
        raider_weapons = with_history("BattleUnits", json.loads((assets/"BattleUnits.json").read_bytes()))[
            "s_raider_boomboom_55"]["weapons"]
        raider_pack = "s_raider_boomboom_55_RAW4444"
        same_unit_clips = json.loads((assets/(raider_pack+"_Metadata.json")).read_bytes())["animationNames"]
        raider_clips = {weapon[side] for weapon in raider_weapons.values()
                        for side in ("frontattackAnimation", "backattackAnimation")}
        self.assertEqual(raider_clips, {"s_raider_boomboom_55_front_attack1", "s_raider_boomboom_55_back_attack"})
        self.assertTrue(raider_clips.issubset(same_unit_clips))
        needs={weapon[side] for unit in historical("BattleUnits").values()
               for weapon in unit.get("weapons",{}).values()
               for side in ("frontattackAnimation","backattackAnimation")} - clips.keys()
        needs.update(raider_clips)
        for pack in json.loads((assets/"AnimationPacks.json").read_bytes())["animationPacks"]:
            metadata=json.loads((assets/(pack+"_Metadata.json")).read_bytes())
            if not needs.intersection(metadata["animationNames"]):
                continue
            data=(assets/(pack+"_Timeline.bin")).read_bytes()
            version=struct.unpack_from("<H",data)[0]
            self.assertIn(version,(4,6,8))
            for expected in needs.intersection(metadata["animationNames"]):
                offset=data.index(expected.encode("ascii").ljust(256,b"\0"))
                count=struct.unpack_from("<H",data,offset+258)[0]
                stride=10 if version==4 else 12 if version==8 and data[offset+260] else 8
                offset+=(262 if version==8 else 260)+count*stride
                frames=struct.unpack_from("<H",data,offset+8)[0]
                if version==4:
                    native_counts[expected]=frames
                    continue
                offset+=10
                for _ in range(frames):
                    length=struct.unpack_from("<H",data,offset)[0]
                    offset+=3+length*2
                duration=struct.unpack_from("<I",data,offset)[0]
                native_counts[expected]=duration
        durations=native_counts | clips
        for weapon in raider_weapons.values():
            for side in ("frontattackAnimation", "backattackAnimation"):
                self.assertLess(max(weapon["firesoundFrame"], weapon["damageAnimationDelay"]), durations[weapon[side]])
        used=set()
        for unit in historical("BattleUnits").values():
            used.update([unit["frontIdleAnimation"],unit["backIdleAnimation"]])
            if unit.get("deathAnimationName") in clips:
                used.add(unit["deathAnimationName"])
            for weapon in unit.get("weapons",{}).values():
                for side in ("frontattackAnimation","backattackAnimation"):
                    clip=weapon[side]
                    self.assertLess(max(weapon.get("firesoundFrame",0),weapon.get("damageAnimationDelay",0)),durations[clip])
                    used.add(clip)
        self.assertEqual(set(clips)-used,{"boss_kraken_arm_hit"})
        self.assertEqual((len(clips),sum(clips.values())),(39,3440))

    def test_upgrade_from_depot_with_old_animation_bindings(self):
        old={"air_assaultcraft":{"frontIdleAnimation":"air_helicopter_new_front_idle"},"s_trooper":{"icon":"original"}}
        updated=with_history("BattleUnits",old)
        self.assertEqual(updated["air_assaultcraft"]["frontIdleAnimation"],"air_assaultcraft_front_idle")
        self.assertEqual(updated["s_trooper"],old["s_trooper"])
        packs={"animationPacks":["original"],"placeholderOverrides":{"original":"placeholder"}}
        merged=with_history("AnimationPacks",packs)
        self.assertEqual(with_history("AnimationPacks",merged),merged)
        self.assertEqual(merged["animationPacks"][0],"original")
        self.assertEqual(merged["placeholderOverrides"],packs["placeholderOverrides"])

