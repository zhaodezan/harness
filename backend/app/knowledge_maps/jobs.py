"""Persistent, explicitly authorized document build jobs."""
import asyncio
import hashlib
import hmac
import json
import logging
import secrets
from uuid import uuid4

from backend.app.db import database_connection
from backend.app.knowledge_maps.drafts import (
    Boundary, Organization, assemble_draft, boundary_batches, validate_batch_boundaries, validate_boundaries,
)
from backend.app.knowledge_maps.model import MapModelError, ask_model, load_model
from backend.app.knowledge_maps.source import SourceError, extract_source, normalize_upload, source_metadata
from backend.app.knowledge_maps.store import MapNotFound, require_map, theme_rows

log = logging.getLogger(__name__)
JOB_SELECT = '''SELECT j.*,v.document_id,v.filename,v.sha256,d.map_id,d.region_id,d.published_version_id
                FROM km_jobs j JOIN km_versions v ON v.id=j.version_id
                JOIN km_documents d ON d.id=v.document_id'''
ACTIVE = ('awaiting_confirmation', 'queued', 'extracting', 'chunking', 'organizing', 'ready')


class MapConflict(ValueError):
    pass


def job_view(row):
    return {k: row[k] for k in ('id', 'document_id', 'version_id', 'filename', 'status', 'error_code')}


def require_job(db, map_id, job_id):
    row = db.execute(JOB_SELECT + ' WHERE d.map_id=? AND j.id=?', (map_id, job_id)).fetchone()
    if row is None:
        raise MapNotFound('map_not_found')
    return row


def create_job(db, map_id, filename, content, model_id, document_id=None):
    meta = normalize_upload(filename, content)
    config = load_model(db, model_id)
    require_map(db, map_id)
    previous = None
    if document_id is None:
        document_id = str(uuid4())
        db.execute('INSERT INTO km_documents(id,map_id,region_id) VALUES(?,?,?)', (document_id, map_id, str(uuid4())))
    else:
        doc = db.execute('SELECT published_version_id FROM km_documents WHERE id=? AND map_id=?', (document_id, map_id)).fetchone()
        if not doc or not doc['published_version_id']:
            raise MapNotFound('map_not_found')
        previous = doc['published_version_id']
        if db.execute(JOB_SELECT + " WHERE d.id=? AND j.status IN (?,?,?,?,?,?)", (document_id, *ACTIVE)).fetchone():
            raise MapConflict('update_in_progress')
    version_id, job_id = str(uuid4()), str(uuid4())
    db.execute('INSERT INTO km_versions(id,document_id,filename,extension,sha256,original) VALUES(?,?,?,?,?,?)',
               (version_id, document_id, meta.filename, meta.extension, meta.sha256, content))
    db.execute('''INSERT INTO km_jobs(id,version_id,base_version_id,model_id,endpoint_fingerprint,status)
                  VALUES(?,?,?,?,?,'awaiting_confirmation')''', (job_id, version_id, previous, model_id, config.fingerprint))
    return job_view(require_job(db, map_id, job_id))


def _consent_digest(job, fingerprint, token):
    return hashlib.sha256(json.dumps([job['id'], job['sha256'], fingerprint, token]).encode()).hexdigest()


def consent(db, job):
    if job['status'] != 'awaiting_confirmation':
        raise MapConflict('invalid_job_state')
    config = load_model(db, job['model_id'])
    token = secrets.token_urlsafe(32)
    db.execute('UPDATE km_jobs SET endpoint_fingerprint=?,consent_digest=? WHERE id=?',
               (config.fingerprint, _consent_digest(job, config.fingerprint, token), job['id']))
    return {'token': token, 'service': config.base_url, 'model': config.model,
            'scope': f'将发送《{job["filename"]}》中提取的文本、区块标题和地图主题名称。不会发送文件路径或原件。'}


def confirm(db, job, token):
    config = load_model(db, job['model_id'])
    if (job['status'] != 'awaiting_confirmation' or config.fingerprint != job['endpoint_fingerprint']
            or not hmac.compare_digest(job['consent_digest'] or '', _consent_digest(job, config.fingerprint, token))):
        raise MapConflict('confirmation_required')
    db.execute("UPDATE km_jobs SET status='queued',consent_digest=NULL WHERE id=?", (job['id'],))


