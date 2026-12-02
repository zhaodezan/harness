import io
import json
import zipfile
from hashlib import sha256
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.db import database_connection

ROOT = '/api/knowledge-maps'


def _json(data):
    return json.dumps(data, ensure_ascii=False)


@pytest.fixture
def map_snapshot(tmp_path):
    from backend.app.routes.map_transfer import router
    from backend.app.knowledge_maps.store import initialize_map_schema

    path = tmp_path / 'map.sqlite3'
    keys = ['map', 'theme', 'doc', 'region', 'old', 'new', 'draft', 'other',
            'other_region', 'pdf', 'unpublished_doc', 'unpublished_region',
            'unpublished_version', 'old_block', 'new_block', 'draft_block', 'pdf_block', 'active', 'repair']
    ids = {key: str(uuid4()) for key in keys}
    raw = {'old': b'Old exact words', 'new': 'New cache data 🐱'.encode(), 'draft': b'private draft',
           'pdf': b'%PDF-1.4\noriginal PDF bytes\n%%EOF', 'unpublished_version': b'unpublished'}
    raw_text = {'old': raw['old'].decode(), 'new': raw['new'].decode(),
                'draft': raw['draft'].decode(), 'pdf': 'Frozen PDF text', 'unpublished_version': None}
    locators = {key: [{'page' if key == 'pdf' else 'line': 1}] for key in raw}
    map_id = ids['map']
    with database_connection(path) as db:
        initialize_map_schema(db)
        db.execute('INSERT INTO km_maps (id,name) VALUES (?,?)', (map_id, '原文地图'))
        for document, region, published in [('doc', 'region', 'new'), ('other', 'other_region', 'pdf'),
                                             ('unpublished_doc', 'unpublished_region', None)]:
            db.execute('INSERT INTO km_documents (id,map_id,region_id,published_version_id) VALUES (?,?,?,?)',
                       (ids[document], map_id, ids[region], ids.get(published)))
        for version, document in [('old', 'doc'), ('new', 'doc'), ('draft', 'doc'), ('pdf', 'other'),
                                  ('unpublished_version', 'unpublished_doc')]:
            text = raw_text[version]
            extension = '.pdf' if version == 'pdf' else '.txt'
            source = None if text is None else _json({'sections': [], 'unsearchable_pages': 0,
                'units': [{'start': 0, 'end': len(text), 'locator': locators[version][0], 'chapter_key': None}]})
            db.execute('INSERT INTO km_versions (id,document_id,filename,extension,sha256,original,extracted_text,source_json) '
                       'VALUES (?,?,?,?,?,?,?,?)', (ids[version], ids[document], version + extension, extension,
                          sha256(raw[version]).hexdigest(), raw[version], text, source))
            status = {'draft': 'ready', 'unpublished_version': 'failed'}.get(version, 'published')
            db.execute('INSERT INTO km_jobs (id,version_id,model_id,endpoint_fingerprint,status) VALUES (?,?,?,?,?)',
                       (str(uuid4()), ids[version], 'private-provider-id', 'https://private.invalid', status))
        for key, parent, doc, version, kind, slot in [
            ('theme', None, None, None, 'theme', 0), ('region', 'theme', 'doc', None, 'document', 0),
            ('other_region', 'theme', 'other', None, 'document', 1),
            ('new_block', 'region', 'doc', 'new', 'block', 0), ('old_block', 'region', 'doc', 'old', 'block', 0),
            ('draft_block', 'region', 'doc', 'draft', 'block', 0), ('pdf_block', 'other_region', 'other', 'pdf', 'block', 0),
        ]:
            db.execute('INSERT INTO km_nodes (id,map_id,parent_id,document_id,version_id,kind,label,slot,ordinal) '
                       'VALUES (?,?,?,?,?,?,?,?,?)', (ids[key], map_id, ids.get(parent), ids.get(doc),
                                                     ids.get(version), kind, key, slot, 0))
            if kind == 'block':
                db.execute('INSERT INTO km_blocks (node_id,start_offset,end_offset,locator_json,terms_json,term_count) '
                           'VALUES (?,?,?,?,?,?)', (ids[key], 0, len(raw_text[version]), _json(locators[version]), '{}', 0))
        for link, version, start, end, status in [('repair', 'old', 0, 3, 'needs_repair'),
                                                   ('active', 'new', 4, 9, 'active')]:
            anchors = {}
            for side, doc, ver, text in [('source', 'doc', version, raw_text[version][start:end]),
                                         ('target', 'other', 'pdf', None)]:
                anchors[side] = {'document_id': ids[doc], 'version_id': ids[ver], 'start_offset': 0,
                    'end_offset': len(raw_text[ver]), 'block_sha256': sha256(raw_text[ver].encode()).hexdigest(),
                    'locator': locators[ver], 'text': text}
            db.execute('INSERT INTO km_links (id,map_id,source_block_id,source_start,source_end,target_block_id,'
                       'anchor_json,status) VALUES (?,?,?,?,?,?,?,?)', (ids[link], map_id, ids[version + '_block'],
                       start, end, ids['pdf_block'], _json(anchors), status))

    app = FastAPI()
    app.state.database_path = path
    app.include_router(router)
    with TestClient(app) as client:
        yield client, path, ids, raw


