"""Catalog pointers and review guards shared by installed station mission inputs."""
from dataclasses import dataclass
import hashlib
import json

from .contracts import RevisionConflict, canonical_bytes


@dataclass
class StationSelection:
    scope: list
    revision: int
    current: dict | None
    previous: dict | None
    legacy_basis: tuple | None = None

    @classmethod
    def load(cls, catalog, table, decode, missing_error):
        row = catalog._db.execute(f"""SELECT deployment_id,revision,current_package,previous_package
            FROM {table} LEFT JOIN deployment_context ON singleton=1 WHERE id=1""").fetchone()
        if row is None:
            raise missing_error
        deployment, revision, current, previous = row
        identity = catalog._identity
        scope = [str(identity.path), identity.device, identity.inode, deployment, table]
        return cls(scope, revision, decode(current), decode(previous))

    def token(self):
        basis = [self.scope, self.revision, self.current if self.revision else None, self.previous,
                 json.dumps(self.legacy_basis)]
        return hashlib.sha256(canonical_bytes(basis)).hexdigest()

    def check_review(self, head, *, project_id, workspace_generation, show_revision, station_revision):
        if (type(workspace_generation) is not int or (show_revision is not None and type(show_revision) is not int)
                or (project_id, workspace_generation, show_revision) != head or station_revision != self.token()):
            raise RevisionConflict("The station project or show changed since review")

    def commit(self, catalog, table, selected, previous, actor):
        catalog._db.execute(f"""UPDATE {table} SET revision=revision+1,current_package=?,previous_package=?,actor=?
                                WHERE id=1""", (canonical_bytes(selected).decode(),
                                                canonical_bytes(previous).decode() if previous is not None else None, actor))
        return type(self)(self.scope, self.revision + 1, selected, previous)

    def describe(self, head, project, summary, *, matches):
        project_id, generation, show_revision = head
        return {
            "project_id": project_id, "workspace_generation": generation, "show_revision": show_revision,
            "station_revision": self.token(), "project": summary(project),
            "station": summary(self.current), "previous": summary(self.previous),
            "can_rollback": self.previous is not None, "matches": matches,
        }
