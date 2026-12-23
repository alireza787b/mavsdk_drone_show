import subprocess
from types import SimpleNamespace

import pytest

from src import network_status


@pytest.mark.parametrize("result,reachable,error", [
    (0, True, None), (1, False, None),
    (2, None, "ICMP probe could not run"),
    (None, None, "ICMP probe utility unavailable"),
    (-1, None, "Network probe not permitted"),
])
def test_icmp_diagnostic_distinguishes_failed_measurement_from_no_reply(monkeypatch, result, reachable, error):
    def run(*args, **kwargs):
        if result is None:
            raise FileNotFoundError("ping")
        if result == -1:
            raise PermissionError("ping")
        return SimpleNamespace(returncode=result)

    monkeypatch.setattr(network_status.subprocess, "run", run)
    monkeypatch.setattr(network_status, "_INTERNET_CACHE", {"checked_at": 0, "payload": None})
    monkeypatch.setenv("MDS_INTERNET_CHECK_ENABLED", "true")
    monkeypatch.setenv("MDS_INTERNET_CHECK_PORT", "0")
    payload = network_status._internet_status()
    assert payload["reachable"] is reachable
    assert payload["error"] == error


def test_bootstrap_and_image_include_the_icmp_runtime_dependency():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for path in ('tools/mds_init_lib/prereqs.sh', 'tools/mds_gcs_init_lib/gcs_prereqs.sh',
                 'tools/sitl_image_prepare.sh'):
        assert 'iputils-ping' in (root / path).read_text()


def test_build_network_info_classifies_usb_modem_default_route(monkeypatch):
    outputs = {
        ("nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,DEVICE", "dev", "wifi"): "no:field:42:wlan0\n",
        ("nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi"): "no:field:42\n",
        ("nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"): (
            "usb0:ethernet:connected:Wired connection 1\n"
            "wlan0:wifi:disconnected:--\n"
            "wt0:tun:connected:netbird\n"
        ),
        ("ip", "-4", "route", "show", "default"): "default via 192.168.8.1 dev usb0 proto dhcp metric 100\n",
    }

    def fake_check_output(command, universal_newlines=True, timeout=None):
        key = tuple(command)
        if key not in outputs:
            raise AssertionError(command)
        return outputs[key]

    class Completed:
        returncode = 0

    monkeypatch.setattr(network_status.subprocess, "check_output", fake_check_output)
    monkeypatch.setattr(network_status.subprocess, "run", lambda *args, **kwargs: Completed())
    monkeypatch.setattr(network_status, "_INTERNET_CACHE", {"checked_at": 0, "payload": None})

    payload = network_status.build_network_info()

    assert payload["usb_modem"]["interface"] == "usb0"
    assert payload["ethernet"] is None
    assert payload["primary_link"]["type"] == "usb_modem"
    assert payload["primary_link"]["label"] == "4G USB"
    assert payload["primary_link"]["internet_reachable"] is True
    assert payload["default_route_interface"] == "usb0"


def test_build_network_info_classifies_enx_usb_ethernet_as_usb_modem(monkeypatch):
    outputs = {
        ("nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,DEVICE", "dev", "wifi"): "",
        ("nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi"): "",
        ("nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"): (
            "enx0c5b8f279a64:ethernet:connected:Huawei E3372\n"
            "eth0:ethernet:disconnected:--\n"
        ),
        ("ip", "-4", "route", "show", "default"): (
            "default via 192.168.8.1 dev enx0c5b8f279a64 proto dhcp metric 900\n"
        ),
    }

    def fake_check_output(command, universal_newlines=True, timeout=None):
        key = tuple(command)
        if key not in outputs:
            raise AssertionError(command)
        return outputs[key]

    class Completed:
        returncode = 0

    monkeypatch.setattr(network_status.subprocess, "check_output", fake_check_output)
    monkeypatch.setattr(network_status.subprocess, "run", lambda *args, **kwargs: Completed())
    monkeypatch.setattr(
        network_status.os.path,
        "realpath",
        lambda path: "/sys/devices/platform/soc/usb1/1-1/1-1.2/net/enx0c5b8f279a64",
    )
    monkeypatch.setattr(network_status, "_INTERNET_CACHE", {"checked_at": 0, "payload": None})

    payload = network_status.build_network_info()

    assert payload["usb_modem"]["interface"] == "enx0c5b8f279a64"
    assert payload["ethernet"] is None
    assert payload["primary_link"]["type"] == "usb_modem"
    assert payload["primary_link"]["label"] == "4G USB"


