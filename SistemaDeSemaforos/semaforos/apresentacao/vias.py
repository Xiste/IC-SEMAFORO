"""Referências legíveis para localizar entradas sem inventar nomes de ruas."""
import math
import re

from semaforos.cenario.demanda import DEPARTURE_SPEED, ROAD_SPEED_LIMIT, road_speed_kmh


# Arestas consecutivas que já recebem o fluxo de outra entrada do mesmo cruzamento.
CONTINUATION_EDGES = {
    '299471494#2', '1156717170#0', '331577748#4',  # Porto Alegre
    '930831032#1', '1156717175#0',  # Niterói
    '576014290#0',  # João Naves
}
ALAGOAS_ENTRY = '30620978#11'
BENJAMIM_CONNECTOR = '853751181#0'
ROTARY_ENTRY = '463014795#0'
DIRECTIONS = ('leste', 'nordeste', 'norte', 'noroeste', 'oeste', 'sudoeste', 'sul', 'sudeste')
SPEED_COLUMNS = {ROAD_SPEED_LIMIT: 'Limite da rede (km/h)', DEPARTURE_SPEED: 'Velocidade inicial (km/h)'}
SPEED_HELP = {
    ROAD_SPEED_LIMIT: 'Editar aplica o limite às faixas motorizadas deste trecho. Se as faixas tiverem limites diferentes na rede, o menor é exibido inicialmente.',
    DEPARTURE_SPEED: 'Velocidade do veículo no ponto de entrada. Zero faz o veículo entrar parado.',
}


def studied_volume_roads(edge_ids, details):
    """Seleciona os campos de demanda do estudo, mantendo as arestas originais."""
    eligible = set(edge_ids)
    details = dict(details)
    default = {edge for edge in eligible
               if details[edge]['crossing'] and details[edge]['street']}
    default.difference_update(CONTINUATION_EDGES | {BENJAMIM_CONNECTOR})
    notes = {}
    if BENJAMIM_CONNECTOR in eligible:
        crossing = details[BENJAMIM_CONNECTOR]['crossing']
        if crossing and ALAGOAS_ENTRY in eligible:
            info = details[ALAGOAS_ENTRY]
            details[ALAGOAS_ENTRY] = {
                **info, 'crossing': crossing, 'street': 'Rua Alagoas',
                'reference': 'Acesso lateral',
            }
            default.add(ALAGOAS_ENTRY)
            notes[crossing] = 'O volume da Rua Alagoas entra antes da ligação com a Rua Ricardo Siquierolli Tucci.'
    if ROTARY_ENTRY in eligible and (crossing := details[ROTARY_ENTRY]['crossing']):
        notes[crossing] = 'A entrada lateral vem pela Rua Rotary Club. A Rua Antônio Crescêncio é uma das saídas desse acesso na rede.'
    return details, default, notes


def identify_roads(network, targets, osm_names=None):
    osm_names = osm_names or {}
    owners = {}
    names = dict(targets)
    for light in network.getTrafficLights():
        if light.getID() in names:
            for connection in light.getConnections():
                edge = connection[0].getEdge()
                owners.setdefault(edge.getID(), set()).add(names[light.getID()])
    entries = sorted(edge.getID() for edge in network.getEdges(withInternal=False)
                     if edge.getID() in owners and edge.allows('passenger'))
    references = {edge: f'Entrada {number}' for number, edge in enumerate(entries, 1)}
    details = {}
    for number, edge in enumerate(sorted(network.getEdges(withInternal=False), key=lambda e: e.getID()), 1):
        edge_id = edge.getID()
        match = re.match(r'^-?(\d+)(?:#|$)', edge_id)
        name = (edge.getName() or '').strip()
        if not name and match:
            name = (osm_names.get(match.group(1), {}).get('name') or '').strip()
        if name.startswith(':'):
            name = ''
        shape = edge.getShape()
        # A direção é a do trecho final de chegada, inclusive em vias curvas.
        end = shape[-1]
        previous = next((point for point in reversed(shape[:-1]) if point != end), None)
        direction = origin = ''
        if previous:
            angle = round(math.atan2(end[1] - previous[1], end[0] - previous[0]) / (math.pi / 4)) % 8
            direction, origin = DIRECTIONS[angle], DIRECTIONS[(angle + 4) % 8]
            approach = f'chega pelo {origin}, segue para {direction}'
        else:
            approach = 'sentido a conferir no mapa'
        reference = references.get(edge_id, f'Trecho de ligação {number}')
        crossing = ' / '.join(sorted(owners.get(edge_id, [])))
        parts = [reference, crossing, name, approach]
        details[edge_id] = {'label': ' · '.join(part for part in parts if part),
                            'reference': reference, 'crossing': crossing, 'street': name,
                            'approach': approach, 'origin': origin, 'direction': direction}
    return details


