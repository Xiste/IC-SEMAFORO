"""Interface de simulação e otimização semafórica no SUMO.

Inicie com: streamlit run interface.py
"""
from semaforos.caminhos import PROJECT_ROOT

import json
from pathlib import Path

import pandas as pd
import streamlit as st
import sumolib

from semaforos.cenario.configuracao import control_parameters, read_config, with_detailed_metrics
from semaforos.cenario.ciclos import adjusted_programs, include_adjusted_times, save_adjusted_network
from semaforos.cenario.demanda import DEPARTURE_SPEED, ROAD_SPEED_LIMIT, motor_lanes
from semaforos.cenario.demanda import planned_vehicle_count
from semaforos.cenario.rede import network_programs, phase_action_spec
from semaforos.apresentacao.sinais import signal_presentation
from semaforos.arquivos import read_json
from semaforos.experimentos.tarefas import start_job as launch_job, saved_jobs, job_state
from semaforos.apresentacao.diagnostico import render_diagnostics
from semaforos.apresentacao.layout import (
    RESULTS_TAB, TRAINING_TAB, configuration_summary, friendly_configuration_error, page_header,
    preparation_summary, select_workflow_tab, workflow_navigation, SETUP_TAB,
)
from semaforos.apresentacao.estudos import load_study_configuration
from semaforos.apresentacao.resultados import (
    duration_label, execution_label, optimization_signal_times, render_execution_results,
)
from semaforos.apresentacao.vias import identify_roads
from semaforos.apresentacao.estado import configuration_key
from semaforos.relatorios.metricas_otimizacao import saved_optimization_trials
from semaforos.apresentacao.treinamento import adaptive_limits_editor
from semaforos.simulacao.janela import measurement_window
from semaforos.cenario.pedestres import crossing_routes
from semaforos.cenario.experimental import prepare_or_reuse, validate_experimental, intersection_names
from semaforos.relatorios.catalogos import sumo_options, traci_getters, parameter_rows, metric_rows
from semaforos.relatorios.legendas import parameter_legend, metric_legend, metric_column_label, metric_legend_rows, portuguese_metric_table, SUMO_CATEGORIES


ROOT = PROJECT_ROOT
DEFAULT = ROOT / "config" / "cenario_rede_corrigida.json"
RESULTS = ROOT / "resultados"


@st.cache_data(show_spinner=False)
def installed_catalogs():
    version, options = sumo_options()
    return version, options, traci_getters()


def downloadable_table(rows, name, label):
    table = pd.DataFrame(rows)
    st.dataframe(table, hide_index=True, width="stretch", column_config={
        name: st.column_config.Column(metric_column_label(name), help=metric_legend(name)[1]) for name in table.columns})
    st.download_button(label, table.to_csv(index=False).encode("utf-8-sig"),
                       file_name=name, mime="text/csv", key=name)


def config_help(name):
    return parameter_legend(name)[1]


def render_result_metrics(path, key):
    try:
        table = pd.read_csv(path)
    except (pd.errors.EmptyDataError, pd.errors.ParserError, OSError):
        st.caption("A tabela está sendo gravada; aguarde a próxima atualização.")
        return
    st.dataframe(table, hide_index=True, width="stretch", column_config={
        name: st.column_config.Column(metric_column_label(name), help=metric_legend(name)[1])
        for name in table.columns})
    legend = pd.DataFrame(metric_legend_rows(table.columns))
    with st.expander(f"Legenda em português — {path.name}"):
        st.dataframe(legend, hide_index=True, width="stretch")
        st.download_button("Exportar legenda das colunas (.csv)", legend.to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"{path.stem}_legenda_pt.csv", mime="text/csv", key=f"{key}_legend")
    st.download_button("Exportar métricas em português (.csv)",
                       portuguese_metric_table(table).to_csv(index=False).encode("utf-8-sig"),
                       file_name=f"{path.stem}_pt.csv", mime="text/csv", key=f"{key}_pt")


