import os
import subprocess
from pathlib import Path
from time import monotonic

import pytest


ROOT = Path(__file__).resolve().parents[1]
SYNC = ROOT / "tools/sync_time_linux.sh"


@pytest.fixture
def clock(tmp_path):
    commands = tmp_path / "commands"
    calls = tmp_path / "calls"
    commands.mkdir()
    stub = """#!/usr/bin/env bash
name=${0##*/}
printf '%s %s\n' "$name" "$*" >> "$CLOCK_CALLS"
case "$name" in
    timedatectl)
        case "${CLOCK_STATE:-sync}" in
            unavailable) exit 1 ;;
            absent) printf 'CanNTP=no\nNTP=no\nNTPSynchronized=no\n' ;;
            stopped) printf 'CanNTP=yes\nNTP=no\nNTPSynchronized=no\n' ;;
            pending) printf 'CanNTP=yes\nNTP=yes\nNTPSynchronized=no\n' ;;
            blocked) exec sleep 60 ;;
            delayed)
                if [[ -f "$CLOCK_CALLS.sample" ]]; then
                    printf 'CanNTP=yes\nNTP=yes\nNTPSynchronized=yes\n'
                else
                    touch "$CLOCK_CALLS.sample"
                    printf 'CanNTP=yes\nNTP=yes\nNTPSynchronized=no\n'
                fi
                ;;
            *) printf 'CanNTP=yes\nNTP=yes\nNTPSynchronized=yes\n' ;;
        esac
        ;;
    systemctl)
        case "$*" in
            *show*LoadState*"${CLOCK_UNIT:-systemd-timesyncd.service}"*)
                active=active
                [[ "${CLOCK_STATE:-sync}" != stopped ]] || active=inactive
                printf 'LoadState=loaded\nActiveState=%s\nUnitFileState=%s\n' "$active" "${CLOCK_BOOT:-enabled}"
                ;;
            *show*LoadState*"${CLOCK_OTHER_UNIT:-systemd-timesyncd.service}"*)
                printf 'LoadState=%s\nActiveState=inactive\nUnitFileState=%s\n' "${CLOCK_OTHER_STATE:-not-found}" "${CLOCK_OTHER_BOOT:-disabled}"
                ;;
            *show*LoadState*) printf 'LoadState=not-found\n' ;;
            *is-active*) [[ "$*" == *"${CLOCK_UNIT:-systemd-timesyncd.service}"* && "${CLOCK_STATE:-sync}" != stopped ]] ;;
            *enable*) [[ "${CLOCK_ENABLE:-ok}" == ok ]] ;;
        esac
        ;;
    chronyc) [[ "${CLOCK_STATE:-sync}" == sync ]] ;;
    dpkg-query) printf '%s\n' "${CLOCK_PACKAGES:-}" ;;
    systemd-analyze) printf '%s\n' "${CLOCK_REGISTERED_UNIT:-}" ;;
esac
"""
    for name in ("timedatectl", "systemctl", "chronyc", "dpkg-query", "systemd-analyze"):
        path = commands / name
        path.write_text(stub)
        path.chmod(0o755)

    def run(option, **overrides):
        calls.unlink(missing_ok=True)
        env = {**os.environ, "PATH": f"{commands}:{os.environ['PATH']}", "CLOCK_CALLS": str(calls), **overrides}
        result = subprocess.run(["bash", str(SYNC), option], env=env, text=True, capture_output=True, timeout=17)
        return result, calls.read_text()

    return run


def test_existing_chrony_keeps_its_configuration_and_uses_its_observation(clock):
    result, calls = clock("--enable", CLOCK_UNIT="chrony.service")
    assert result.returncode == 0
    assert "chrony.service" in result.stdout
    assert " enable " not in calls
    assert "set-ntp" not in calls
    result, calls = clock("--status", CLOCK_UNIT="chrony.service")
    assert result.returncode == 0
    assert "synchronized" in result.stdout
    assert "chronyc" in calls


