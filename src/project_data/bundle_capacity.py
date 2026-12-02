"""Transactional backup capacity check for a portable project resource edit."""

from . import bundles
from .bundle_manifest import BundleError
from .resources import RESOURCE_DOMAINS
from .revision_graph import reference_key


def check_bundle_capacity(service, previous_revision, saved):
    """Size the exporter's manifest against proposed heads before committing the edit.

    Catalog payloads are immutable canonical UTF-8. Existing payloads therefore
    contribute their stored byte lengths exactly, without reading them into Python.
    """
    db = service.catalog._db
    project_id = saved["project_id"]
    project = db.execute("SELECT project_id, name FROM projects WHERE project_id=?", (project_id,)).fetchone()
    rows = db.execute(
        """SELECT c.domain, c.resource_id, c.revision, r.digest, length(CAST(r.payload AS BLOB)) AS payload_bytes
           FROM current_revisions c JOIN revisions r USING (project_id, domain, resource_id, revision)
           WHERE c.project_id=? LIMIT ?""", (project_id, bundles.MAX_RESOURCES + 1),
    ).fetchall()
    if len(rows) > bundles.MAX_RESOURCES:
        raise BundleError(f"The project backup supports at most {bundles.MAX_RESOURCES} current resources")
    if any(row["domain"] not in RESOURCE_DOMAINS and row["domain"] != "fleet-plan" for row in rows):
        raise BundleError("This project contains a resource type unsupported by project backup")
    if db.execute("""SELECT 1 FROM current_revisions JOIN revision_references
                     USING (project_id, domain, resource_id, revision) WHERE project_id=? LIMIT 1""",
                  (project_id,)).fetchone():
        # No current typed resource domain supports pinned dependencies.
        raise BundleError("This project contains resource references unsupported by project backup")

    saved_key = reference_key(saved)
    resources, heads, payload_bytes = {}, [], 0
    for row in rows:
        key = reference_key(row)
        head = {field: row[field] for field in ("domain", "resource_id", "revision")}
        heads.append(head)
        # Keep the new payload in the enclosing shape for the writer's JSON nesting check.
        payload = saved["payload"] if key == saved_key else 0
        if key != saved_key:
            payload_bytes += row["payload_bytes"] - 1  # Replace the one-byte JSON placeholder.
        resources[key] = {**head, "digest": row["digest"], "payload": payload, "assets": [], "references": []}

    checksums = set()
    for index, row in enumerate(db.execute(
        """SELECT c.domain, c.resource_id, c.revision, a.digest FROM current_revisions c JOIN revision_assets a
           USING (project_id, domain, resource_id, revision) WHERE c.project_id=?""", (project_id,),
    )):
        if index >= bundles.MAX_MANIFEST_BYTES // 64:
            raise BundleError("Bundle manifest exceeds its size limit")
        checksums.add(row["digest"])
        resources[reference_key(row)]["assets"].append(row["digest"])
    if len(checksums) > bundles.MAX_OBJECTS:
        raise BundleError("The project backup exceeds its object count limit")

    inventory = bundles._object_inventory(checksums, lambda _: 0)
    manifest = bundles._export_manifest(project, list(resources.values()), heads, inventory)
    minimum_size = len(bundles._manifest_bytes(manifest)) + payload_bytes
    if minimum_size > bundles.MAX_MANIFEST_BYTES:
        raise BundleError("Bundle manifest exceeds its size limit")

    # Ordinary dashboard edits retain or remove previously reviewed object references.
    # Only a new pin can increase total object bytes. A near-full manifest also
    # requires the exact decimal widths of the object sizes.
    prior_assets = {row[0] for row in db.execute(
        """SELECT digest FROM revision_assets WHERE project_id=? AND domain=? AND resource_id=? AND revision=?""",
        (project_id, saved["domain"], saved["resource_id"], previous_revision),
    )} if saved["assets"] else set()
    maximum_size = minimum_size + len(checksums) * (len(str(bundles.MAX_ASSET_BYTES)) - 1)
    if maximum_size <= bundles.MAX_MANIFEST_BYTES and not set(saved["assets"]) - prior_assets:
        return
    sizes = [service.assets.size(checksum) for checksum in checksums]
    if any(size > bundles.MAX_ASSET_BYTES for size in sizes) or sum(sizes) > bundles.MAX_TOTAL_ASSET_BYTES:
        raise BundleError("The project backup exceeds its object size limit")
    if minimum_size + sum(len(str(size)) - 1 for size in sizes) > bundles.MAX_MANIFEST_BYTES:
        raise BundleError("Bundle manifest exceeds its size limit")