@st.cache_data(show_spinner=False)
def road_options(network_path, target_ids):
    network_data = sumolib.net.readNet(network_path)
    edges = network_data.getEdges(withInternal=False)
    ids = sorted(edge.getID() for edge in edges if edge.allows("passenger")
                 and any(destination.allows('passenger') for destination in edge.getOutgoing()))
    exits = sorted(edge.getID() for edge in edges if not edge.getOutgoing() and edge.allows("passenger"))
    approaches = {connection[0].getEdge()
                  for light in network_data.getTrafficLights() if light.getID() in target_ids
                  for connection in light.getConnections()
                  if connection[0].getEdge().allows("passenger")}
    controlled_nodes = {edge.getToNode().getID() for edge in approaches}
    incoming = sorted(edge.getID() for edge in approaches if edge.getFromNode().getID() not in controlled_nodes)
    return ids, exits, incoming


@st.cache_data(show_spinner=False)
def road_details(network_path, targets, names_version=0):
    network_data = sumolib.net.readNet(network_path)
    names_file = ROOT / "dados/auditoria/nomes_vias_osm.json"
    osm_names = json.loads(names_file.read_text(encoding="utf-8"))["ways"] if names_file.exists() else {}
    details = identify_roads(network_data, targets, osm_names)
    for edge in network_data.getEdges(withInternal=False):
        lanes = motor_lanes(edge)
        if lanes:
            details[edge.getID()]['network_speed_kmh'] = round(min(lane.getSpeed() for lane in lanes) * 3.6, 1)
    return details


def road_labels(network_path, targets, names_version=0):
    return {edge: info['label'] for edge, info in road_details(network_path, targets, names_version).items()}


@st.cache_data(show_spinner=False)
def map_pedestrian_routes(network_path, version, targets):
    return crossing_routes(network_path, [{'tls_id': tls, 'name': name} for tls, name in targets])




def start_job(command, config):
    st.session_state.job = launch_job(config, command, RESULTS)
    select_workflow_tab(RESULTS_TAB)


st.set_page_config(page_title="Semáforos Rondon Norte", layout="wide")
page_header()
setup_tab, training_tab, results_tab, advanced_tab = workflow_navigation()
jobs = [job for job in saved_jobs(RESULTS)
        if (read_json(job['folder'] / 'job.json') or {}).get('command') in ('optimize', 'run-reference', 'validate-demand')]
show_results = st.session_state.ui_default_tab == RESULTS_TAB

with results_tab:
    if show_results and jobs:
        by_path = {str(job['folder']): job for job in jobs}
        current = st.session_state.get('job')
        current_path = str(current['folder']) if current else ''
        if current_path not in by_path:
            current_path = next(iter(by_path))
        st.session_state['results_execution'] = current_path

        def follow_execution(entries):
            st.session_state.job = entries[st.session_state['results_execution']]

        followed = st.selectbox('Execução', list(by_path), format_func=execution_label,
                                key='results_execution', on_change=follow_execution, args=(by_path,))
        st.session_state.job = by_path[followed]
        job = st.session_state.job

        def load_execution_draft(path):
            if error := load_study_configuration(path):
                st.session_state['results_load_error'] = error
            else:
                select_workflow_tab(SETUP_TAB)

        st.button('Carregar configurações desta execução',
                  help='Usa a configuração salva como um novo rascunho em Cenário e tráfego.',
                  on_click=load_execution_draft, args=(job['folder'] / 'cenario.json',))
        if error := st.session_state.pop('results_load_error', None):
            st.error(error)
    elif show_results:
        st.session_state.pop('job', None)
    current_results = st.container()

with setup_tab:
    source = st.session_state.get('study_source')
    if source and source['kind'] in ('duplicate', 'recovered'):
        prefix = 'Cópia de ' if source['kind'] == 'duplicate' else ''
        st.caption(f"Rascunho: {prefix}{source['label']}")
    base = st.session_state.get('loaded_config') or read_config(DEFAULT)
    wanted_names = set(intersection_names())
    joint = True
    experimental_ready = False
    preparation_status = st.empty()
    if st.session_state.get('configuration_focus') == 'scenario':
        st.session_state.pop('configuration_focus', None)
    try:
        prepared = st.session_state.get('experimental_config', {})
        if {t['name'] for t in prepared.get('targets', [])} != wanted_names:
            with preparation_status.container(), st.spinner('Preparando a rede…'):
                prepared, rows, _ = prepare_or_reuse(base, RESULTS)
                prepared['duration_seconds'] = base['duration_seconds']
                st.session_state.experimental_config = prepared
                st.session_state.experimental_rows = rows
        selected_rows = validate_experimental(prepared)
        base = prepared
        experimental_ready = True
    except Exception as error:
        with preparation_status.container():
            st.error(f'Não foi possível preparar a rede. {friendly_configuration_error(error)}')
            st.button('Tentar novamente', on_click=lambda: st.session_state.pop('experimental_config', None))
        if base.get('experimental'):
            base = read_config(DEFAULT)
    if experimental_ready and base['experimental']['method'] == 'serial_links_v1':
        st.warning('Este cenário salvo usa atendimento serial antigo. Abra um cenário novo para editar ciclos com movimentos agrupados.')
    network = str(base["network"])
    plans = str(base["plans"])

