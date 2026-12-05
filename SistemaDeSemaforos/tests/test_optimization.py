import csv
from pathlib import Path
import xml.etree.ElementTree as ET

import sumolib

from semaforos.caminhos import PROJECT_ROOT
from semaforos.arquivos import write_json
from semaforos.cenario.configuracao import read_config
from semaforos.cenario.rede import phase_kind
from semaforos.experimentos.otimizacao import run_optimization
from semaforos.relatorios.metricas_otimizacao import saved_optimization_trials


def test_search_compares_a_fixed_plan_with_reference_in_sumo(tmp_path):
    config = read_config(PROJECT_ROOT / 'config/cenario.json')
    config['duration_seconds'] = 60
    config['optimization'] = {'candidates': 1}
    config['objectives']['queues'] = 0
    config['demand'] = {'mode': 'edge_volumes', 'edge_volumes': [
        {'from_edge': '1156272393#6', 'vehicles_per_hour': 360, 'speed_limit_kmh': 36},
    ]}
    config['control'] = config.pop('ppo')
    output = tmp_path / 'search'
    summary = run_optimization(config, output)
    baseline, selected = summary['runs']
    assert summary['same_planned_demand_per_seed']
    assert baseline['demand_sha256'] == selected['demand_sha256']
    assert selected['reward'] >= baseline['reward']
    assert len(summary['trials']) == 2
    with (output / 'optimization_trials.csv').open(encoding='utf-8', newline='') as file:
        trials = list(csv.DictReader(file))
    assert len(trials) == 2
    assert list(trials[0]) == [
        'trial', 'optimization_score', 'wait_vehicle_seconds',
        'active_vehicle_seconds', 'unfinished', 'pending_departure',
    ]
    for field, value in trials[0].items():
        source = 'reward' if field == 'optimization_score' else field
        assert float(value) == (0 if field == 'trial' else baseline[source])

    tls = config['targets'][0]['tls_id']
    before = ET.parse(config['network']).getroot().find(f'tlLogic[@id="{tls}"]')
    after = ET.parse(output / 'plano_01/rede.net.xml').getroot().find(f'tlLogic[@id="{tls}"]')
    assert float(before.get('offset', '0')) != float(after.get('offset'))
    phases_before, phases_after = before.findall('phase'), after.findall('phase')
    assert sum(float(p.get('duration')) for p in phases_before) == sum(float(p.get('duration')) for p in phases_after)
    assert [p.get('state') for p in phases_before] == [p.get('state') for p in phases_after]
    for previous, candidate in zip(phases_before, phases_after):
        if phase_kind(previous.get('state')) != 'green':
            assert float(previous.get('duration')) == float(candidate.get('duration'))

    best_network = sumolib.net.readNet(str(output / 'melhor_plano.net.xml'))
    lane = next(lane for lane in best_network.getEdge('1156272393#6').getLanes() if lane.allows('passenger'))
    assert lane.getSpeed() == 10
    assert not (Path(selected['episode_output']) / 'actions.csv').is_file()


def test_saved_optimization_filters_old_metrics_and_recovers_recorded_inputs(tmp_path):
    episode = tmp_path / 'plano_00' / 'episodes' / 'episode_00001'
    episode.mkdir(parents=True)
    (episode / 'corridor.add.xml').touch()
    write_json(episode / 'episode_metrics.json', {
        'active_vehicle_seconds': 20, 'corridor_green_pairs': 3, 'unfinished': 0,
        'pending_departure': 0, 'corridor_green_percent': 75,
    })
    rows = saved_optimization_trials(tmp_path, {
        'config': {'objectives': {'waiting': 1, 'queues': 0, 'travel': 1, 'corridor': 1}},
        'trials': [{'trial': 0, 'optimization_score': 1, 'wait_vehicle_seconds': 5,
                    'queue_vehicle_seconds': 8, 'arrived': 10, 'corridor_green_percent': 75}],
    })
    assert rows == [{'trial': 0, 'optimization_score': 1, 'wait_vehicle_seconds': 5,
                     'active_vehicle_seconds': 20, 'corridor_green_pairs': 3,
                     'unfinished': 0, 'pending_departure': 0}]
