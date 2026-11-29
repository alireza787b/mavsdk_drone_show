"""Graph operations within the catalog's existing transaction/connection owner.

Imports preserve project-scoped resource and revision identities, not deployment
authority. Typed services must validate domain schemas and asset objects first.
"""
from .catalog import _prepare_project, _prepare_revision
from .contracts import digest, identifier, label, revision_number
from .revision_graph import MAX_GRAPH_REFERENCES, MAX_GRAPH_REVISIONS, graph_order, reference_key

_RECORD_FIELDS = {"domain", "resource_id", "revision", "payload", "assets", "references"}


def graph_snapshot(catalog, project_id):
    with catalog._transaction(write=False):
        catalog._require_project(project_id)
        count = catalog._db.execute(
            "SELECT COUNT(*) FROM current_revisions WHERE project_id=?", (project_id,)).fetchone()[0]
        if count > MAX_GRAPH_REVISIONS:
            raise ValueError("Revision graph exceeds its head limit")
        snapshot = catalog._snapshot_in_transaction(project_id)
        heads = [{field: row[field] for field in ("domain", "resource_id", "revision")}
                 for row in snapshot["resources"]]
        records = {reference_key(row): row for row in snapshot["resources"]}
        pending = list(records.values())
        edges = 0
        while pending:
            record = pending.pop()
            edges += len(record["references"])
            if edges > MAX_GRAPH_REFERENCES:
                raise ValueError("Revision graph exceeds its reference limit")
            for reference in record["references"]:
                key = reference_key(reference)
                if key in records:
                    continue
                if len(records) >= MAX_GRAPH_REVISIONS:
                    raise ValueError("Revision graph exceeds its record limit")
                target = catalog.get_revision(project_id, reference["domain"], reference["revision"],
                                              resource_id=reference["resource_id"])
                if target is None:
                    raise ValueError("Stored revision graph has a missing dependency")
                records[key] = target
                pending.append(target)
        ordered_records = [records[key] for key in sorted(records)]
        if ordered_records:
            heads, _ = graph_order(ordered_records, heads)
        return {**snapshot, "heads": heads, "resources": ordered_records}


def import_graph(catalog, name, resources, heads, *, actor, project_id=None,
                 source_project_id=None, source_snapshot_digest=None):
    project = _prepare_project(name, project_id)
    actor = label(actor, maximum=128)
    if source_project_id is not None:
        identifier(source_project_id)
    if source_snapshot_digest is not None:
        digest(source_snapshot_digest)
        if source_project_id is None:
            raise ValueError("Source snapshot digest requires source project identity")
    if not isinstance(resources, list) or not resources or len(resources) > MAX_GRAPH_REVISIONS:
        raise ValueError("Import requires a bounded nonempty revision graph")
    prepared, graph = {}, []
    for resource in resources:
        if not isinstance(resource, dict) or set(resource) != _RECORD_FIELDS:
            raise ValueError("Invalid graph resource fields")
        number = revision_number(resource["revision"])
        item = _prepare_revision(resource["domain"], resource["payload"], actor, resource["assets"],
                                 resource_id=resource["resource_id"], references=resource["references"])
        key = (item.domain, item.resource_id, number)
        if key in prepared:
            raise ValueError("Duplicate graph revision identity")
        prepared[key] = item
        graph.append({"domain": item.domain, "resource_id": item.resource_id, "revision": number,
                      "references": list(item.references)})
    normalized_heads, order = graph_order(graph, heads)
    with catalog._transaction():
        catalog._insert_project(project)
        if source_project_id is not None:
            catalog._db.execute("INSERT INTO project_provenance VALUES (?, ?, ?, ?, ?)",
                (project["project_id"], source_project_id, source_snapshot_digest, project["created_at"], actor))
        saved = {}
        for key in order:
            saved[key] = catalog._insert_prepared_revision(project["project_id"], prepared[key], key[2], set_head=False)
        catalog._db.executemany("INSERT INTO current_revisions VALUES (?, ?, ?, ?)",
            [(project["project_id"], head["domain"], head["resource_id"], head["revision"])
             for head in normalized_heads])
    return {"project": project, "resources": [saved[key] for key in sorted(saved)], "heads": normalized_heads}
