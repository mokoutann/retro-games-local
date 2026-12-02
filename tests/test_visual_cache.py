from contextlib import redirect_stdout
from hashlib import sha1
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import chinese
import solo_server as server


class VisualCacheTests(unittest.TestCase):
    def test_restored_weapons_have_the_matching_playable_steam_recordings(self):
        units = chinese.with_history("BattleUnits",{})
        expected = {"veh_tank_mech":["mech_tank_attack1","mech_tank_attack2","mech_tank_attack3"],
                    "kraken_arm_player":["naval_kraken_arm_slam","naval_kraken_arm_sub"],
                    "boss_kraken_body_strong":["naval_kraken_head_bite","naval_kraken_head_tar"]}
        for rank in (40,50,60):
            expected[f"boss_kraken_arm_{rank}"] = expected["kraken_arm_player"]
            expected[f"boss_kraken_body_{rank}"] = expected["boss_kraken_body_strong"]
        recordings = set()
        for unit, sounds in expected.items():
            for slot, stem in zip(("primary","secondary","special"),sounds):
                name = units[unit]["weapons"][slot]["firesound"]
                self.assertEqual(name,f"unit_{stem}_01_sfx.caf")
                with wave.open(str(chinese.HISTORY/(name+".wav")),"rb") as clip:
                    pcm = clip.readframes(clip.getnframes())
                    self.assertGreater(clip.getframerate(),0)
                    self.assertTrue(any(pcm))
                    recordings.add(sha1(pcm).hexdigest())
                self.assertTrue((chinese.HISTORY/name).read_bytes().endswith(pcm))
        self.assertEqual(len(recordings),7)

    def test_shared_chinese_labels_upgrade_old_layouts_without_covering_art(self):
        def apply(file, edit):
            source = (server.ASSETS/(file+"-xib.json")).read_bytes()
            result = edit(source)
            self.assertEqual(edit(result),result)
            layout = json.loads(result)
            todo = list(layout["rootObjects"])
            nodes = {}
            while todo:
                n = todo.pop()
                nodes[n["_xibObjectId"]] = n
                todo.extend(n["children"])
            return nodes
        nodes = apply("MissionList_ItemExpanded",chinese.mission_speaker_label)
        self.assertNotIn("solo-speaker-plaque",nodes)
        label = nodes["fds-MD-oeC"]
        icon = nodes["Nkg-8Y-L7g"]
        def center(view):
            return view["frameOrigin"]["x"] + view["frameSize"]["x"]/2
        self.assertEqual(center(icon),center(label))
        self.assertEqual(label["backgroundColor"]["a"],0)
        for file in ("EnemyHUD","EnemyHUD~ipad","HUD_Enemy"):
            nodes = apply(file,chinese.enemy_caption)
            name,level = nodes["7"],nodes["5"]
            self.assertEqual(name["textAlignment"],1)
            self.assertGreaterEqual(name["frameOrigin"]["y"],0)
            self.assertLessEqual(name["frameOrigin"]["y"]+name["frameSize"]["y"],level["frameOrigin"]["y"])
        nodes = apply("TroopInfoView_newStats",chinese.troop_information)
        self.assertEqual(nodes["103"]["contentMode"],0)
        for key in ("168","260"):
            self.assertEqual(nodes[key]["backgroundColor"]["a"],1)
        self.assertLessEqual(nodes["165"]["frameOrigin"]["y"]+nodes["165"]["frameSize"]["y"],
                             nodes["168"]["frameOrigin"]["y"])
        self.assertEqual(nodes["264"]["imageResourceName"],"BN_ProgBarStandardBar.png")
        nodes = apply("ContextMenuItemResource",chinese.resource_count_label)
        label, icon = nodes["5"], nodes["6"]
        self.assertLess(icon["frameOrigin"]["x"]+icon["frameSize"]["x"],label["frameOrigin"]["x"])
        self.assertEqual(label["textAlignment"],0)
        self.assertEqual(label["frameOrigin"]["x"]+label["frameSize"]["x"],nodes["4"]["frameSize"]["x"])

    def test_launch_repairs_original_and_modified_cache_entries_without_creating_other_copies(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        state,assets = root/"state",root/"assets"
        cache = root/"Z2/cache/remoteData"
        resume = cache/"_resumeCache"
        for folder in (state,assets,resume):
            folder.mkdir(parents=True)
        self.enterContext(patch.object(chinese,"client_directory",return_value=root))
        self.enterContext(patch.object(chinese,"state_directory",return_value=state))
        self.enterContext(patch.object(chinese,"backup_directory",return_value=state))
        for file in ("BattleNations_zh-Hans.json","BattleNations_en.json"):
            (assets/file).write_text('{"guest":"Guest"}')
        alert = "ALERTS_RAW4444_0.z2raw"
        icon = "trooper_icon@2x.png"
        original = {n:(server.ASSETS/n).read_bytes() for n in sorted(chinese.ALERT_ATLAS|{icon})}
        for n,data in original.items():
            (assets/n).write_bytes(data)
        localized = "localized.png"
        expected = b"locally published art"
        (assets/localized).write_bytes(expected)
        (state/"chinese-assets.json").write_text(json.dumps({localized:sha1(expected).hexdigest()}))
        manifest = {n:{"sha":sha1(v).hexdigest()} for n,v in original.items()}
        manifest[localized] = {"sha":sha1(b"original").hexdigest()}
        (assets/"z2manifest.json").write_text(json.dumps(manifest))
        (cache/alert).write_bytes(b"")
        (resume/icon).write_bytes(original[icon])
        (assets/icon).write_bytes(b"independent primary edit")
        (cache/icon).write_bytes(b"incomplete copy")
        (cache/localized).write_bytes(b"original")
        (cache/"unknown.png").write_bytes(b"custom")
        chinese.prepare_commander("")
        self.assertEqual((cache/alert).read_bytes(),original[alert])
        self.assertEqual((assets/icon).read_bytes(),original[icon])
        self.assertEqual((cache/icon).read_bytes(),original[icon])
        self.assertEqual((cache/localized).read_bytes(),expected)
        self.assertEqual((cache/"unknown.png").read_bytes(),b"custom")
        self.assertFalse((resume/alert).exists())
        self.assertEqual((state/"visual-recovery"/sha1(b"independent primary edit").hexdigest()).read_bytes(),b"independent primary edit")
        # The shared atlas can recover from its previous verified installation
        # even when neither current copy is usable.
        (assets/alert).unlink()
        (cache/alert).write_bytes(b"damaged")
        chinese.prepare_commander("")
        self.assertEqual((assets/alert).read_bytes(),original[alert])
        self.assertEqual((cache/alert).read_bytes(),original[alert])
        # An unverified copy must not be propagated into an ordinary unit icon.
        (assets/icon).write_bytes(b"bad primary")
        (cache/icon).write_bytes(b"bad cache")
        (resume/icon).unlink()
        with redirect_stdout(StringIO()) as captured:
            chinese.prepare_commander("")
        self.assertIn(icon,captured.getvalue())
        self.assertEqual((cache/icon).read_bytes(),b"bad cache")
