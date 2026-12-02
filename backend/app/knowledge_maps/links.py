"""Published map link queries, validated anchors and transactional version repair."""

import json
from bisect import bisect_left
from collections import defaultdict
from hashlib import sha256
from unicodedata import category
from uuid import uuid4

from backend.app.kb.lexical_search import rank_lexical
from backend.app.knowledge_maps.store import MapNotFound, read_layer, require_map


MAX_SELECTION = 300
MAX_CONTEXT = 64
MAX_CANDIDATES = 8
MAX_SNIPPET = 600
_REBIND_CONTEXT = 32


class LinkError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


_BLOCK_COLUMNS = '''n.id,n.document_id,n.version_id,v.filename,d.published_version_id,
                    b.start_offset,b.end_offset,b.locator_json'''
_BLOCK_JOINS = """
      FROM km_nodes n
      JOIN km_documents d ON d.map_id=n.map_id AND d.id=n.document_id
      JOIN km_versions v ON v.document_id=n.document_id AND v.id=n.version_id
      JOIN km_blocks b ON b.node_id=n.id
     WHERE n.map_id=? AND n.kind='block'
"""
_CURRENT = ' AND n.version_id=d.published_version_id'
_SCOPE = {'all': '', 'document': ' AND n.document_id=?', 'other': ' AND n.document_id<>?'}


def _block(db, map_id, block_id, *, current=True, with_text=True):
    query = 'SELECT ' + _BLOCK_COLUMNS + (',v.extracted_text' if with_text else '') + _BLOCK_JOINS + ' AND n.id=?'
    return db.execute(query + (_CURRENT if current else ''), (map_id, block_id)).fetchone()


def _require_block(db, map_id, block_id):
    row = _block(db, map_id, block_id)
    if row is None:
        raise MapNotFound('map_block_not_found')
    return row


def _span_text(row, frozen):
    return frozen[row['start_offset']:row['end_offset']]


def _body(row):
    return _span_text(row, row['extracted_text'])


def _frozen(db, document_id, version_id):
    return db.execute('SELECT extracted_text FROM km_versions WHERE document_id=? AND id=?',
                      (document_id, version_id)).fetchone()[0]


def _selected(body, start, end):
    if (type(start) is not int or type(end) is not int
            or not 0 <= start < end <= len(body) or end - start > MAX_SELECTION):
        raise LinkError('invalid_selection')
    text = body[start:end]
    if not any(category(char)[0] in 'LNS' for char in text):
        raise LinkError('invalid_selection')
    return text


def _link_view(row):
    return {**dict(row), 'anchor_json': json.loads(row['anchor_json'])}


def list_links(db, map_id):
    require_map(db, map_id)
    return [_link_view(row) for row in db.execute('SELECT * FROM km_links WHERE map_id=? ORDER BY id', (map_id,))]


def links_for_block(db, map_id, block_id):
    """Only originating links for a currently visible block, under the caller's read snapshot."""
    return [_link_view(row) for row in db.execute('''
        SELECT l.* FROM km_links l
        JOIN km_nodes n ON n.id=l.source_block_id AND n.map_id=l.map_id
        JOIN km_documents d ON d.id=n.document_id AND d.map_id=n.map_id
        WHERE l.map_id=? AND l.source_block_id=? AND n.version_id=d.published_version_id
        ORDER BY l.source_start,l.source_end,l.id
    ''', (map_id, block_id))]


def _require_link(db, map_id, link_id):
    row = db.execute('SELECT * FROM km_links WHERE map_id=? AND id=?', (map_id, link_id)).fetchone()
    if row is None:
        raise MapNotFound('map_link_not_found')
    return row


def _anchor(block, body, selected):
    return {
        'document_id': block['document_id'], 'version_id': block['version_id'],
        'block_sha256': sha256(body.encode()).hexdigest(), 'locator': json.loads(block['locator_json']),
        'start_offset': block['start_offset'], 'end_offset': block['end_offset'], 'text': selected,
    }


def _overlaps(db, map_id, block_id, start, end, except_id):
    return db.execute('''
        SELECT 1 FROM km_links WHERE map_id=? AND source_block_id=? AND status='active'
          AND source_start<? AND source_end>? AND id<>? LIMIT 1
    ''', (map_id, block_id, end, start, except_id)).fetchone() is not None


