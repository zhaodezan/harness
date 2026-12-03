import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from tests.test_evaluations import MemorySecrets


ROOT = '/api/evaluations/datasets'
CASES = [
    {'input': '退货条件是什么？\n  已拆封。', 'reference_output': '\n先核实商品类别。\n  再说明条件。\n'},
    {'input': '在哪里查看订单？', 'reference_output': '打开「我的订单」。'},
]


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / 'app.db', data_dir=tmp_path / 'data', secret_store=MemorySecrets())


def test_dataset_crud_preserves_text_order_and_existing_dimensions(app):
    with TestClient(app) as client:
        assert client.get(ROOT).raise_for_status().json() == []
        dimensions = client.get('/api/evaluations/dimensions').raise_for_status().json()
        response = client.post(ROOT, json={'name': '  售后 ', 'cases': CASES})
        assert response.status_code == 201, response.text
        first = response.json()
        assert first == {'id': first['id'], 'name': '售后', 'cases': CASES}
        first_url = f'{ROOT}/{first["id"]}'
        assert client.get(first_url).raise_for_status().json() == first
        second = client.post(ROOT, json={'name': '订单', 'cases': CASES[:1]}).raise_for_status().json()
        update = {'name': '售后新版', 'cases': [CASES[1], {**CASES[0], 'input': '\n  已签收。\n'}]}
        assert client.put(first_url, json=update).raise_for_status().json() == {'id': first['id'], **update}
        assert client.get(ROOT).raise_for_status().json() == [
            {'id': second['id'], 'name': '订单'}, {'id': first['id'], 'name': '售后新版'},
        ]
    with TestClient(app) as client:
        assert client.get(first_url).raise_for_status().json() == {'id': first['id'], **update}
        assert client.get('/api/evaluations/dimensions').raise_for_status().json() == dimensions
        assert client.delete(first_url).status_code == 204
    with TestClient(app) as client:
        assert client.get(ROOT).raise_for_status().json() == [{'id': second['id'], 'name': '订单'}]
        assert client.get(first_url).status_code == 404
        assert client.put(first_url, json=update).status_code == 404
        assert client.delete(first_url).status_code == 404


@pytest.mark.parametrize('override', [
    {'name': ' \n '}, {'name': 42}, {'name': '字' * 121}, {'cases': []}, {'cases': CASES[:1] * 101},
    {'cases': [{'input': '\t ', 'reference_output': '答'}]},
    {'cases': [{'input': '问', 'reference_output': '\n  '}]},
    {'cases': [{'input': '字' * 8001, 'reference_output': '答'}]},
    {'cases': [{'input': '问', 'reference_output': '答', 'extra': True}]},
    {'id': 'client-supplied'},
])
def test_invalid_payload_does_not_create_or_overwrite_dataset(app, override):
    valid = {'name': '测评集', 'cases': CASES}
    with TestClient(app) as client:
        created = client.post(ROOT, json=valid).raise_for_status().json()
        path = f'{ROOT}/{created["id"]}'
        assert client.post(ROOT, json={**valid, **override}).status_code == 422
        assert client.put(path, json={**valid, **override}).status_code == 422
        assert client.get(path).raise_for_status().json() == created
        assert client.get(ROOT).raise_for_status().json() == [{'id': created['id'], 'name': created['name']}]
