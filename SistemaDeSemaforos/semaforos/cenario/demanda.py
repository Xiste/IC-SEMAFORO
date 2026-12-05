"""Geração de rotas sintéticas ou fluxos informados por via."""

import subprocess
import sys
import json
import math
import random
import xml.etree.ElementTree as ET

from semaforos.cenario.configuracao import sumo_executable


ROAD_SPEED_LIMIT = 'speed_limit_kmh'
DEPARTURE_SPEED = 'departure_speed_kmh'
MOTOR_VEHICLE_CLASSES = ('passenger', 'bus', 'truck', 'delivery', 'motorcycle')


def road_speed_kmh(entry, field):
    value = entry.get(field)
    if value is None:
        return None
    label = 'Limite da via' if field == ROAD_SPEED_LIMIT else 'Velocidade inicial'
    try:
        speed = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f'{label} em {entry["from_edge"]}: informe uma velocidade em km/h.') from error
    if not math.isfinite(speed) or speed < 0 or (field == ROAD_SPEED_LIMIT and not speed):
        minimum = 'positiva' if field == ROAD_SPEED_LIMIT else 'maior ou igual a zero'
        raise ValueError(f'{label} em {entry["from_edge"]}: use uma velocidade finita e {minimum} em km/h.')
    return speed


def motor_lanes(edge):
    return [lane for lane in edge.getLanes() if any(lane.allows(vclass) for vclass in MOTOR_VEHICLE_CLASSES)]


def lane_speed_overrides(entries, edges):
    limits = {}
    for entry in entries:
        speed = road_speed_kmh(entry, ROAD_SPEED_LIMIT)
        if speed is None:
            continue
        edge_id = entry['from_edge']
        lanes = motor_lanes(edges[edge_id]) if edge_id in edges else []
        if not lanes:
            raise ValueError(f'Limite da via: trecho {edge_id} ausente ou sem faixas para veículos motorizados.')
        limits.update({lane.getID(): speed / 3.6 for lane in lanes})
    return limits


def network_with_speed_limits(source, network, demand, destination):
    if demand['mode'] != 'edge_volumes':
        return source
    edges = {edge.getID(): edge for edge in network.getEdges(withInternal=False)}
    limits = lane_speed_overrides(demand.get('edge_volumes', []), edges)
    if not limits:
        return source
    tree = ET.parse(source)
    for lane in tree.getroot().iterfind('edge/lane'):
        if lane.get('id') in limits:
            lane.set('speed', str(limits[lane.get('id')]))
    tree.write(destination, encoding='utf-8', xml_declaration=True)
    return destination


def planned_vehicle_count(vehicles_per_hour, duration_seconds):
    """Arredonda a demanda de um trecho como no gerador de viagens."""
    return math.floor(vehicles_per_hour * duration_seconds / 3600 + 0.5)


def validate_time_profile(config):
    duration = float(config["duration_seconds"])
    profile = config["demand"].get("time_profile") or [{"begin": 0, "end": duration, "multiplier": 1.0}]
    previous = 0.0
    total = 0.0
    for window in profile:
        begin, end, multiplier = (float(window[key]) for key in ("begin", "end", "multiplier"))
        if not all(math.isfinite(v) for v in (begin, end, multiplier)) or abs(begin - previous) > 1e-6 or end <= begin or end > duration or multiplier < 0:
            raise ValueError("Perfil temporal deve cobrir o horizonte sem lacunas e ter multiplicadores não negativos")
        previous = end
        total += (end - begin) * multiplier
    if abs(previous - duration) > 1e-6 or total <= 0:
        raise ValueError("Perfil deve terminar na duração do episódio e ter volume positivo")
    return profile


def validate_vehicle_types(config):
    types = config["demand"].get("vehicle_types") or [{"id": "car", "vClass": "passenger", "share": 1.0}]
    allowed = {"passenger", "bus", "truck", "delivery", "motorcycle", "bicycle"}
    if any(not isinstance(t.get("id"), str) or not t["id"].strip() for t in types) or len({t["id"] for t in types}) != len(types) or any(t.get("vClass") not in allowed or not math.isfinite(float(t.get("share", 0))) or float(t.get("share", 0)) <= 0 for t in types) or abs(sum(float(t["share"]) for t in types) - 1) > 1e-6:
        raise ValueError("Tipos de veículo exigem IDs únicos, classes válidas e proporções somando 1")
    return types


def departure_attributes(departure, origin, edges, vehicle_class):
    if not departure:
        return {'from': origin}
    start, position, via = departure['edge'], float(departure['position']), departure['via']
    path = [start, *via]
    if path[-1] != origin or any(edge not in edges or not edges[edge].allows(vehicle_class) for edge in path):
        raise ValueError(f'Início da aproximação de {origin} indisponível para {vehicle_class}')
    for source, target in zip(path, path[1:]):
        if not any(link.allows(vehicle_class) and link.getFromLane().allows(vehicle_class)
                   and link.getToLane().allows(vehicle_class)
                   for link in edges[source].getConnections(edges[target])):
            raise ValueError(f'A aproximação até {origin} não está conectada para {vehicle_class}')
    lane = next(lane for lane in edges[start].getLanes() if lane.allows(vehicle_class))
    if not math.isfinite(position) or not 0 <= position < lane.getLength():
        raise ValueError(f'Posição de partida fora da faixa em {start}')
    attributes = {'from': start}
    if position:
        attributes['departPos'] = str(position)
    if via:
        attributes['via'] = ' '.join(via)
    return attributes


