import io
import json
from zipfile import ZipFile

from fastapi.testclient import TestClient

from backend.app.main import create_app
from tests.test_kb_index_lifecycle import wait_for_index


def test_remote_restore_requires_explicit_confirmation(tmp_path):
    import httpx
    sent = []
    def reply(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={'data': [{'index': 0, 'embedding': [1, 0]}]})
    with TestClient(create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(reply))) as client:
        assert client.patch('/api/embedding', json={'provider': 'remote', 'model': 'fixture', 'base_url': 'https://test.example/v1', 'consent': True, 'api_key': ''}).status_code == 200
        payload = {'format_version': 2, 'agents': [], 'sessions': [], 'messages': [], 'knowledge_bases': [{'id': 'old', 'name': 'docs'}], 'knowledge_documents': [{'id': 'old-doc', 'knowledge_base_id': 'old', 'filename': 'a.txt', 'extension': '.txt', 'extracted_text': 'local-only fixture', 'status': 'ready'}]}
        assert client.post('/api/data/preview', json=payload).json()['remote_embedding_confirmation'] is True
        assert client.post('/api/data/import', json=payload).status_code == 409
        assert len(sent) == 1
        assert client.post('/api/data/import?confirm_remote_embedding=true', json=payload).status_code == 200
        wait_for_index(client)
        assert any('local-only fixture' in item['input'] for item in sent)


def test_archive_restores_original_and_settings(tmp_path):
    with TestClient(create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        prefix = f'/api/knowledge-bases/{base}'
        client.patch(f'{prefix}/settings', json={'neighbor_blocks': 2})
        doc = client.post(f'{prefix}/documents', files={'files': ('note.txt', b'number KB-42')}).json()[0]['id']
        archive = client.get('/api/data/export-archive')
        assert archive.status_code == 200
        with ZipFile(io.BytesIO(archive.content)) as zipped:
            manifest = json.loads(zipped.read('manifest.json'))
            assert manifest['secrets_included'] is False
            assert zipped.read(f'originals/{doc}') == b'number KB-42'
        result = client.post('/api/data/import-archive', files={'file': ('backup.zip', archive.content)})
        assert result.status_code == 200, result.text
        restored = result.json()['knowledge_bases'][0]['id']
        wait_for_index(client)
        root = f'/api/knowledge-bases/{restored}'
        assert client.get(root).json()['settings']['neighbor_blocks'] == 2
        restored_doc = client.get(f'{root}/documents').json()[0]['id']
        assert client.get(f'{root}/documents/{restored_doc}/original').content == b'number KB-42'
        assert client.post(f'{root}/search', json={'mode': 'lexical', 'query': 'KB-42'}).json()['groups']
