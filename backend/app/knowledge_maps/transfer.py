"""Versioned, map-only ZIP snapshots. Original files remain SQLite BLOBs."""

import json
import sqlite3
import zipfile
from collections import Counter, defaultdict, deque
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from typing import Annotated, Literal
from unicodedata import category
from uuid import uuid4
from zlib import error as ZlibError

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from backend.app.kb.chunking import lexical_terms
from backend.app.knowledge_documents import MAX_EXTRACTED_CHARS, MAX_UPLOAD_BYTES
from backend.app.knowledge_maps.links import MAX_SELECTION
from backend.app.knowledge_maps.store import require_map

MAX_ZIP = 100 * 1024 * 1024
MAX_EXPANDED = 250 * 1024 * 1024
MAX_MEMBERS = 2000


class BackupError(ValueError):
    pass


class BackupTooLarge(BackupError):
    pass


UUID = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')]
Digest = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{64}$')]
Label = Annotated[str, StringConstraints(min_length=1, max_length=120)]
Offset = Annotated[int, Field(ge=0, le=MAX_EXTRACTED_CHARS)]
Slot = Annotated[int, Field(ge=0, le=2**63 - 2)]
SourceLabel = Annotated[str, StringConstraints(min_length=1, max_length=MAX_EXTRACTED_CHARS)]
Locator = dict[str, Annotated[int, Field(ge=1)]]