def road_volume_state(network, initial, *, map_only):
    import streamlit as st
    from semaforos.apresentacao.estado import configuration_key

    signature = tuple(row['from_edge'] for row in initial)
    if map_only:
        from hashlib import sha256
        signature = sha256(repr(signature).encode()).hexdigest()[:20]
    scope = configuration_key(f'{network}_{signature}')
    state_key = f'road_volume_values_{scope}'
    if state_key not in st.session_state:
        st.session_state[state_key] = {row['from_edge']: float(row.get('vehicles_per_hour', 0)) for row in initial}
    return scope, st.session_state[state_key]


def road_speed_state(scope, initial, state):
    key = f'road_speed_values_{scope}'
    if key not in state:
        state[key] = {row['from_edge']: {field: row.get(field) for field in SPEED_COLUMNS} for row in initial}
    return state[key]


def default_road_speeds(details):
    return {ROAD_SPEED_LIMIT: details.get('network_speed_kmh'), DEPARTURE_SPEED: 0.}


def effective_road_speeds(settings, details):
    return {field: default if settings[field] is None else settings[field]
            for field, default in default_road_speeds(details).items()}


def road_speed_override(edge, field, value, details):
    speed = road_speed_kmh({'from_edge': edge, field: value}, field)
    return None if speed == default_road_speeds(details)[field] else speed


