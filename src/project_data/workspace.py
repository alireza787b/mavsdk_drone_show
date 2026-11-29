"""The one project edited by this station. Selection never changes device assignments."""
from hashlib import sha256

from .bundles import backup_selection_tag
from .contracts import RevisionConflict, canonical_bytes, identifier, label


def migrate_v8(catalog):
    """Keep old project IDs and history. Only an unambiguous eligible workspace is inherited."""
    from .library_review import list_saved_projects
    db = catalog._db
    db.execute("""CREATE TABLE project_workspace_history (
        generation INTEGER PRIMARY KEY CHECK(generation>0),
        project_id TEXT NOT NULL REFERENCES projects(project_id),
        actor TEXT NOT NULL, created_at TEXT NOT NULL)""")
    db.execute("""CREATE TABLE project_workspace_legacy (
        project_id TEXT PRIMARY KEY REFERENCES projects(project_id))""")
    db.execute("CREATE INDEX project_audit_sequence ON audit_events(project_id,event_id)")
    for action in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER immutable_workspace_{action.lower()} BEFORE {action} ON project_workspace_history
                    BEGIN SELECT RAISE(ABORT, 'workspace history is immutable'); END""")
    projects = list_saved_projects(catalog)
    db.executemany("INSERT INTO project_workspace_legacy(project_id) VALUES(?)",
                   [(project["project_id"],) for project in projects])
    if len(projects) == 1 and _has_fleet_plan(db, projects[0]["project_id"]):
        _select(db, projects[0]["project_id"], "migration")
    db.execute("PRAGMA user_version=8")


def _has_fleet_plan(db, project_id):
    return db.execute("""SELECT 1 FROM current_revisions WHERE project_id=?
        AND domain='fleet-plan' AND resource_id='default'""", (project_id,)).fetchone() is not None


def _select(db, project_id, actor):
    from .catalog import _now
    db.execute("INSERT INTO project_workspace_history(project_id, actor, created_at) VALUES(?,?,?)",
               (project_id, actor, _now()))


def selection(catalog):
    row = catalog._db.execute("""SELECT generation, project_id FROM project_workspace_history
                                  ORDER BY generation DESC LIMIT 1""").fetchone()
    return (row[0], row[1]) if row else (0, None)


def selection_generation(catalog):
    with catalog._access():
        return selection(catalog)[0]


def check_edit(catalog, project_id, expected_generation):
    """Check on the writer connection inside the transaction that advances the head."""
    generation, current = selection(catalog)
    if (current is not None and current != project_id) or (
            expected_generation is not None and generation != expected_generation):
        raise RevisionConflict("Station project changed since review")


def _candidate(catalog, project):
    event = catalog._db.execute("SELECT MAX(event_id) FROM audit_events WHERE project_id=?",
                                (project["project_id"],)).fetchone()[0]
    tag = sha256(canonical_bytes([project["project_id"], project["name"], event])).hexdigest()
    return {**project, "etag": f'"candidate:{tag}"'}


def _state(catalog, *, candidates=False):
    from .library_review import list_saved_projects
    projects = []
    history = []
    if catalog is not None:
        history = catalog._db.execute("""SELECT h.generation,p.project_id,p.name,p.created_at
            FROM project_workspace_history h JOIN projects p USING(project_id)
            ORDER BY h.generation DESC LIMIT 2""").fetchall()
        if not history and candidates:
            # Intermediate import receipts from this software version are staged
            # files, never legacy choices surfaced as extra operator projects.
            inherited = {row[0] for row in catalog._db.execute("SELECT project_id FROM project_workspace_legacy")}
            if inherited:
                projects = [_candidate(catalog, project) for project in list_saved_projects(catalog)
                            if project["project_id"] in inherited and _has_fleet_plan(catalog._db, project["project_id"])]
    def project_at(index):
        if index >= len(history):
            return None
        row = history[index]
        return _candidate(catalog, {key: row[key] for key in ("project_id", "name", "created_at")})

    current, previous = project_at(0), project_at(1)
    generation = history[0]["generation"] if history else 0
    tag = sha256(canonical_bytes([generation, current])).hexdigest()
    return {"generation": generation, "etag": f'"workspace:{tag}"', "project": current,
            "previous": previous, "candidates": projects}


def read_workspace(catalog):
    if catalog is None:
        return _state(None)
    with catalog._transaction(write=False):
        return _state(catalog, candidates=True)


class WorkspaceReviewRequired(ValueError):
    """A newly staged backup needs its original content review before selection."""


def _unselected_import(catalog, project_id):
    return catalog._db.execute("""SELECT 1 FROM project_provenance
        WHERE project_id=? AND source_snapshot_digest IS NOT NULL
          AND project_id NOT IN (SELECT project_id FROM project_workspace_legacy)
          AND project_id NOT IN (SELECT project_id FROM project_workspace_history)""",
        (project_id,)).fetchone() is not None


def choose_workspace(service, project_id, *, expected_tag, candidate_etag, actor):
    from .library_review import _project_metadata
    catalog = service.catalog
    backup_review = candidate_etag is not None and candidate_etag.startswith('"backup:')
    identifier(project_id)
    actor = label(actor, maximum=128)
    with catalog._transaction(write=False):
        if _state(catalog)["etag"] != expected_tag:
            raise RevisionConflict("Station project changed since review")
        project, _, _, archived, _ = _project_metadata(catalog, project_id)
        if archived or not _has_fleet_plan(catalog._db, project_id):
            raise ValueError("Choose a project with a saved fleet")
        target_tag = _candidate(catalog, project)["etag"]
        if not backup_review and _unselected_import(catalog, project_id):
            raise WorkspaceReviewRequired("Review the original backup before selecting it")
        if not backup_review and candidate_etag is not None and candidate_etag != target_tag:
            raise RevisionConflict("Reviewed project changed")
    # Validate the entire project and its external objects outside the writer lock.
    snapshot = service.snapshot(project_id)
    if backup_review and backup_selection_tag(snapshot["project"]["name"], snapshot["resources"], snapshot["heads"]) != candidate_etag:
        raise RevisionConflict("The staged project no longer matches its reviewed backup")
    with catalog._transaction():
        state = _state(catalog)
        project, _, _, archived, _ = _project_metadata(catalog, project_id)
        if (state["etag"] != expected_tag or archived or _candidate(catalog, project)["etag"] != target_tag):
            raise RevisionConflict("Station or reviewed project changed")
        if not state["project"] or state["project"]["project_id"] != project_id:
            _select(catalog._db, project_id, actor)
        return _state(catalog)