import copy
limits_config = copy.deepcopy(base)
limits_config['control'] = {**control_parameters(base), 'action_mode': 'phase_durations'}
programs = network_programs(network)
selected_specs = phase_action_spec(limits_config, programs)[1]
max_yellow = max(s['durations_seconds'][1] for s in selected_specs if s['kind'] == 'yellow')
max_clearance = max(s['durations_seconds'][1] for s in selected_specs if s['kind'] == 'all_red')
maximum_cycle = float(control_parameters(base).get('maximum_cycle_seconds', 3600))
warmup_seconds = float(base.get('measurement', {}).get('warmup_seconds', 0))

@st.fragment
def traffic_configuration():
    focus = st.session_state.get('configuration_focus')
    focus_object = None
    if focus in ('roads', 'pedestrians', 'signals', 'duration'):
        st.session_state.pop('configuration_focus', None)
        focus_object = st.session_state.pop('configuration_focus_object', None)
    duration_column, pedestrian_controls, filter_controls = st.columns(3)
    default_duration = int(base['duration_seconds'])
    entered_duration = duration_column.number_input('Duração da simulação (segundos)', min_value=1,
        value=default_duration, step=1, key=configuration_key('Duração da simulação (segundos)'))
    duration_incomplete = entered_duration is None
    duration = default_duration if duration_incomplete else entered_duration
    duration_error = None
    if duration_incomplete:
        duration_error = 'Preencha a duração da simulação em segundos.'
    elif duration <= warmup_seconds:
        duration_error = f'A duração da simulação precisa superar os {warmup_seconds:g} s de aquecimento do cenário.'
    if duration_error:
        st.warning(duration_error)
    if base['demand']['mode'] != 'edge_volumes' and st.session_state.get('loaded_config'):
        st.caption('Informe os volumes por via no mapa. A quantidade total da execução antiga não é distribuída automaticamente entre as vias.')
    if base['demand'].get('time_profile'):
        st.caption('O estudo salvo usava uma distribuição por período. Novas execuções deste rascunho usam o volume por hora de cada via durante todo o episódio.')
    road_table = None
    pedestrian_table = None
    pedestrian_enabled = False
    if not joint or experimental_ready:
        try:
            edge_ids, _, incoming_ids = road_options(network, tuple(t['tls_id'] for t in base['targets']))
            by_edge = {row['from_edge']: row for row in base['demand'].get('edge_volumes', [])}
            initial = [by_edge.get(edge, {'from_edge': edge, 'vehicles_per_hour': 0., 'to_edge': ''}) for edge in edge_ids]
            names_file = ROOT / 'dados/auditoria/nomes_vias_osm.json'
            details = road_details(network, tuple((t['tls_id'], t['name']) for t in base['targets']),
                names_file.stat().st_mtime_ns if names_file.exists() else 0)
            ped_routes = map_pedestrian_routes(network, Path(network).stat().st_mtime_ns,
                tuple((t['tls_id'], t['name']) for t in base['targets']))
            saved_pedestrians = {(row['intersection'], row['from_edge'], row['to_edge']): row['persons_per_hour']
                                 for row in base.get('pedestrians', {}).get('flows', [])}
            defaults = [{**row, 'persons_per_hour': saved_pedestrians.get((row['intersection'], row['from_edge'], row['to_edge']), 0.)}
                        for row in ped_routes]
            from semaforos.apresentacao.mapa_configuracao import render_configuration_map
            road_table, pedestrian_table, pedestrian_enabled = render_configuration_map(
                base, initial, details, incoming_ids, defaults,
                duration=None if duration_incomplete else duration, focus=focus, focus_object=focus_object,
                pedestrian_controls=pedestrian_controls, filter_controls=filter_controls)
        except Exception as error:
            st.error(friendly_configuration_error(error))
    if road_table is not None:
        rates = pd.to_numeric(road_table["vehicles_per_hour"], errors="coerce").fillna(0)
        active_entries = int(rates.gt(0).sum())
        status = 'pedestres ativados' if pedestrian_enabled else 'pedestres desativados'
        entries_label = 'entrada com fluxo' if active_entries == 1 else 'entradas com fluxo'
        shown_duration = f'{duration:g} s' if not duration_error else 'duração a conferir'
        st.caption(f'{shown_duration} · {active_entries} {entries_label} · {status}')
        if not active_entries and not pedestrian_enabled:
            st.caption('Preencha o volume de pelo menos uma entrada para simular.')
    st.session_state['traffic_configuration_values'] = {
        'road_table': road_table,
        'pedestrian_table': pedestrian_table,
        'pedestrian_enabled': pedestrian_enabled,
        'duration': duration,
        'duration_error': duration_error,
    }

