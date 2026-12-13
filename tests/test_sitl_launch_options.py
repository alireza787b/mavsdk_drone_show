from unittest.mock import Mock

from docker import DockerClient
import pytest

from src.project_data import host_instance
from src.project_data.sitl_launch_options import build_launch_options
from src.project_data.sitl_creation import _options


@pytest.fixture
def client():
    docker = DockerClient(base_url='unix:///nonexistent-docker.sock', version='1.43')
    try:
        yield docker
    finally:
        docker.close()


@pytest.fixture(autouse=True)
def unsupported_host(monkeypatch):
    monkeypatch.setattr(host_instance, 'host_binding_provider', lambda: None)


def build(client, tmp_path, environ=None, **changes):
    args = dict(hw_id=7, network='drone-network', ip='172.18.0.8',
                command='exec bash "$STARTUP"', repo_root=tmp_path, environ=environ or {})
    args.update(changes)
    return build_launch_options(client, **args)


def test_default_options_pass_through_creator_and_docker_sdk(client, tmp_path, monkeypatch):
    options, readonly = build(client, tmp_path)
    assert readonly == ()
    normalized, mounts, policy = _options(options, 7, readonly)
    assert policy == 'unless-stopped'
    assert mounts == []
    create = Mock(return_value={'Id': 'example'})
    monkeypatch.setattr(client.api, 'create_container', create)
    monkeypatch.setattr(client.api, 'inspect_container', Mock(return_value={'Id': 'example'}))
    client.containers.create(image='example:latest', **normalized)
    call = create.call_args.kwargs
    assert call['name'] == 'drone-7'
    assert call['command'] == ['bash', '-lc', 'exec bash "$STARTUP"']
    assert call['host_config']['NetworkMode'] == 'drone-network'
    assert call['host_config']['RestartPolicy'] == {'Name': 'unless-stopped'}
    assert call['networking_config'] == {
        'EndpointsConfig': {'drone-network': {'IPAMConfig': {'IPv4Address': '172.18.0.8'}}}
    }
    assert call['environment'] == {
        'MDS_BASE_DIR': '/root/mavsdk_drone_show',
        'MDS_INSTALL_DIR': '/root/mavsdk_drone_show',
        'MDS_REPO_ROOT': '/root/mavsdk_drone_show',
        'MDS_DEPLOYMENT_PROFILE_FILE': '/root/mavsdk_drone_show/deployment/defaults.env',
        'MDS_SITL_USE_HOST_STARTUP_SCRIPT': 'false',
        'MDS_MODE': 'sitl',
        'MDS_HW_ID': '7',
        'MDS_NODE_IDENTITY_FILE': '/etc/mds/node_identity.json',
        'MDS_CONTAINER_LAUNCH_FILE': '/run/mds-container/launch.json',
        'MDS_LOCAL_ENV_FILE': '/run/mds-managed-maintenance-no-local.env',
    }
    assert {'Memory', 'MemorySwap', 'NanoCpus', 'PidsLimit'}.isdisjoint(call['host_config'])


def test_host_identity_bind_and_provider_label_pass_through_creator(client, tmp_path, monkeypatch):
    bind = host_instance.HostIdentityBind('dmi-product-uuid', '/sys/devices/virtual/dmi/id/product_uuid',
                                          '/run/mds-host-identity/dmi-product-uuid')
    monkeypatch.setattr(host_instance, 'host_binding_provider', lambda: bind)
    options, readonly = build(client, tmp_path, {'MDS_HOST_IDENTITY_PROVIDER': 'untrusted'})
    normalized, mounts, _ = _options(options, 7, readonly)
    assert readonly == (bind.source,)
    assert mounts == [{'Source': bind.source, 'Target': bind.destination, 'Type': 'bind', 'ReadOnly': True}]
    assert normalized['labels']['io.mds.sitl.host-identity-provider'] == bind.provider
    assert 'MDS_HOST_IDENTITY_PROVIDER' not in normalized['environment']


