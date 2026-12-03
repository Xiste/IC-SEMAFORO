"""Visualização e edição de fases do programa semafórico no painel."""
import math
import xml.etree.ElementTree as ET

import altair as alt
import streamlit as st

from semaforos.apresentacao.mapa_vias import short_path
from semaforos.cenario.grupos import signal_links
from semaforos.cenario.rede import phase_kind


PHASE_LABELS = {'green': 'Verde', 'yellow': 'Amarelo', 'all_red': 'Todos em vermelho'}
SIGNAL_LABELS = {'g': 'Verde', 'y': 'Amarelo', 'r': 'Vermelho'}
SIGNAL_COLORS = {'Verde': '#087f5b', 'Amarelo': '#b47b05', 'Vermelho': '#bf3348', 'Outro': '#64748b'}


@st.cache_data(show_spinner=False)
def phase_movements(network, version, controller, details):
    root = ET.parse(network).getroot()
    edges = {edge.get('id'): edge for edge in root.findall('edge')}
    lanes = {lane.get('id'): lane for edge in edges.values() for lane in edge.findall('lane')}
    turns = {'s': 'Segue em frente', 'l': 'Vira à esquerda', 'r': 'Vira à direita', 't': 'Faz o retorno'}

    def shape(lane_id):
        lane = lanes.get(lane_id)
        return [tuple(map(float, point.split(',')[:2])) for point in lane.get('shape', '').split()] if lane is not None else []

    movements = []
    for link in signal_links(root, controller):
        source, destination = link.get('from'), link.get('to')
        pedestrian = any(edges[edge].get('function') in ('walkingarea', 'crossing') for edge in (source, destination))
        before = shape(f"{source}_{link.get('fromLane')}")
        after = shape(f"{destination}_{link.get('toLane')}")
        via = shape(link.get('via'))
        path = (short_path(before, 28, end=True) if before else []) + via + (short_path(after, 28) if after else [])
        info = details.get(source, {})
        street = info.get('street') or edges[source].get('name') or info.get('reference') or source
        origin = info.get('origin')
        approach = f'{street} · chegada pelo {origin}' if origin else street
        movements.append({'index': int(link.get('linkIndex')), 'path': path,
                          'approach': 'Travessia de pedestres' if pedestrian else approach,
                          'movement': 'Atravessa' if pedestrian else turns.get(link.get('dir', '').lower(), 'Passa pelo cruzamento')})
    return movements


def movement_state(state, index):
    return SIGNAL_LABELS.get(state[index].lower(), 'Outro')


def phase_chart(movements, state):
    points, arrows = [], []
    for number, movement in enumerate(movements):
        path = movement['path']
        label = movement_state(state, movement['index'])
        style = {'link': movement['index'], 'approach': movement['approach'], 'movement': movement['movement'],
                 'state': label, 'path': number, 'priority': int(label != 'Vermelho')}
        points.extend({**style, 'x': x, 'y': y, 'order': index} for index, (x, y) in enumerate(path))
        if len(path) > 1:
            (a, b), (x, y) = path[-2:]
            if (a, b) != (x, y):
                arrows.append({**style, 'x': x, 'y': y, 'angle': math.degrees(math.atan2(x - a, y - b)) % 360})
    if not points:
        return None

    coordinates = {'x': alt.X('x:Q', axis=None, scale=alt.Scale(zero=False, nice=False, padding=20)),
                   'y': alt.Y('y:Q', axis=None, scale=alt.Scale(zero=False, nice=False, padding=20))}
    color = alt.Color('state:N', legend=None,
                      scale=alt.Scale(domain=list(SIGNAL_COLORS), range=list(SIGNAL_COLORS.values())))
    tooltip = [alt.Tooltip(field, title=title) for field, title in (
        ('approach:N', 'Via'), ('movement:N', 'Movimento'), ('state:N', 'Sinal'), ('link:Q', 'Índice SUMO'))]
    paths = alt.Chart(alt.Data(values=points)).mark_line(strokeWidth=3, strokeCap='round').encode(
        **coordinates, detail='path:N', order='order:Q', color=color, tooltip=tooltip)
    directions = alt.Chart(alt.Data(values=arrows)).mark_point(shape='triangle-up', filled=True, size=72).encode(
        **coordinates, angle=alt.Angle('angle:Q', scale=None), color=color, tooltip=tooltip)
    stopped, moving = 'datum.priority === 0', 'datum.priority === 1'
    return alt.layer(
        paths.transform_filter(stopped).encode(opacity=alt.value(.5)),
        directions.transform_filter(stopped).encode(opacity=alt.value(.65)),
        paths.transform_filter(moving), directions.transform_filter(moving),
    ).properties(height=260).configure_view(fill='#f1f5f9', stroke=None)


def render_phase_preview(movements, phase, *, key):
    state = phase['state']
    chart = phase_chart(movements, state)
    if chart is not None:
        st.altair_chart(chart, width='stretch', key=key)
    st.caption(':green[●] Verde · :orange[●] Amarelo · :red[●] Vermelho. As setas mostram o sentido do movimento.')
    with st.expander('Movimentos e estados da fase'):
        rows = [{'Índice SUMO': m['index'], 'Via': m['approach'], 'Movimento': m['movement'],
                 'Sinal': movement_state(state, m['index'])} for m in movements]
        if rows:
            st.dataframe(sorted(rows, key=lambda row: row['Índice SUMO']), hide_index=True, width='stretch')
        st.code(state, language=None)


def phase_label(index, phase):
    return f'Fase {index} · {PHASE_LABELS[phase_kind(phase["state"])]}'