@pytest.mark.parametrize("unit", ["chrony.service", "systemd-timesyncd.service"])
def test_start_the_installed_daemon_without_changing_sources(clock, unit):
    result, calls = clock("--enable", CLOCK_STATE="stopped", CLOCK_UNIT=unit)
    assert result.returncode == 0
    assert "requested" in result.stdout
    assert any("enable --now" in call and call.endswith(unit) for call in calls.splitlines())
    assert "set-ntp" not in calls


def test_missing_or_unavailable_service_reports_the_prerequisite(clock):
    result, calls = clock("--enable", CLOCK_STATE="absent", CLOCK_UNIT="none.service")
    assert result.returncode != 0
    assert "time service" in result.stdout
    assert "enable --now" not in calls
    result, calls = clock("--status", CLOCK_STATE="unavailable")
    assert result.returncode != 0
    assert "unavailable" in result.stdout


def test_active_service_is_not_reported_as_synchronized(clock):
    result, calls = clock("--status", CLOCK_STATE="pending")
    assert result.returncode != 0
    assert "unconfirmed" in result.stdout
    assert "set-ntp" not in calls


def test_enabled_alternative_is_preferred_over_inactive_timesyncd(clock):
    result, calls = clock("--enable", CLOCK_STATE="stopped", CLOCK_UNIT="ntpsec.service",
                          CLOCK_OTHER_STATE="loaded")
    assert result.returncode == 0
    assert any("enable --now" in call and call.endswith("ntpsec.service") for call in calls.splitlines())
    assert calls.count("enable --now") == 1


def test_uses_a_registered_custom_time_service(clock):
    result, calls = clock("--enable", CLOCK_STATE="stopped", CLOCK_UNIT="site-clock.service",
                          CLOCK_REGISTERED_UNIT="site-clock.service", CLOCK_OTHER_STATE="loaded")
    assert result.returncode == 0
    assert any("enable --now" in call and call.endswith("site-clock.service") for call in calls.splitlines())
    assert calls.count("enable --now") == 1


def test_optional_distro_package_requires_a_missing_unmasked_owner(clock):
    result, calls = clock("--needs-provider", CLOCK_STATE="absent", CLOCK_UNIT="none.service")
    assert result.returncode == 0
    assert " enable " not in calls
    result, _ = clock("--needs-provider", CLOCK_STATE="absent", CLOCK_UNIT="none.service", CLOCK_OTHER_STATE="masked")
    assert result.returncode != 0
    result, _ = clock("--needs-provider", CLOCK_STATE="absent", CLOCK_UNIT="none.service",
                      CLOCK_PACKAGES="installed time-daemon")
    assert result.returncode != 0


def test_enablement_failure_does_not_claim_success_or_start_a_second_daemon(clock):
    result, calls = clock("--enable", CLOCK_STATE="stopped", CLOCK_UNIT="chrony.service", CLOCK_ENABLE="failed")
    assert result.returncode != 0
    assert "Could not enable" in result.stdout
    assert calls.count("enable --now") == 1
    assert "set-ntp" not in calls


def test_startup_observes_late_sync_without_adjusting_the_clock(clock):
    result, calls = clock("--wait", CLOCK_STATE="delayed")
    assert result.returncode == 0
    assert "synchronized" in result.stdout
    assert calls.count("timedatectl show") == 2
    assert "set-ntp" not in calls


def test_startup_observation_deadline_even_with_a_stuck_system_bus(clock):
    start = monotonic()
    result, calls = clock("--wait", CLOCK_STATE="blocked")
    assert monotonic() - start < 11
    assert result.returncode != 0
    assert "unavailable" in result.stdout
    assert "set-ntp" not in calls


def test_preparation_has_a_total_deadline_when_the_daemon_never_synchronizes(clock):
    start = monotonic()
    result, calls = clock("--prepare", CLOCK_STATE="pending")
    assert monotonic() - start < 15
    assert result.returncode != 0
    assert "Using the existing OS time service" in result.stdout
    assert "unconfirmed" in result.stdout
    assert "set-ntp" not in calls