def test_registry_and_supported_runtime_settings_preserve_exact_values(client, tmp_path):
    expected = {
        'MDS_BRANCH': 'release/site-a',
        'MDS_REPO_URL': 'git@github.com:example/test.git',
        'MDS_DEFAULT_REPO_URL_HTTPS': 'https://github.com/example/test.git',
        'MDS_GIT_AUTH_USERNAME': 'x-access-token',
        'MDS_GCS_IP': '172.18.0.1',
        'MDS_GCS_API_PORT': '5031',
        'MDS_GCS_API_BASE_URL': 'https://station.example/drone',
        'MDS_ULOG_DOWNLOAD_REQUIRE_DISARMED': 'false',
        'MDS_SITL_REQUIREMENTS_SYNC': 'false',
        'MDS_SITL_FILE_LOG_BACKUP_COUNT': '0',
        'MDS_SITL_PARAM_OVERRIDES': 'COM_RC_IN_MODE=4,EXAMPLE="quoted value"\nSDLOG_MODE=0',
        'MDS_GZ_PARTITION': '',
        'MDS_PX4_GZ_TARGET': 'gz_x500',
        'MDS_MAVSDK_VERSION': 'custom',
    }
    host_only = {
        'MDS_AUTH_ADMIN_USER', 'MDS_AUTH_ADMIN_PASSWORD_FILE', 'MDS_AUTH_SESSION_SECRET_FILE',
        'MDS_API_TOKENS_FILE', 'MDS_GIT_AUTH_TOKEN', 'MDS_GCS_API_TOKEN',
        'MDS_GCS_COMMAND_STATE_DIR', 'MDS_AGENT_OPENAI_API_KEY_FILE', 'MDS_QUICKSCOUT_DB_PATH',
        'MDS_LOG_DIR', 'MDS_GCS_RUNTIME_DIR', 'MDS_FLEET_SIDECAR_DIR', 'MDS_ACTIVE_CONFIG_BACKEND',
        'MDS_DATA_ROOT', 'MDS_MODE', 'MDS_HW_ID', 'MDS_POS_ID', 'MDS_CONTAINER_LAUNCH_FILE',
        'MDS_NODE_IDENTITY_FILE', 'MDS_LOCAL_ENV_FILE', 'MDS_SWARM_RUNTIME_ASSIGNMENT_PATH',
        'MDS_PX4_PARAMETER_METADATA_CACHE_DIR', 'MDS_SITL_HOST_SWARM_TRAJECTORY_DIR',
        'MDS_SITL_SHARED_SWARM_TRAJECTORY_DIR', 'MDS_SITL_SHARE_SWARM_TRAJECTORY',
        'MDS_SITL_HOST_RUNTIME_ROOT', 'MDS_SITL_DOCKER_NETWORK', 'MDS_SITL_WAIT_FOR_READY',
        'MDS_SITL_KEEP_ARM_TOOLCHAIN', 'MDS_USER_HOME', 'MDS_SITL_UNRECOGNIZED_KEY', 'PATH',
    }
    env = dict.fromkeys(host_only, 'host-only')
    env.update(expected)
    env.update(MDS_BASE_DIR='/host/source', MDS_INSTALL_DIR='/host/install',
               MDS_REPO_ROOT='/host/checkout', MDS_DEPLOYMENT_PROFILE_FILE='/host/profile',
               MDS_SITL_USE_HOST_STARTUP_SCRIPT='true')
    options, readonly = build(client, tmp_path, env)
    assert host_only.isdisjoint(options['environment'])
    assert all(options['environment'][key] == value for key, value in expected.items())
    assert options['environment']['MDS_SITL_USE_HOST_STARTUP_SCRIPT'] == 'false'
    for key in ('MDS_BASE_DIR', 'MDS_INSTALL_DIR', 'MDS_REPO_ROOT'):
        assert options['environment'][key] == '/root/mavsdk_drone_show'
    assert options['environment']['MDS_DEPLOYMENT_PROFILE_FILE'] == '/root/mavsdk_drone_show/deployment/defaults.env'
    assert readonly == ()


def test_secret_and_host_startup_binds_are_read_only(client, tmp_path):
    paths = ['git token', 'git-ssh', 'drone-api', 'multiple_sitl/startup_sitl.sh', 'tools/git_token_askpass.sh']
    for relative in paths:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('file contents stay out of create options')
    token_link = tmp_path / 'token-link'
    token_link.symlink_to(tmp_path / 'git token')
    fallback = tmp_path / 'node-api'
    fallback.touch()
    options, readonly = build(client, tmp_path, {
        'MDS_GIT_AUTH_TOKEN_FILE': str(token_link),
        'MDS_GIT_SSH_KEY_FILE': str(tmp_path / 'git-ssh'),
        'MDS_SITL_GCS_API_TOKEN_FILE': str(tmp_path / 'drone-api'),
        'MDS_GCS_API_TOKEN_FILE': str(fallback),
    }, use_host_startup_script=True)
    env = options['environment']
    assert env['MDS_GIT_AUTH_TOKEN_FILE'] == '/run/secrets/mds_git_auth_token'
    assert env['MDS_GIT_SSH_KEY_FILE'] == '/run/secrets/mds_git_ssh_key'
    assert env['MDS_GCS_API_TOKEN_FILE'] == '/run/secrets/mds_gcs_api_token'
    assert 'MDS_SITL_GCS_API_TOKEN_FILE' not in env
    assert env['MDS_SITL_USE_HOST_STARTUP_SCRIPT'] == 'true'
    assert str(tmp_path) not in repr(env)
    assert 'file contents' not in repr(options)
    assert readonly == tuple(str(tmp_path / relative) for relative in paths)
    assert options['mounts'] == [
        {'Source': source, 'Target': target, 'Type': 'bind', 'ReadOnly': True}
        for source, target in zip(readonly, [env['MDS_GIT_AUTH_TOKEN_FILE'], env['MDS_GIT_SSH_KEY_FILE'],
                                           env['MDS_GCS_API_TOKEN_FILE'], '/tmp/mds_startup_sitl.sh',
                                           '/tmp/git_token_askpass.sh'])
    ]
    _options(options, 7, readonly)


