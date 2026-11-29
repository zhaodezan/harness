import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.kb.embedding import EmbeddingUnavailable, RemoteEmbedding, normalize_vectors
from backend.app.main import create_app


def test_remote_returns_vectors_in_request_order_and_rejects_wrong_dimensions():
    async def run():
        def request_handler(request):
            assert request.url.path == '/v1/embeddings'
            assert json.loads(request.content) == {'model': 'fixture', 'input': ['甲', '乙']}
            return httpx.Response(200, json={'data': [{'index': 1, 'embedding': [0, 2]}, {'index': 0, 'embedding': [3, 4]}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(request_handler)) as client:
            model = RemoteEmbedding(client, 'https://example.test/v1', 'fixture', None, dimension=2)
            result = await model.encode(['甲', '乙'], kind='document')
            assert result[0].tolist() == pytest.approx([0.6, 0.8])
            assert result[1].tolist() == [0.0, 1.0]
            wrong = RemoteEmbedding(client, 'https://example.test/v1', 'fixture', None, dimension=4)
            with pytest.raises(EmbeddingUnavailable):
                await wrong.encode(['甲', '乙'], kind='document')
    asyncio.run(run())


@pytest.mark.parametrize('bad', [[[0, 0]], [[1, float('nan')]], [[1, 2], [3]]])
def test_rejects_invalid_vectors(bad):
    with pytest.raises(ValueError):
        normalize_vectors(bad)


def test_remote_credentials_are_not_reused_for_a_different_url(tmp_path):
    class Secrets:
        values = {}
        def get(self, name): return self.values.get(name)
        def set(self, name, value): self.values[name] = value
        def delete(self, name): self.values.pop(name, None)
    seen = []
    def handler(request):
        seen.append((request.url.host, request.headers.get('authorization')))
        return httpx.Response(200, json={'data': [{'index': 0, 'embedding': [1, 0]}]})
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(handler), secret_store=Secrets())
    with TestClient(app) as client:
        config = {'provider': 'remote', 'model': 'fixture', 'base_url': 'https://first.example/v1', 'consent': True, 'api_key': 'private'}
        assert client.patch('/api/embedding', json=config).status_code == 200
        config.pop('api_key')
        config['base_url'] = 'https://second.example/v1'
        assert client.patch('/api/embedding', json=config).status_code == 200
        assert seen == [('first.example', 'Bearer private'), ('second.example', None)]


def test_default_local_and_remote_requires_consent_and_redacts_details(tmp_path):
    sent = []
    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={'data': [{'index': 0, 'embedding': [1, 0]}]})
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        assert client.get('/api/embedding').json()['provider'] == 'local'
        payload = {'provider': 'remote', 'base_url': 'https://remote.example/v1', 'model': 'test'}
        assert client.patch('/api/embedding', json=payload).status_code == 422
        assert not sent
        test = client.post('/api/embedding/test', json=payload)
        assert test.json()['dimension'] == 2
        assert sent == [{'model': 'test', 'input': ['Knowledge search connection test']}]
        invalid = client.patch('/api/embedding', json={**payload, 'api_key': {'private': 'no-echo'}})
        assert 'no-echo' not in invalid.text