def suggest_theme(output, themes):
    kind = output.get('kind')
    if kind == 'existing' and set(output) == {'kind', 'id'} and any(t['id'] == output['id'] for t in themes):
        return output
    if kind == 'unclassified' and set(output) == {'kind'}:
        return output
    label = output.get('label')
    if kind == 'new' and set(output) == {'kind', 'label'} and isinstance(label, str) and 0 < len(label.strip()) <= 120:
        match = next((t for t in themes if t['label'].casefold() == label.strip().casefold()), None)
        return {'kind': 'existing', 'id': match['id']} if match else {'kind': 'new', 'label': label.strip()}
    raise MapModelError('invalid_model_output')


class MapJobs:
    def __init__(self, state):
        self.state = state
        self.wake = asyncio.Event()
        self.task = None

    def start(self):
        with database_connection(self.state.database_path) as db:
            db.execute("UPDATE km_jobs SET status='failed',error_code='interrupted' WHERE status IN ('extracting','chunking','organizing')")
        self.task = asyncio.create_task(self._run())

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def _set_status(self, job_id, status, code=None):
        with database_connection(self.state.database_path) as db:
            db.execute('UPDATE km_jobs SET status=?,error_code=? WHERE id=?', (status, code, job_id))

    async def _run(self):
        while True:
            self.wake.clear()
            with database_connection(self.state.database_path) as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute(JOB_SELECT + " WHERE j.status='queued' ORDER BY j.created_at,j.rowid LIMIT 1").fetchone()
                if row:
                    db.execute("UPDATE km_jobs SET status='extracting' WHERE id=?", (row['id'],))
            if row is None:
                await self.wake.wait()
                continue
            try:
                await self._build(row)
            except (MapModelError, SourceError) as e:
                self._set_status(row['id'], 'failed', e.code)
            except (ValueError, TypeError, KeyError, RecursionError):
                self._set_status(row['id'], 'failed', 'invalid_model_output')
            except Exception as e:
                log.error('Map job %s failed (%s)', row['id'], type(e).__name__)
                self._set_status(row['id'], 'failed', 'internal_error')

    async def _build(self, job):
        with database_connection(self.state.database_path) as db:
            data = db.execute('SELECT original FROM km_versions WHERE id=?', (job['version_id'],)).fetchone()[0]
        source = await asyncio.to_thread(extract_source, job['filename'], data)

        async def call(operation, payload):
            with database_connection(self.state.database_path) as db:
                config = load_model(db, job['model_id'])
            if config.fingerprint != job['endpoint_fingerprint']:
                raise MapModelError('model_changed')
            return await ask_model(self.state, config, operation, payload)

        self._set_status(job['id'], 'chunking')
        all_boundaries = []
        for batch in boundary_batches(source):
            units = [{'id': i, 'text': source.text[source.units[i].start:source.units[i].end]} for i in batch]
            output = await call('boundary', {'units': units})
            if (set(output) != {'boundaries'} or not isinstance(output['boundaries'], list)
                    or len(output['boundaries']) > len(batch)):
                raise MapModelError('invalid_model_output')
            boundaries = [Boundary.model_validate(item) for item in output['boundaries']]
            validate_batch_boundaries(source, batch, boundaries)
            all_boundaries.extend(boundaries)
        blocks = validate_boundaries(source, all_boundaries)
        self._set_status(job['id'], 'organizing')

        async def organize(items):
            return Organization.model_validate(await call('organize', {'items': items}))

        draft = await assemble_draft(source, blocks, organize)
        with database_connection(self.state.database_path) as db:
            themes = theme_rows(db, job['map_id'])[:200]
        summary = {'filename': job['filename'], 'titles': [block.label for block in blocks[:32]], 'excerpt': source.text[:1200]}
        theme = suggest_theme(await call('theme', {'document': summary, 'themes': themes}), themes)
        with database_connection(self.state.database_path) as db:
            db.execute('UPDATE km_versions SET extracted_text=?,source_json=? WHERE id=?',
                       (source.text, json.dumps(source_metadata(source), ensure_ascii=False), job['version_id']))
            db.execute("UPDATE km_jobs SET status='ready',draft_json=?,suggested_theme_json=? WHERE id=?",
                       (draft.model_dump_json(), json.dumps(theme, ensure_ascii=False), job['id']))