def save_link(db, map_id, picks, *, link_id=None):
    """Create or explicitly rebind a link under the caller's write transaction."""
    if link_id is not None:
        _require_link(db, map_id, link_id)
    else:
        link_id = str(uuid4())
    source_id, target_id = picks['source_block_id'], picks['target_block_id']
    source = _require_block(db, map_id, source_id)
    target = _require_block(db, map_id, target_id)
    if source_id == target_id:
        raise LinkError('self_link')
    source_body, target_body = _body(source), _body(target)
    start, end = picks['source_start'], picks['source_end']
    source_text = _selected(source_body, start, end)
    target_start, target_end = picks.get('target_start'), picks.get('target_end')
    target_text = None if target_start is target_end is None else _selected(target_body, target_start, target_end)
    if _overlaps(db, map_id, source_id, start, end, link_id):
        raise LinkError('overlapping_link')
    anchors = json.dumps({'source': _anchor(source, source_body, source_text),
                          'target': _anchor(target, target_body, target_text)}, ensure_ascii=False)
    db.execute('''INSERT INTO km_links (id,map_id,source_block_id,source_start,source_end,
                   target_block_id,target_start,target_end,anchor_json,status)
        VALUES (?,?,?,?,?,?,?,?,?,'active')
        ON CONFLICT(id) DO UPDATE SET source_block_id=excluded.source_block_id,
          source_start=excluded.source_start,source_end=excluded.source_end,target_block_id=excluded.target_block_id,
          target_start=excluded.target_start,target_end=excluded.target_end,anchor_json=excluded.anchor_json,status='active'
        WHERE km_links.map_id=excluded.map_id
    ''', (link_id, map_id, source_id, start, end, target_id, target_start, target_end, anchors))
    return _link_view(_require_link(db, map_id, link_id))


def delete_link(db, map_id, link_id):
    if not db.execute('DELETE FROM km_links WHERE map_id=? AND id=?', (map_id, link_id)).rowcount:
        raise MapNotFound('map_link_not_found')


def find_candidates(db, map_id, picks, *, query=None, browse=False, after_id=None):
    """Return the verified selection, public previews, version binding and browse cursor."""
    source = _require_block(db, map_id, picks['source_block_id'])
    body = _body(source)
    start, end = picks['source_start'], picks['source_end']
    selection = {'text': _selected(body, start, end), 'before': body[max(0, start - MAX_CONTEXT):start],
                 'after': body[end:end + MAX_CONTEXT]}
    scope = picks['scope']
    params = [map_id, source['id']]
    if scope != 'all':
        params.append(source['document_id'])
    candidate_query = ('SELECT ' + _BLOCK_COLUMNS + ',b.terms_json,b.term_count' + _BLOCK_JOINS
                       + _CURRENT + ' AND n.id<>?' + _SCOPE[scope])
    if browse:
        if after_id is not None:
            candidate_query += ' AND n.id>?'
            params.append(after_id)
        candidate_query += f' ORDER BY n.id LIMIT {MAX_CANDIDATES + 1}'
    else:
        candidate_query += ' ORDER BY n.document_id,n.id'
    rows, previous, frozen = [], None, None
    for row in db.execute(candidate_query, params):
        key = row['document_id'], row['version_id']
        if key != previous:
            frozen = _frozen(db, *key)
            previous = key
        # Slice in Python: SQLite's text functions stop at embedded NULs.
        rows.append({**dict(row), 'body': _span_text(row, frozen)})
    next_after_id = rows[MAX_CANDIDATES - 1]['id'] if browse and len(rows) > MAX_CANDIDATES else None
    if browse:
        ranked = rows[:MAX_CANDIDATES]
    else:
        ranked_ids = rank_lexical(rows, query or selection['text'], MAX_CANDIDATES)
        if query is None and len(ranked_ids) < MAX_CANDIDATES:
            nearby = ' '.join(selection[key] for key in ('before', 'text', 'after'))
            secondary = rank_lexical(rows, nearby, MAX_CANDIDATES)
            ranked_ids = (ranked_ids + [block_id for block_id in secondary if block_id not in ranked_ids])[:MAX_CANDIDATES]
        by_id = {row['id']: row for row in rows}
        ranked = [by_id[block_id] for block_id in ranked_ids]

    versions = {source['id']: source['version_id']}
    items = []
    for row in ranked:
        block_id = row['id']
        versions[block_id] = row['version_id']
        excerpt_from = max(0, row['body'].find(query or selection['text']) - MAX_CONTEXT)
        items.append({'block_id': block_id, 'body': row['body'][excerpt_from:excerpt_from + MAX_SNIPPET],
                      'filename': row['filename'], 'path': read_layer(db, map_id, block_id)['path'],
                      'locator': json.loads(row['locator_json'])})
    return selection, items, versions, next_after_id


def versions_are_current(db, map_id, versions):
    rows = db.execute('''
        SELECT n.id,n.version_id FROM km_nodes n
        JOIN km_documents d ON d.map_id=n.map_id AND d.id=n.document_id AND d.published_version_id=n.version_id
        JOIN km_blocks b ON b.node_id=n.id WHERE n.map_id=? AND n.kind='block'
    ''' + ' AND n.id IN (' + ','.join('?' for _ in versions) + ')', (map_id, *versions))
    return dict(rows) == versions


def unique_exact_match(text: str, body: str, before: str, after: str):
    if not body:
        return None
    needle = before + body + after
    offset = text.find(needle)
    if offset < 0 or text.find(needle, offset + 1) >= 0:
        return None
    start = offset + len(before)
    return start, start + len(body)


