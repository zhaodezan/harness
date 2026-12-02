import asyncio

import pytest
from pydantic import ValidationError

from backend.app.knowledge_maps.drafts import (
    Assignment,
    Boundary,
    HierarchySection,
    Organization,
    assemble_draft,
    boundary_batches,
    validate_batch_boundaries,
    validate_boundaries,
    validate_organization,
)
from backend.app.knowledge_maps.source import MapSource, Unit, extract_source


def test_only_source_text_can_be_published():
    source = extract_source('a.txt', '原文 A\n原文 B\n'.encode())
    result = validate_boundaries(source, [Boundary(first=0, last=0, label='摘要'),
                                          Boundary(first=1, last=1, label='另一个标题')])
    assert source.text[result[0].start:result[0].end] == '原文 A\n'
    assert result[0].label == '摘要'
    with pytest.raises(ValueError, match='invalid_boundaries'):
        validate_boundaries(source, [Boundary(first=1, last=1, label='遗漏第一行')])


def test_block_spanning_pages_preserves_every_source_page():
    source = MapSource('first\n\nthird', (), (Unit(0, 5, None, {'page': 1}), Unit(7, 12, None, {'page': 3})), 1)
    block, = validate_boundaries(source, [Boundary(first=0, last=1, label='跨页')])
    assert block.locators == [{'page': 1}, {'page': 3}]
    assert source.text[block.start:block.end] == 'first\n\nthird'


@pytest.mark.parametrize('ranges', [[(0, 0), (0, 1)], [(0, 1), (2, 3)], [(0, 0)], [(0, 2)]])
def test_boundaries_reject_duplicate_missing_and_out_of_range_units(ranges):
    source = extract_source('a.txt', b'a\nb')
    with pytest.raises(ValueError, match='invalid_boundaries'):
        validate_boundaries(source, [Boundary(first=i, last=j, label='x') for i, j in ranges])


def test_batch_boundaries_cannot_cross_chapter_or_refer_outside_sent_ids():
    source = extract_source('a.md', b'# one\nintro\n## child\ntext')
    assert boundary_batches(source) == [(0, 1), (2, 3)]
    with pytest.raises(ValueError, match='cross_chapter'):
        validate_boundaries(source, [Boundary(first=0, last=3, label='mixed')])
    with pytest.raises(ValueError, match='invalid_boundaries'):
        validate_batch_boundaries(source, (2, 3), [Boundary(first=0, last=1, label='outside')])


def test_boundary_batches_cap_source_span_including_gaps():
    source = extract_source('a.txt', ('a\n' + '\n' * 6500 + 'b' * 7001).encode())
    batches = boundary_batches(source)
    assert [i for batch in batches for i in batch] == list(range(len(source.units)))
    assert all(source.units[batch[-1]].end - source.units[batch[0]].start <= 6000 for batch in batches)
    with pytest.raises(ValueError, match='invalid_boundaries'):
        validate_batch_boundaries(source, batches[0], [Boundary(first=0, last=1, label='too much')])


@pytest.mark.parametrize('data', [dict(first=False, last=0, label='x'), dict(first='0', last=0, label='x'),
                                 dict(first=0, last=0, label=' '), dict(first=0, last=0, label='x', body='fake')])
def test_boundary_dto_is_strict_and_excludes_text(data):
    with pytest.raises(ValidationError):
        Boundary.model_validate(data)


def _organization(section_pairs, assignments):
    return Organization(sections=[HierarchySection(key=key, parent_key=parent, label=key) for key, parent in section_pairs],
                        assignments=[Assignment(block_number=i, section_key=key) for i, key in assignments])


@pytest.mark.parametrize(('sections', 'assignments'), [
    ([('a', 'b'), ('b', 'a')], [(7, 'a')]),
    ([('a', 'missing')], [(7, 'a')]),
    ([('a', None), ('a', None)], [(7, 'a')]),
    ([('a', None)], [(7, 'unknown')]),
    ([('a', None)], [(7, 'a'), (7, 'a')]),
    ([('a', None), ('empty', 'a')], [(7, 'a')]),
    ([('a', None)], [(8, 'a')]),
    ([('a', None)], []),
    ([], [(7, 'a')]),
])
def test_organization_rejects_invalid_relationships(sections, assignments):
    with pytest.raises(ValueError, match='invalid_organization'):
        validate_organization([7], _organization(sections, assignments))


