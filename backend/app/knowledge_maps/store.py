import json
import sqlite3
from uuid import uuid4


_SCHEMA = (
    """CREATE TABLE km_maps (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE km_documents (
        id TEXT PRIMARY KEY, map_id TEXT NOT NULL REFERENCES km_maps(id) ON DELETE CASCADE,
        region_id TEXT NOT NULL UNIQUE, published_version_id TEXT, UNIQUE (map_id,id)
    )""",
    """CREATE TABLE km_versions (
        id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES km_documents(id) ON DELETE CASCADE,
        filename TEXT NOT NULL, extension TEXT NOT NULL, sha256 TEXT NOT NULL, original BLOB NOT NULL,
        extracted_text TEXT, source_json TEXT, UNIQUE(document_id,id)
    )""",
    """CREATE TABLE km_nodes (
        id TEXT PRIMARY KEY, map_id TEXT NOT NULL REFERENCES km_maps(id) ON DELETE CASCADE,
        parent_id TEXT, document_id TEXT, version_id TEXT,
        kind TEXT NOT NULL CHECK(kind IN ('theme','document','section','semantic','block')),
        label TEXT NOT NULL, slot INTEGER NOT NULL CHECK(slot >= 0), ordinal INTEGER NOT NULL,
        UNIQUE(map_id,id), FOREIGN KEY(map_id,parent_id) REFERENCES km_nodes(map_id,id),
        FOREIGN KEY(map_id,document_id) REFERENCES km_documents(map_id,id) ON DELETE CASCADE,
        FOREIGN KEY(document_id,version_id) REFERENCES km_versions(document_id,id) ON DELETE CASCADE
    )""",
    'CREATE INDEX km_parent ON km_nodes(map_id,parent_id,slot)',
    'CREATE INDEX km_version_nodes ON km_nodes(version_id,kind,ordinal)',
    """CREATE TABLE km_blocks (
        node_id TEXT PRIMARY KEY REFERENCES km_nodes(id) ON DELETE CASCADE,
        start_offset INTEGER NOT NULL CHECK(start_offset >= 0), end_offset INTEGER NOT NULL CHECK(end_offset > start_offset),
        locator_json TEXT NOT NULL, terms_json TEXT NOT NULL, term_count INTEGER NOT NULL
    )""",
    """CREATE TABLE km_jobs (
        id TEXT PRIMARY KEY, version_id TEXT NOT NULL UNIQUE REFERENCES km_versions(id) ON DELETE CASCADE,
        base_version_id TEXT, model_id TEXT NOT NULL, endpoint_fingerprint TEXT NOT NULL,
        consent_digest TEXT, status TEXT NOT NULL, error_code TEXT, draft_json TEXT, suggested_theme_json TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE km_links (
        id TEXT PRIMARY KEY, map_id TEXT NOT NULL REFERENCES km_maps(id) ON DELETE CASCADE,
        source_block_id TEXT NOT NULL, source_start INTEGER NOT NULL, source_end INTEGER NOT NULL,
        target_block_id TEXT NOT NULL, target_start INTEGER, target_end INTEGER,
        anchor_json TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('active','needs_repair')),
        FOREIGN KEY(map_id,source_block_id) REFERENCES km_nodes(map_id,id),
        FOREIGN KEY(map_id,target_block_id) REFERENCES km_nodes(map_id,id)
    )""",
    'CREATE INDEX km_link_source ON km_links(map_id,source_block_id)',
    'CREATE INDEX km_link_target ON km_links(map_id,target_block_id)',
)


class MapNotFound(LookupError):
    """A map or a visible object scoped to that map does not exist."""


def initialize_map_schema(db: sqlite3.Connection) -> None:
    for statement in _SCHEMA:
        db.execute(statement)


def create_map(db: sqlite3.Connection, name: str) -> dict:
    map_id = str(uuid4())
    db.execute('INSERT INTO km_maps(id,name) VALUES (?,?)', (map_id, name))
    return {'id': map_id, 'name': name}