def _rebind_block(old, body, frozen, new_text, blocks_by_span):
    start, end = old['start_offset'], old['end_offset']
    matching = unique_exact_match(new_text, body, frozen[max(0, start - _REBIND_CONTEXT):start],
                                  frozen[end:end + _REBIND_CONTEXT])
    blocks = blocks_by_span.get(matching, ())
    return blocks[0] if len(blocks) == 1 else None


def reconcile_links(db, map_id, document_id, old_version_id, new_version_id):
    """Apply conservative repairs after the pointer update, in the same publication transaction."""
    if old_version_id is None or old_version_id == new_version_id:
        return
    current = db.execute('''SELECT v.extracted_text FROM km_versions v JOIN km_documents d
        ON d.id=v.document_id AND d.published_version_id=v.id WHERE d.map_id=? AND d.id=? AND v.id=?
    ''', (map_id, document_id, new_version_id)).fetchone()
    if current is None:
        raise ValueError('reconcile_links requires the new published pointer')
    affected = db.execute('''SELECT l.* FROM km_links l
        JOIN km_nodes s ON s.id=l.source_block_id AND s.map_id=l.map_id
        JOIN km_nodes t ON t.id=l.target_block_id AND t.map_id=l.map_id
        WHERE l.map_id=? AND l.status='active' AND
          ((s.document_id=? AND s.version_id=?) OR (t.document_id=? AND t.version_id=?))
    ''', (map_id, document_id, old_version_id, document_id, old_version_id)).fetchall()
    if not affected:
        return
    by_span = defaultdict(list)
    for block in db.execute('SELECT ' + _BLOCK_COLUMNS + _BLOCK_JOINS + _CURRENT + ' AND n.document_id=?',
                            (map_id, document_id)):
        by_span[block['start_offset'], block['end_offset']].append(block)
    old_text = _frozen(db, document_id, old_version_id)
    new_text = current['extracted_text']
    matches = {}

    def resolve(block_id):
        if block_id not in matches:
            old = _block(db, map_id, block_id, current=False, with_text=False)
            if old is None:
                matches[block_id] = (None, None, None)
            elif old['document_id'] == document_id and old['version_id'] == old_version_id:
                body = _span_text(old, old_text)
                matches[block_id] = (old, _rebind_block(old, body, old_text, new_text, by_span), body)
            elif old['version_id'] == old['published_version_id']:
                matches[block_id] = (old, old, _span_text(old, _frozen(db, old['document_id'], old['version_id'])))
            else:
                matches[block_id] = (old, None, None)
        return matches[block_id]

    proposed, failed, incoming = {}, set(), defaultdict(list)
    for row in affected:
        link_id, snapshot = row['id'], json.loads(row['anchor_json'])
        endpoints = {}
        for side in ('source', 'target'):
            old, new, body = resolve(row[f'{side}_block_id'])
            if new is None:
                break
            start, end = row[f'{side}_start'], row[f'{side}_end']
            selected = None if start is end is None else body[start:end]
            if snapshot.get(side) != _anchor(old, body, selected):
                break
            new_body = body if new is old else _span_text(new, new_text)
            if new_body != body or (selected is not None and new_body[start:end] != selected):
                break
            endpoints[side] = (new['id'], _anchor(new, new_body, selected))
        if len(endpoints) != 2 or endpoints['source'][0] == endpoints['target'][0]:
            failed.add(link_id)
            continue
        source_id, source_anchor = endpoints['source']
        target_id, target_anchor = endpoints['target']
        start, end = row['source_start'], row['source_end']
        # If the source itself is unchanged, its span is already reserved by this active link.
        if source_id != row['source_block_id']:
            if _overlaps(db, map_id, source_id, start, end, link_id):
                failed.add(link_id)
            incoming[source_id].append((start, end, link_id))
        proposed[link_id] = (source_id, target_id, json.dumps({'source': source_anchor, 'target': target_anchor},
                                                             ensure_ascii=False))

    # Do not pick a winner if multiple migrated links claim overlapping ranges.
    for spans in incoming.values():
        spans.sort()
        starts = [start for start, _, _ in spans]
        for i, (_, end, link_id) in enumerate(spans):
            if i + 1 < len(spans) and starts[i + 1] < end:
                failed.add(link_id)
                failed.update(other_id for _, _, other_id in spans[i + 1:bisect_left(starts, end)])
    for link_id, (source_id, target_id, anchors) in proposed.items():
        if link_id not in failed:
            db.execute('UPDATE km_links SET source_block_id=?,target_block_id=?,anchor_json=? WHERE map_id=? AND id=?',
                       (source_id, target_id, anchors, map_id, link_id))
    db.executemany("UPDATE km_links SET status='needs_repair' WHERE map_id=? AND id=?",
                   ((map_id, link_id) for link_id in failed))
