from src.gcs_auth_client import gcs_auth_headers, read_gcs_api_token
import pytest
import os
import subprocess
import sys


def test_gcs_auth_headers_prefers_token_file(monkeypatch, tmp_path):
    token_file = tmp_path / "gcs_api_token"
    token_file.write_text("mds_token_from_file\n", encoding="utf-8")
    monkeypatch.setenv("MDS_GCS_API_TOKEN_FILE", str(token_file))

    assert read_gcs_api_token() == "mds_token_from_file"
    assert gcs_auth_headers({"X-Test": "1"}) == {
        "X-Test": "1",
        "Authorization": "Bearer mds_token_from_file",
    }


def test_gcs_auth_headers_allows_no_token(monkeypatch):
    monkeypatch.delenv("MDS_GCS_API_TOKEN_FILE", raising=False)

    assert read_gcs_api_token() is None
    assert gcs_auth_headers() == {}


def test_native_station_url_honors_installed_https_prefix(monkeypatch):
    from src.gcs_auth_client import gcs_api_url
    monkeypatch.setenv("MDS_GCS_API_BASE_URL", "https://station.example/mds/")
    assert gcs_api_url("/api/v1/fleet/configuration", host="192.0.2.1", port=5030) == \
        "https://station.example/mds/api/v1/fleet/configuration"


def test_first_native_request_reads_installed_url_before_resolving_legacy_host(tmp_path):
    local = tmp_path / "local.env"
    local.write_text("MDS_GCS_API_BASE_URL=https://station.example/mds\nMDS_GCS_IP=192.0.2.1\n")
    env = {key: value for key, value in os.environ.items() if key != "MDS_GCS_API_BASE_URL"}
    env["MDS_LOCAL_ENV_FILE"] = str(local)
    result = subprocess.run([sys.executable, "-c", "from src.gcs_auth_client import gcs_api_url; "
        "print(gcs_api_url('/api/v1/fleet/configuration'))"], env=env, text=True, capture_output=True, check=True)
    assert result.stdout.strip() == "https://station.example/mds/api/v1/fleet/configuration"


def test_native_station_url_handles_ipv6_and_legacy_host_port(monkeypatch):
    from src.gcs_auth_client import gcs_api_url
    monkeypatch.delenv("MDS_GCS_API_BASE_URL", raising=False)
    assert gcs_api_url("/api/v1/fleet/heartbeats", host="2001:db8::4", port=5030) == \
        "http://[2001:db8::4]:5030/api/v1/fleet/heartbeats"


@pytest.mark.parametrize("suffix", ["/api", "/api/v1", "/api/v1/fleet/candidates/announce", "/api/v1/fleet/node-boot-status"])
def test_native_station_endpoint_matches_bootstrap_normalization(monkeypatch, suffix):
    from src.gcs_auth_client import gcs_api_url
    monkeypatch.setenv("MDS_GCS_API_BASE_URL", "https://station.example/mds" + suffix)
    assert gcs_api_url("/api/v1/fleet/configuration") == "https://station.example/mds/api/v1/fleet/configuration"


@pytest.mark.parametrize("base", ["ftp://station.example", "https://user:pass@station.example",
    "https://station.example/?secret=x", "https://station.example/#fragment", "https://",
    "https://station.example:99999", "https://station.example/../other", " https://station.example",
    "https://station.example/\n"])
def test_invalid_explicit_station_url_never_falls_back_to_another_host(monkeypatch, base):
    from src.gcs_auth_client import gcs_api_url
    monkeypatch.setenv("MDS_GCS_API_BASE_URL", base)
    with pytest.raises(ValueError):
        gcs_api_url("/api/v1/fleet/configuration", host="192.0.2.1", port=5030)


def test_single_label_station_named_api_keeps_its_authority(monkeypatch):
    from src.gcs_auth_client import gcs_api_url
    monkeypatch.setenv("MDS_GCS_API_BASE_URL", "http://api")
    assert gcs_api_url("/api/v1/fleet/configuration") == "http://api/api/v1/fleet/configuration"


@pytest.mark.parametrize("delimiter", ["?", "#"])
def test_empty_url_delimiters_are_not_an_api_prefix(monkeypatch, delimiter):
    from src.gcs_auth_client import gcs_api_url
    monkeypatch.setenv("MDS_GCS_API_BASE_URL", "https://station.example/" + delimiter)
    with pytest.raises(ValueError):
        gcs_api_url("/api/v1/fleet/configuration")