def test_build_network_info_reports_wifi_and_cached_internet(monkeypatch):
    outputs = {
        ("nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,DEVICE", "dev", "wifi"): "yes:FieldNet-Alpha:79:wlan0\n",
        ("nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"): "wlan0:wifi:connected:FieldNet-Alpha\n",
        ("ip", "-4", "route", "show", "default"): "default via 192.168.1.1 dev wlan0 proto dhcp metric 600\n",
    }

    def fake_check_output(command, universal_newlines=True, timeout=None):
        return outputs[tuple(command)]

    calls = {"run": 0}

    class Completed:
        returncode = 0

    def fake_run(*args, **kwargs):
        calls["run"] += 1
        return Completed()

    monkeypatch.setattr(network_status.subprocess, "check_output", fake_check_output)
    monkeypatch.setattr(network_status.subprocess, "run", fake_run)
    monkeypatch.setattr(network_status, "_INTERNET_CACHE", {"checked_at": 0, "payload": None})

    first = network_status.build_network_info()
    second = network_status.build_network_info()

    assert first["wifi"]["ssid"] == "FieldNet-Alpha"
    assert first["primary_link"]["type"] == "wifi"
    assert second["internet"]["reachable"] is True
    assert calls["run"] == 1


def test_build_network_info_handles_missing_nmcli(monkeypatch):
    def fake_check_output(command, universal_newlines=True, timeout=None):
        raise FileNotFoundError(command[0])

    def fake_run(*args, **kwargs):
        raise subprocess.SubprocessError("ping unavailable")

    monkeypatch.setattr(network_status.subprocess, "check_output", fake_check_output)
    monkeypatch.setattr(network_status.subprocess, "run", fake_run)
    monkeypatch.setattr(network_status, "_INTERNET_CACHE", {"checked_at": 0, "payload": None})

    payload = network_status.build_network_info()

    assert payload["wifi"] is None
    assert payload["ethernet"] is None
    assert payload["primary_link"] is None
    assert payload["internet"]["reachable"] is False


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('default', ['wlan1', 'eth0', 'missing', ''])
def test_dual_radio_network_report_keeps_observations_by_device(monkeypatch, reverse, default):
    wifi_rows = ['yes:Onboard:82:wlan0', r'yes:Field\\\:USB\\:46:wlan1', 'yes:Gone:99:wlan9']
    links = ['wlan0:wifi:connected:Onboard', r'wlan1:wifi:connected:Field\\\:USB\\',
             'wlan9:wifi:disconnected:--', 'eth0:ethernet:connected:Wired']
    if reverse:
        wifi_rows.reverse()
        links.reverse()
    outputs = {
        ('nmcli', '-t', '-f', 'ACTIVE,SSID,SIGNAL,DEVICE', 'dev', 'wifi'): '\n'.join(wifi_rows),
        ('nmcli', '-t', '-f', 'DEVICE,TYPE,STATE,CONNECTION', 'device', 'status'): '\n'.join(links),
        ('ip', '-4', 'route', 'show', 'default'): f'default dev {default}' if default else '',
    }
    monkeypatch.setattr(network_status, '_run_text', lambda command, **_: outputs[tuple(command)])
    monkeypatch.setattr(network_status, '_internet_status', lambda: {'reachable': None})

    report = network_status.build_network_info()
    active = {link['interface']: link for link in report['active_links']}
    assert set(active) == {'wlan0', 'wlan1', 'eth0'}
    assert (active['wlan0']['ssid'], active['wlan0']['signal_strength_percent']) == ('Onboard', 82)
    assert (active['wlan1']['ssid'], active['wlan1']['signal_strength_percent']) == ('Field\\:USB\\', 46)
    assert active['wlan1']['connection_name'] == 'Field\\:USB\\'
    assert 'ssid' not in active['eth0']
    assert report['default_route_interface'] == default
    if default == 'wlan1':
        assert report['primary_link']['is_default_route'] is True
        assert report['primary_link']['ssid'] == 'Field\\:USB\\'
        assert report['wifi'] == {'interface': 'wlan1', 'ssid': 'Field\\:USB\\', 'signal_strength_percent': 46}
    else:
        assert report['wifi'] is None
        if default == 'eth0':
            assert report['primary_link']['type'] == 'ethernet'
        else:
            assert report['primary_link'] is None


