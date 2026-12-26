"""Terminal and unattended installer answers are data, never shell programs."""

import os
import subprocess
from pathlib import Path

import pytest


COMMON = Path(__file__).resolve().parents[1] / "tools/mds_init_lib/common.sh"


@pytest.mark.parametrize("interactive", [False, True])
@pytest.mark.parametrize("password", [False, True])
def test_prompt_assigns_literal_text(tmp_path, interactive, password):
    marker = tmp_path / "injected"
    value = f"$(touch {marker})" + r" \raw\path"
    answer = tmp_path / "answer"
    answer.write_text(value + "\n")
    result_file = tmp_path / "result"
    (tmp_path / "platform.sh").write_bytes(COMMON.with_name("platform.sh").read_bytes())
    fixture = tmp_path / "common.sh"
    fixture.write_text(COMMON.read_text().replace("</dev/tty", f"<'{answer}'"))
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{fixture}'
can_prompt() {{ {'return 0' if interactive else 'return 1'}; }}
prompt_input 'Choice' "$TEST_VALUE" answer {str(password).lower()}
printf '%s' "$answer" > '{result_file}'
"""], env=os.environ | {"TEST_VALUE": value}, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert not marker.exists()
    assert result_file.read_text() == value


def test_prompt_requires_a_scalar_output_name():
    result = subprocess.run(["bash", "-c", f"""
source '{COMMON}'
can_prompt() {{ return 1; }}
prompt_input Choice default 'answer[0]'
"""], capture_output=True, text=True, check=False)
    assert result.returncode == 1
