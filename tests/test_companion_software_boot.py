"""Startup reads one station approval and leaves mutation to the existing updater."""
import json

import httpx
import pytest

from src.companion_software import fetch_station_approval, main


APPROVAL = dict(
    approval_id="11111111-1111-4111-8111-111111111111",
    repository="github.com/team/mds", source_ref="refs/heads/release",
    branch="station", commit="b" * 40,
)


@pytest.mark.parametrize("body", [APPROVAL, None])
def test_fetch_uses_installed_management_path_and_machine_auth(monkeypatch, tmp_path, body):
    token = tmp_path / "token"
    token.write_text("test-only-machine-key")
    monkeypatch.setenv("MDS_GCS_API_BASE_URL", "https://station.example/mds/api/v1")
    monkeypatch.setenv("MDS_GCS_API_TOKEN_FILE", str(token))
    def serve(request):
        assert str(request.url) == "https://station.example/mds/api/v1/system/software-approval"
        assert request.headers["authorization"] == "Bearer test-only-machine-key"
        return httpx.Response(200, content=json.dumps(body).encode())
    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        result = fetch_station_approval(client)
    assert (result.model_dump(mode="json") if result else None) == body


@pytest.mark.parametrize("response", [
    httpx.Response(302, headers={"location": "https://other.example/"}),
    httpx.Response(401, json={"error": "unauthorized"}),
    httpx.Response(200, content=b"x" * 17000),
    httpx.Response(200, json={**APPROVAL, "commit": "branch-tip"}),
])
def test_invalid_or_redirected_approval_is_rejected(monkeypatch, response):
    monkeypatch.setenv("MDS_GCS_API_BASE_URL", "https://station.example")
    with httpx.Client(transport=httpx.MockTransport(lambda request: response)) as client:
        with pytest.raises((ValueError, httpx.HTTPError)):
            fetch_station_approval(client)


def test_manual_policy_performs_no_station_request(monkeypatch, capsys):
    monkeypatch.setenv("MDS_SOFTWARE_UPDATE_POLICY", "manual")
    monkeypatch.setattr("src.companion_software.fetch_station_approval",
                        lambda *args: (_ for _ in ()).throw(AssertionError("network request")))
    assert main() == 0
    assert capsys.readouterr().out == "manual\n"


def test_boot_prints_the_exact_reviewed_target(monkeypatch, capsys):
    from src.software_approval import SoftwareApproval
    monkeypatch.setenv("MDS_SOFTWARE_UPDATE_POLICY", "automatic")
    monkeypatch.setattr("src.companion_software.fetch_station_approval",
                        lambda *args: SoftwareApproval(**APPROVAL))
    assert main() == 0
    assert capsys.readouterr().out.splitlines() == [
        "approved", APPROVAL["branch"], APPROVAL["commit"],
        APPROVAL["source_ref"], APPROVAL["repository"],
    ]


def test_boot_rereads_after_a_transport_failure(monkeypatch, capsys):
    from unittest.mock import Mock
    from src.software_approval import SoftwareApproval
    monkeypatch.setenv("MDS_SOFTWARE_UPDATE_POLICY", "automatic")
    monkeypatch.setattr("src.companion_software.time.sleep", lambda _: None)
    fetch = Mock(side_effect=[httpx.ConnectError("no route"), SoftwareApproval.model_validate(APPROVAL)])
    monkeypatch.setattr("src.companion_software.fetch_station_approval", fetch)
    assert main() == 0
    assert fetch.call_count == 2
    assert capsys.readouterr().out.splitlines() == [
        "approved", APPROVAL["branch"], APPROVAL["commit"], APPROVAL["source_ref"], APPROVAL["repository"]]


def test_boot_never_retries_invalid_approval(monkeypatch):
    from unittest.mock import Mock
    monkeypatch.setenv("MDS_SOFTWARE_UPDATE_POLICY", "automatic")
    fetch = Mock(side_effect=ValueError("Invalid response"))
    monkeypatch.setattr("src.companion_software.fetch_station_approval", fetch)
    assert main() == 1
    fetch.assert_called_once()
