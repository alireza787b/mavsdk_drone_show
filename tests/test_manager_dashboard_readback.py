import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tools import manager_dashboard_version as probe


@pytest.mark.parametrize("body,status,expected", [
    ({"version": "2.2.4"}, 200, "v2.2.4"),
    ({"version": "v3.0.10"}, 200, "v3.0.10"),
    ({}, 200, None), ({"version": "unknown"}, 200, None),
    ({"version": "2.2.4"}, 403, None),
])
def test_readback_uses_version_from_serving_endpoint(body, status, expected):
    with patch.object(probe.http.client, "HTTPConnection") as constructor:
        service = constructor.return_value
        service.getresponse.return_value = SimpleNamespace(
            status=status, read=lambda limit: json.dumps(body).encode()
        )
        assert probe.running_version("0.0.0.0:9080", "/api/meta") == expected
        constructor.assert_called_once_with("127.0.0.1", 9080, timeout=1)
        service.close.assert_called_once()


@pytest.mark.parametrize("running,requested,expected", [
    ("v2.2.4", "v2.2.4", True), ("v2.2.4", "custom", True),
    ("v2.1.14", "v2.2.4", False), ("v2.2.4", "v2.1.14", False),
])
def test_installed_running_and_pinned_versions_must_agree(tmp_path, running, requested, expected):
    binary = tmp_path / "dashboard"
    binary.write_text('#!/bin/sh\necho "smart-wifi-manager dashboard v2.2.4 (test)"\n')
    binary.chmod(0o755)
    assert probe.matches_binary(running, str(binary), requested) is expected
