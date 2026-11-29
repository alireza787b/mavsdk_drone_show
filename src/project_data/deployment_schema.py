"""Schema v3: installation-local desired assignments, never portable authority."""

DEPLOYMENT_TABLES = frozenset({
    "deployment_context", "configuration_assignments", "configuration_assignment_head",
})

DEPLOYMENT_SCHEMA = (
    """CREATE TABLE deployment_context (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        deployment_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)""",
    """CREATE TABLE configuration_assignments (
        deployment_id TEXT NOT NULL REFERENCES deployment_context(deployment_id),
        generation INTEGER NOT NULL CHECK(generation > 0),
        project_id TEXT NOT NULL, domain TEXT NOT NULL CHECK(domain='fleet-plan'),
        resource_revision INTEGER NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(deployment_id, generation),
        FOREIGN KEY(project_id, domain, resource_revision)
            REFERENCES revisions(project_id, domain, revision))""",
    """CREATE TABLE configuration_assignment_head (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        deployment_id TEXT NOT NULL, generation INTEGER NOT NULL,
        FOREIGN KEY(deployment_id, generation)
            REFERENCES configuration_assignments(deployment_id, generation))""",
    """CREATE TRIGGER immutable_deployment_context_update BEFORE UPDATE ON deployment_context
        BEGIN SELECT RAISE(ABORT, 'deployment identity is immutable'); END""",
    """CREATE TRIGGER immutable_deployment_context_delete BEFORE DELETE ON deployment_context
        BEGIN SELECT RAISE(ABORT, 'deployment identity is immutable'); END""",
    """CREATE TRIGGER immutable_assignment_update BEFORE UPDATE ON configuration_assignments
        BEGIN SELECT RAISE(ABORT, 'configuration assignments are immutable'); END""",
    """CREATE TRIGGER immutable_assignment_delete BEFORE DELETE ON configuration_assignments
        BEGIN SELECT RAISE(ABORT, 'configuration assignments are immutable'); END""",
)

# Schema-v4 replacement tables. The v3 statements above remain historical
# migration input; deployed assignment identity/generation never changes.
RESOURCE_ASSIGNMENT_SCHEMA = (
    """CREATE TABLE configuration_assignments (
        deployment_id TEXT NOT NULL REFERENCES deployment_context(deployment_id),
        generation INTEGER NOT NULL CHECK(generation > 0),
        project_id TEXT NOT NULL, domain TEXT NOT NULL CHECK(domain='fleet-plan'),
        resource_id TEXT NOT NULL CHECK(resource_id='default'),
        resource_revision INTEGER NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(deployment_id, generation),
        FOREIGN KEY(project_id, domain, resource_id, resource_revision)
            REFERENCES revisions(project_id, domain, resource_id, revision))""",
    DEPLOYMENT_SCHEMA[2],
    DEPLOYMENT_SCHEMA[5],
    DEPLOYMENT_SCHEMA[6],
)