def _backup(client, map_id):
    response = client.get(f'{ROOT}/{map_id}/backup')
    assert response.status_code == 200, response.text
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['content-type'] == 'application/zip'
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    return response.content, json.loads(files.pop('manifest.json')), files


def _zip(manifest, files):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('manifest.json', _json(manifest))
        for name, data in files.items():
            archive.writestr(name, data)
    return output.getvalue()


def _restore(client, data):
    return client.post(f'{ROOT}/restore', files={'file': ('backup.zip', data, 'application/zip')})


def _counts(path):
    with database_connection(path) as db:
        return {table: db.execute(f'SELECT count(*) FROM km_{table}').fetchone()[0]
                for table in ('maps', 'documents', 'versions', 'nodes', 'blocks', 'jobs', 'links')}


def test_restore_rekeys_history_and_does_not_contact_model_or_parse_originals(map_snapshot, monkeypatch):
    from backend.app import knowledge_documents

    def unexpected(*args, **kwargs):
        pytest.fail('transfer called an external service or parsed an original')

    monkeypatch.setattr(httpx.AsyncClient, 'send', unexpected)
    monkeypatch.setattr(knowledge_documents, 'extract_document', unexpected)
    client, path, ids, raw = map_snapshot
    data, manifest, originals = _backup(client, ids['map'])
    assert manifest['format'] == 'harness-knowledge-map' and manifest['version'] == 1
    assert set(files for files in originals.values()) == {raw['old'], raw['new'], raw['pdf']}
    assert set(manifest) == {'format', 'version', 'map', 'documents', 'versions', 'nodes', 'blocks', 'links'}
    assert len(manifest['documents']) == 2
    assert 'private' not in _json(manifest)
    assert 'terms_json' not in _json(manifest)
    restored = _restore(client, data)
    assert restored.status_code == 201, restored.text
    new_id = restored.json()['id']
    assert new_id != ids['map'] and restored.json()['name'] == '原文地图'
    _, restored_manifest, restored_originals = _backup(client, new_id)
    assert set(restored_originals.values()) == set(originals.values())
    assert not (set(ids.values()) & set(_json(restored_manifest).split('"')))
    with database_connection(path) as db:
        links = [dict(row) for row in db.execute('SELECT * FROM km_links WHERE map_id=?', (new_id,))]
        assert len(links) == 2
        for link in links:
            anchors = json.loads(link['anchor_json'])
            for endpoint, anchor in anchors.items():
                row = db.execute('SELECT n.version_id,n.document_id,d.published_version_id,b.terms_json,b.term_count '
                                 'FROM km_nodes n JOIN km_documents d ON d.id=n.document_id '
                                 'JOIN km_blocks b ON b.node_id=n.id WHERE n.map_id=? AND n.id=?',
                                 (new_id, link[endpoint + '_block_id'])).fetchone()
                assert row['version_id'] == anchor['version_id'] and row['document_id'] == anchor['document_id']
                assert json.loads(row['terms_json']) and row['term_count'] > 0
                assert (row['version_id'] == row['published_version_id']) == (
                    endpoint == 'target' or link['status'] == 'active')
            assert anchors['source']['text'] == ('cache' if link['status'] == 'active' else 'Old')
        jobs = db.execute('SELECT count(*) FROM km_jobs j JOIN km_versions v ON v.id=j.version_id '
                          'JOIN km_documents d ON d.id=v.document_id WHERE d.map_id=?', (new_id,)).fetchone()[0]
        assert jobs == 0


