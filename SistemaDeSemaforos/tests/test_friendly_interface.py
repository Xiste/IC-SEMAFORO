import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from semaforos.arquivos import write_json
from semaforos.caminhos import PROJECT_ROOT
from semaforos.experimentos.tarefas import job_paths
from semaforos.apresentacao.resultados import comparison_table
from test_interface_configuration_contract import pick_map


class FriendlyInterfaceTest(unittest.TestCase):
    def test_results_hide_legacy_rl_and_keep_optimization_history(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            current, legacy = job_paths(folder / 'search'), job_paths(folder / 'old_rl')
            for job, command in ((current, 'optimize'), (legacy, 'rl-eval')):
                job['folder'].mkdir()
                write_json(job['folder'] / 'job.json', {'command': command, 'status': 'completed'})
            with patch('semaforos.experimentos.tarefas.saved_jobs', return_value=[legacy, current]):
                app = AppTest.from_file(str(PROJECT_ROOT / 'interface.py'), default_timeout=90)
                app.session_state['ui_default_tab'] = '3 · Resultados'
                app.run()
                self.assertFalse(app.exception, str(app.exception))
                history = next(w for w in app.selectbox if w.label == 'Execução')
                self.assertEqual(len(history.options), 1)
                self.assertIn('Otimização rápida', history.options[0])
                self.assertFalse(any(w.label.startswith('Modelo ') for w in app.selectbox))

    def test_comparison_excludes_partial_runs_and_keeps_missing_values(self):
        runs = pd.DataFrame([
            {'controller': 'network_reference', 'seed': 101, 'episode_complete': True, 'arrived': 10, 'unfinished': 2, 'pending_departure': 1, 'mean_trip_waiting_seconds': 8},
            {'controller': 'PPO', 'seed': 101, 'episode_complete': True, 'arrived': 12, 'unfinished': 0, 'pending_departure': 1, 'mean_trip_waiting_seconds': 6},
            {'controller': 'network_reference', 'seed': 102, 'episode_complete': True, 'arrived': 100},
            {'controller': 'PPO', 'seed': 102, 'episode_complete': False, 'arrived': 0},
        ])
        table, pairs = comparison_table(runs, 'PPO')
        self.assertEqual(pairs, 1)
        self.assertEqual(table.iloc[0]['Diferença'], -2)
        self.assertEqual(table.iloc[2]['Controle avaliado'], 12)
        self.assertTrue(pd.isna(table.iloc[1]['Controle avaliado']))
        self.assertEqual(table.iloc[4]['Controle avaliado'], 1)

    def test_optimization_uses_current_duration_priorities_and_candidate_count(self):
        with tempfile.TemporaryDirectory(dir=PROJECT_ROOT / 'resultados', prefix='ui_friendly_') as temporary:
            folder = Path(temporary)
            paths = job_paths(folder)
            paths['output'].mkdir()
            with patch('semaforos.experimentos.tarefas.start_job', return_value=paths) as launch:
                app = AppTest.from_file(str(PROJECT_ROOT / 'interface.py'), default_timeout=90)
                app.session_state['job'] = paths
                app.run()
                self.assertFalse(app.exception, str(app.exception))
                self.assertFalse(any(w.label == 'Começar com um exemplo' for w in app.button))
                layers = json.loads(app.get('deck_gl_json_chart')[0].proto.json)['layers']
                roads = next(layer['data'] for layer in layers if layer['id'] == 'configuration-roads')
                entry = next(road['edge_id'] for road in roads if road['controllers'])
                next(w for w in app.selectbox if w.label == 'Buscar rua ou cruzamento no mapa').select(('roads', entry)).run()
                pick_map(app, 'configuration-roads', 'edge_id', entry)
                next(w for w in app.number_input if w.label == 'Veículos por hora').set_value(360.).run()
                next(w for w in app.button if w.label == 'Fechar ajustes').click().run()
                launch.assert_not_called()
                duration = next(w for w in app.number_input if w.label == 'Duração da simulação (segundos)')
                self.assertEqual(duration.value, 600)
                duration.set_value(901).run()
                next(w for w in app.radio if w.label == 'Etapas do estudo').set_value('2 · Otimização').run()
                self.assertFalse(any(w.label == 'Algoritmo de treinamento' for w in app.selectbox))
                next(w for w in app.number_input if w.label == 'Quantidade de planos candidatos').set_value(2).run()
                next(w for w in app.button if w.label == 'Iniciar otimização').click().run()
                self.assertFalse(app.exception, str(app.exception))
                config, command = launch.call_args.args[:2]
                self.assertEqual(command, 'optimize')
                self.assertEqual(config['optimization'], {'candidates': 2})
                self.assertNotIn('algorithm', config)
                self.assertEqual(config['duration_seconds'], 901)
                self.assertEqual(config['objectives'], {'waiting': 1.0, 'queues': 1.0, 'travel': 1.0, 'corridor': 1.0})
                self.assertTrue(config['metrics']['collect_extended'])
                self.assertTrue(config['metrics']['collect_vehicle_dynamics'])
                self.assertTrue(config['metrics']['collect_lane_details'])
                self.assertTrue(config['metrics']['collect_emissions'])
                self.assertTrue(config['metrics']['collect_events'])
                self.assertTrue(config['metrics']['collect_resources'])
                self.assertTrue(config['metrics']['collect_vehicle_classes'])
                next(w for w in app.radio if w.label == 'Etapas do estudo').set_value('1 · Cenário e tráfego').run()
                search = next(w for w in app.selectbox if w.label == 'Buscar rua ou cruzamento no mapa')
                search.select(('signals', config['targets'][0]['tls_id'])).run()
                pick_map(app, 'configuration-signals', 'tls_id', config['targets'][0]['tls_id'])
                self.assertTrue(any(w.label == 'Verde mínimo (s)' for w in app.number_input))
                self.assertFalse(any(w.label == 'Movimento no ciclo' for w in app.selectbox))
                self.assertFalse(any(w.label == 'Ver um ciclo completo no SUMO' for w in app.button))
                self.assertEqual(config['control']['action_mode'], 'phase_durations')
                launch.reset_mock()
                next(w for w in app.button if w.label == 'Fechar ajustes').click().run()
                next(w for w in app.radio if w.label == 'Etapas do estudo').set_value('2 · Otimização').run()
                next(w for w in app.button if w.label == 'Iniciar otimização').click().run()
                self.assertFalse(app.exception, str(app.exception))
                detailed = launch.call_args.args[0]
                self.assertTrue(detailed['metrics']['collect_extended'])
                self.assertTrue(detailed['metrics']['collect_vehicle_dynamics'])
                self.assertTrue(detailed['metrics']['collect_lane_details'])
                self.assertEqual(detailed['control']['phase_duration_bounds'], config['control']['phase_duration_bounds'])