def test_node_client_api_token_is_the_fallback(client, tmp_path):
    fallback = tmp_path / 'node-api'
    fallback.touch()
    options, readonly = build(client, tmp_path, {
        'MDS_GCS_API_TOKEN_FILE': str(fallback),
        'MDS_SITL_GCS_API_TOKEN_FILE': '',
        'MDS_API_TOKENS_FILE': '/host/server-tokens',
    })
    assert readonly == (str(fallback),)
    assert options['environment']['MDS_GCS_API_TOKEN_FILE'] == '/run/secrets/mds_gcs_api_token'
    assert 'MDS_API_TOKENS_FILE' not in options['environment']
    assert options['mounts'] == [{
        'Source': str(fallback), 'Target': '/run/secrets/mds_gcs_api_token', 'Type': 'bind', 'ReadOnly': True,
    }]


def test_invalid_secret_file_reports_only_the_setting(client, tmp_path, monkeypatch):
    denied = tmp_path / 'denied'
    denied.touch()
    monkeypatch.setattr('src.project_data.sitl_launch_options.os.access', lambda path, mode: path != denied)
    for path in (tmp_path, tmp_path / 'missing', denied):
        with pytest.raises(ValueError) as error:
            build(client, tmp_path, {'MDS_SITL_GCS_API_TOKEN_FILE': str(path)})
        assert str(error.value) == 'MDS_SITL_GCS_API_TOKEN_FILE must point to a readable regular file'


@pytest.mark.parametrize('url', ['https://username:secret@github.com/example/repo.git',
                                 'https://github.com/example/repo.git?token=secret'])
def test_inline_repo_credentials_are_rejected_before_creation(client, tmp_path, url):
    with pytest.raises(ValueError, match='MDS_REPO_URL must not contain credentials') as error:
        build(client, tmp_path, {'MDS_REPO_URL': url})
    assert 'secret' not in str(error.value)


def test_resource_limits_are_translated_to_engine_options(client, tmp_path, monkeypatch):
    options, _ = build(client, tmp_path, {
        'MDS_SITL_DOCKER_MEMORY': '2g', 'MDS_SITL_DOCKER_MEMORY_SWAP': '2G',
        'MDS_SITL_DOCKER_CPUS': '1.5', 'MDS_SITL_DOCKER_PIDS_LIMIT': '512',
    }, restart_policy='on-failure')
    create = Mock(return_value={'Id': 'example'})
    monkeypatch.setattr(client.api, 'create_container', create)
    monkeypatch.setattr(client.api, 'inspect_container', Mock(return_value={'Id': 'example'}))
    client.containers.create(image='example:latest', **options)
    host = create.call_args.kwargs['host_config']
    assert host['Memory'] == host['MemorySwap'] == 2**31
    assert host['NanoCpus'] == 1_500_000_000
    assert host['PidsLimit'] == 512
    assert host['RestartPolicy'] == {'Name': 'on-failure'}
    assert not any(key.startswith('MDS_SITL_DOCKER_') for key in options['environment'])


@pytest.mark.parametrize(('setting', 'value'), [
    ('MEMORY', '-1'), ('MEMORY_SWAP', '2g'), ('CPUS', '0'), ('CPUS', '1e-2'),
    ('CPUS', '.0000000001'), ('PIDS_LIMIT', '5.5'),
])
def test_invalid_optional_resource_limits_fail_before_creation(client, tmp_path, setting, value):
    key = f'MDS_SITL_DOCKER_{setting}'
    with pytest.raises(ValueError, match=key):
        build(client, tmp_path, {key: value})


@pytest.mark.parametrize('changes', [
    {'hw_id': True}, {'network': 'host'}, {'network': 'container:other'},
    {'ip': 'not-an-ip'}, {'restart_policy': 'on-failure:3'},
])
def test_invalid_launch_inputs_are_rejected(client, tmp_path, changes):
    with pytest.raises(ValueError):
        build(client, tmp_path, **changes)