def render_road_volume_table(network, initial, details, primary_ids, visible_ids, notes):
    import pandas as pd
    import streamlit as st

    scope, values = road_volume_state(network, initial, map_only=True)
    speeds = road_speed_state(scope, initial, st.session_state)
    eligible = [edge for edge in values if edge in visible_ids]
    if not eligible:
        st.caption('Abra Filtros para mostrar outros trechos da rede.')
        return
    groups = {}
    for edge in eligible:
        owners = details[edge]['crossing'] if edge in primary_ids else ''
        for crossing in owners.split(' / '):
            groups.setdefault(crossing or 'Outros trechos', []).append(edge)
    crossings = sorted(groups, key=lambda name: (name == 'Outros trechos', name))
    with st.container():
        crossing = st.selectbox('Cruzamento das vias', crossings, key=f'road_table_crossing_{scope}')
        edges = sorted(groups[crossing], key=lambda edge: (details[edge]['street'], details[edge]['reference']))
        rows = [{'Entrada': details[edge]['reference'], 'Via': details[edge]['street'] or 'Via sem nome',
                 'Sentido de chegada': details[edge]['approach'], 'Veículos por hora': values[edge],
                 **{SPEED_COLUMNS[field]: speed
                    for field, speed in effective_road_speeds(speeds[edge], details[edge]).items()}}
                for edge in edges]
        table = pd.DataFrame(rows).astype({column: float for column in ('Veículos por hora', *SPEED_COLUMNS.values())})
        signature = tuple((edge, values[edge], *speeds[edge].values()) for edge in edges)
        editor_key = f'road_table_{scope}_{hash(signature)}'
        feedback_key = f'road_table_feedback_{scope}'

        def apply_road_settings():
            edited_rows = st.session_state[editor_key]['edited_rows']
            updates = {}
            try:
                for index, cells in edited_rows.items():
                    edge = edges[index]
                    rate = cells.get('Veículos por hora', values[edge])
                    if pd.isna(rate) or not math.isfinite(rate) or rate < 0:
                        raise ValueError('Informe um volume maior ou igual a zero.')
                    settings = speeds[edge].copy()
                    for field, label in SPEED_COLUMNS.items():
                        if label in cells:
                            value = None if pd.isna(cells[label]) else cells[label]
                            settings[field] = road_speed_override(edge, field, value, details[edge])
                    updates[edge] = (float(rate), settings)
            except ValueError as error:
                st.session_state[feedback_key] = str(error)
                return
            for edge, (rate, settings) in updates.items():
                if rate != values[edge] or settings != speeds[edge]:
                    revision_key = f'road_settings_revision_{scope}_{edge}'
                    st.session_state[revision_key] = st.session_state.get(revision_key, 0) + 1
                    values[edge] = rate
                    speeds[edge] = settings
            st.session_state[feedback_key] = ''

        st.caption('Informe volume apenas onde os veículos entram na simulação. Use 0 nos trechos em que eles só passam.')
        if crossing in notes:
            st.caption(notes[crossing])
        with st.form(f'road_table_form_{scope}'):
            st.data_editor(table, hide_index=True, width='stretch', key=editor_key,
                disabled=['Entrada', 'Via', 'Sentido de chegada'],
                column_config={
                    'Veículos por hora': st.column_config.NumberColumn(min_value=0., step=1., required=True),
                    **{label: st.column_config.NumberColumn(min_value=0., step=0.1, required=True,
                                                           help=SPEED_HELP[field])
                       for field, label in SPEED_COLUMNS.items()},
                })
            st.form_submit_button('Aplicar ajustes das vias', on_click=apply_road_settings)
        feedback = st.session_state.pop(feedback_key, None)
        if feedback:
            st.error(feedback)
        elif feedback == '':
            st.success('Ajustes das vias aplicados.')


