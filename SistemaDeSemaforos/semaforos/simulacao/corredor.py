"""Progressão veicular nos movimentos de passagem da Rondon Pacheco."""

import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import traci

from semaforos.caminhos import PROJECT_ROOT

# Continuação da avenida após o cruzamento com a Av. Anselmo, sem nome no inventário.
ANSELMO_CONTINUATIONS = {'46711471', '261432318'}


@dataclass
class Passage:
    intersection: str
    green: bool
    stopped: bool = False


class GreenCorridor:
    def __init__(self, targets, root, output):
        self.file = None
        self.pairs = self.green_pairs = 0
        self.previous = {}
        self.last_entries = set()
        self.detectors = {}
        names = {target['tls_id']: target['name'] for target in targets}
        if len(set(names.values())) < 2:
            return
        inventory = json.loads((PROJECT_ROOT / 'dados/auditoria/nomes_vias_osm.json').read_text(encoding='utf-8'))
        corridor_ways = ANSELMO_CONTINUATIONS | {
            way for way, info in inventory['ways'].items() if 'rondon pacheco' in info.get('name', '').casefold()
        }
        self.edges = {
            edge.get('id') for edge in root.findall('edge')
            if ('rondon pacheco' in edge.get('name', '').casefold()
                or edge.get('id').lstrip('-').split('#', 1)[0] in corridor_ways)
        }
        links = {}
        for connection in root.findall('connection'):
            tls, via = connection.get('tl'), connection.get('via')
            if (tls in names and via and connection.get('dir') == 's'
                    and connection.get('from') in self.edges and connection.get('to') in self.edges):
                links.setdefault(via, set()).add((tls, int(connection.get('linkIndex'))))
        additional = ET.Element('additional')
        for lane, owners in links.items():
            if len(owners) != 1:
                continue
            tls, index = next(iter(owners))
            detector = f'corridor_{len(self.detectors)}'
            self.detectors[detector] = (tls, index, names[tls])
            ET.SubElement(additional, 'inductionLoop', id=detector, lane=lane, pos='0',
                          file='corridor_detectors.xml')
        if len({data[2] for data in self.detectors.values()}) < 2:
            self.detectors.clear()
            return
        self.file = output / 'corridor.add.xml'
        ET.ElementTree(additional).write(self.file, encoding='utf-8', xml_declaration=True)

    def sample(self, start, end, speeds):
        if not self.detectors:
            return 0
        teleported = set(traci.simulation.getStartingTeleportIDList())
        entries = set()
        passages = []
        states = {}
        for detector, (tls, index, intersection) in self.detectors.items():
            for vehicle, _, time, _, _ in traci.inductionloop.getVehicleData(detector):
                if time < start or time > end or vehicle in teleported:
                    continue
                entry = (time, detector, vehicle)
                entries.add(entry)
                if entry in self.last_entries:
                    continue
                if tls not in states:
                    states[tls] = traci.trafficlight.getRedYellowGreenState(tls)
                passages.append((time, vehicle, intersection, states[tls][index] in 'Gg'))
        self.last_entries = entries

        for vehicle, passage in self.previous.items():
            if vehicle in speeds and speeds[vehicle] < 0.1:
                passage.stopped = True
        for vehicle in teleported:
            self.previous.pop(vehicle, None)

        successful = 0
        for _, vehicle, intersection, green in sorted(passages):
            prior = self.previous.get(vehicle)
            if prior and prior.intersection != intersection:
                self.pairs += 1
                successful += prior.green and green and not prior.stopped
            elif prior:
                green = green and prior.green and not prior.stopped
            self.previous[vehicle] = Passage(intersection, green, speeds.get(vehicle, 0.1) < 0.1)

        for vehicle in list(self.previous):
            road = traci.vehicle.getRoadID(vehicle) if vehicle in speeds else ''
            if road not in self.edges and not road.startswith(':'):
                del self.previous[vehicle]
        self.green_pairs += successful
        return successful

    def summary(self):
        return {
            'corridor_pairs': self.pairs,
            'corridor_green_pairs': self.green_pairs,
            'corridor_green_percent': 100 * self.green_pairs / self.pairs if self.pairs else None,
        }