with setup_tab:
    traffic_configuration()
traffic_values = st.session_state['traffic_configuration_values']
(road_table, pedestrian_table,
 pedestrian_enabled, duration, duration_error) = (
    traffic_values[name] for name in (
        'road_table', 'pedestrian_table',
        'pedestrian_enabled', 'duration', 'duration_error'))

with training_tab:
    training_focus = st.session_state.get('configuration_focus')
    training_focus_object = {}
    if training_focus in ('seeds', 'objectives', 'green_limits'):
        st.session_state.pop('configuration_focus', None)
        training_focus_object = st.session_state.pop('configuration_focus_object', {})
    candidates = st.number_input('Quantidade de planos candidatos', min_value=1, max_value=20,
                                 value=int(base.get('optimization', {}).get('candidates', 3)),
                                 key=configuration_key('optimization_candidates'))
    st.caption('A busca simula os tempos iniciais e os candidatos com a mesma demanda e semente.')
    can_coordinate = len({target['name'] for target in base['targets']}) > 1
    default_weights = {'waiting': 1.0, 'queues': 1.0, 'travel': 1.0, 'corridor': float(can_coordinate)}
    weights = {**default_weights, **base.get('objectives', {})}
    weights['corridor'] = weights['corridor'] if can_coordinate else 0.0
    w_wait = w_queue = w_travel = 1.0
    w_corridor = default_weights['corridor']
    start_training_controls = st.container()
    phase_table = None
    with st.expander("Configurações avançadas", expanded=training_focus in ('seeds', 'objectives', 'green_limits')):
        if experimental_ready:
            with st.expander('Limites de verde da otimização', expanded=training_focus == 'green_limits'):
                target_names = {t['tls_id']: t['name'] for t in base['targets']}
                crossing_key = configuration_key('green_limits_crossing')
                focused_crossing = target_names.get(training_focus_object.get('tls_id'))
                if focused_crossing:
                    st.session_state[crossing_key] = focused_crossing
                crossing = st.selectbox('Cruzamento para ajustar limites', list(dict.fromkeys(target_names.values())),
                                        key=crossing_key)
                names_file = ROOT / 'dados/auditoria/nomes_vias_osm.json'
                details = road_details(network, tuple(target_names.items()),
                    names_file.stat().st_mtime_ns if names_file.exists() else 0)
                labels = {edge: info['reference'] + ' · ' + (info['street'] or 'Nome não cadastrado')
                          for edge, info in details.items()}
                phase_table = adaptive_limits_editor(base, selected_specs, labels, key=f'adaptive_limits_{network}',
                                                     selected_crossing=crossing, map_only=True)
        st.caption("A semente torna a busca reproduzível. Os pesos indicam quais objetivos a busca prioriza.")
        seed = st.number_input("Semente", min_value=0, value=int(base["seeds"][0]), help=config_help("seeds"), key=configuration_key('Semente'))
        custom_weights = st.checkbox('Personalizar pesos do objetivo', value=weights != default_weights, key=configuration_key('Personalizar pesos do objetivo'))
        if custom_weights:
            w_wait = st.number_input("Prioridade: espera", min_value=0.0, value=float(weights['waiting']), step=0.1, help=config_help("objectives.waiting"), key=configuration_key('Prioridade: espera'))
            w_queue = st.number_input("Prioridade: filas", min_value=0.0, value=float(weights['queues']), step=0.1, help=config_help("objectives.queues"), key=configuration_key('Prioridade: filas'))
            w_travel = st.number_input("Prioridade: tempo de viagem (aproximação)", min_value=0.0, value=float(weights['travel']), step=0.1, help=config_help("objectives.travel"), key=configuration_key('Prioridade: tempo de viagem (aproximação)'))
            if can_coordinate:
                w_corridor = st.number_input("Prioridade: corredor verde", min_value=0.0,
                    value=float(weights['corridor']), step=0.1, help=config_help('objectives.corridor'),
                    key=configuration_key('Prioridade: corredor verde'))
        if can_coordinate:
            st.caption('Corredor verde: a busca pontua pares de cruzamentos da Rondon Pacheco em que o mesmo veículo passa no verde, sem parar entre eles.')
        with st.expander('Indicadores e critérios da análise detalhada'):
            st.markdown(
                'Indicadores detalhados da simulação com os tempos iniciais:\n'
                '- Velocidade e ocupação das faixas\n'
                '- CO₂, CO, HC, NOx, partículas, combustível e eletricidade\n'
                '- Teletransportes e colisões\n'
                '- CPU e memória\n'
                '- Faixas, movimentos, filas em metros e bloqueios\n'
                '- Frenagens, paradas, velocidade e TTC exploratório\n'
                '- Indicadores por classe de veículo'
            )
            thresholds = dict(base.get('metrics', {}).get('thresholds', {}))
            thresholds['spillback_occupancy_percent'] = st.number_input('Ocupação para indicar transbordamento (%)', min_value=1.0, max_value=100.0, value=float(thresholds.get('spillback_occupancy_percent', 80)), key=configuration_key('Ocupação para indicar transbordamento (%)'))
            thresholds['downstream_occupancy_percent'] = st.number_input('Ocupação da saída para indicar bloqueio (%)', min_value=1.0, max_value=100.0, value=float(thresholds.get('downstream_occupancy_percent', 80)), key=configuration_key('Ocupação da saída para indicar bloqueio (%)'))
            thresholds['long_wait_seconds'] = st.number_input('Espera considerada longa (s)', min_value=1.0, value=float(thresholds.get('long_wait_seconds', 120)), key=configuration_key('Espera considerada longa (s)'))
            thresholds['hard_braking_meters_per_second_squared'] = st.number_input('Desaceleração para frenagem forte (m/s²)', min_value=0.1, value=float(thresholds.get('hard_braking_meters_per_second_squared', 4)), key=configuration_key('Desaceleração para frenagem forte (m/s²)'))
            thresholds['ttc_seconds'] = st.number_input('Limiar de TTC longitudinal exploratório (s)', min_value=0.1, value=float(thresholds.get('ttc_seconds', 1.5)), key=configuration_key('Limiar de TTC longitudinal exploratório (s)'))
            st.caption('Detalhes adicionais aumentam o custo de coleta. Bloqueio é um indicador baseado em verde, veículos parados e ocupação da saída; TTC não certifica risco de acidente. Limiares são configuráveis e ficam registrados.')


