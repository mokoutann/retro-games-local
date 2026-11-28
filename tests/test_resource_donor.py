import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from resource_import.prepare import canonical, prepare


class ResourceDonorTests(unittest.TestCase):
    def test_zip_and_external_directory_supply_derived_table_without_original(self):
        name = "unit-4.8-fields.json"
        relative = "historical-strikes/" + name
        value = {"unit": {"statusEffectImmunities": ["Breach"]}}
        row = {"kind":"table", "unitFields":{}, "sources":["BattleUnits.json"],
               "sha256":hashlib.sha256(canonical(value)).hexdigest()}
        for zipped in (False, True):
            with self.subTest(zipped=zipped), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                project = root/"pure"
                (project/"resource_import").mkdir(parents=True)
                (project/"resource_import/recipes.json").write_text(json.dumps({"files":{relative:row}}))
                files = {"old-copy/"+name:b"damaged JSON", "unrelated/"+name:b"{}"}
                old = root/("previous.zip" if zipped else "previous")
                def supply():
                    if zipped:
                        with ZipFile(old, "w") as archive:
                            for key, data in files.items():
                                archive.writestr(key, data)
                    else:
                        for key,data in files.items():
                            path = old/key
                            path.parent.mkdir(parents=True, exist_ok=True)
                            path.write_bytes(data)
                with patch("setup_client.steam_roots", return_value=[]):
                    supply()
                    with self.assertRaisesRegex(ValueError, "4.8 OBB"):
                        prepare(project, root/"windows", [old])
                    self.assertFalse((project/relative).exists())
                    files[relative] = json.dumps(value, indent=2).encode()
                    supply()
                    prepare(project, root/"windows", [old])
                    self.assertEqual(json.loads((project/relative).read_bytes()), value)
