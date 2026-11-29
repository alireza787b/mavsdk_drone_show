"""Saved-project metadata and reference review, independent of live setup."""
from hashlib import sha256

from .workspace import check_edit, selection
from .catalog import _now
from .contracts import RevisionConflict, canonical_bytes, identifier, label


MAX_REVIEW_ITEMS = 200
MAX_REVIEW_REFERENCES = 500


class ProjectReviewTooLarge(ValueError):
    """The complete library review does not fit the interactive view."""


class ProjectArchiveBlocked(ValueError):
    """The saved copy is retained by setup history."""


# An old maintenance reader can still read archived copies by exact ID. If
# setup history ever references an archived copy, it is visible again. This
# query changes library presentation, never installation assignment.
# Group the append-only history once, not once for every displayed project.
_VISIBILITY = """
    WITH metadata AS (
        SELECT project_id, MAX(revision) AS metadata_revision,
               MAX(CASE WHEN action IN ('archive_project', 'restore_project') THEN event_id END) AS archive_event_id
        FROM audit_events
        WHERE (:project_id IS NULL OR project_id=:project_id)
          AND action IN ('rename_project', 'archive_project', 'restore_project')
        GROUP BY project_id
    ), retained AS (
        SELECT DISTINCT project_id FROM configuration_assignments
        WHERE :project_id IS NULL OR project_id=:project_id
    ), visibility AS (
        SELECT p.project_id, p.name, p.created_at,
               COALESCE(metadata.metadata_revision, 0) AS metadata_revision,
               retained.project_id IS NOT NULL AS has_retained_assignment,
               COALESCE(a.action='archive_project' AND retained.project_id IS NULL, 0) AS archived
        FROM projects p
        LEFT JOIN metadata ON metadata.project_id=p.project_id
        LEFT JOIN audit_events a ON a.event_id=metadata.archive_event_id
        LEFT JOIN retained ON retained.project_id=p.project_id
        WHERE :project_id IS NULL OR p.project_id=:project_id
    )
"""


def list_saved_projects(catalog, *, archived: bool = False) -> list[dict]:
    with catalog._access():
        return [dict(row) for row in catalog._db.execute(
            f"""{_VISIBILITY} SELECT project_id, name, created_at FROM visibility
            WHERE archived=:archived ORDER BY created_at, project_id""",
            {"project_id": None, "archived": int(archived)},
        )]


def _project_metadata(catalog, project_id):
    row = catalog._db.execute(
        f"{_VISIBILITY} SELECT * FROM visibility", {"project_id": project_id},
    ).fetchone()
    if row is None:
        raise LookupError("Project not found")
    project = {key: row[key] for key in ("project_id", "name", "created_at")}
    retained = bool(row["has_retained_assignment"])
    archived = bool(row["archived"])
    revision = row["metadata_revision"]
    version = [project_id, project["name"], archived, retained, revision]
    generation, _ = selection(catalog)
    if generation:
        version.append(generation)
    checksum = sha256(canonical_bytes(version)).hexdigest()
    return project, f'"saved-project:{checksum}"', revision, archived, retained


def _record_change(catalog, project_id: str, revision: int, action: str, actor: str) -> None:
    catalog._db.execute(
        "INSERT INTO audit_events VALUES (NULL, ?, 'project-metadata', 'default', ?, ?, ?, ?)",
        (project_id, revision + 1, action, actor, _now()),
    )


def review_saved_project(catalog, project_id: str) -> tuple[dict, str]:
    """Review saved heads and retained references in one transaction.

    No resource bodies, addresses, or live readiness are returned. Reference
    counts include old revisions; that evidence is not permission to remove.
    """
    identifier(project_id)
    with catalog._transaction(write=False):
        project, tag, _, archived, retained_assignment = _project_metadata(catalog, project_id)
        heads = [dict(row) for row in catalog._db.execute(
            """SELECT domain, resource_id FROM current_revisions WHERE project_id=?
            ORDER BY domain, resource_id LIMIT ?""", (project_id, MAX_REVIEW_ITEMS + 1),
        )]
        if len(heads) > MAX_REVIEW_ITEMS:
            raise ProjectReviewTooLarge("Too many saved items for interactive review")
        references = [dict(row) for row in catalog._db.execute(
            """SELECT d.ref_domain AS target_domain, d.ref_resource_id AS target_resource_id,
                      d.domain, d.resource_id, COUNT(*) AS reference_count
            FROM revision_references AS d JOIN current_revisions AS h
              ON h.project_id=d.project_id AND h.domain=d.ref_domain AND h.resource_id=d.ref_resource_id
            WHERE d.project_id=?
            GROUP BY d.ref_domain, d.ref_resource_id, d.domain, d.resource_id
            ORDER BY d.ref_domain, d.ref_resource_id, d.domain, d.resource_id LIMIT ?""",
            (project_id, MAX_REVIEW_REFERENCES + 1),
        )]
        if len(references) > MAX_REVIEW_REFERENCES:
            raise ProjectReviewTooLarge("Too many saved references for interactive review")
    return {"project": project, "items": heads, "references": references,
            "has_retained_assignment": retained_assignment, "archived": archived}, tag


def rename_saved_project(catalog, project_id: str, name: str, *, expected_tag: str, actor: str) -> dict:
    """Change only the saved display name; record the change without delivery."""
    identifier(project_id)
    name, actor = label(name), label(actor, maximum=128)
    with catalog._transaction():
        project, tag, revision, _, _ = _project_metadata(catalog, project_id)
        check_edit(catalog, project_id, expected_generation=None)
        if expected_tag != tag:
            raise RevisionConflict("Saved project name changed since review")
        if project["name"] != name:
            catalog._db.execute("UPDATE projects SET name=? WHERE project_id=?", (name, project_id))
            _record_change(catalog, project_id, revision, "rename_project", actor)
            project["name"] = name
        return project


def set_saved_project_archive(catalog, project_id: str, archived: bool, *, expected_tag: str, actor: str) -> dict:
    """Change library visibility only, retaining every revision and asset."""
    identifier(project_id)
    actor = label(actor, maximum=128)
    if type(archived) is not bool:
        raise ValueError("Archive choice must be explicit")
    with catalog._transaction():
        project, tag, revision, previous, retained = _project_metadata(catalog, project_id)
        if expected_tag != tag:
            raise RevisionConflict("Saved project changed since review")
        if archived and (retained or catalog._db.execute(
                "SELECT 1 FROM project_workspace_history WHERE project_id=? LIMIT 1", (project_id,)).fetchone()):
            raise ProjectArchiveBlocked("Referenced by setup history")
        if archived != previous:
            action = "archive_project" if archived else "restore_project"
            _record_change(catalog, project_id, revision, action, actor)
        return {"project": project, "archived": archived}