def test_missing_primary_radio_sample_does_not_borrow_other_radio(monkeypatch):
    outputs = {
        ('nmcli', '-t', '-f', 'ACTIVE,SSID,SIGNAL,DEVICE', 'dev', 'wifi'): 'yes:Onboard:82:wlan0',
        ('nmcli', '-t', '-f', 'DEVICE,TYPE,STATE,CONNECTION', 'device', 'status'):
            'wlan0:wifi:connected:Onboard\nwlan1:wifi:connected:USB',
        ('ip', '-4', 'route', 'show', 'default'): 'default dev wlan1',
    }
    monkeypatch.setattr(network_status, '_run_text', lambda command, **_: outputs[tuple(command)])
    monkeypatch.setattr(network_status, '_internet_status', lambda: {'reachable': None})
    report = network_status.build_network_info()
    assert report['primary_link']['interface'] == 'wlan1'
    assert 'signal_strength_percent' not in report['primary_link']
    assert report['wifi'] is None


def test_older_nmcli_reads_each_connected_wifi_device_separately(monkeypatch):
    outputs = {
        ('nmcli', '-t', '-f', 'DEVICE,TYPE,STATE,CONNECTION', 'device', 'status'):
            'wlan0:wifi:connected:Onboard\nwlan1:wifi:connected:USB',
        ('nmcli', '-t', '-f', 'ACTIVE,SSID,SIGNAL', 'dev', 'wifi', 'list', 'ifname', 'wlan0', '--rescan', 'no'):
            'yes:Onboard:82',
        ('nmcli', '-t', '-f', 'ACTIVE,SSID,SIGNAL', 'dev', 'wifi', 'list', 'ifname', 'wlan1', '--rescan', 'no'):
            'yes:USB:46',
        ('ip', '-4', 'route', 'show', 'default'): 'default dev wlan1',
    }

    def run(command, **_):
        if 'ACTIVE,SSID,SIGNAL,DEVICE' in command:
            raise subprocess.CalledProcessError(2, command)
        return outputs[tuple(command)]

    monkeypatch.setattr(network_status, '_run_text', run)
    monkeypatch.setattr(network_status, '_internet_status', lambda: {'reachable': None})
    report = network_status.build_network_info()
    assert [(link['interface'], link['ssid']) for link in report['active_links']] == [
        ('wlan0', 'Onboard'), ('wlan1', 'USB'),
    ]
    assert report['primary_link']['signal_strength_percent'] == 46


def test_env_float_rejects_non_finite(monkeypatch):
    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "nan")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 1.5) == 1.5

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "inf")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 2.0, minimum=0.2) == 2.0

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "-inf")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 3.0, minimum=1.0) == 3.0

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "0.05")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 1.0, minimum=0.2) == 0.2


def test_env_int_rejects_non_finite_and_overflow(monkeypatch):
    monkeypatch.setenv("MDS_TEST_ENV_INT", "nan")
    assert network_status._env_int("MDS_TEST_ENV_INT", 7) == 7

    monkeypatch.setenv("MDS_TEST_ENV_INT", "inf")
    assert network_status._env_int("MDS_TEST_ENV_INT", 8, minimum=1) == 8

    monkeypatch.setenv("MDS_TEST_ENV_INT", "4.2")
    assert network_status._env_int("MDS_TEST_ENV_INT", 0, minimum=1) == 4


