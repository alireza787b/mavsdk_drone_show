"""Host observations bind the exact private container and persistent slot mounts."""
from copy import deepcopy
from uuid import uuid4

import pytest
from src.project_data import host_instance
from src.project_data.container_host import launch_binding, stopped_evidence


@pytest.fixture
def host_container(tmp_path):
    data = tmp_path / 'data'; data.mkdir()
    identity = tmp_path / 'node_identity.json'; identity.write_text('{}')
    launch = tmp_path / 'launch'; launch.mkdir()
    slot = {'identity': {'node_uuid':str(uuid4()), 'hw_id':1, 'runtime_mode':'sitl'},
            'identity_file':str(identity), 'data_root':str(data)}
    container = {'Id':'a'*64, 'Config':{'User':'0:0'},
        'HostConfig': {'PidMode':'','Privileged':False,'Devices':[],'CapAdd':[],'Binds':[]},
        'State': {'Status':'created','Pid':0,'Running':False,'Restarting':False,'Paused':False},
        'Mounts': [dict(Type='bind',Source=str(data),Destination=str(data),RW=True),
                   dict(Type='bind',Source=str(identity),Destination='/etc/mds/node_identity.json',RW=False),
                   dict(Type='bind',Source=str(launch),Destination='/run/mds-container',RW=False)]}
    return container, slot


def test_host_prestart_binding_uses_full_inspected_id_and_exact_mounts(host_container):
    container, slot = host_container
    result = launch_binding(container, 'engine-1', slot)
    assert result == {'version':1,'engine_id':'engine-1','container_id':'a'*64,
                      'node_uuid':slot['identity']['node_uuid'],'data_root':slot['data_root']}


@pytest.mark.parametrize('defect', ['short_id','host_pid','privileged','device','capability','wrong_data',
                                  'read_only_data','writable_identity','daemon_socket','duplicate_mount'])
def test_unsafe_or_foreign_container_never_gets_launch_authority(host_container, defect):
    container, slot = host_container
    if defect == 'short_id': container['Id']='a'*12
    if defect == 'host_pid': container['HostConfig']['PidMode']='host'
    if defect == 'privileged': container['HostConfig']['Privileged']=True
    if defect == 'device': container['HostConfig']['Devices']=[{'PathOnHost':'/dev/mem'}]
    if defect == 'capability': container['HostConfig']['CapAdd']=['SYS_ADMIN']
    if defect == 'wrong_data': container['Mounts'][0]['Source']='/other'
    if defect == 'read_only_data': container['Mounts'][0]['RW']=False
    if defect == 'writable_identity': container['Mounts'][1]['RW']=True
    if defect == 'daemon_socket':
        container['Mounts'].append(dict(Type='bind',Source='/var/run/docker.sock',Destination='/run/socket',RW=False))
    if defect == 'duplicate_mount': container['Mounts'].append(deepcopy(container['Mounts'][0]))
    with pytest.raises(ValueError):
        launch_binding(container,'engine-1',slot)


def test_stopped_evidence_is_tied_to_the_exact_namespace_and_generation(host_container):
    container, slot = host_container
    container['State'].update(Status='exited',FinishedAt='2026-12-13T10:00:00Z')
    generation=str(uuid4())
    proof=stopped_evidence(container,'engine-1',slot,generation)
    assert proof['generation']==generation and proof['container_id']==container['Id']
    assert proof['mount']==container['Mounts'][0] and proof['state']==container['State']
    container['State']['Running']=True
    assert proof['state']['Running'] is False
    with pytest.raises(ValueError):
        stopped_evidence(container,'engine-1',slot,generation)


@pytest.fixture
def host_identity_mount(host_container, tmp_path, monkeypatch):
    target, slot = host_container
    provider = 'dmi-product-uuid'
    source = tmp_path / 'sysfs-product-uuid'
    monkeypatch.setitem(host_instance._KERNEL_FILES, provider, source)
    target['Config']['Labels'] = {'io.mds.sitl.host-identity-provider': provider}
    mount = dict(Type='bind', Source=str(source), Destination=f'/run/mds-host-identity/{provider}', RW=False)
    target['Mounts'].append(mount)
    return target, slot, mount, provider


def test_stopped_proof_keeps_known_provider_from_approved_bind(host_identity_mount):
    container, slot, mount, provider = host_identity_mount
    pairs = [[mount['Source'], mount['Destination']]]
    container['State'].update(Status='exited', FinishedAt='2026-12-13T10:00:00Z')
    assert launch_binding(container, 'engine-1', slot, readonly_mounts=pairs)['host_identity_provider'] == provider
    proof = stopped_evidence(container, 'engine-1', slot, str(uuid4()), readonly_mounts=pairs)
    assert proof['host_identity_provider'] == provider


@pytest.mark.parametrize('defect', ['source', 'destination', 'writable', 'volume', 'unknown', 'absent-label',
                                  'absent-mount', 'extra-file', 'unapproved'])
def test_identity_provider_requires_exact_approved_read_only_bind(host_identity_mount, defect):
    container, slot, mount, _ = host_identity_mount
    labels = container['Config']['Labels']
    if defect == 'source':
        mount['Source'] = '/etc/machine-id'
    elif defect == 'destination':
        mount['Destination'] = '/run/other'
    elif defect == 'writable':
        mount['RW'] = True
    elif defect == 'volume':
        mount['Type'] = 'volume'
    elif defect == 'unknown':
        labels['io.mds.sitl.host-identity-provider'] = '../other'
    elif defect == 'absent-label':
        labels.clear()
    elif defect == 'absent-mount':
        container['Mounts'].remove(mount)
    elif defect == 'extra-file':
        container['Mounts'].append(dict(mount, Destination='/run/mds-host-identity/other'))
    pairs = [[row['Source'], row['Destination']] for row in container['Mounts'][3:]]
    with pytest.raises(ValueError):
        launch_binding(container, 'engine-1', slot, readonly_mounts=[] if defect == 'unapproved' else pairs)