class _Fields(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')


class Map(_Fields):
    id: UUID
    name: Label


class Document(_Fields):
    id: UUID
    region_id: UUID
    published_version_id: UUID


class Interval(_Fields):
    start: Offset
    end: Offset


class Chapter(Interval):
    key: str
    parent_key: str | None
    label: SourceLabel


class Unit(Interval):
    chapter_key: str | None
    locator: Locator


class Source(_Fields):
    sections: list[Chapter]
    units: list[Unit]
    unsearchable_pages: Offset


class Version(_Fields):
    id: UUID
    document_id: UUID
    filename: SourceLabel
    extension: Literal['.md', '.markdown', '.txt', '.pdf', '.docx']
    sha256: Digest
    extracted_text: Annotated[str, StringConstraints(min_length=1, max_length=MAX_EXTRACTED_CHARS)]
    source: Source
    status: Literal['published']

    @property
    def member(self):
        return f'originals/{self.id}{self.extension}'


class Node(_Fields):
    id: UUID
    parent_id: UUID | None
    document_id: UUID | None
    version_id: UUID | None
    kind: Literal['theme', 'document', 'section', 'semantic', 'block']
    label: SourceLabel
    slot: Slot
    ordinal: Slot


class Block(_Fields):
    node_id: UUID
    start_offset: Offset
    end_offset: Offset
    locator: list[Locator]


class Anchor(_Fields):
    document_id: UUID
    version_id: UUID
    block_sha256: Digest
    start_offset: Offset
    end_offset: Offset
    locator: list[Locator]
    text: Annotated[str, StringConstraints(max_length=MAX_SELECTION)] | None


class Anchors(_Fields):
    source: Anchor
    target: Anchor


class Link(_Fields):
    id: UUID
    source_block_id: UUID
    source_start: Offset
    source_end: Offset
    target_block_id: UUID
    target_start: Offset | None
    target_end: Offset | None
    anchor: Anchors
    status: Literal['active', 'needs_repair']


class Manifest(_Fields):
    format: Literal['harness-knowledge-map']
    version: Literal[1]
    map: Map
    documents: list[Document]
    versions: list[Version]
    nodes: list[Node]
    blocks: list[Block]
    links: list[Link]


def _check(condition):
    if not condition:
        raise BackupError('invalid_map_backup')


def _index(items, key='id'):
    result = {getattr(item, key): item for item in items}
    _check(len(result) == len(items))
    return result


def _validate_source(version):
    text, source = version.extracted_text, version.source
    filename = version.filename
    _check(filename == filename.strip() and PurePosixPath(filename).suffix.lower() == version.extension
           and not any(char in '/\\' or ord(char) < 32 or ord(char) == 127 for char in filename))
    allowed_locators = {
        '.pdf': ({'page'},), '.docx': ({'paragraph'}, {'table', 'row'}),
        '.txt': ({'line'},), '.md': ({'line'},), '.markdown': ({'line'},),
    }[version.extension]
    sections = _index(source.sections, 'key')
    ranges = []
    # Real chapters are properly nested and have unique source starts.
    for chapter in sorted(sections.values(), key=lambda chapter: chapter.start):
        while ranges and chapter.start >= ranges[-1].end:
            ranges.pop()
        parent = ranges[-1] if ranges else None
        _check(chapter.parent_key == (parent.key if parent else None))
        _check(chapter.start < chapter.end <= len(text) and
               (parent is None or parent.start < chapter.start < chapter.end <= parent.end))
        ranges.append(chapter)
    chapters = iter(sorted(sections.values(), key=lambda chapter: chapter.start))
    next_chapter = next(chapters, None)
    ranges.clear()
    end = 0
    for unit in source.units:
        _check(end <= unit.start < unit.end <= len(text) and not text[end:unit.start].strip())
        _check(unit.locator.keys() in allowed_locators)
        while next_chapter and next_chapter.start <= unit.start:
            while ranges and next_chapter.start >= ranges[-1].end:
                ranges.pop()
            ranges.append(next_chapter)
            next_chapter = next(chapters, None)
        while ranges and unit.start >= ranges[-1].end:
            ranges.pop()
        _check(unit.chapter_key == (ranges[-1].key if ranges else None))
        _check((not ranges or unit.end <= ranges[-1].end) and (not next_chapter or unit.end <= next_chapter.start))
        end = unit.end
    _check(source.units and not text[end:].strip())
    return sections


def _validate_tree(manifest, documents, versions, nodes, chapters):
    children = defaultdict(list)
    used_slots = set()
    for node in manifest.nodes:
        parent = nodes.get(node.parent_id)
        _check(node.label.strip() and (node.parent_id is None or parent is not None))
        if node.kind == 'theme':
            _check(node.document_id is None and node.version_id is None and (parent is None or parent.kind == 'theme'))
        else:
            doc = documents.get(node.document_id)
            _check(doc is not None)
            if node.kind == 'document':
                _check(node.id == doc.region_id and node.version_id is None and (parent is None or parent.kind == 'theme'))
            else:
                version = versions.get(node.version_id)
                _check(version is not None and version.document_id == doc.id and parent is not None)
                _check(parent.id == doc.region_id or (parent.kind in {'section', 'semantic'} and
                       parent.document_id == doc.id and parent.version_id == version.id))
                _check(node.kind != 'section' or parent.kind != 'semantic')
        slot = (node.parent_id, node.version_id, node.slot)
        _check(slot not in used_slots)
        used_slots.add(slot)
        children[node.parent_id].append(node)
    for doc in documents.values():
        _check(doc.region_id in nodes and nodes[doc.region_id].kind == 'document' and
               nodes[doc.region_id].document_id == doc.id)
    # A queue gives both cycle detection and FK-safe parent-first insertion order.
    order, chapter_by_node = [], {}
    unassigned = {(version_id, chapter.start): chapter for version_id, sections in chapters.items()
                  for chapter in sections.values()}
    pending = deque(children[None])
    while pending:
        node = pending.popleft()
        order.append(node)
        pending.extend(children[node.id])
        owner = chapter_by_node.get(node.parent_id)
        if node.kind == 'section':
            chapter = unassigned.pop((node.version_id, node.ordinal), None)
            _check(chapter is not None and chapter.parent_key == owner and chapter.label == node.label)
            owner = chapter.key
        chapter_by_node[node.id] = owner
        _check(node.kind != 'semantic' or children[node.id])
    _check(len(order) == len(nodes) and not unassigned)
    return order, chapter_by_node


def _validate_blocks(versions, nodes, blocks, chapter_by_node):
    _check(set(blocks) == {node.id for node in nodes.values() if node.kind == 'block'})
    by_version = defaultdict(list)
    for block in blocks.values():
        by_version[nodes[block.node_id].version_id].append(block)
    bodies = {}
    # A block consumes consecutive complete units from a single frozen chapter.
    for version in versions.values():
        units = version.source.units
        cursor = 0
        for block in sorted(by_version[version.id], key=lambda block: block.start_offset):
            _check(cursor < len(units) and units[cursor].start == block.start_offset)
            chapter_key = units[cursor].chapter_key
            locators = []
            while cursor < len(units) and units[cursor].end <= block.end_offset:
                unit = units[cursor]
                _check(unit.chapter_key == chapter_key)
                locators.append(unit.locator)
                cursor += 1
            _check(locators and units[cursor - 1].end == block.end_offset)
            unique_locators = list({tuple(sorted(locator.items())): locator for locator in locators}.values())
            _check(block.locator in (locators, unique_locators))
            _check(chapter_by_node[block.node_id] == chapter_key)
            bodies[block.node_id] = version.extracted_text[block.start_offset:block.end_offset]
        _check(cursor == len(units))
    return bodies


def _validate_links(manifest, documents, nodes, blocks, bodies):
    _index(manifest.links)
    spans = defaultdict(list)
    # Hash each block at most once, even when many links point to it.
    hashes = {}
    for link in manifest.links:
        _check(link.source_block_id != link.target_block_id)
        for side in ('source', 'target'):
            block_id = getattr(link, f'{side}_block_id')
            start, end = getattr(link, f'{side}_start'), getattr(link, f'{side}_end')
            anchor = getattr(link.anchor, side)
            _check(block_id in blocks)
            node, block, body = nodes[block_id], blocks[block_id], bodies[block_id]
            selected = None
            if side != 'target' or start is not None or end is not None:
                _check(start is not None and end is not None and 0 <= start < end <= len(body) and end - start <= MAX_SELECTION)
                selected = body[start:end]
                _check(any(category(char)[0] in 'LNS' for char in selected))
            if block_id not in hashes:
                hashes[block_id] = sha256(body.encode()).hexdigest()
            _check((anchor.document_id, anchor.version_id, anchor.block_sha256, anchor.start_offset,
                    anchor.end_offset, anchor.locator, anchor.text) ==
                   (node.document_id, node.version_id, hashes[block_id], block.start_offset,
                    block.end_offset, block.locator, selected))
            if link.status == 'active':
                _check(documents[node.document_id].published_version_id == node.version_id)
                if side == 'source':
                    spans[block_id].append((start, end))
    for ranges in spans.values():
        end = 0
        for start, next_end in sorted(ranges):
            _check(start >= end)
            end = next_end


def _validate_manifest(payload):
    _check(type(payload) is dict and type(payload.get('version')) is int)
    manifest = Manifest.model_validate(payload)
    documents, versions, nodes = map(_index, (manifest.documents, manifest.versions, manifest.nodes))
    blocks = _index(manifest.blocks, 'node_id')
    _check(manifest.map.name == manifest.map.name.strip())
    for doc in documents.values():
        current = versions.get(doc.published_version_id)
        _check(current is not None and current.document_id == doc.id)
    _check(all(version.document_id in documents for version in versions.values()))
    chapters = {version.id: _validate_source(version) for version in versions.values()}
    manifest.nodes, chapter_by_node = _validate_tree(manifest, documents, versions, nodes, chapters)
    bodies = _validate_blocks(versions, nodes, blocks, chapter_by_node)
    _validate_links(manifest, documents, nodes, blocks, bodies)
    return manifest


def _json_object(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs))
    return result


