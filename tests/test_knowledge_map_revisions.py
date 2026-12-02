import pytest

from backend.app.db import database_connection
from test_knowledge_map_links import client, demo  # noqa: F401 - shared isolated fixtures


def publish(demo, document, old, new, *, fail=False):
    from backend.app.knowledge_maps.links import reconcile_links

    with database_connection(demo.db_path) as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('UPDATE km_documents SET published_version_id=? WHERE id=?', (new, document))
        reconcile_links(db, demo.map_id, document, old, new)
        if fail:
            raise RuntimeError('publication rollback')


def test_anchor_requires_unique_exact_match():
    from backend.app.knowledge_maps.links import unique_exact_match

    assert unique_exact_match('标题\n解释\n尾句', '解释', '标题\n', '\n尾句') == (3, 5)
    assert unique_exact_match('标题\n解释\n尾句\n标题\n解释\n尾句', '解释', '标题\n', '\n尾句') is None
    assert unique_exact_match('标题\n改写\n尾句', '解释', '标题\n', '\n尾句') is None
    assert unique_exact_match('aaa', 'aa', '', '') is None


CONTEXT = '上下文' * 12
BODY = '🧭仲裁条件'


def setup_link(client, demo, scenario):
    # Identical block text has different exact context at the two endpoints.
    old_document, old_version, (_, block, _, peer, _) = demo.add_document([
        CONTEXT, BODY, '中' * len(CONTEXT), BODY, '后' * len(CONTEXT),
    ])
    selection = {'source_block_id': block, 'source_start': 1, 'source_end': 5,
                 'target_block_id': peer, 'target_start': 1, 'target_end': 5}
    if scenario == 'source':
        selection['target_block_id'] = demo.target
    if scenario == 'target':
        selection.update(source_block_id=demo.source, source_start=6, source_end=10)
    response = client.post(demo.root + '/links', json=selection)
    assert response.status_code == 201
    return old_document, old_version, response.json()


@pytest.mark.parametrize('scenario', ['source', 'target', 'both'])
def test_rebinds_exact_moved_blocks_at_either_end(client, demo, scenario):
    doc, old, link = setup_link(client, demo, scenario)
    new, (_, _, new_source, _, new_target, _) = demo.add_version(doc, [
        '新序', CONTEXT, BODY, '中' * len(CONTEXT), BODY, '后' * len(CONTEXT),
    ], publish=False)
    publish(demo, doc, old, new)
    result, = client.get(demo.root + '/links').json()
    assert result['id'] == link['id']
    assert result['status'] == 'active'
    for side, new_block, changes in [('source', new_source, scenario != 'target'), ('target', new_target, scenario != 'source')]:
        assert result[f'{side}_block_id'] == (new_block if changes else link[f'{side}_block_id'])
        assert result['anchor_json'][side]['version_id'] == (new if changes else link['anchor_json'][side]['version_id'])
        assert result[f'{side}_start'] == link[f'{side}_start']
        assert result[f'{side}_end'] == link[f'{side}_end']


@pytest.mark.parametrize('replacement', ['duplicate', 'changed', 'not_separate_block', 'context_changed', 'stale_counterpart'])
def test_ambiguous_or_changed_endpoint_preserves_old_anchor_and_requires_repair(client, demo, replacement):
    doc, old, link = setup_link(client, demo, 'source')
    contents = [CONTEXT, BODY, '中' * len(CONTEXT)]
    if replacement == 'duplicate':
        contents = contents * 2
    elif replacement == 'changed':
        contents[1] = '🧭改写条件'
    elif replacement == 'not_separate_block':
        contents = ['\n'.join(contents)]
    elif replacement == 'context_changed':
        contents[2] = '新' * len(CONTEXT)
    else:
        demo.add_version(demo.target_doc, ['新版'], publish=True)
    new, _ = demo.add_version(doc, contents, publish=False)
    publish(demo, doc, old, new)
    assert client.get(demo.root + '/links').json() == [{**link, 'status': 'needs_repair'}]
    with database_connection(demo.db_path) as db:
        from backend.app.knowledge_maps.links import links_for_block

        assert links_for_block(db, demo.map_id, link['source_block_id']) == []
    url = demo.root + '/links/' + link['id']
    assert client.patch(url, json=demo.link(source_block_id=link['source_block_id'])).status_code == 404
    fixed = client.patch(url, json=demo.link())
    assert fixed.status_code == 200
    assert fixed.json()['id'] == link['id'] and fixed.json()['status'] == 'active'
    assert fixed.json()['anchor_json']['source']['version_id'] == demo.source_version


def test_publication_rollback_preserves_pointer_and_link(client, demo):
    doc, old, link = setup_link(client, demo, 'source')
    new, _ = demo.add_version(doc, [CONTEXT, BODY, '中' * len(CONTEXT)], publish=False)
    with pytest.raises(RuntimeError, match='publication rollback'):
        publish(demo, doc, old, new, fail=True)
    with database_connection(demo.db_path) as db:
        assert db.execute('SELECT published_version_id FROM km_documents WHERE id=?', (doc,)).fetchone()[0] == old
    assert client.get(demo.root + '/links').json() == [link]


def test_stale_targets_are_not_offered_after_revision(client, demo):
    new, _ = demo.add_version(demo.target_doc, ['未涉及此项'], publish=False)
    publish(demo, demo.target_doc, demo.target_version, new)
    result = client.post(demo.root + '/link-candidates', json=demo.selection(scope='other', query='仲裁条件'))
    assert result.json() == {'items': []}
