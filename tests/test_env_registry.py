import ast
import json
import re
from pathlib import Path

import pytest

from src.settings.env_registry import EnvRegistryError, coerce_value, load_env_registry
from tools.audit_mds_env_registry import audit_mds_env_references
from tools.generate_mds_env_reference import DEFAULT_OUTPUT_PATH, build_env_reference_markdown


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_group_names_are_declared_once_and_older_registries_still_load(tmp_path):
    row = {**load_env_registry().require("MDS_LOG_LEVEL").to_public_dict(), "domain": "field-notes"}
    for filename, groups in (("current", {"groups": {"field-notes": "Field notes"}}), ("legacy", {})):
        path = tmp_path / (filename + ".json")
        path.write_text(json.dumps({"version": 1, **groups, "entries": [row]}))
        registry = load_env_registry(path)
        expected = "Field notes" if groups else None
        assert registry.group_label("field-notes") == expected
        assert registry.public_payload()["entries"][0]["group_label"] == expected
    unknown = tmp_path / "typo.json"
    unknown.write_text(json.dumps({"version": 1, "groups": {"field-notes": "Field notes"},
                                   "entries": [{**row, "domain": "field-note"}]}))
    with pytest.raises(EnvRegistryError, match="missing group definition"):
        load_env_registry(unknown)


def _extract_mds_keys(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    return set(re.findall(r"\bMDS_[A-Z0-9_]+\b", text))


def test_env_registry_loads_without_raw_secret_entries():
    registry = load_env_registry()

    assert registry.version >= 1
    assert registry.content_hash
    assert registry.require("MDS_AUTH_ENABLED").domain == "auth"
    assert not [entry.name for entry in registry.entries.values() if entry.secret]


def test_documented_params_bindings_point_to_real_assignments_using_each_env_key():
    registry = load_env_registry()
    bindings = {key: entry.params_attribute for key, entry in registry.entries.items() if entry.params_attribute}
    assert bindings["MDS_GCS_API_PORT"] == "gcs_api_port"
    assert bindings["MDS_ULOG_DOWNLOAD_MAX_JOBS"] == "ULOG_DOWNLOAD_MAX_JOBS"
    lookup_names = {(registry.require(key).scope, attr.casefold()) for key, attr in bindings.items()}
    assert len(lookup_names) == len(bindings), "Each Params name needs one settings row per target"
    module = ast.parse((REPO_ROOT / "src/params.py").read_text())
    params = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == "Params")
    assignments = {target.id: node.value for node in params.body if isinstance(node, ast.Assign)
                   for target in node.targets if isinstance(target, ast.Name)}
    for key, attr in bindings.items():
        assert any(isinstance(node, ast.Constant) and node.value == key for node in ast.walk(assignments[attr]))
    assert "params_attribute" not in registry.require("MDS_LOG_LEVEL").to_public_dict()


def test_show_preparation_is_visible_and_requires_coordinated_deployment_restart():
    entry = load_env_registry().require("MDS_SYNCHRONIZED_SHOW_PREPARATION_SEC")
    assert entry.scope == "deployment"
    assert entry.default == 10
    assert entry.value_type == "float"
    assert entry.ui_visibility == "advanced"
    assert entry.restart_required == "manual"
    assert entry.apply_action == "manual"
    assert entry.editable is False
    assert entry.source_of_truth == "/etc/mds/gcs.env and /etc/mds/local.env"


def test_supervisor_home_override_is_registered_but_resolved_home_is_shell_local():
    registry = load_env_registry()
    entry = registry.require("MDS_USER_HOME")

    assert entry.scope == "bootstrap"
    assert entry.domain == "runtime"
    assert entry.source_of_truth == "process env"
    assert entry.value_type == "path"
    assert entry.editable is False

    audit = audit_mds_env_references()
    assert "MDS_USER_HOME" in audit.registered
    assert "MDS_USER_HOME" not in audit.internal
    assert "MDS_RESOLVED_USER_HOME" not in {
        *audit.registered,
        *audit.internal,
        *audit.unclassified,
    }


def test_env_registry_covers_active_templates():
    registry = load_env_registry()
    expected_keys = set()
    expected_keys.update(_extract_mds_keys(REPO_ROOT / "deployment" / "defaults.env"))
    expected_keys.update(_extract_mds_keys(REPO_ROOT / "tools" / "local.env.template"))

    missing = sorted(key for key in expected_keys if registry.get(key) is None)

    assert missing == []


def test_env_registry_docs_links_exist():
    registry = load_env_registry()

    missing_docs = sorted(
        {entry.docs for entry in registry.entries.values() if not (REPO_ROOT / entry.docs).exists()}
    )

    assert missing_docs == []


def test_active_mds_env_references_are_registered_or_classified():
    result = audit_mds_env_references()

    assert result.unclassified == {}