def _json_dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _members(archive):
    entries = archive.infolist()
    if len(entries) > MAX_MEMBERS or sum(entry.file_size for entry in entries) > MAX_EXPANDED:
        raise BackupTooLarge('map_backup_too_large')
    names = {}
    for entry in entries:
        name = entry.filename
        path = PurePosixPath(name)
        _check(name not in names and entry.orig_filename == name and not entry.is_dir() and not path.is_absolute()
               and '..' not in path.parts and '\\' not in name and name == path.as_posix()
               and not entry.flag_bits & 1 and (entry.external_attr >> 16) & 0o170000 in (0, 0o100000)
               and entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
        names[name] = entry
    return names


def _read(archive, entry, limit):
    if entry.file_size > limit:
        raise BackupTooLarge('map_backup_too_large')
    with archive.open(entry) as member:
        data = member.read(entry.file_size + 1)
    _check(len(data) == entry.file_size)
    return data


def read_backup(data):
    if len(data) > MAX_ZIP:
        raise BackupTooLarge('map_backup_too_large')
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            entries = _members(archive)
            _check('manifest.json' in entries)
            manifest_data = _read(archive, entries['manifest.json'], MAX_EXPANDED)
            manifest = _validate_manifest(json.loads(manifest_data.decode('utf-8'), object_pairs_hook=_json_object))
            _check(set(entries) == {'manifest.json', *(version.member for version in manifest.versions)})
            originals = {}
            for version in manifest.versions:
                raw = _read(archive, entries[version.member], MAX_UPLOAD_BYTES)
                _check(raw and sha256(raw).hexdigest() == version.sha256)
                originals[version.id] = raw
            return manifest, originals
    except BackupError:
        raise
    except (zipfile.BadZipFile, ValueError, RuntimeError, EOFError, OSError, ZlibError) as error:
        raise BackupError('invalid_map_backup') from error


# Publication creates versioned nodes. While a job exists it must also have
# completed publication; restored snapshots intentionally have no jobs.
_VERSIONS = '''FROM km_versions v JOIN km_documents d ON d.id=v.document_id
    WHERE d.map_id=? AND d.published_version_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM km_nodes n WHERE n.map_id=d.map_id AND n.document_id=d.id AND n.version_id=v.id)
    AND NOT EXISTS (SELECT 1 FROM km_jobs j WHERE j.version_id=v.id AND j.status<>'published')'''


def _rows(db, sql, map_id, aliases=()):
    output = []
    for row in db.execute(sql, (map_id,)):
        item = dict(row)
        for column, alias in aliases:
            item[alias] = json.loads(item.pop(column))
        output.append(item)
    return output


class _CappedZip(BytesIO):
    def write(self, value):
        if self.tell() + len(value) > MAX_ZIP:
            raise BackupTooLarge('map_backup_too_large')
        return super().write(value)


def export_map(db, map_id):
    db.execute('BEGIN')
    summary = require_map(db, map_id)
    count, total, largest, minimum = db.execute(
        'SELECT count(*),coalesce(sum(length(v.original)),0),coalesce(max(length(v.original)),0),'
        'coalesce(min(length(v.original)),1) ' + _VERSIONS, (map_id,)).fetchone()
    if count + 1 > MAX_MEMBERS or total >= MAX_EXPANDED or largest > MAX_UPLOAD_BYTES:
        raise BackupTooLarge('map_backup_too_large')
    _check(minimum > 0)
    try:
        payload = {'format': 'harness-knowledge-map', 'version': 1, 'map': {'id': summary['id'], 'name': summary['name']}}
        payload['documents'] = _rows(db, '''SELECT id,region_id,published_version_id FROM km_documents
                                           WHERE map_id=? AND published_version_id IS NOT NULL ORDER BY id''', map_id)
        payload['versions'] = _rows(db, "SELECT v.id,v.document_id,v.filename,v.extension,v.sha256,v.extracted_text,"
                                    "v.source_json,'published' AS status " + _VERSIONS + ' ORDER BY v.id', map_id,
                                    [('source_json', 'source')])
        visible = '''FROM km_nodes n LEFT JOIN km_documents d ON d.id=n.document_id
            WHERE n.map_id=? AND (n.kind='theme' OR (d.published_version_id IS NOT NULL AND
                NOT EXISTS (SELECT 1 FROM km_jobs j WHERE j.version_id=n.version_id AND j.status<>'published')))'''
        payload['nodes'] = _rows(db, 'SELECT n.id,n.parent_id,n.document_id,n.version_id,n.kind,n.label,n.slot,n.ordinal '
                                 + visible + ' ORDER BY n.id', map_id)
        payload['blocks'] = _rows(db, 'SELECT b.node_id,b.start_offset,b.end_offset,b.locator_json '
                                  + visible.replace('FROM km_nodes n', 'FROM km_nodes n JOIN km_blocks b ON b.node_id=n.id')
                                  + ' ORDER BY b.node_id', map_id, [('locator_json', 'locator')])
        payload['links'] = _rows(db, '''SELECT id,source_block_id,source_start,source_end,target_block_id,target_start,
                    target_end,anchor_json,status FROM km_links WHERE map_id=? ORDER BY id''', map_id, [('anchor_json', 'anchor')])
        manifest = _validate_manifest(payload)
        output = _CappedZip()
        with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            with archive.open('manifest.json', 'w') as member:
                for chunk in json.JSONEncoder(ensure_ascii=False, separators=(',', ':')).iterencode(payload):
                    encoded = chunk.encode()
                    total += len(encoded)
                    if total > MAX_EXPANDED:
                        raise BackupTooLarge('map_backup_too_large')
                    member.write(encoded)
            for version in manifest.versions:
                raw = db.execute('SELECT original FROM km_versions WHERE id=?', (version.id,)).fetchone()[0]
                _check(sha256(raw).hexdigest() == version.sha256)
                archive.writestr(version.member, raw)
        return output.getvalue()
    except BackupError:
        raise
    except (ValueError, TypeError, RecursionError) as error:
        raise BackupError('invalid_map_backup') from error


def _insert(db, table, values):
    # Columns and table names are exclusively supplied by server-side models/call sites.
    db.execute(f"INSERT INTO km_{table} ({','.join(values)}) VALUES ({','.join('?' for _ in values)})",
               tuple(values.values()))


def restore_map(db, manifest, originals):
    map_id = str(uuid4())
    doc_ids = {doc.id: str(uuid4()) for doc in manifest.documents}
    version_ids = {version.id: str(uuid4()) for version in manifest.versions}
    node_ids = {node.id: str(uuid4()) for node in manifest.nodes}
    db.execute('BEGIN IMMEDIATE')
    summary = {'id': map_id, 'name': manifest.map.name}
    _insert(db, 'maps', summary)
    for doc in manifest.documents:
        _insert(db, 'documents', {'id': doc_ids[doc.id], 'map_id': map_id, 'region_id': node_ids[doc.region_id],
                                  'published_version_id': version_ids[doc.published_version_id]})
    for version in manifest.versions:
        _insert(db, 'versions', {**version.model_dump(exclude={'id', 'document_id', 'source', 'status'}),
                                 'id': version_ids[version.id], 'document_id': doc_ids[version.document_id],
                                 'original': originals[version.id], 'source_json': _json_dump(version.source.model_dump())})
    nodes, versions = _index(manifest.nodes), _index(manifest.versions)
    for node in manifest.nodes:
        _insert(db, 'nodes', {**node.model_dump(), 'id': node_ids[node.id], 'map_id': map_id,
                              'parent_id': node_ids.get(node.parent_id), 'document_id': doc_ids.get(node.document_id),
                              'version_id': version_ids.get(node.version_id)})
    for block in manifest.blocks:
        text = versions[nodes[block.node_id].version_id].extracted_text
        terms = lexical_terms(text[block.start_offset:block.end_offset])
        _insert(db, 'blocks', {'node_id': node_ids[block.node_id], 'start_offset': block.start_offset,
                               'end_offset': block.end_offset, 'locator_json': _json_dump(block.locator),
                               'terms_json': _json_dump(dict(Counter(terms))), 'term_count': len(terms)})
    for link in manifest.links:
        anchors = link.anchor.model_dump()
        for anchor in anchors.values():
            anchor['document_id'] = doc_ids[anchor['document_id']]
            anchor['version_id'] = version_ids[anchor['version_id']]
        _insert(db, 'links', {**link.model_dump(exclude={'anchor'}), 'id': str(uuid4()), 'map_id': map_id,
                              'source_block_id': node_ids[link.source_block_id], 'target_block_id': node_ids[link.target_block_id],
                              'anchor_json': _json_dump(anchors)})
    return summary
