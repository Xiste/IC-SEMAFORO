"""Geração de demanda por volume de cada via da rede."""

import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import traci

from semaforos.cenario.configuracao import read_config
from semaforos.cenario.demanda import create_demand
from semaforos.simulacao.ambiente import SemaforosEnv
from semaforos.simulacao.execucao import load_scenario


ROOT = Path(__file__).resolve().parents[1]


class EdgeVolumeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = read_config(ROOT / "config" / "cenario.json")
        _, cls.network, _ = load_scenario(cls.config)

    def test_counts_and_reachable_destinations(self):
        config = dict(self.config)
        config["duration_seconds"] = 60
        config["demand"] = {"mode": "edge_volumes", "edge_volumes": [
            {"from_edge": "1156272393#6", "vehicles_per_hour": 360},
            {"from_edge": "1156717168", "vehicles_per_hour": 180},
        ]}
        with tempfile.TemporaryDirectory() as folder:
            path = create_demand(config, self.network, Path(folder), 11)
            trips = ET.parse(path).getroot().findall("trip")
            manifest = json.loads((Path(folder) / "demand_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(len(trips), 9)
            self.assertEqual([entry["planned_vehicles"] for entry in manifest["entries"]], [6, 3])
            departures = [float(trip.attrib["depart"]) for trip in trips]
            self.assertEqual(departures, sorted(departures))
            for trip in trips:
                origin = self.network.getEdge(trip.attrib["from"])
                destination = self.network.getEdge(trip.attrib["to"])
                self.assertTrue(self.network.getShortestPath(origin, destination, vClass="passenger")[0])

    def test_duplicate_origin_rejected(self):
        config = dict(self.config)
        config["demand"] = {"mode": "edge_volumes", "edge_volumes": [
            {"from_edge": "1156272393#6", "vehicles_per_hour": 360},
            {"from_edge": "1156272393#6", "vehicles_per_hour": 180},
        ]}
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "repetida"):
                create_demand(config, self.network, Path(folder), 11)

    def test_speed_settings_reach_sumo_including_limit_on_a_pass_through_road(self):
        config = dict(self.config)
        origin, pass_through = '1156272393#6', '1156717168'
        config['demand'] = {'mode': 'edge_volumes', 'edge_volumes': [
            {'from_edge': origin, 'vehicles_per_hour': 360, 'departure_speed_kmh': 18},
            {'from_edge': pass_through, 'vehicles_per_hour': 0, 'speed_limit_kmh': 36},
        ]}
        origin_lane = next(lane for lane in self.network.getEdge(origin).getLanes() if lane.allows('passenger'))
        pass_through_lane = next(lane for lane in self.network.getEdge(pass_through).getLanes() if lane.allows('passenger'))
        with tempfile.TemporaryDirectory() as folder:
            env = SemaforosEnv(config, Path(folder))
            try:
                env.reset(seed=11)
                trips = ET.parse(env.current_output / 'routes.rou.xml').getroot().findall('trip')
                self.assertTrue(trips)
                self.assertTrue(all(trip.get('from') == origin and float(trip.get('departSpeed')) == 5 for trip in trips))
                self.assertAlmostEqual(traci.lane.getMaxSpeed(pass_through_lane.getID()), 10)
                self.assertAlmostEqual(traci.lane.getMaxSpeed(origin_lane.getID()), origin_lane.getSpeed())
                for _ in range(20):
                    traci.simulationStep()
                    if departed := traci.simulation.getDepartedIDList():
                        self.assertAlmostEqual(traci.vehicle.getSpeed(departed[0]), 5)
                        break
                else:
                    self.fail('Nenhum veículo entrou no SUMO com a velocidade inicial configurada.')
            finally:
                env.close()

    def test_departure_speed_uses_limit_at_actual_insertion_edge(self):
        config = dict(self.config)
        config['demand'] = {'mode': 'edge_volumes', 'edge_volumes': [
            {'from_edge': '1156272393#6', 'vehicles_per_hour': 360,
             'speed_limit_kmh': 30, 'departure_speed_kmh': 40},
        ]}
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, 'acima do limite da faixa de partida'):
                create_demand(config, self.network, Path(folder), 11)

    def test_profile_destination_shares_and_vehicle_type(self):
        origin = self.network.getEdge("1156272393#6")
        exits = [edge.getID() for edge in self.network.getEdges(withInternal=False)
                 if not edge.getOutgoing() and edge.allows("passenger")
                 and self.network.getShortestPath(origin, edge, vClass="passenger")[0]]
        self.assertGreaterEqual(len(exits), 2)
        config = dict(self.config)
        config["duration_seconds"] = 100
        config["demand"] = {"mode": "edge_volumes", "edge_volumes": [{
            "from_edge": origin.getID(), "vehicles_per_hour": 360,
            "destinations": [{"to_edge": exits[0], "share": 0.75},
                             {"to_edge": exits[1], "share": 0.25}]}],
            "time_profile": [{"begin": 0, "end": 50, "multiplier": 1},
                             {"begin": 50, "end": 100, "multiplier": 3}],
            "vehicle_types": [{"id": "cars", "vClass": "passenger", "share": 1}]}
        with tempfile.TemporaryDirectory() as folder:
            path = create_demand(config, self.network, Path(folder), 11)
            root = ET.parse(path).getroot()
            trips = root.findall("trip")
            self.assertEqual(len(trips), 10)
            self.assertEqual(len([trip for trip in trips if float(trip.attrib["depart"]) < 50]), 3)
            self.assertTrue(all(trip.attrib["to"] in exits[:2] for trip in trips))
            self.assertTrue(all(trip.attrib["type"] == "cars" for trip in trips))
            self.assertEqual(root.find("vType").attrib["vClass"], "passenger")

    def test_non_finite_shares_and_flow_rates_are_rejected(self):
        config = dict(self.config)
        config["demand"] = {"mode": "edge_volumes",
                            "vehicle_types": [{"id": "car", "vClass": "passenger", "share": float("nan")}],
                            "edge_volumes": [{"from_edge": "1156272393#6", "vehicles_per_hour": 360}]}
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "proporções"):
                create_demand(config, self.network, Path(folder), 11)
        config["demand"] = {"mode": "flows", "flows": [{"from_edge": "1156272393#6",
                            "to_edge": "1156717168", "vehicles_per_hour": float("inf")}]}
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "taxa inválida"):
                create_demand(config, self.network, Path(folder), 11)


if __name__ == "__main__":
    unittest.main()
