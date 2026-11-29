"""Review flat legacy metadata before placing it in a portable field namespace."""
from collections import Counter
from dataclasses import dataclass, field

from src.project_data.resources import validate_extension_fields


# Documented per-aircraft metadata in docs/guides/config-json-format.md.
DOCUMENTED_FLEET_FIELDS = frozenset({"maintenance_tag", "payload_type", "role_hint", "ready_for_show"})
# These names refer to station connectivity, provisioning, or environment data
# in MDS. A flat legacy column does not establish portable project ownership.
_STATION_FIELDS = frozenset({"debug_port", "ssid", "bssid", "wifi_profile", "wifi_profiles", "mavlink_profile",
                             "mavlink_profiles", "node_identity", "enrollment_id", "ssh_key", "gcs_env", "local_env"})


def _installation_field(value):
    if isinstance(value, dict):
        return any(key.casefold() in _STATION_FIELDS or _installation_field(nested) for key, nested in value.items())
    return isinstance(value, list) and any(_installation_field(item) for item in value)


@dataclass
class FieldReview:
    blocked: Counter = field(default_factory=Counter)
    eligible: bool = False
    included: set[str] = field(default_factory=set)
    issue: str = ""


def review_flat_fields(rows, header, domain, known, *, include):
    """Move approved flat fields in memory. Preserve the original bytes on disk."""
    unexpected = Counter(key for row in rows for key in row if key not in known)
    for key in header:
        if key not in known:
            unexpected.setdefault(key, 0)
    if domain not in {"fleet", "origin"}:
        return FieldReview(blocked=unexpected)

    namespaced = [row["extensions"] for row in rows if "extensions" in row]
    if "extensions" in header and not namespaced:
        return FieldReview(blocked=Counter({"extensions": 0}), issue="An empty portable field column needs review.")
    if not unexpected and not namespaced:
        return FieldReview()
    documented = DOCUMENTED_FLEET_FIELDS if domain == "fleet" else set()
    additional = Counter({key: count for key, count in unexpected.items() if key not in documented})
    all_fields = unexpected.copy()
    if namespaced:
        all_fields["extensions"] = len(namespaced)
    if any(count == 0 for count in unexpected.values()):
        # A project stores metadata on records. An empty CSV header has no row
        # on which to preserve its custom column definitions.
        return FieldReview(blocked=all_fields, issue="Empty custom columns need a record before they can be copied.")
    for row in rows:
        flat = {k: row[k] for k in unexpected.keys() & row.keys()}
        explicit = row.get("extensions", {})
        if not isinstance(explicit, dict):
            return FieldReview(blocked=all_fields, issue="The legacy extensions field must be an object to review its members.")
        if flat.keys() & explicit.keys():
            return FieldReview(blocked=all_fields, issue="A flat field also appears in portable fields.")
        fields = {**explicit, **flat}
        if _installation_field(fields):
            return FieldReview(blocked=all_fields, issue="Station settings must be reviewed in their owning workspace.")
        try:
            validate_extension_fields(domain, fields)
        except ValueError:
            return FieldReview(blocked=all_fields, issue="One or more fields cannot be stored as portable metadata.")
        additional.update(explicit.keys())
    reviewable = bool(additional or namespaced)
    detail = "Review the legacy extensions object. Its member names will become portable fields." if namespaced else ""
    if reviewable and not include:
        blocked = additional or Counter({"extensions": len(namespaced)})
        return FieldReview(blocked=blocked, eligible=True,
                           issue=detail or "Additional station fields are available for review.")
    for row in rows:
        keys = unexpected.keys() & row.keys()
        if keys:
            row["extensions"] = {**row.get("extensions", {}), **{k: row.pop(k) for k in keys}}
    return FieldReview(eligible=reviewable, included=set(additional), issue=detail)
