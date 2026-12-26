import os
from select import select
import signal
import subprocess
import sys

from src.mission_process_group import MISSION_PROCESS_ENV, stop_marked_mission_group


def _session(marker, code):
    return subprocess.Popen(
        [sys.executable, "-c", code],
        env={**os.environ, MISSION_PROCESS_ENV: marker},
        start_new_session=True,
        stdout=subprocess.PIPE, text=True,
    )


def test_different_marker_in_session_is_never_signalled():
    process = _session("foreign-mission", "import time; print('ready', flush=True); time.sleep(20)")
    try:
        assert process.stdout.readline().strip() == "ready"
        assert not stop_marked_mission_group(process.pid, "expired-mission")
        assert process.poll() is None
        assert stop_marked_mission_group(process.pid, "foreign-mission")
        assert process.wait(timeout=3) < 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=3)
        process.stdout.close()


def test_marked_helper_is_signalled_after_session_leader_exits():
    leader = _session("owned-mission", '''
import subprocess, sys
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], stdout=subprocess.DEVNULL)
print(helper.pid, flush=True)
''')
    try:
        (pid_text, _) = leader.communicate(timeout=3)
        helper_pid = int(pid_text)
        assert leader.returncode == 0
        with_pidfd = os.pidfd_open(helper_pid)
        try:
            assert stop_marked_mission_group(leader.pid, "owned-mission")
            assert select([with_pidfd], [], [], 3)[0] == [with_pidfd]
        finally:
            os.close(with_pidfd)
            stop_marked_mission_group(leader.pid, "owned-mission")
    finally:
        if leader.poll() is None:
            leader.kill()
            leader.wait(timeout=3)


def test_force_stop_catches_helper_started_as_controller_is_signalled(monkeypatch, tmp_path):
    import src.mission_process_group as groups

    spawn = tmp_path / "spawn-helper"
    leader = _session("owned-mission", f'''
from pathlib import Path
import subprocess, sys, time
print('ready', flush=True)
while not Path({str(spawn)!r}).exists():
    time.sleep(.005)
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], stdout=subprocess.DEVNULL)
print(helper.pid, flush=True)
time.sleep(20)
''')
    helper_pidfd = None
    original_send = signal.pidfd_send_signal

    def spawn_before_first_signal(pidfd, signum):
        nonlocal helper_pidfd
        if helper_pidfd is None:
            spawn.touch()
            assert select([leader.stdout], [], [], 3)[0]
            helper_pidfd = os.pidfd_open(int(leader.stdout.readline()))
        return original_send(pidfd, signum)

    try:
        assert select([leader.stdout], [], [], 3)[0]
        assert leader.stdout.readline().strip() == "ready"
        with monkeypatch.context() as patch:
            patch.setattr(groups, "_STOP_TIMEOUT_MS", 1000)
            patch.setattr(signal, "pidfd_send_signal", spawn_before_first_signal)
            assert stop_marked_mission_group(leader.pid, "owned-mission")
        assert leader.wait(timeout=3) < 0
        assert select([helper_pidfd], [], [], 3)[0] == [helper_pidfd]
    finally:
        if helper_pidfd is not None:
            try:
                original_send(helper_pidfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(helper_pidfd)
        if leader.poll() is None:
            leader.kill()
            leader.wait(timeout=3)
        leader.stdout.close()
