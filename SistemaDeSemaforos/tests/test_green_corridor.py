import subprocess
import xml.etree.ElementTree as ET

import pytest
import traci

from semaforos.cenario.configuracao import sumo_executable
from semaforos.simulacao.corredor import GreenCorridor


@pytest.mark.parametrize('red_until, green_pairs', [(0, 1), (25, 0)])
def test_corridor_measures_two_green_crossings_only_without_stopping(tmp_path, red_until, green_pairs):
    nodes = tmp_path / 'network.nod.xml'
    nodes.write_text('''<nodes>
        <node id="a" x="0" y="0"/>
        <node id="b" x="60" y="0" type="traffic_light"/>
        <node id="c" x="120" y="0" type="traffic_light"/>
        <node id="d" x="200" y="0"/>
    </nodes>''', encoding='utf-8')
    edges = tmp_path / 'network.edg.xml'
    edges.write_text('''<edges>
        <edge id="one" from="a" to="b" name="Rondon Pacheco"/>
        <edge id="two" from="b" to="c" name="Rondon Pacheco"/>
        <edge id="three" from="c" to="d" name="Rondon Pacheco"/>
    </edges>''', encoding='utf-8')
    network = tmp_path / 'network.net.xml'
    sumo = sumo_executable()
    subprocess.run([str(sumo.with_name('netconvert' + sumo.suffix)), '-n', str(nodes), '-e', str(edges),
                    '-o', str(network)], check=True, capture_output=True)
    routes = tmp_path / 'vehicles.rou.xml'
    routes.write_text('''<routes>
        <vehicle id="v" depart="0" departSpeed="8"><route edges="one two three"/></vehicle>
    </routes>''', encoding='utf-8')
    corridor = GreenCorridor([{'tls_id': 'b', 'name': 'Primeiro'}, {'tls_id': 'c', 'name': 'Segundo'}],
                             ET.parse(network).getroot(), tmp_path)
    assert corridor.summary()['corridor_green_percent'] is None
    traci.start([str(sumo), '-n', str(network), '-r', str(routes),
                 '-a', str(corridor.file), '--no-step-log', 'true'])
    try:
        traci.trafficlight.setRedYellowGreenState('b', 'G')
        traci.trafficlight.setRedYellowGreenState('c', 'r' if red_until else 'G')
        for step in range(40):
            if step == red_until:
                traci.trafficlight.setRedYellowGreenState('c', 'G')
            traci.simulationStep()
            corridor.sample(step, step + 1, {vehicle: traci.vehicle.getSpeed(vehicle)
                                             for vehicle in traci.vehicle.getIDList()})
        assert corridor.summary() == {
            'corridor_pairs': 1,
            'corridor_green_pairs': green_pairs,
            'corridor_green_percent': 100 * green_pairs,
        }
    finally:
        traci.close()