def configured():
    if duration_error:
        raise ValueError(duration_error)
    if joint and not experimental_ready:
        raise ValueError("Prepare o cenário selecionado antes de executar")
    config = dict(base)
    config["network"] = str(Path(network).resolve())
    config["plans"] = str(Path(plans).resolve())
    if road_table is None:
        raise ValueError("Selecione uma rede válida para preencher as vias")
    if road_table.attrs.get('validation_error'):
        raise ValueError(road_table.attrs['validation_error'])
    vehicle_types = [dict(row) for row in base["demand"].get("vehicle_types", [])]
    departure_points = road_table.attrs.get('departure_points', {})
    entries = []
    for row in road_table.to_dict("records"):
        if not row.get("from_edge") or pd.isna(row["from_edge"]):
            continue
        entry = {"from_edge": row["from_edge"],
                 "vehicles_per_hour": float(row.get("vehicles_per_hour") or 0),
                 "to_edge": row.get("to_edge") or ""}
        if isinstance(row.get('destinations'), list):
            entry['destinations'] = row['destinations']
        for field in (ROAD_SPEED_LIMIT, DEPARTURE_SPEED):
            if pd.notna(row.get(field)):
                entry[field] = float(row[field])
        if entry['vehicles_per_hour'] > 0 and (departure := departure_points.get(entry['from_edge'])):
            entry['departure'] = departure
        entries.append(entry)
    config["demand"] = {"mode": "edge_volumes", "edge_volumes": entries, "synthetic": True}
    if vehicle_types:
        config["demand"]["vehicle_types"] = vehicle_types
    if w_wait + w_queue + w_travel + w_corridor <= 0:
        raise ValueError("Escolha ao menos uma prioridade positiva")
    config["objectives"] = {"waiting": float(w_wait), "queues": float(w_queue), "travel": float(w_travel)}
    if w_corridor:
        config['objectives']['corridor'] = float(w_corridor)
    config["duration_seconds"] = int(duration)
    config['measurement'] = {'warmup_seconds': warmup_seconds, 'start_seconds': warmup_seconds, 'end_seconds': float(duration)}
    if pedestrian_enabled:
        if pedestrian_table is None:
            raise ValueError('Prepare uma rede com travessias antes de ativar pedestres')
        if pedestrian_table.attrs.get('validation_error'):
            raise ValueError(pedestrian_table.attrs['validation_error'])
        ped_flows = [row for row in pedestrian_table.to_dict('records') if float(row.get('persons_per_hour', 0)) > 0]
        if not ped_flows or sum(int(row['persons_per_hour'] * duration / 3600 + 0.5) for row in ped_flows) == 0:
            raise ValueError('Preencha pessoas/h suficientes para gerar ao menos um pedestre no episódio')
        speed = float(base.get('pedestrians', {}).get('walking_speed_meters_per_second', .8))
        config['pedestrians'] = {'enabled': True, 'walking_speed_meters_per_second': speed,
                                'synthetic': True, 'flows': ped_flows}
    else:
        config['pedestrians'] = {'enabled': False}
    if not config['pedestrians']['enabled']:
        planned_vehicles = sum(planned_vehicle_count(row['vehicles_per_hour'], duration) for row in entries)
        if planned_vehicles <= 0:
            raise ValueError('Informe veículos por hora em pelo menos uma entrada para gerar tráfego nesta duração de simulação')
    config["seeds"] = [int(seed)]
    config["optimization"] = {"candidates": int(candidates)}
    config["metrics"] = {"thresholds": thresholds}
    config = with_detailed_metrics(config)
    config["control"] = {**control_parameters(base), "gui": False,
                         "action_mode": "phase_durations",
                     "phase_types": ["green", "yellow", "all_red"],
                     "duration_limits": {"yellow": {"maximum_seconds": float(max_yellow)},
                                         "all_red": {"maximum_seconds": float(max_clearance)}},
                     "phase_duration_bounds": {row["key"]: {"minimum_seconds": float(row["minimum_seconds"]),
                                                             "maximum_seconds": min(float(row["maximum_seconds"]), float(max_yellow) if row["type"] == "Amarelo" else float(max_clearance) if row["type"] == "Intervalo de segurança" else float(row["maximum_seconds"]))}
                                               for row in phase_table.to_dict("records")}, "maximum_cycle_seconds": float(maximum_cycle)}
    if joint:
        # Os pisos geométricos não são removidos por ajustes avançados na interface.
        floors = base["experimental"]["minimum_durations"]
        for key, floor in base["experimental"]["green_floors"].items():
            bounds = config["control"]["phase_duration_bounds"].setdefault(key, {})
            bounds["minimum_seconds"] = max(floor, bounds.get("minimum_seconds", floor))
        largest_clearance = max(value for key, value in floors.items() if int(key.rsplit(":", 1)[1]) % 3 == 2)
        config["control"]["duration_limits"]["all_red"]["maximum_seconds"] = max(float(max_clearance), largest_clearance)
    if joint:
        validate_experimental(config)
    measurement_window(config)
    from semaforos.apresentacao.mapa_configuracao import cycle_edit_key

    cycle_edits = st.session_state.get(cycle_edit_key(network), {})
    effective_programs = adjusted_programs(config, programs, cycle_edits)
    if cycle_edits:
        include_adjusted_times(config['control'], effective_programs, cycle_edits)
    phase_action_spec(config, effective_programs)
    from semaforos.cenario.demanda import validate_vehicle_types
    validate_vehicle_types(config)
    if cycle_edits:
        save_adjusted_network(config, cycle_edits, RESULTS / 'redes_ajustadas')
        validate_experimental(config)
    for legacy in ('algorithm', 'ppo', 'a2c', 'evaluation', 'study'):
        config.pop(legacy, None)
    return config


