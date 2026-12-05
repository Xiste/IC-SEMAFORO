"""Busca local reproduzível de planos fixos, avaliados no SUMO."""

import copy
import random
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd

from semaforos.arquivos import read_json, write_json
from semaforos.cenario.configuracao import control_parameters
from semaforos.cenario.experimental import digest
from semaforos.cenario.rede import network_programs, phase_action_spec
from semaforos.relatorios.episodios import append_episode, export_details
from semaforos.relatorios.exportacao import write_evaluation_report
from semaforos.relatorios.metricas_otimizacao import optimization_trial_columns
from semaforos.simulacao.ambiente import SemaforosEnv
from .tarefas import cancellation_requested


def propose_plan(rng, incumbent, bounds, cycles, step):
    plan = copy.deepcopy(incumbent)
    for tls in rng.sample(list(cycles), k=min(3, len(cycles))):
        durations, offset = plan[tls]
        green = bounds.get(tls, {})
        donors = [index for index, (low, _) in green.items() if durations[index] - step >= low]
        moves = [(i, j) for i in donors for j, (_, high) in green.items()
                 if i != j and durations[j] + step <= high]
        if moves:
            i, j = rng.choice(moves)
            room = min(durations[i] - green[i][0], green[j][1] - durations[j])
            delta = step * rng.randint(1, min(5, round(room / step)))
            durations[i] -= delta
            durations[j] += delta
        offset = (offset + rng.choice((-1, 1)) * rng.randint(1, 8) * step) % cycles[tls]
        plan[tls] = durations, offset
    return plan


def save_plan(source, plan, destination):
    tree = ET.parse(source)
    for logic in tree.getroot().findall('tlLogic'):
        if logic.get('id') not in plan:
            continue
        durations, offset = plan[logic.get('id')]
        logic.set('offset', str(offset))
        for phase, duration in zip(logic.findall('phase'), durations):
            phase.set('duration', str(duration))
    tree.write(destination, encoding='utf-8', xml_declaration=True)


def evaluate_plan(config, output, seed, job_output):
    env = SemaforosEnv(config, output)
    env.reference_mode = True
    try:
        env.reset(seed=seed)
        action = np.ones(len(env.action_spec), dtype=np.int64)
        done = False
        while not done and not cancellation_requested(job_output):
            _, _, done, _, _ = env.step(action)
    except InterruptedError:
        if not cancellation_requested(job_output):
            raise
        return None
    finally:
        env.close()
    if done:
        return read_json(env.current_output / 'episode_metrics.json'), env.corridor.file is not None
    return None


def run_optimization(config, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    settings = config.get('optimization', {})
    candidates = int(settings.get('candidates', 3))
    if not 1 <= candidates <= 20:
        raise ValueError('Configure entre 1 e 20 candidatos.')
    seed = config['seeds'][0]
    rng = random.Random(seed)
    source = config['network']
    config = copy.deepcopy(config)
    config['control'] = {**control_parameters(config), 'action_mode': 'phase_durations', 'gui': False}
    config['metrics'] = {**config.get('metrics', {}), 'collect_extended': False, 'collect_emissions': False,
                         'collect_resources': False, 'collect_lane_details': False}
    programs = network_programs(source)
    _, specs = phase_action_spec(config, programs)
    bounds = {}
    for spec in specs:
        if spec['kind'] == 'green':
            low, _, high = spec['durations_seconds']
            bounds.setdefault(spec['tls_id'], {})[spec['phase_index']] = (low, high)
    targets = {target['tls_id'] for target in config['targets']}
    incumbent = {
        logic.get('id'): ([float(phase.get('duration')) for phase in logic.findall('phase')],
                          float(logic.get('offset', '0')))
        for logic in ET.parse(source).getroot().findall('tlLogic') if logic.get('id') in targets
    }
    cycles = {tls: sum(durations) for tls, (durations, _) in incumbent.items()}
    trials = []
    reference = best = None
    corridor_available = False
    best_index = 0
    for index in range(candidates + 1):
        if cancellation_requested(output):
            break
        write_json(output / 'progress.json', {'completed_trials': index, 'total_trials': candidates + 1})
        trial_output = output / f'plano_{index:02d}'
        trial_output.mkdir()
        trial_config = copy.deepcopy(config)
        if index:
            plan = propose_plan(rng, incumbent, bounds, cycles, float(config['step_seconds']))
            network = trial_output / 'rede.net.xml'
            save_plan(source, plan, network)
            trial_config['network'] = str(network.resolve())
            if trial_config.get('experimental'):
                trial_config['experimental']['network_sha256'] = digest(network)
        result = evaluate_plan(trial_config, trial_output / 'episodes', seed, output)
        if result is None:
            break
        info, has_corridor = result
        if index == 0:
            reference = best = info
            corridor_available = has_corridor
        else:
            if info['demand_sha256'] != reference['demand_sha256']:
                raise ValueError('A demanda gerada mudou entre os planos da otimização.')
            if info['reward'] > best['reward']:
                incumbent, best, best_index = plan, info, index
        columns = optimization_trial_columns(config, corridor_available)
        trials.append({'trial': index, 'optimization_score': info['reward'],
                       **{column: info[column] for column in columns[2:]}})
        pd.DataFrame(trials).to_csv(output / 'optimization_trials.csv', index=False)
    metadata = {'kind': 'optimization', 'algorithm': 'Busca local', 'config': config, 'seed': seed,
                'cancelled': len(trials) < candidates + 1, 'best_trial': best_index, 'trials': trials,
                'corridor_available': corridor_available}
    if reference is None:
        write_json(output / 'summary.json', metadata)
        return metadata
    command = read_json(Path(best['episode_output']) / 'run_config.json')['sumo_command']
    shutil.copyfile(command[command.index('-n') + 1], output / 'melhor_plano.net.xml')
    rows, signals, intersections, crossings, flows = [], [], [], [], []
    append_episode(rows, signals, intersections, crossings, flows, reference, 'network_reference', seed, reference['reward'])
    append_episode(rows, signals, intersections, crossings, flows, best, 'Plano selecionado', seed, best['reward'])
    export_details(output, intersections, crossings, flows)
    return write_evaluation_report(output, rows, signals, metadata)
