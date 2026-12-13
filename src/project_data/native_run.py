"""Current native-run custody in the installation-owned command ledger.

The caller holds the existing pull-owner lock. Stopped setup alone initializes
the schema; process provenance never grants automatic recovery authority."""
from contextlib import closing
import json
from uuid import UUID


class RunCustody:
    def __init__(self, history):
        self.history = history

    def prepare_stopped(self):
        """Only installation maintenance can initialize a first clean run row."""
        with closing(self.history._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            version = db.execute('PRAGMA user_version').fetchone()[0]
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_run'").fetchone()
            if version not in {0, 1} or (version == 1 and not exists) or (version == 0 and exists):
                raise ValueError('Custody schema is missing, partial or unsupported')
            if version == 0:
                db.execute("CREATE TABLE native_run (singleton INTEGER PRIMARY KEY CHECK(singleton=1), generation TEXT, state TEXT NOT NULL CHECK(state IN ('clean','active')), containment TEXT)")
                db.execute("INSERT INTO native_run VALUES(1,NULL,'clean',NULL)")
                db.execute('PRAGMA user_version=1')
            elif db.execute('SELECT 1 FROM native_run WHERE singleton=1').fetchone() is None:
                raise ValueError('Native custody row disappeared; restore installation history')
        self.history._file_identity.require_current()

    @staticmethod
    def _read(db):
        if db.execute('PRAGMA user_version').fetchone()[0] != 1:
            raise ValueError('Custody schema needs stopped preparation or recovery')
        row = db.execute('SELECT generation,state,containment FROM native_run WHERE singleton=1').fetchone()
        if row is None:
            raise ValueError('Native custody row is missing')
        if row['state'] not in {'clean', 'active'}:
            raise ValueError('Invalid native custody state')
        if row['state'] == 'active' and (not isinstance(row['generation'], str)
                or not row['generation'] or str(UUID(row['generation'])) != row['generation']):
            raise ValueError('Invalid active native generation')
        return row

    def status(self):
        with closing(self.history._connect()) as db:
            row = self._read(db)
        self.history._file_identity.require_current()
        return dict(row)

    def begin(self, generation, *, containment, stop_requested=None):
        generation = str(UUID(generation))
        # Diagnostic provenance is not proof of containment retirement.
        metadata = json.dumps(containment, allow_nan=False, sort_keys=True)
        with closing(self.history._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = self._read(db)
            # The claim decision is made after acquiring SQLite's writer lock,
            # so a stop delivered while waiting cannot strand a clean run.
            claimed = row['state'] == 'clean' and not (stop_requested and stop_requested())
            if claimed:
                db.execute("UPDATE native_run SET generation=?, state='active', containment=? WHERE singleton=1", (generation, metadata))
        self.history._file_identity.require_current()
        return claimed

    def finish(self, generation):
        generation = str(UUID(generation))
        with closing(self.history._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self._read(db)
            changed = db.execute("UPDATE native_run SET state='clean' WHERE singleton=1 AND generation=? AND state='active'", (generation,)).rowcount
            if changed != 1:
                raise ValueError('Native custody belongs to another or already retired generation')
        self.history._file_identity.require_current()

    def retire_stopped(self, generation, *, containment):
        """Caller holds the installation lock and verified this exact OS boundary."""
        generation = str(UUID(generation))
        with closing(self.history._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = self._read(db)
            if row['generation'] != generation or row['containment'] != containment:
                raise ValueError('Native custody changed during stopped verification')
            # A matching lost-response retry leaves the original generation intact.
            if row['state'] == 'active':
                db.execute("UPDATE native_run SET state='clean' WHERE singleton=1")
        self.history._file_identity.require_current()