with advanced_tab:
    st.subheader("Referência técnica")
    st.caption("Consulta opcional. Você não precisa alterar estes catálogos para iniciar a otimização.")
    if experimental_ready and st.session_state.get('ui_default_tab') == 'Referência técnica':
        with st.expander('Programas iniciais da rede'):
            timing_labels = road_labels(network, tuple((t['tls_id'], t['name']) for t in base['targets']))
            preparation_summary(selected_rows, base['experimental'].get('external_repaired', []),
                                signal_presentation(base, timing_labels))
    tab_options, tab_parameters, tab_metrics = st.tabs(["Opções SUMO", "Parâmetros do cenário", "Dicionário de métricas"])
configuration_error = None
raw_configuration_error = None

try:
    current_config = configured()
except (ValueError, TypeError, KeyError) as error:
    current_config = None
    raw_configuration_error = error
    configuration_error = friendly_configuration_error(error)

with tab_options:
    version, options, queries = installed_catalogs()
    st.caption(f"{version}: {len(options)} opções CLI em {len({row['categoria'] for row in options})} categorias. Catálogo gerado pelo executável instalado.")
    st.info("Esta tabela inclui todas as opções do executável SUMO. Atributos XML de redes, veículos e modelos e opções de outras ferramentas têm catálogos próprios. Apenas os campos da interface são editáveis aqui; o catálogo não aplica opções automaticamente.")
    category = st.selectbox("Categoria SUMO", ["Todas"] + sorted({row["categoria"] for row in options}),
                            format_func=lambda name: SUMO_CATEGORIES.get(name, name))
    with st.expander("Legenda das categorias e tipos SUMO"):
        st.dataframe(pd.DataFrame([{"categoria técnica": name, "significado em português": label}
                                  for name, label in SUMO_CATEGORIES.items()]), hide_index=True)
        st.write("BOOL = verdadeiro/falso; INT = inteiro; FLOAT = número decimal; TIME = tempo; STR = texto; FILE = arquivo. O nome da opção e a descrição original SUMO são preservados para consulta técnica.")
    search = st.text_input("Pesquisar opção ou descrição SUMO")
    selected = [row for row in options if (category == "Todas" or row["categoria"] == category)
                and search.casefold() in " ".join(str(value) for value in row.values()).casefold()]
    st.dataframe(pd.DataFrame(selected), hide_index=True, width="stretch")
    st.download_button("Baixar catálogo completo SUMO", pd.DataFrame(options).to_csv(index=False).encode("utf-8-sig"),
                       "sumo_options.csv", "text/csv")

