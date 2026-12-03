import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from tests.test_evaluations import MemorySecrets


ROOT = '/api/evaluations/dimensions'
DIMENSION = {
    'name': '完整性',
    'scenario_type': '智能客服-工单',
    'description': '衡量答复是否覆盖所有问题。',
    'prompt': '5 分：覆盖全部问题\n3 分：遗漏次要内容\n1 分：遗漏关键问题',
}


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / 'app.db', data_dir=tmp_path / 'data', secret_store=MemorySecrets())


def test_migration_seeds_exact_example_once_even_after_deletion(app):
    with TestClient(app) as client:
        [sample] = client.get(ROOT).raise_for_status().json()
        assert sample['name'] == '准确性'
        assert sample['scenario_type'] == '智能客服-产品问答'
        assert sample['description'] == '衡量智能客服回答与官方知识库、标准话术的匹配程度，包括信息的正确性、专业术语 / 流程 / 参数的精准度，以及模糊信息的规范标注情况。'
        assert sample['prompt'].splitlines() == [
            '5 分：与官方知识库 / 标准话术完全一致；术语、流程、参数 / 预警无错；模糊信息标注前提 / 版本并给出依据',
            '3 分：核心结论正确，但次要细节（非关键参数、流程微差）轻微出入，不影响用户理解',
            '1 分：关键结论与知识库不符 / 错误；混淆产品 / 术语 / 流程；关键信息凭猜测且未标注',
        ]
    with TestClient(app) as client:
        assert client.get(ROOT).json() == [sample]
        assert client.delete(f'{ROOT}/{sample["id"]}').status_code == 204
    with TestClient(app) as client:
        assert client.get(ROOT).raise_for_status().json() == []


def test_dimension_create_edit_persist_delete_and_stable_order(app):
    with TestClient(app) as client:
        sample = client.get(ROOT).raise_for_status().json()[0]
        response = client.post(ROOT, json={**DIMENSION, 'name': '  完整性 '})
        assert response.status_code == 201, response.text
        dimension = response.json()
        assert dimension == {'id': dimension['id'], **DIMENSION}
        update = {**DIMENSION, 'scenario_type': '智能客服-售后', 'prompt': '\n5 分：信息齐全\n  保留缩进\n'}
        item_url = f'{ROOT}/{dimension["id"]}'
        assert client.put(item_url, json=update).raise_for_status().json() == {'id': dimension['id'], **update}
        assert client.get(ROOT).json() == [sample, {'id': dimension['id'], **update}]
    with TestClient(app) as client:
        assert client.get(ROOT).json()[1]['prompt'] == update['prompt']
        assert client.delete(item_url).status_code == 204
        assert client.put(item_url, json=DIMENSION).status_code == 404
        assert client.delete(item_url).status_code == 404


@pytest.mark.parametrize('invalid', [
    {'name': '   '}, {'scenario_type': ''}, {'description': '\n\t'}, {'prompt': '\n  '},
    {'prompt': 'x' * 8001}, {'name': 17}, {'id': 'supplied-by-client'},
])
def test_invalid_dimensions_are_rejected_without_saving(app, invalid):
    with TestClient(app) as client:
        assert client.post(ROOT, json={**DIMENSION, **invalid}).status_code == 422
        assert len(client.get(ROOT).raise_for_status().json()) == 1