@pytest.mark.parametrize('damage', ['json', 'extra', 'traversal', 'duplicate', 'symlink', 'missing', 'checksum',
    'cycle', 'cross_version_tree', 'random-id', 'not_published', 'source_offset', 'anchor', 'historical_active',
    'section_ownership', 'duplicate_key', 'crc', 'encrypted', 'original_too_large', 'collapsed_link_range',
    'self_link'])
def test_invalid_backup_does_not_create_rows(map_snapshot, damage, monkeypatch):
    from backend.app.knowledge_maps import transfer

    client, path, ids, _ = map_snapshot
    _, manifest, files = _backup(client, ids['map'])
    if damage == 'extra':
        files['junk.txt'] = b'junk'
    elif damage == 'traversal':
        files['originals/../stray.txt'] = b'junk'
    elif damage == 'missing':
        files.pop(next(iter(files)))
    elif damage == 'checksum':
        files[next(iter(files))] = b'checksum mismatch'
    elif damage == 'cycle':
        theme = next(node for node in manifest['nodes'] if node['kind'] == 'theme')
        theme['parent_id'] = theme['id']
    elif damage == 'cross_version_tree':
        block = next(node for node in manifest['nodes'] if node['id'] == ids['old_block'])
        block['parent_id'] = ids['other_region']
    elif damage == 'random-id':
        manifest['map']['id'] = '../outside'
    elif damage == 'not_published':
        manifest['versions'][0]['status'] = 'draft'
    elif damage == 'source_offset':
        manifest['blocks'][0]['end_offset'] = 9999
    elif damage == 'anchor':
        manifest['links'][0]['anchor']['source']['version_id'] = ids['pdf']
    elif damage == 'historical_active':
        next(link for link in manifest['links'] if link['status'] == 'needs_repair')['status'] = 'active'
    elif damage == 'section_ownership':
        version = next(item for item in manifest['versions'] if item['id'] == ids['new'])
        version['source']['units'][0]['chapter_key'] = 'unknown-section'
    elif damage == 'collapsed_link_range':
        manifest['links'][0]['source_end'] = manifest['links'][0]['source_start']
    elif damage == 'self_link':
        link = next(link for link in manifest['links'] if link['status'] == 'active')
        link['target_block_id'] = link['source_block_id']
        link['anchor']['target'] = {**link['anchor']['source'], 'text': None}
    old_counts = _counts(path)
    data = _zip(manifest, files)
    if damage in {'json', 'duplicate', 'symlink', 'duplicate_key'}:
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as archive:
            archive.writestr('manifest.json', {'json': '{', 'duplicate_key': _json(manifest).replace(
                '"version": 1', '"version": 1, "version": 1')}.get(damage, _json(manifest)))
            for name, content in files.items():
                archive.writestr(name, content)
            if damage == 'duplicate':
                with pytest.warns(UserWarning, match='Duplicate name'):
                    archive.writestr('manifest.json', '{}')
            elif damage == 'symlink':
                entry = zipfile.ZipInfo('link')
                entry.create_system = 3
                entry.external_attr = 0o120777 << 16
                archive.writestr(entry, 'manifest.json')
        data = output.getvalue()
    elif damage == 'crc':
        raw = files[next(iter(files))]
        data = data.replace(raw, b'X' * len(raw), 1)  # no change to the ZIP's stored CRC
    elif damage == 'encrypted':
        offset = data.index(b'PK\x01\x02') + 8
        data = data[:offset] + bytes([data[offset] | 1]) + data[offset + 1:]
    elif damage == 'original_too_large':
        monkeypatch.setattr(transfer, 'MAX_UPLOAD_BYTES', 1)
    response = _restore(client, data)
    assert response.status_code == (413 if damage == 'original_too_large' else 422), response.text
    assert response.headers['X-Harness-Error'].startswith(('invalid_map_backup', 'map_backup_too_large'))
    assert _counts(path) == old_counts