def list_maps(db: sqlite3.Connection) -> list[dict]:
    return [dict(row) for row in db.execute('SELECT id,name FROM km_maps ORDER BY created_at DESC, rowid DESC')]


def require_map(db: sqlite3.Connection, map_id: str) -> dict:
    row = db.execute('SELECT id,name FROM km_maps WHERE id=?', (map_id,)).fetchone()
    if row is None:
        raise MapNotFound('map_not_found')
    return dict(row)


def theme_rows(db: sqlite3.Connection, map_id: str) -> list[dict]:
    require_map(db, map_id)
    return [dict(row) for row in db.execute(
        "SELECT id,label FROM km_nodes WHERE map_id=? AND kind='theme' ORDER BY slot,id", (map_id,),
    )]


# Both the selected node and has_children use the same visibility predicate.
# Restrict the CTE to the current map and let SQLite use the parent index.
_VISIBLE = """WITH visible AS NOT MATERIALIZED (
    SELECT n.id,n.map_id,n.parent_id,n.kind,n.label,n.slot,n.document_id,n.version_id
      FROM km_nodes n
      LEFT JOIN km_documents d ON d.map_id=n.map_id AND d.id=n.document_id
     WHERE n.map_id=? AND (
        n.kind='theme' OR (d.published_version_id IS NOT NULL AND (
            (n.kind='document' AND n.id=d.region_id AND n.version_id IS NULL) OR
            (n.kind IN ('section','semantic','block') AND n.version_id=d.published_version_id)
        ))
     )
)"""
_SUMMARY = """SELECT n.id,n.parent_id,n.kind,n.label,n.slot,n.document_id,
    EXISTS (SELECT 1 FROM visible c WHERE c.parent_id=n.id) AS has_children
    FROM visible n"""


def _node_summary(row: sqlite3.Row) -> dict:
    return {**dict(row), 'has_children': bool(row['has_children'])}


def _path(db: sqlite3.Connection, map_id: str, node_id: str | None) -> list[dict]:
    path = []
    seen = set()
    while node_id is not None:
        if node_id in seen:
            raise MapNotFound('map_not_found')
        seen.add(node_id)
        row = db.execute(_VISIBLE + _SUMMARY + ' WHERE n.id=?', (map_id, node_id)).fetchone()
        if row is None:
            raise MapNotFound('map_not_found')
        path.append(_node_summary(row))
        node_id = row['parent_id']
    return path[::-1]


def read_layer(db: sqlite3.Connection, map_id: str, parent_id: str | None = None) -> dict:
    require_map(db, map_id)
    path = _path(db, map_id, parent_id)
    children = db.execute(_VISIBLE + _SUMMARY + ' WHERE n.parent_id IS ? ORDER BY n.slot,n.id', (map_id, parent_id))
    return {'path': path, 'children': [_node_summary(row) for row in children]}


def read_block(db: sqlite3.Connection, map_id: str, block_id: str) -> dict:
    row = db.execute(_VISIBLE + """
        SELECT n.id,n.document_id,n.version_id,v.filename,v.extracted_text,b.start_offset,b.end_offset,b.locator_json
          FROM visible n
          JOIN km_versions v ON v.document_id=n.document_id AND v.id=n.version_id
          JOIN km_blocks b ON b.node_id=n.id
         WHERE n.id=? AND n.kind='block'""", (map_id, block_id)).fetchone()
    if row is None:
        raise MapNotFound('map_not_found')
    from backend.app.knowledge_maps.links import links_for_block

    return {
        'id': row['id'], 'document_id': row['document_id'], 'version_id': row['version_id'],
        'body': row['extracted_text'][row['start_offset']:row['end_offset']], 'filename': row['filename'],
        'locator': json.loads(row['locator_json']), 'path': _path(db, map_id, block_id),
        'links': links_for_block(db, map_id, block_id),
    }
