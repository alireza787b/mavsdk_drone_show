"""Catalog v6/v7: retained ordered attempts and immutable host continuity.

V5 statements remain frozen migration input. The caller owns one transaction
with foreign keys enabled; no migration opens a connection or commits early.
"""

from .contracts import SchemaVersionError

V5_DELIVERY_TABLES = frozenset({"stage_delivery_intents", "stage_delivery_attempts"})

V5_DELIVERY_SCHEMA = (
    """CREATE TABLE stage_delivery_intents (
        intent_id TEXT PRIMARY KEY,
        deployment_id TEXT NOT NULL, generation INTEGER NOT NULL CHECK(generation>0),
        project_id TEXT NOT NULL, resource_revision INTEGER NOT NULL CHECK(resource_revision>0),
        resource_digest TEXT NOT NULL, hw_id TEXT NOT NULL, target TEXT NOT NULL,
        projection_asset_digest TEXT NOT NULL, projection_digest TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(deployment_id, generation, hw_id), UNIQUE(intent_id, deployment_id, hw_id),
        FOREIGN KEY(deployment_id, generation)
            REFERENCES configuration_assignments(deployment_id, generation))""",
    """CREATE TABLE stage_delivery_attempts (
        attempt_id TEXT PRIMARY KEY, intent_id TEXT NOT NULL,
        deployment_id TEXT NOT NULL, hw_id TEXT NOT NULL,
        process_boot_id TEXT NOT NULL, body_sha256 TEXT NOT NULL,
        outcome TEXT NOT NULL CHECK(outcome IN
            ('possibly_sent','not_dispatched','uncertain','staged','rejected','conflict')),
        responder_process_boot_id TEXT, evidence_kind TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        FOREIGN KEY(intent_id, deployment_id, hw_id)
            REFERENCES stage_delivery_intents(intent_id, deployment_id, hw_id),
        CHECK((responder_process_boot_id IS NULL) = (evidence_kind IS NULL)),
        CHECK(evidence_kind IS NULL OR evidence_kind IN ('response','status')),
        CHECK(outcome<>'staged' OR responder_process_boot_id IS NOT NULL),
        CHECK(outcome NOT IN ('possibly_sent','not_dispatched') OR responder_process_boot_id IS NULL))""",
    """CREATE UNIQUE INDEX one_unresolved_stage_per_node
        ON stage_delivery_attempts(deployment_id, hw_id)
        WHERE outcome IN ('possibly_sent','uncertain')""",
    "CREATE INDEX stage_attempt_history ON stage_delivery_attempts(intent_id, created_at)",
    """CREATE TRIGGER immutable_stage_intent_update BEFORE UPDATE ON stage_delivery_intents
        BEGIN SELECT RAISE(ABORT, 'stage delivery intents are immutable'); END""",
    """CREATE TRIGGER immutable_stage_intent_delete BEFORE DELETE ON stage_delivery_intents
        BEGIN SELECT RAISE(ABORT, 'stage delivery intents are immutable'); END""",
    """CREATE TRIGGER immutable_stage_attempt_delete BEFORE DELETE ON stage_delivery_attempts
        BEGIN SELECT RAISE(ABORT, 'stage delivery attempts are retained'); END""",
    """CREATE TRIGGER guarded_stage_attempt_update BEFORE UPDATE ON stage_delivery_attempts
        WHEN NEW.attempt_id IS NOT OLD.attempt_id OR NEW.intent_id IS NOT OLD.intent_id
          OR NEW.deployment_id IS NOT OLD.deployment_id OR NEW.hw_id IS NOT OLD.hw_id
          OR NEW.process_boot_id IS NOT OLD.process_boot_id OR NEW.body_sha256 IS NOT OLD.body_sha256
          OR NEW.created_at IS NOT OLD.created_at
          OR NOT (
            (NEW.outcome IS OLD.outcome
             AND NEW.responder_process_boot_id IS OLD.responder_process_boot_id
             AND NEW.evidence_kind IS OLD.evidence_kind AND NEW.updated_at IS OLD.updated_at)
            OR (OLD.outcome='possibly_sent'
                AND NEW.outcome IN ('not_dispatched','uncertain','staged','rejected','conflict'))
            OR (OLD.outcome='uncertain' AND NEW.outcome='staged'))
        BEGIN SELECT RAISE(ABORT, 'invalid stage delivery attempt transition'); END""",
)


DELIVERY_TABLES = frozenset({"configuration_delivery_intents", "configuration_delivery_attempts"})