def test_env_float_rejects_non_finite(monkeypatch):
    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "nan")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 1.5) == 1.5

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "inf")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 2.0, minimum=0.2) == 2.0

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "-inf")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 3.0, minimum=1.0) == 3.0

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "0.05")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 1.0, minimum=0.2) == 0.2


def test_env_int_rejects_non_finite_and_overflow(monkeypatch):
    monkeypatch.setenv("MDS_TEST_ENV_INT", "nan")
    assert network_status._env_int("MDS_TEST_ENV_INT", 7) == 7

    monkeypatch.setenv("MDS_TEST_ENV_INT", "inf")
    assert network_status._env_int("MDS_TEST_ENV_INT", 8, minimum=1) == 8

    monkeypatch.setenv("MDS_TEST_ENV_INT", "4.2")
    assert network_status._env_int("MDS_TEST_ENV_INT", 0, minimum=1) == 4


def test_env_float_rejects_non_finite(monkeypatch):
    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "nan")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 1.5) == 1.5

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "inf")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 2.0, minimum=0.2) == 2.0

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "-inf")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 3.0, minimum=1.0) == 3.0

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "0.05")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 1.0, minimum=0.2) == 0.2


def test_env_int_rejects_non_finite_and_overflow(monkeypatch):
    monkeypatch.setenv("MDS_TEST_ENV_INT", "nan")
    assert network_status._env_int("MDS_TEST_ENV_INT", 7) == 7

    monkeypatch.setenv("MDS_TEST_ENV_INT", "inf")
    assert network_status._env_int("MDS_TEST_ENV_INT", 8, minimum=1) == 8

    monkeypatch.setenv("MDS_TEST_ENV_INT", "4.2")
    assert network_status._env_int("MDS_TEST_ENV_INT", 0, minimum=1) == 4


def test_env_float_rejects_non_finite(monkeypatch):
    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "nan")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 1.5) == 1.5

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "inf")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 2.0, minimum=0.2) == 2.0

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "-inf")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 3.0, minimum=1.0) == 3.0

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "0.05")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 1.0, minimum=0.2) == 0.2


def test_env_int_rejects_non_finite_and_overflow(monkeypatch):
    monkeypatch.setenv("MDS_TEST_ENV_INT", "nan")
    assert network_status._env_int("MDS_TEST_ENV_INT", 7) == 7

    monkeypatch.setenv("MDS_TEST_ENV_INT", "inf")
    assert network_status._env_int("MDS_TEST_ENV_INT", 8, minimum=1) == 8

    monkeypatch.setenv("MDS_TEST_ENV_INT", "4.2")
    assert network_status._env_int("MDS_TEST_ENV_INT", 0, minimum=1) == 4


def test_env_float_rejects_non_finite(monkeypatch):
    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "nan")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 1.5) == 1.5

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "inf")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 2.0, minimum=0.2) == 2.0

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "-inf")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 3.0, minimum=1.0) == 3.0

    monkeypatch.setenv("MDS_TEST_ENV_FLOAT", "0.05")
    assert network_status._env_float("MDS_TEST_ENV_FLOAT", 1.0, minimum=0.2) == 0.2


def test_env_int_rejects_non_finite_and_overflow(monkeypatch):
    monkeypatch.setenv("MDS_TEST_ENV_INT", "nan")
    assert network_status._env_int("MDS_TEST_ENV_INT", 7) == 7

    monkeypatch.setenv("MDS_TEST_ENV_INT", "inf")
    assert network_status._env_int("MDS_TEST_ENV_INT", 8, minimum=1) == 8

    monkeypatch.setenv("MDS_TEST_ENV_INT", "4.2")
    assert network_status._env_int("MDS_TEST_ENV_INT", 0, minimum=1) == 4
