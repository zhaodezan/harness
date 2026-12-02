"""Publish a validated document draft and maintain stable map regions."""
import json
from collections import Counter
from uuid import uuid4

from backend.app.kb.chunking import lexical_terms
from backend.app.knowledge_maps.jobs import MapConflict
from backend.app.knowledge_maps.links import reconcile_links
from backend.app.knowledge_maps.store import MapNotFound, require_map


def next_slot(db, map_id, parent_id):
    return db.execute('SELECT COALESCE(MAX(slot),-1)+1 FROM km_nodes WHERE map_id=? AND parent_id IS ?',
                      (map_id, parent_id)).fetchone()[0]


def theme_row(db, map_id, theme_id):
    row = db.execute("SELECT * FROM km_nodes WHERE map_id=? AND id=? AND kind='theme'", (map_id, theme_id)).fetchone()
    if row is None:
        raise MapNotFound('map_not_found')
    return row


def duplicate_theme(db, map_id, parent_id, label, except_id=None):
    rows = db.execute("SELECT id,label FROM km_nodes WHERE map_id=? AND parent_id IS ? AND kind='theme'", (map_id, parent_id))
    return next((r['id'] for r in rows if r['id'] != except_id and r['label'].casefold() == label.casefold()), None)


def insert_theme(db, map_id, parent_id, label):
    require_map(db, map_id)
    if parent_id is not None:
        theme_row(db, map_id, parent_id)
    if duplicate_theme(db, map_id, parent_id, label):
        raise MapConflict('duplicate_theme')
    theme_id, slot = str(uuid4()), next_slot(db, map_id, parent_id)
    db.execute("INSERT INTO km_nodes(id,map_id,parent_id,kind,label,slot,ordinal) VALUES(?,?,?,'theme',?,?,0)",
               (theme_id, map_id, parent_id, label, slot))
    return theme_id


def change_theme(db, map_id, theme_id, fields):
    row = theme_row(db, map_id, theme_id)
    parent = fields.get('parent_id', row['parent_id'])
    label = fields.get('label', row['label'])
    current = parent
    while current is not None:
        if current == theme_id:
            raise MapConflict('theme_cycle')
        current = theme_row(db, map_id, current)['parent_id']
    if duplicate_theme(db, map_id, parent, label, except_id=theme_id):
        raise MapConflict('duplicate_theme')
    slot = next_slot(db, map_id, parent) if parent != row['parent_id'] else row['slot']
    db.execute('UPDATE km_nodes SET parent_id=?,label=?,slot=? WHERE id=?', (parent, label, slot, theme_id))


def delete_theme(db, map_id, theme_id):
    theme_row(db, map_id, theme_id)
    if db.execute('SELECT 1 FROM km_nodes WHERE map_id=? AND parent_id=?', (map_id, theme_id)).fetchone():
        raise MapConflict('theme_not_empty')
    db.execute('DELETE FROM km_nodes WHERE id=?', (theme_id,))


def change_document(db, map_id, document_id, fields):
    row = db.execute('''SELECT n.* FROM km_nodes n JOIN km_documents d ON d.region_id=n.id
                        WHERE d.map_id=? AND d.id=? AND d.published_version_id IS NOT NULL''',
                     (map_id, document_id)).fetchone()
    if not row:
        raise MapNotFound('map_not_found')
    parent = fields.get('theme_id', row['parent_id'])
    if parent is None:
        parent = _unclassified(db, map_id)
    else:
        theme_row(db, map_id, parent)
    slot = next_slot(db, map_id, parent) if parent != row['parent_id'] else row['slot']
    db.execute('UPDATE km_nodes SET parent_id=?,label=?,slot=? WHERE id=?',
               (parent, fields.get('label', row['label']), slot, row['id']))
    return row['id']


def _unclassified(db, map_id):
    return duplicate_theme(db, map_id, None, '未归类') or insert_theme(db, map_id, None, '未归类')


def draft_preview(db, job, include_body=True):
    if job['status'] != 'ready':
        raise MapConflict('invalid_job_state')
    tree = json.loads(job['draft_json'])
    if include_body:
        text = db.execute('SELECT extracted_text FROM km_versions WHERE id=?', (job['version_id'],)).fetchone()[0]
        for block in tree['blocks']:
            block['body'] = text[block['start']:block['end']]
        tree['theme_suggestion'] = json.loads(job['suggested_theme_json'])
    return tree


def publish(db, job, theme, label=None):
    tree = draft_preview(db, job, include_body=False)
    map_id, document_id, version_id = job['map_id'], job['document_id'], job['version_id']
    old_version = job['published_version_id']
    if old_version != job['base_version_id']:
        raise MapConflict('stale_draft')
    existing = db.execute('SELECT * FROM km_nodes WHERE id=?', (job['region_id'],)).fetchone()
    if theme is None:
        theme_id = existing['parent_id'] if existing else _unclassified(db, map_id)
    elif theme.kind == 'existing':
        theme_id = theme_row(db, map_id, theme.id)['id']
    elif theme.kind == 'new':
        theme_id = insert_theme(db, map_id, None, theme.label)
    else:
        theme_id = _unclassified(db, map_id)
    region_id = job['region_id']
    if existing:
        slot = existing['slot'] if existing['parent_id'] == theme_id else next_slot(db, map_id, theme_id)
        db.execute('UPDATE km_nodes SET parent_id=?,label=?,slot=? WHERE id=?',
                   (theme_id, label or existing['label'], slot, region_id))
    else:
        db.execute('''INSERT INTO km_nodes(id,map_id,parent_id,document_id,kind,label,slot,ordinal)
                      VALUES(?,?,?,?,'document',?,?,0)''',
                   (region_id, map_id, theme_id, document_id, label or job['filename'], next_slot(db, map_id, theme_id)))
    groups = {}
    for section in tree['sections']:
        groups.setdefault(section['parent_key'], []).append((section['ordinal'], False, section))
    for block in tree['blocks']:
        groups.setdefault(block['section_key'], []).append((block['start'], True, block))
    text = db.execute('SELECT extracted_text FROM km_versions WHERE id=?', (version_id,)).fetchone()[0]
    pending = [(None, region_id)]
    while pending:
        key, parent_id = pending.pop()
        for slot, (ordinal, leaf, node) in enumerate(sorted(groups.get(key, ()), key=lambda entry: entry[:2])):
            node_id = str(uuid4())
            kind = 'block' if leaf else node['kind']
            db.execute('''INSERT INTO km_nodes(id,map_id,parent_id,document_id,version_id,kind,label,slot,ordinal)
                          VALUES(?,?,?,?,?,?,?,?,?)''', (node_id, map_id, parent_id, document_id, version_id,
                                                        kind, node['label'], slot, ordinal))
            if leaf:
                terms = Counter(lexical_terms(text[node['start']:node['end']]))
                db.execute('INSERT INTO km_blocks VALUES(?,?,?,?,?,?)',
                           (node_id, node['start'], node['end'], json.dumps(node['locators'], ensure_ascii=False),
                            json.dumps(terms, ensure_ascii=False), sum(terms.values())))
            else:
                pending.append((node['key'], node_id))
    db.execute('UPDATE km_documents SET published_version_id=? WHERE id=?', (version_id, document_id))
    reconcile_links(db, map_id, document_id, old_version, version_id)
    db.execute("UPDATE km_jobs SET status='published',draft_json=NULL,suggested_theme_json=NULL WHERE id=?", (job['id'],))
    return {'document_id': document_id, 'region_id': region_id, 'version_id': version_id}
