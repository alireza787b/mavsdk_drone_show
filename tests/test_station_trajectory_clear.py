from pathlib import Path

from functions import swarm_trajectory_service as service


def test_clear_reset_is_limited_to_selected_external_mode(tmp_path, monkeypatch):
    roots = {}
    for mode in ('real', 'sitl'):
        root = tmp_path / 'external' / mode
        for directory in ('raw', 'processed', 'plots'):
            (root / directory).mkdir(parents=True)
        (root / 'raw' / 'Drone 7.csv').write_text(mode)
        (root / '.trajectory_session.json').write_text(mode)
        roots[mode] = root
    def folders(sim_mode=None):
        root = roots['sitl' if sim_mode else 'real']
        return {key: str(root / key) for key in ('raw', 'processed', 'plots')} | {'base': str(root)}
    monkeypatch.setattr(service, 'get_swarm_trajectory_folders', folders)
    result = service.clear_all_payload()
    assert result['success']
    assert set(result['cleared_directories']) == {'raw/Drone 7.csv', '.trajectory_session.json'}
    assert (roots['sitl'] / 'raw' / 'Drone 7.csv').read_text() == 'sitl'
    assert (roots['sitl'] / '.trajectory_session.json').is_file()