@pytest.mark.parametrize('limit', ['MAX_ZIP', 'MAX_EXPANDED', 'MAX_MEMBERS'])
def test_restore_and_export_enforce_size_limits(map_snapshot, monkeypatch, limit):
    from backend.app.knowledge_maps import transfer

    client, path, ids, _ = map_snapshot
    data, _, _ = _backup(client, ids['map'])
    old_counts = _counts(path)
    monkeypatch.setattr(transfer, limit, 1)
    for response in [_restore(client, data), client.get(f'{ROOT}/{ids["map"]}/backup')]:
        assert response.status_code == 413, response.text
        assert response.headers['X-Harness-Error'] == 'map_backup_too_large'
    assert _counts(path) == old_counts


def test_restore_rolls_back_if_insert_fails(map_snapshot):
    client, path, ids, _ = map_snapshot
    data, _, _ = _backup(client, ids['map'])
    old_counts = _counts(path)
    with database_connection(path) as db:
        db.execute("CREATE TRIGGER deny_links BEFORE INSERT ON km_links BEGIN SELECT RAISE(ABORT, 'test-only'); END")
    response = _restore(client, data)
    assert response.status_code == 422, response.text
    assert _counts(path) == old_counts


def test_round_trip_frozen_markdown_with_long_heading(map_snapshot):
    import asyncio

    from backend.app.knowledge_maps.drafts import Boundary, assemble_draft, validate_boundaries
    from backend.app.knowledge_maps.publishing import publish
    from backend.app.knowledge_maps.source import extract_source, source_metadata
    from backend.app.knowledge_maps.store import read_block

    client, path, ids, _ = map_snapshot
    doc, region, version = (str(uuid4()) for _ in range(3))
    heading = 'Reliable original chapter title ' * 6 + 'continued'
    original = f'# {heading}\nFirst line\n## Nested\nSecond line 🐱\n'.encode()
    source = extract_source('manual.md', original)
    blocks = validate_boundaries(source, [Boundary(first=0, last=1, label='Parent'),
                                           Boundary(first=2, last=3, label='Child')])

    async def unexpected(_):
        pytest.fail('one-block chapters do not require organization')

    draft = asyncio.run(assemble_draft(source, blocks, unexpected))
    with database_connection(path) as db:
        db.execute('INSERT INTO km_documents VALUES (?,?,?,NULL)', (doc, ids['map'], region))
        db.execute('INSERT INTO km_versions VALUES (?,?,?,?,?,?,?,?)', (version, doc, 'manual.md', '.md',
                   sha256(original).hexdigest(), original, source.text, _json(source_metadata(source))))
        publish(db, {'id': str(uuid4()), 'status': 'ready', 'draft_json': draft.model_dump_json(),
                     'map_id': ids['map'], 'document_id': doc, 'version_id': version, 'filename': 'manual.md',
                     'published_version_id': None, 'base_version_id': None, 'region_id': region}, theme=None)
    data, manifest, originals = _backup(client, ids['map'])
    next(node for node in manifest['nodes'] if node['kind'] == 'section')['ordinal'] += 1
    assert _restore(client, _zip(manifest, originals)).status_code == 422
    response = _restore(client, data)
    assert response.status_code == 201, response.text
    with database_connection(path) as db:
        new_map = response.json()['id']
        block = db.execute('SELECT n.id FROM km_nodes n JOIN km_versions v ON v.id=n.version_id '
                           'WHERE n.map_id=? AND v.extension=\'.md\' AND n.kind=\'block\' '
                           'ORDER BY n.ordinal DESC LIMIT 1', (new_map,)).fetchone()[0]
        result = read_block(db, new_map, block)
        assert result['body'] == '## Nested\nSecond line 🐱\n'
        assert result['locator'] == [{'line': 3}, {'line': 4}]
        assert [node['label'] for node in result['path'] if node['kind'] == 'section'] == [heading, 'Nested']


def test_missing_map_backup_is_not_found(map_snapshot):
    client, _, _, _ = map_snapshot
    assert client.get(f'{ROOT}/{uuid4()}/backup').status_code == 404
