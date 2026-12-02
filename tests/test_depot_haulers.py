import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solo_server as server


class HaulerTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server, "prepare_layout_aliases"))
        self.reconnect()
        self.game.profile["layout"] = "LandLayout_3"
        self.game.profile.pop("world")
        self.game.save()
        self.reconnect()
        self.game.progress.wallet({"money": 1000, "resources": {"stone": 100}})
        for entity_id in (712, 713):
            self.call("createBuildingWithMods", id=entity_id, type="comp_res_resourcedepot",
                      createdAt=1, x=-40, y=32)
            self.call("collectConstructionWithMods", id=entity_id)
            self.assertIn(str(entity_id), self.game.progress.entities)
        self.initial_workers = self.home()["population"]["allocatedPopulation"]

    def reconnect(self):
        self.game = server.LocalGame(self.directory)
        self.channel = server.GameChannel()
        self.request = 0

    def call(self, command, **data):
        self.request += 1
        frame = dict(cmd=command, req=self.request, ses="depot", to="bn-building", data=data)
        return self.channel.exchange(self.game, frame)[0]["data"]

    def home(self):
        return self.call("retrieveMyLandPossiblyCompressed")["u"]["player"]

    def assign(self, depot, count):
        return self.call("assignHaulers", id=depot, numHauler=count)

    def test_counts_per_depot_and_population_survive_restart(self):
        self.assign(712, 3)
        self.assign(713, 2)
        self.assign(712, 3)
        self.reconnect()
        home = self.home()
        self.assertEqual(home["entities"]["712"]["c"]["Depot"]["haulersAssigned"], 3)
        self.assertEqual(home["entities"]["713"]["c"]["Depot"]["haulersAssigned"], 2)
        self.assertEqual(home["population"]["allocatedPopulation"], self.initial_workers + 5)
        self.assign(712, 1)
        self.call("sellBuildingWithMods", id=713)
        self.reconnect()
        self.assertEqual(self.home()["population"]["allocatedPopulation"], self.initial_workers)
        self.assertNotIn("713", self.home()["entities"])
        self.assign(712, 0)
        self.assertEqual(self.home()["population"]["allocatedPopulation"], self.initial_workers - 1)

    def test_old_assignment_cannot_overwrite_new_assignment_after_reconnect(self):
        self.assign(712,3)
        old = self.request
        self.assign(712,1)
        self.reconnect()
        self.request = old - 1
        self.assertEqual(self.assign(712,3)["status"],"success")
        self.assertEqual(self.home()["entities"]["712"]["c"]["Depot"]["haulersAssigned"],1)
        self.assertEqual(self.home()["population"]["allocatedPopulation"],self.initial_workers+1)

    def test_old_save_limits_and_retry_after_later_edit(self):
        old = json.loads(self.game.path.read_bytes())
        old["world"]["player"]["entities"]["712"]["c"].pop("Depot", None)
        self.game.path.write_text(json.dumps(old), encoding="utf8")
        self.reconnect()
        self.assertEqual(self.home()["entities"]["712"]["c"]["Depot"]["haulersAssigned"], 0)
        self.assign(712, 2)
        original_request = self.request
        self.assign(712, 1)
        self.request = original_request - 1
        self.assign(712, 2)
        self.request += 10
        pop = self.game.progress.player["population"]
        pop["currentPopulation"] = pop["allocatedPopulation"]
        for depot, count in ((712, 2), (712, 6), (712, -1), (712, True), (712, 1.5),
                             (712, "4"), (712, None), (999999, 1), (572, 1)):
            self.assertFalse(self.assign(depot, count)["success"])
        self.assertEqual(self.home()["entities"]["712"]["c"]["Depot"]["haulersAssigned"], 1)
        self.assertEqual(pop["allocatedPopulation"], self.initial_workers + 1)