def edit_road_volumes(network, initial, details, incoming_ids, render_map, *, selected_crossing=None, selected_edge=None, show_map=True, map_only=False, duration=None):
    """Edita um cruzamento mantendo volumes dos demais na mesma configuração."""
    import pandas as pd
    import streamlit as st

    scope, values = road_volume_state(network, initial, map_only=map_only)
    if map_only:
        speeds = road_speed_state(scope, initial, st.session_state)
        if selected_edge in values:
            info = details[selected_edge]
            st.markdown('**' + (info['street'] or 'Via sem nome cadastrado') + '**')
            st.caption(info['reference'] + ' · ' + info['approach'])
            revision = st.session_state.get(f'road_settings_revision_{scope}_{selected_edge}', 0)
            input_key = f'road_rate_{scope}_{selected_edge}_{revision}'
            if input_key not in st.session_state:
                st.session_state[input_key] = values[selected_edge]
            values[selected_edge] = st.number_input('Veículos por hora', min_value=0., step=10.,
                key=input_key, help='Quantidade de veículos inseridos por hora neste trecho e neste sentido. Zero não insere veículos.')
            settings = speeds[selected_edge]

            def update_speed(field, key):
                try:
                    settings[field] = road_speed_override(selected_edge, field, st.session_state[key], info)
                except ValueError as error:
                    st.session_state[f'{key}_error'] = str(error)
                st.session_state[key] = effective_road_speeds(settings, info)[field]

            speed_columns = st.columns(2)
            for column, (field, current) in zip(speed_columns, effective_road_speeds(settings, info).items()):
                key = f'road_{field}_{scope}_{selected_edge}_{revision}'
                if key not in st.session_state:
                    st.session_state[key] = current
                column.number_input(SPEED_COLUMNS[field], min_value=0., step=0.1, key=key, help=SPEED_HELP[field],
                                    on_change=update_speed, args=(field, key))
                if error := st.session_state.pop(f'{key}_error', None):
                    column.error(error)
            rate = values[selected_edge]
            if duration is not None and rate is not None and math.isfinite(rate) and rate >= 0:
                from semaforos.cenario.demanda import planned_vehicle_count

                planned = planned_vehicle_count(rate, duration)
                horizon = f'{duration // 60:g} min' if duration % 60 == 0 else f'{duration:g} s'
                label = 'veículo previsto' if planned == 1 else 'veículos previstos'
                st.markdown(f'**{planned:,} {label} em {horizon}**'.replace(',', '.'))
                st.caption('Demanda programada para este sentido. Partidas e chegadas efetivas variam durante a simulação.')
        result = pd.DataFrame([dict(row, vehicles_per_hour=values[row['from_edge']], **speeds[row['from_edge']])
                               for row in initial])
        if any(v is None or not math.isfinite(v) or v < 0 for v in values.values()):
            result.attrs['validation_error'] = 'Confira os volumes das vias: use números maiores ou iguais a zero.'
        return result
    crossings = list(dict.fromkeys(details[row['from_edge']]['crossing'] or 'Outras entradas' for row in initial))
    crossing = selected_crossing if selected_crossing in crossings else st.selectbox('Cruzamento para preencher os volumes', crossings, key=f'volume_crossing_{scope}')
    visible = [row['from_edge'] for row in initial if (details[row['from_edge']]['crossing'] or 'Outras entradas') == crossing]
    if selected_edge in visible:
        visible = [selected_edge]
    st.caption('Preencha os veículos por hora deste cruzamento. Os valores dos outros cruzamentos são mantidos ao trocar a seleção. As saídas são escolhidas automaticamente.')
    records = [{'Entrada': details[edge]['reference'], 'Via': details[edge]['street'] or 'Nome não cadastrado',
                'Sentido de chegada': details[edge]['approach'], 'vehicles_per_hour': values[edge]} for edge in visible]
    edited = st.data_editor(pd.DataFrame(records), hide_index=True, num_rows='fixed', width='stretch',
        disabled=['Entrada', 'Via', 'Sentido de chegada'], key=f'volume_editor_{scope}_{crossing}' + (f'_{selected_edge}' if selected_edge else ''),
        column_config={'vehicles_per_hour': st.column_config.NumberColumn('Veículos/h', min_value=0., step=10., required=True),
                       'Via': st.column_config.TextColumn(width='large'),
                       'Sentido de chegada': st.column_config.TextColumn(width='large')})
    for edge, value in zip(visible, edited['vehicles_per_hour']):
        values[edge] = float(value) if pd.notna(value) else None
    if selected_edge in visible:
        st.info(f"{details[selected_edge]['reference']} · {details[selected_edge]['street'] or 'Nome não cadastrado'} · {details[selected_edge]['approach']}")
    if show_map:
        selected = st.selectbox('Entrada a localizar', visible,
            format_func=lambda edge: f"{details[edge]['reference']} · {details[edge]['street'] or 'Nome não cadastrado'} · {details[edge]['approach']}",
            key=f'volume_map_entry_{scope}_{crossing}')
        render_map(network, selected, {edge: info['label'] for edge, info in details.items()}, incoming_ids)
    result = pd.DataFrame([dict(row, vehicles_per_hour=values[row['from_edge']], to_edge='') for row in initial])
    if any(v is None or not math.isfinite(v) or v < 0 for v in values.values()):
        result.attrs['validation_error'] = 'Preencha um volume válido, maior ou igual a zero, em todas as entradas. Use zero quando não houver veículos.'
        st.error(result.attrs['validation_error'])
    return result