DELIVERY_SCHEMA = (
    V5_DELIVERY_SCHEMA[0].replace("stage_delivery_intents", "configuration_delivery_intents"),
    """CREATE TABLE configuration_delivery_attempts (
        attempt_id TEXT PRIMARY KEY, intent_id TEXT NOT NULL,
        deployment_id TEXT NOT NULL, hw_id TEXT NOT NULL,
        operation TEXT NOT NULL CHECK(operation IN ('config.stage','config.select')),
        process_boot_id TEXT NOT NULL, body_sha256 TEXT NOT NULL,
        selection_request TEXT, selection_basis TEXT,
        outcome TEXT NOT NULL CHECK(outcome IN
            ('possibly_sent','not_dispatched','uncertain','staged','selected','rejected','conflict')),
        responder_process_boot_id TEXT, evidence_kind TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        FOREIGN KEY(intent_id, deployment_id, hw_id)
            REFERENCES configuration_delivery_intents(intent_id, deployment_id, hw_id),
        CHECK((operation='config.stage' AND selection_request IS NULL AND selection_basis IS NULL)
            OR (operation='config.select' AND selection_request IS NOT NULL AND selection_basis IS NOT NULL)),
        CHECK(outcome<>'staged' OR operation='config.stage'),
        CHECK(outcome<>'selected' OR operation='config.select'),
        CHECK((responder_process_boot_id IS NULL) = (evidence_kind IS NULL)),
        CHECK(evidence_kind IS NULL OR evidence_kind IN ('response','status')),
        CHECK(outcome NOT IN ('staged','selected') OR responder_process_boot_id IS NOT NULL),
        CHECK(outcome NOT IN ('possibly_sent','not_dispatched') OR responder_process_boot_id IS NULL))""",
    """CREATE UNIQUE INDEX one_unresolved_configuration_per_node
        ON configuration_delivery_attempts(deployment_id, hw_id)
        WHERE outcome IN ('possibly_sent','uncertain')""",
    """CREATE INDEX configuration_attempt_history
        ON configuration_delivery_attempts(intent_id, operation, created_at)""",
    """CREATE TRIGGER immutable_configuration_intent_update BEFORE UPDATE ON configuration_delivery_intents
        BEGIN SELECT RAISE(ABORT, 'configuration delivery intents are immutable'); END""",
    """CREATE TRIGGER immutable_configuration_intent_delete BEFORE DELETE ON configuration_delivery_intents
        BEGIN SELECT RAISE(ABORT, 'configuration delivery intents are immutable'); END""",
    """CREATE TRIGGER immutable_configuration_attempt_delete BEFORE DELETE ON configuration_delivery_attempts
        BEGIN SELECT RAISE(ABORT, 'configuration delivery attempts are retained'); END""",
    """CREATE TRIGGER guarded_configuration_attempt_update BEFORE UPDATE ON configuration_delivery_attempts
        WHEN NEW.attempt_id IS NOT OLD.attempt_id OR NEW.intent_id IS NOT OLD.intent_id
          OR NEW.deployment_id IS NOT OLD.deployment_id OR NEW.hw_id IS NOT OLD.hw_id
          OR NEW.operation IS NOT OLD.operation
          OR NEW.process_boot_id IS NOT OLD.process_boot_id OR NEW.body_sha256 IS NOT OLD.body_sha256
          OR NEW.selection_request IS NOT OLD.selection_request OR NEW.selection_basis IS NOT OLD.selection_basis
          OR NEW.created_at IS NOT OLD.created_at
          OR NOT (
            (NEW.outcome IS OLD.outcome
             AND NEW.responder_process_boot_id IS OLD.responder_process_boot_id
             AND NEW.evidence_kind IS OLD.evidence_kind AND NEW.updated_at IS OLD.updated_at)
            OR (OLD.outcome='possibly_sent'
                AND NEW.outcome IN ('not_dispatched','uncertain','staged','selected','rejected','conflict'))
            OR (OLD.outcome='uncertain' AND
                ((OLD.operation='config.stage' AND NEW.outcome='staged')
                 OR (OLD.operation='config.select' AND NEW.outcome='selected'))))
        BEGIN SELECT RAISE(ABORT, 'invalid configuration delivery attempt transition'); END""",
)


def migrate_v6(db):
    """Retain all stage identities/evidence; add purpose without new authority."""
    if not db.in_transaction:
        raise RuntimeError("Configuration delivery migration requires the catalog transaction")
    if db.execute("PRAGMA user_version").fetchone()[0] != 5:
        raise SchemaVersionError("Configuration delivery migration requires schema 5")
    for statement in DELIVERY_SCHEMA:
        db.execute(statement)
    db.execute("""INSERT INTO configuration_delivery_intents SELECT * FROM stage_delivery_intents ORDER BY rowid""")
    db.execute("""INSERT INTO configuration_delivery_attempts
        (attempt_id,intent_id,deployment_id,hw_id,operation,process_boot_id,body_sha256,
         selection_request,selection_basis,outcome,responder_process_boot_id,evidence_kind,created_at,updated_at)
        SELECT attempt_id,intent_id,deployment_id,hw_id,'config.stage',process_boot_id,body_sha256,
               NULL,NULL,outcome,responder_process_boot_id,evidence_kind,created_at,updated_at
        FROM stage_delivery_attempts ORDER BY rowid""")
    for trigger in ("immutable_stage_attempt_delete", "guarded_stage_attempt_update",
                    "immutable_stage_intent_update", "immutable_stage_intent_delete"):
        db.execute(f"DROP TRIGGER {trigger}")
    db.execute("DROP TABLE stage_delivery_attempts")
    db.execute("DROP TABLE stage_delivery_intents")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("Configuration delivery migration found invalid foreign keys")
    db.execute("PRAGMA user_version=6")


def migrate_v7(db):
    """Add immutable creation continuity without inventing historical grants.

    DELIVERY_SCHEMA above remains the frozen v6 DDL. The existing unconditional
    intent update guard protects the added column too; uniqueness is unchanged.
    """
    if not db.in_transaction:
        raise RuntimeError("Delivery continuity migration requires the catalog transaction")
    if db.execute("PRAGMA user_version").fetchone()[0] != 6:
        raise SchemaVersionError("Delivery continuity migration requires schema 6")
    db.execute("ALTER TABLE configuration_delivery_intents ADD COLUMN delivery_epoch TEXT")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("Delivery continuity migration found invalid foreign keys")
    db.execute("PRAGMA user_version=7")