with tab_parameters:
    if current_config is not None:
        downloadable_table(parameter_rows(current_config), "effective_parameters.csv", "Baixar todos os parâmetros atuais")
        st.download_button("Baixar cenário atual", json.dumps(current_config, ensure_ascii=False, indent=2, default=str),
                           "cenario.json", "application/json")

with tab_metrics:
    st.info("1 veículo·s equivale a um veículo durante um segundo. Exemplo: 10 veículos parados durante 30 s = 300 veículo·s. P95 é o percentil 95; uma célula vazia significa ausência de valor válido, não zero.")
    if current_config is not None:
        downloadable_table(metric_rows(current_config), "metrics_catalog.csv", "Baixar catálogo de métricas (.csv)")
    st.caption("A avaliação exporta runs.csv, signals.csv, aggregate.csv, comparison.png, report.md e summary.json. Viagens incompletas são contadas, mas ficam fora das estatísticas de viagem; std de viagens é populacional e std entre execuções é amostral.")
    with st.expander(f"Todas as consultas TraCI disponíveis na instalação ({len(queries)})"):
        st.write("Inventário da API, incluindo identificadores, geometria e estruturas. A disponibilidade de uma consulta não significa que ela esteja no relatório; detectores e pedestres dependem dos elementos da rede.")
        domain = st.selectbox("Domínio TraCI", ["Todos"] + sorted({row["domínio"] for row in queries}))
        st.dataframe(pd.DataFrame([row for row in queries if domain == "Todos" or row["domínio"] == domain]), hide_index=True)
        st.download_button("Baixar catálogo completo TraCI", pd.DataFrame(queries).to_csv(index=False).encode("utf-8-sig"),
                           "traci_queries.csv", "text/csv")