def create_edge_volume_demand(config, network, output, seed, *, allow_empty=False):
    """Converte contagens por via em viagens com saídas conectadas.

    Na ausência de destino informado, a saída é sintética e sorteada entre
    bordas alcançáveis por automóveis. As partidas são espaçadas no horizonte.
    """
    entries = config["demand"].get("edge_volumes", [])
    if not entries:
        raise ValueError("Informe ao menos uma via em demand.edge_volumes")
    edges = {edge.getID(): edge for edge in network.getEdges(withInternal=False)}
    limits = lane_speed_overrides(entries, edges)
    exits = [edge for edge in edges.values() if not edge.getOutgoing() and edge.allows("passenger")]
    if not exits:
        raise ValueError("A rede não contém vias de saída para gerar destinos automáticos")
    rng = random.Random(seed)
    duration = float(config["duration_seconds"])
    profile = validate_time_profile(config)
    weights_time = [(float(item["end"]) - float(item["begin"])) * float(item["multiplier"])
                    for item in profile]
    vehicle_types = validate_vehicle_types(config)
    seen = set()
    trips = []
    manifest = []
    for index, entry in enumerate(entries):
        origin = str(entry.get("from_edge", "")).strip()
        if origin in seen:
            raise ValueError(f"Via de origem repetida: {origin}")
        seen.add(origin)
        try:
            rate = float(entry["vehicles_per_hour"])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Via {index}: informe veículos/h numérico") from error
        if origin not in edges or not edges[origin].allows("passenger"):
            raise ValueError(f"Via {index}: origem ausente ou sem permissão para automóveis: {origin}")
        if not math.isfinite(rate) or rate < 0:
            raise ValueError(f"Via {index}: veículos/h deve ser finito e não negativo")
        count = planned_vehicle_count(rate, duration)
        if count > 100000 or len(trips) + count > 100000:
            raise ValueError("Demanda acima do limite de 100000 viagens por cenário")
        fixed_exit = str(entry.get("to_edge") or "").strip()
        destination_mix = entry.get("destinations") or []
        if fixed_exit and destination_mix:
            raise ValueError(f"Via {index}: use to_edge ou destinations, não ambos")
        if fixed_exit and fixed_exit not in edges:
            raise ValueError(f"Via {index}: destino inexistente: {fixed_exit}")
        if destination_mix:
            if (any(item.get("to_edge") not in edges
                    or not math.isfinite(float(item.get("share", 0)))
                    or float(item.get("share", 0)) <= 0
                    for item in destination_mix)
                    or abs(sum(float(item["share"]) for item in destination_mix) - 1) > 1e-6):
                raise ValueError(f"Via {index}: destinos precisam existir e proporções somar 1")
            candidate_ids = [item["to_edge"] for item in destination_mix]
            destination_weights = [float(item["share"]) for item in destination_mix]
            destination_source = "weighted_user"
        elif fixed_exit:
            candidate_ids = [fixed_exit]
            destination_weights = [1.0]
            destination_source = "informed"
        else:
            candidate_ids = [edge.getID() for edge in exits]
            destination_weights = [1.0] * len(exits)
            destination_source = "synthetic_uniform_reachable_exits"
        departure = entry.get('departure')
        departure_speed = road_speed_kmh(entry, DEPARTURE_SPEED)
        available, starts = {}, {}
        if count:
            for vehicle_type in vehicle_types:
                vehicle_class = vehicle_type["vClass"]
                if not edges[origin].allows(vehicle_class):
                    raise ValueError(f"Via {index}: origem não aceita {vehicle_class}")
                start = departure_attributes(departure, origin, edges, vehicle_class)
                if departure_speed is not None:
                    lane = next(lane for lane in edges[start['from']].getLanes() if lane.allows(vehicle_class))
                    limit = limits.get(lane.getID(), lane.getSpeed())
                    maximum_kmh = limit * 3.6
                    # Aceita o valor arredondado que a tabela mostra como limite da rede.
                    if departure_speed > max(maximum_kmh, round(maximum_kmh, 1)) + 1e-9:
                        raise ValueError(f'Velocidade inicial em {origin} acima do limite da faixa de partida '
                                         f'em {start["from"]} ({limit * 3.6:g} km/h).')
                    start['departSpeed'] = str(min(departure_speed / 3.6, limit))
                starts[vehicle_type['id']] = start
                valid = [(edge_id, weight) for edge_id, weight in zip(candidate_ids, destination_weights)
                         if edge_id != origin and edges[edge_id].allows(vehicle_class)
                         and network.getShortestPath(edges[origin], edges[edge_id],
                                                     vClass=vehicle_class)[0]]
                if destination_source != "synthetic_uniform_reachable_exits" and len(valid) != len(candidate_ids):
                    raise ValueError(f"Via {index}: destino informado não é alcançável por {vehicle_class}")
                if not valid:
                    raise ValueError(f"Via {index}: não há saída alcançável para {vehicle_class}")
                available[vehicle_type["id"]] = valid
        allocated = 0
        cumulative = 0.0
        for window, weight in zip(profile, weights_time):
            cumulative += count * weight / sum(weights_time)
            in_window = math.floor(cumulative + 0.5) - allocated
            allocated += in_window
            begin, end = float(window["begin"]), float(window["end"])
            for number in range(in_window):
                vehicle_type = rng.choices(vehicle_types,
                                           weights=[float(item["share"]) for item in vehicle_types])[0]
                valid = available[vehicle_type["id"]]
                destination = rng.choices([item[0] for item in valid],
                                          weights=[item[1] for item in valid])[0]
                depart = begin + (number + 0.5) * (end - begin) / in_window
                trips.append((depart, {"id": f"via_{index}_{len(trips)}",
                                       "depart": f"{depart:.3f}", **starts[vehicle_type['id']],
                                       "to": destination, "type": vehicle_type["id"]}))
        manifest.append({"from_edge": origin, "vehicles_per_hour": rate,
                         "planned_vehicles": count, "to_edge": fixed_exit or None,
                         "destinations": destination_mix,
                         "destination_source": destination_source})
        if departure:
            manifest[-1]['departure'] = departure
        for field in (ROAD_SPEED_LIMIT, DEPARTURE_SPEED):
            if entry.get(field) is not None:
                manifest[-1][field] = float(entry[field])
    if not trips and not allow_empty:
        raise ValueError("Os volumes e a duração selecionados geram zero veículos")
    root = ET.Element("routes")
    for vehicle_type in vehicle_types:
        ET.SubElement(root, "vType", {"id": vehicle_type["id"], "vClass": vehicle_type["vClass"]})
    for _, attributes in sorted(trips, key=lambda item: item[0]):
        ET.SubElement(root, "trip", attributes)
    routes = output / "routes.rou.xml"
    ET.ElementTree(root).write(routes, encoding="utf-8", xml_declaration=True)
    (output / "demand_manifest.json").write_text(json.dumps({
        "mode": "edge_volumes", "seed": seed, "duration_seconds": duration,
        "total_planned_vehicles": len(trips), "time_profile": profile,
        "vehicle_types": vehicle_types, "entries": manifest,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return routes


def create_demand(config, network, output, seed, *, allow_empty_edge_demand=False):
    demand = config["demand"]
    routes = output / "routes.rou.xml"
    if demand["mode"] == "observed_counts":
        from .calibracao import create_calibrated_demand
        return create_calibrated_demand(config, output, seed)
    if demand["mode"] == "edge_volumes":
        return create_edge_volume_demand(config, network, output, seed, allow_empty=allow_empty_edge_demand)
    if demand["mode"] == "random":
        rate = demand["vehicles_per_hour"]
        if rate <= 0:
            raise ValueError("vehicles_per_hour deve ser positivo")
        tool = sumo_executable().parent.parent / "tools" / "randomTrips.py"
        if not tool.is_file():
            raise RuntimeError(f"randomTrips.py não encontrado: {tool}")
        result = subprocess.run([
            sys.executable, str(tool), "-n", str(config["network"]),
            "-o", str(output / "trips.trips.xml"), "--route-file", str(routes),
            "-b", "0", "-e", str(config["duration_seconds"]),
            "-p", str(3600 / rate), "--seed", str(seed),
        ], capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(f"Falha ao gerar rotas: {result.stderr[-2000:]}")
    else:
        known_edges = {edge.getID(): edge for edge in network.getEdges(withInternal=False)}
        if not demand["flows"]:
            raise ValueError("demand.flows está vazio")
        root = ET.Element("routes")
        for index, flow in enumerate(demand["flows"]):
            origin, destination = flow["from_edge"], flow["to_edge"]
            rate = float(flow["vehicles_per_hour"])
            if origin not in known_edges or destination not in known_edges or not math.isfinite(rate) or rate <= 0:
                raise ValueError(f"Fluxo {index}: vias ausentes ou taxa inválida")
            if origin == destination:
                raise ValueError(f"Fluxo {index}: origem e destino devem ser diferentes")
            path, _ = network.getShortestPath(known_edges[origin], known_edges[destination])
            if not path:
                raise ValueError(f"Fluxo {index}: não há percurso conectado de {origin} até {destination}")
            ET.SubElement(root, "flow", {
                "id": f"flow_{index}", "from": origin, "to": destination,
                "begin": "0", "end": str(config["duration_seconds"]),
                "vehsPerHour": str(rate),
            })
        ET.ElementTree(root).write(routes, encoding="utf-8", xml_declaration=True)
    return routes
