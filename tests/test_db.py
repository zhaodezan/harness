import sqlite3

import pytest

from backend.app.db import initialize_database


def test_initialize_database_creates_core_tables(tmp_path):
    database_path = tmp_path / "harness.sqlite3"

    initialize_database(database_path)

    with sqlite3.connect(database_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    assert {"agents", "sessions", "messages", "schema_migrations", "evaluation_datasets"} <= tables


def test_initialize_database_is_safe_to_repeat(tmp_path):
    database_path = tmp_path / "harness.sqlite3"

    initialize_database(database_path)
    initialize_database(database_path)

    with sqlite3.connect(database_path) as connection:
        migrations = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()

    assert migrations == [(1,), (2,), (3,), (4,), (5,), (6,), (7,), (8,), (9,), (10,), (11,), (12,), (14,), (15,), (16,), (17,), (18,), (19,), (20,), (21,), (22,), (23,), (24,), (25,), (26,), (27,), (28,), (29,), (30,), (31,), (32,), (33,), (34,), (35,), (36,), (37,)]


def test_migration_37_deletes_agent_memories_and_preserves_global_rows(tmp_path):
    database_path = tmp_path / "legacy-memory.sqlite3"
    initialize_database(database_path)

    with sqlite3.connect(database_path) as connection:
        connection.execute("DROP INDEX IF EXISTS idx_memories_scope_agent")
        connection.execute("DROP INDEX IF EXISTS idx_memories_global_updated")
        connection.execute("DROP TABLE memories")
        connection.execute("""CREATE TABLE memories (
            id TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            scope TEXT NOT NULL CHECK (scope IN ('global', 'agent')),
            agent_id TEXT REFERENCES agents(id) ON DELETE CASCADE,
            source TEXT NOT NULL DEFAULT 'user_confirmed',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK ((scope = 'global' AND agent_id IS NULL) OR
                   (scope = 'agent' AND agent_id IS NOT NULL))
        )""")
        connection.execute("CREATE INDEX idx_memories_scope_agent ON memories(scope, agent_id, updated_at DESC)")
        connection.execute("INSERT INTO agents(id, name) VALUES('agent', 'Legacy Agent')")
        connection.executemany(
            "INSERT INTO memories(id, content, scope, agent_id, source, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
            [
                ("global-1", "keep one", "global", None, "user_confirmed", "2025-01-01", "2025-01-02"),
                ("global-2", "keep two", "global", None, "user_confirmed", "2025-02-01", "2025-02-02"),
                ("agent-1", "delete one", "agent", "agent", "user_confirmed", "2025-03-01", "2025-03-02"),
                ("agent-2", "delete two", "agent", "agent", "user_confirmed", "2025-04-01", "2025-04-02"),
            ],
        )
        connection.execute("DELETE FROM schema_migrations WHERE version = 37")
        connection.commit()

    initialize_database(database_path)
    initialize_database(database_path)

    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            "SELECT id, content, scope, agent_id, source, created_at, updated_at FROM memories ORDER BY id"
        ).fetchall()
        assert rows == [
            ("global-1", "keep one", "global", None, "user_confirmed", "2025-01-01", "2025-01-02"),
            ("global-2", "keep two", "global", None, "user_confirmed", "2025-02-01", "2025-02-02"),
        ]
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO memories(id, content, scope, agent_id) VALUES('invalid-agent', 'x', 'agent', 'agent')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO memories(id, content, scope, agent_id) VALUES('invalid-link', 'x', 'global', 'agent')"
            )
