"""Integration test: full init -> log -> verify JSONL file."""
import json
import logging
import os
import subprocess
import sys
import pytest
from mds_logging.drone import init_drone_logging, running_console_log_level
from mds_logging import get_logger, reset


@pytest.fixture(autouse=True)
def clean_logging_state():
    """Reset mds_logging global state between tests."""
    reset()
    yield
    reset()


@pytest.fixture
def tmp_log_env(tmp_path):
    log_dir = str(tmp_path / "sessions")
    return log_dir


class TestEndToEnd:
    @pytest.mark.parametrize("role", ["server", "drone"])
    @pytest.mark.parametrize("count,size", [("-1", "0"), ("0", "-1"), ("bad", "0"), ("0", "")])
    def test_invalid_retention_preserves_history_and_starts_logging(self, tmp_path, role, count, size):
        previous = {tmp_path / f"s_20260101_00000{i}.jsonl": f"previous {i}\n" for i in range(3)}
        for path, content in previous.items():
            path.write_text(content)
        program = (
            f"from mds_logging.{role} import init_{role}_logging\n"
            "from mds_logging import get_logger\n"
            f"init_{role}_logging()\n"
            "get_logger('test').info('new session is recording')\n"
        )
        env = dict(os.environ, MDS_LOG_DIR=str(tmp_path), MDS_LOG_MAX_SESSIONS=count, MDS_LOG_MAX_SIZE_MB=size)
        result = subprocess.run([sys.executable, "-c", program], env=env, capture_output=True, text=True, check=True)
        assert "Session log cleanup skipped" in result.stderr
        assert all(path.read_text() == content for path, content in previous.items())
        new_session, = set(tmp_path.glob("s_*.jsonl")) - previous.keys()
        assert "new session is recording" in new_session.read_text()

    def test_existing_mixed_case_console_level_loads_at_startup(self, tmp_log_env, monkeypatch, capsys):
        monkeypatch.setenv("MDS_LOG_LEVEL", "Critical")
        init_drone_logging(log_dir=tmp_log_env)
        logger = get_logger("settings")
        logger.error("below the console threshold")
        logger.critical("at the console threshold")
        console = capsys.readouterr().out
        assert "at the console threshold" in console
        assert "below the console threshold" not in console
        assert running_console_log_level() == "CRITICAL"
        root = logging.getLogger()
        handler = next(item for item in root.handlers if getattr(item, "stream", None) is sys.stdout)
        handler.setLevel(logging.WARNING)
        assert running_console_log_level() == "WARNING"
        root.removeHandler(handler)
        assert running_console_log_level() is None

    def test_drone_init_creates_session_and_logs(self, tmp_log_env):
        session_id = init_drone_logging(drone_id=5, log_dir=tmp_log_env)
        logger = get_logger("coordinator")
        logger.info("Armed successfully", extra={"mds_drone_id": 5, "mds_extra": {"mode": "OFFBOARD"}})

        # Verify JSONL file exists and contains valid entry
        session_file = os.path.join(tmp_log_env, f"{session_id}.jsonl")
        assert os.path.exists(session_file)

        with open(session_file) as f:
            lines = f.readlines()
            assert len(lines) >= 1
            entry = json.loads(lines[-1])
            assert entry["component"] == "coordinator"
            assert entry["source"] == "drone"
            assert entry["drone_id"] == 5
            assert entry["msg"] == "Armed successfully"
            assert entry["extra"]["mode"] == "OFFBOARD"