def test_organization_rejects_hierarchy_deeper_than_parser_limit():
    hierarchy = [(str(i), str(i - 1) if i else None) for i in range(33)]
    with pytest.raises(ValueError, match='invalid_organization'):
        validate_organization([0], _organization(hierarchy[::-1], [(0, '32')]))


def _all_units(source):
    return validate_boundaries(source, [Boundary(first=i, last=i, label=f'title-{i}')
                                        for i in range(len(source.units))])


def test_organization_can_leave_a_block_directly_under_its_chapter():
    source = extract_source('a.md', b'# chapter\nintro\nbody')

    async def organize(items):
        return _organization([('detail', None)], [(0, None), (1, None), (2, 'detail')])

    tree = asyncio.run(assemble_draft(source, _all_units(source), organize))
    chapter, detail = tree.sections
    assert [block.section_key for block in tree.blocks] == [chapter.key, chapter.key, detail.key]


def test_organization_can_leave_all_blocks_at_root():
    source = extract_source('a.txt', b'first\nsecond')

    async def organize(items):
        return _organization([], [(0, None), (1, None)])

    tree = asyncio.run(assemble_draft(source, _all_units(source), organize))
    assert not tree.sections
    assert all(block.section_key is None for block in tree.blocks)


def test_no_outline_builds_nested_semantics_in_earliest_block_order():
    source = extract_source('incident.txt', b'first\nsecond\nthird\nfourth')

    async def organize(items):
        assert [item['id'] for item in items] == [0, 1, 2, 3]
        return _organization([('later', None), ('inner', 'earlier'), ('earlier', None)],
                             [(0, 'inner'), (1, 'later'), (2, 'inner'), (3, 'later')])

    tree = asyncio.run(assemble_draft(source, _all_units(source), organize))
    early, inner, later = tree.sections
    assert [section.label for section in tree.sections] == ['earlier', 'inner', 'later']
    assert inner.parent_key == early.key
    assert [block.section_key for block in tree.blocks] == [inner.key, later.key, inner.key, later.key]
    assert list(tree.model_dump(mode='json')) == ['sections', 'blocks', 'missing_pages']
    assert 'body' not in tree.model_dump(mode='json')['blocks'][0]


def test_organization_is_chapter_scoped_and_preserves_original_hierarchy():
    source = extract_source('book.md', b'# parent\nintro\n## child\nparagraph')
    sent = []

    async def organize(items):
        ids = [item['id'] for item in items]
        sent.append(ids)
        return _organization([('same key', None)], [(i, 'same key') for i in ids])

    tree = asyncio.run(assemble_draft(source, _all_units(source), organize))
    assert sent == [[0, 1], [2, 3]]
    parent, inner1, child, inner2 = tree.sections
    assert [node.kind for node in tree.sections] == ['section', 'semantic', 'section', 'semantic']
    assert len({node.key for node in tree.sections}) == 4
    assert child.parent_key == inner1.parent_key == parent.key and inner2.parent_key == child.key

    async def cross_chapter(items):
        return _organization([('fake', None)], [(0, 'fake'), (2, 'fake')])

    with pytest.raises(ValueError, match='invalid_organization'):
        asyncio.run(assemble_draft(source, _all_units(source), cross_chapter))


def test_long_organization_reduces_even_if_provider_only_makes_singletons():
    source = extract_source('long.txt', b'line\n' * 81)
    sent = []

    async def organize(items):
        ids = [item['id'] for item in items]
        sent.append(ids)
        return _organization([(f's{i}', None) for i in ids], [(i, f's{i}') for i in ids])

    tree = asyncio.run(assemble_draft(source, _all_units(source), organize))
    assert [len(items) for items in sent] == [40, 40, 3]
    assert len(set(sent[0] + sent[1]).intersection(sent[2])) == 0
    assert [block.unit_first for block in tree.blocks] == list(range(81))
    expected_parents = {section.key for section in tree.sections}
    assert all(block.section_key in expected_parents for block in tree.blocks)
    assert sum(section.parent_key is None for section in tree.sections) == 3


def test_single_block_does_not_need_semantic_wrapper():
    source = extract_source('only.txt', b'only')

    async def organize(items):
        pytest.fail('single-block document needs no organizing call')

    tree = asyncio.run(assemble_draft(source, _all_units(source), organize))
    assert tree.sections == [] and tree.blocks[0].section_key is None
