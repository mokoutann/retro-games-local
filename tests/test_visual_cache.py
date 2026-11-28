from contextlib import redirect_stdout
from hashlib import sha1
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import chinese
import solo_server as server


class VisualCacheTests(unittest.TestCase):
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
        for key in ("168","260"):
            self.assertEqual(nodes[key]["backgroundColor"]["a"],0)
        self.assertLessEqual(nodes["165"]["frameOrigin"]["y"]+nodes["165"]["frameSize"]["y"],
                             nodes["168"]["frameOrigin"]["y"])
        self.assertEqual(nodes["264"]["imageResourceName"],"BN_ProgBarStandardBar.png")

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
