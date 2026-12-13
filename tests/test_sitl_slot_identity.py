"""A simulator slot keeps its own identity without borrowing the GCS instance."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from uuid import UUID

import pytest
from src.project_data.sitl_slot import prepare_slot


def test_new_and_recreated_slots_keep_distinct_persistent_node_identities(tmp_path):
    code = tmp_path / 'software'
    code.mkdir()
    runtime = tmp_path / 'simulators'
    first = prepare_slot(runtime, hw_id=1, code_root=code)
    second = prepare_slot(runtime, hw_id=2, code_root=code)
    assert first['data_root'] != second['data_root']
    assert UUID(first['identity']['node_uuid']) != UUID(second['identity']['node_uuid'])
    assert first['identity']['runtime_mode'] == 'sitl'
    assert first['identity']['hw_id'] == 1
    assert Path(first['identity_file']).read_text()
    data = Path(first['data_root'])
    data.joinpath('retained-command').write_text('consumed')
    repeated = prepare_slot(runtime, hw_id=1, code_root=code)
    assert repeated == first
    assert data.joinpath('retained-command').read_text() == 'consumed'
    assert data.resolve() == data and not data.is_relative_to(code)


def test_parallel_requests_publish_one_identity(tmp_path):
    code = tmp_path / 'software'; code.mkdir()
    with ThreadPoolExecutor(max_workers=4) as pool:
        outputs = list(pool.map(lambda _: prepare_slot(tmp_path / 'simulators', hw_id=1, code_root=code), range(8)))
    assert all(row == outputs[0] for row in outputs)


@pytest.mark.parametrize('defect', ['missing_identity', 'wrong_hw', 'real_mode', 'broken_uuid', 'redirected_identity', 'redirected_data'])
def test_existing_slot_is_never_reinitialized_over_corruption(tmp_path, defect):
    code = tmp_path / 'software'; code.mkdir()
    root = tmp_path / 'simulators'
    previous = prepare_slot(root, hw_id=1, code_root=code)
    identity_file = Path(previous['identity_file'])
    data = Path(previous['data_root'])
    if defect == 'missing_identity':
        identity_file.unlink()
    elif defect == 'redirected_identity':
        payload = identity_file.read_bytes(); identity_file.unlink()
        other = tmp_path / 'foreign_identity'; other.write_bytes(payload)
        identity_file.symlink_to(other)
    elif defect == 'redirected_data':
        data.rmdir(); other = tmp_path / 'foreign_data'; other.mkdir()
        data.symlink_to(other, target_is_directory=True)
    else:
        identity = previous['identity']
        identity[{'wrong_hw':'hw_id','real_mode':'runtime_mode','broken_uuid':'node_uuid'}[defect]] = {
            'wrong_hw':2, 'real_mode':'real', 'broken_uuid':'not-a-uuid'}[defect]
        identity_file.write_text(json.dumps(identity))
    before = identity_file.read_bytes() if identity_file.exists() else None
    with pytest.raises(ValueError):
        prepare_slot(root, hw_id=1, code_root=code)
    assert (identity_file.read_bytes() if identity_file.exists() else None) == before


@pytest.mark.parametrize('hw', [True, 0, -1, '1'])
def test_invalid_hardware_slot_does_not_create_storage(tmp_path, hw):
    runtime = tmp_path / 'runtime'
    with pytest.raises(ValueError):
        prepare_slot(runtime, hw_id=hw, code_root=tmp_path / 'code')
    assert not runtime.exists()


def test_software_and_station_data_cannot_be_slot_roots(tmp_path):
    code = tmp_path / 'code'; code.mkdir()
    with pytest.raises(ValueError):
        prepare_slot(code / 'simulators', hw_id=1, code_root=code)
    with pytest.raises(ValueError):
        prepare_slot(Path('relative'), hw_id=1, code_root=code)