active = any(job_state(job)['status'] in ('starting', 'running') for job in jobs)
with setup_tab:
    show_sumo = st.checkbox('Abrir SUMO-GUI na simulação inicial', key=configuration_key('reference_gui'))
    simulate, continue_training = st.columns(2)
    if simulate.button("Simular com os tempos iniciais", disabled=active, type='primary'):
        try:
            reference_config = configured()
            reference_config['control']['gui'] = show_sumo
            start_job("run-reference", reference_config)
            st.rerun()
        except Exception as error:
            st.error(friendly_configuration_error(error))
    continue_training.button('Continuar para a otimização', on_click=select_workflow_tab, args=(TRAINING_TAB,))

with start_training_controls:
    if active:
        st.info('Já existe uma execução em andamento. Aguarde a conclusão ou interrompa na etapa Resultados para iniciar outra.')
    configuration_summary(current_config, configuration_error, baseline=base, raw_error=raw_configuration_error)
    if st.button("Iniciar otimização", disabled=active or current_config is None, type="primary"):
        try:
            start_job("optimize", configured())
            st.rerun()
        except Exception as error:
            st.error(friendly_configuration_error(error))

results_job = st.session_state.get('job') if show_results else None
was_running = bool(results_job and job_state(results_job)['status'] in ('starting', 'running'))


def progress_panel():
    job = st.session_state.get("job")
    if not job:
        return
    state = job_state(job)
    running = state['status'] in ('starting', 'running')
    if was_running and not running:
        st.rerun()
    status = {'starting': 'Iniciando', 'running': 'Em andamento', 'completed': 'Concluída', 'failed': 'Falhou',
              'cancelled': 'Interrompida', 'interrupted': 'Processo encerrado sem conclusão'}
    st.caption(status.get(state['status'], 'Estado indisponível'))
    if state.get('error'):
        st.error(friendly_configuration_error(state['error']))
    if running and st.button("Interromper execução"):
        (job["folder"] / "cancel.flag").touch()
        st.info("Cancelamento solicitado; a execução será encerrada ao concluir o passo atual.")
    progress = read_json(job['output'] / 'progress.json') or {}
    execution_config = read_json(job['folder'] / 'cenario.json') or {}
    if running:
        live_output = job['output']
        if total := progress.get('total_trials'):
            completed = progress['completed_trials']
            st.progress(completed / total, text=f'{completed} de {total} planos avaliados')
            live_output /= f'plano_{completed:02d}'
        live = read_json(live_output / 'live.json')
        if live:
            metrics = [
                ('Tempo simulado', duration_label(live['simulated_seconds'])),
                ('Fila atual nas entradas', live['queue_vehicles_now']),
                ('Veículos que chegaram', live['arrived']),
            ]
            if execution_config.get('pedestrians', {}).get('enabled') or live.get('pedestrians_arrived'):
                metrics.append(('Pedestres que chegaram', live.get('pedestrians_arrived', 0)))
            for column, (label, value) in zip(st.columns(len(metrics)), metrics):
                column.metric(label, value)
        return

    if state.get('command') == 'optimize':
        summary = read_json(job['output'] / 'summary.json') or {}
        if summary.get('trials'):
            best = summary['best_trial']
            st.write(f'Melhor pontuação: plano {best}.' if best else 'Os tempos iniciais tiveram a melhor pontuação.')
            trials = saved_optimization_trials(job['output'], summary)
            downloadable_table(trials, 'optimization_trials.csv', 'Baixar métricas da otimização (.csv)')
            signal_times = optimization_signal_times(job['output'], summary)
            if not signal_times.empty:
                st.download_button('Baixar tempos dos semáforos (.csv)',
                    signal_times.to_csv(index=False).encode('utf-8-sig'), file_name='tempos_semaforos.csv',
                    mime='text/csv', on_click='ignore')
        plan = job['output'] / 'melhor_plano.net.xml'
        if plan.is_file():
            st.download_button('Baixar rede SUMO com o plano selecionado', plan.read_bytes(), file_name=plan.name)
    render_execution_results(job['output'], f"results_{job['folder']}", 'Métricas',
                             download_label=None if state.get('command') == 'optimize' else 'Baixar resultados em Excel')


if show_results:
    with current_results:
        if not results_job:
            st.info('Inicie uma simulação ou otimização para ver os resultados aqui.')
            st.button('Ir para a otimização', on_click=select_workflow_tab, args=(TRAINING_TAB,))
        if was_running:
            st.fragment(run_every='2s')(progress_panel)()
        else:
            progress_panel()
