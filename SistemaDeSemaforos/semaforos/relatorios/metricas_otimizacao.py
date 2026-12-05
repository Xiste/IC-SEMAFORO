"""Colunas do CSV de acordo com a função objetivo aplicada."""

from semaforos.arquivos import read_json


def optimization_trial_columns(config, corridor_available):
    weights = config.get('objectives', {'waiting': 1, 'queues': 1, 'travel': 1})
    columns = ['trial', 'optimization_score']
    for objective, metric in (
        ('waiting', 'wait_vehicle_seconds'),
        ('queues', 'queue_vehicle_seconds'),
        ('travel', 'active_vehicle_seconds'),
        ('corridor', 'corridor_green_pairs'),
    ):
        if weights.get(objective) and (objective != 'corridor' or corridor_available):
            columns.append(metric)
    if config.get('training', {}).get('unfinished_penalty_seconds', 1):
        columns.extend(('unfinished', 'pending_departure'))
    return columns


def saved_optimization_trials(output, summary):
    trials = summary['trials']
    corridor_available = summary.get('corridor_available')
    if corridor_available is None:
        corridor_available = (
            any((output / 'plano_00' / 'episodes').glob('*/corridor.add.xml'))
            or any(trial.get('corridor_green_pairs', 0) > 0 for trial in trials)
        )
    columns = optimization_trial_columns(summary.get('config', {}), corridor_available)
    rows = []
    for trial in trials:
        values = trial
        if any(column not in trial for column in columns):
            folder = output / f"plano_{trial['trial']:02d}" / 'episodes'
            episode = next(iter(folder.glob('*/episode_metrics.json')), None)
            if episode:
                values = {**(read_json(episode) or {}), **trial}
        rows.append(values)
    present = {column for row in rows for column in row}
    return [{column: row.get(column) for column in columns if column in present} for row in rows]