def test_generated_env_registry_reference_is_current():
    expected = build_env_reference_markdown(load_env_registry())

    assert DEFAULT_OUTPUT_PATH.read_text(encoding="utf-8") == expected


def test_legacy_git_publication_setting_is_retired():
    registry = load_env_registry()
    setting = registry.require("MDS_GIT_AUTO_PUSH")
    assert setting.deprecated
    assert not setting.editable
    assert setting.default is False
    assert setting.restart_required == "none"
    assert setting.apply_action == "none"
    assert registry.classify_keys({"MDS_GIT_AUTO_PUSH": "true"})["deprecated"] == ["MDS_GIT_AUTO_PUSH"]


def test_env_registry_classifies_unknown_keys():
    registry = load_env_registry()

    result = registry.classify_keys(
        {
            "MDS_AUTH_ENABLED": "true",
            "MDS_GCS_API_TOKEN": "raw-token",
            "GCS_PORT": "5030",
        }
    )

    assert result["known"] == ["MDS_AUTH_ENABLED"]
    assert "GCS_PORT" in result["deprecated"]
    assert result["unknown"] == ["MDS_GCS_API_TOKEN"]


def test_env_registry_coerces_and_validates_values():
    registry = load_env_registry()

    assert coerce_value(registry.require("MDS_AUTH_ENABLED"), "yes") == "true"
    assert coerce_value(registry.require("MDS_AUTH_SESSION_TTL_HOURS"), "24") == "24"
    assert coerce_value(registry.require("MDS_MODE"), "real") == "real"

    with pytest.raises(EnvRegistryError):
        coerce_value(registry.require("MDS_AUTH_ENABLED"), "maybe")

    with pytest.raises(EnvRegistryError):
        coerce_value(registry.require("MDS_MODE"), "lab")

    with pytest.raises(KeyError):
        registry.require("MDS_GCS_API_TOKEN")


@pytest.mark.parametrize("value", [0, -0.5, "nan", "inf", "1e9999", False, {}, None])
def test_ulog_timeout_rejects_values_the_proxy_cannot_use(value):
    timeout = load_env_registry().require("MDS_ULOG_PROXY_TIMEOUT_SEC")
    assert coerce_value(timeout, 0.25) == "0.25"
    with pytest.raises(EnvRegistryError):
        coerce_value(timeout, value)


def test_portability_is_opt_in_and_checked_against_native_registry_rules():
    from dataclasses import asdict
    from src.settings.env_registry import EnvRegistryEntry

    registry = load_env_registry()
    portable = {entry.name for entry in registry.entries.values() if entry.project_portable}
    assert {"MDS_LOG_LEVEL", "MDS_PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED"} <= portable
    assert portable.isdisjoint({"MDS_HW_ID", "MDS_GCS_API_TOKEN_FILE", "MDS_LOCAL_ENV_FILE"})
    template = asdict(registry.require("MDS_LOG_LEVEL"))
    for override in (
        {"project_portable": "false"}, {"scope": "bootstrap"}, {"secret": True}, {"editable": False},
        {"editable": "false"}, {"deprecated": True}, {"value_type": "path"}, {"value_type": "url"},
        {"value_type": "csv"}, {"allowed_values": []}, {"allowed_values": "INFO"}, {"allowed_values": ["info", "INFO"]},
        {"allowed_values": ["INFO", None]}, {"allowed_values": ["INFO", "free\ntext"]}, {"default": None},
    ):
        with pytest.raises(EnvRegistryError):
            EnvRegistryEntry.from_dict({**template, **override})
    del template["project_portable"]
    assert not EnvRegistryEntry.from_dict(template).project_portable


def test_numeric_minimum_is_inclusive_and_validates_registry_metadata():
    from src.settings.env_registry import EnvRegistryEntry
    from src.settings.env_status import build_env_value_payload

    template = load_env_registry().require("MDS_LOG_LEVEL").to_public_dict()
    numeric = {**template, "value_type": "float", "allowed_values": [], "default": 0.5, "minimum": 0.5}
    entry = EnvRegistryEntry.from_dict(numeric)
    assert coerce_value(entry, 0.5) == "0.5"
    assert entry.to_public_dict()["minimum"] == 0.5
    assert build_env_value_payload(entry, {})["minimum"] == 0.5
    assert coerce_value(EnvRegistryEntry.from_dict({**numeric, "maximum": 0.5}), 0.5) == "0.5"
    for value in (0.49, None, "", False, float("inf")):
        with pytest.raises(EnvRegistryError):
            coerce_value(entry, value)
    for override in (
        {"minimum": "0.5"}, {"minimum": False}, {"minimum": float("nan")},
        {"minimum": 1}, {"maximum": 0}, {"exclusive_minimum": 0},
        {"value_type": "string"}, {"value_type": "boolean"},
    ):
        with pytest.raises(EnvRegistryError):
            EnvRegistryEntry.from_dict({**numeric, **override})
