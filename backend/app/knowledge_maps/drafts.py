"""Validate model-produced references and assemble a draft without storing model text as source."""

from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from backend.app.knowledge_maps.source import MapSource

MAX_BATCH_CHARS = 6_000
MAX_ORGANIZE_ITEMS = 40
MAX_HIERARCHY_DEPTH = 32
_Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
_Key = Annotated[str, StringConstraints(min_length=1, max_length=120)]
_Index = Annotated[int, Field(ge=0)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)


class Boundary(_Strict):
    first: _Index
    last: _Index
    label: _Label


class HierarchySection(_Strict):
    key: _Key
    parent_key: _Key | None
    label: _Label


class Assignment(_Strict):
    block_number: _Index
    section_key: _Key | None


class Organization(_Strict):
    sections: Annotated[list[HierarchySection], Field(max_length=MAX_ORGANIZE_ITEMS * MAX_HIERARCHY_DEPTH)]
    assignments: Annotated[list[Assignment], Field(max_length=MAX_ORGANIZE_ITEMS)]


class DraftSection(_Strict):
    key: str
    parent_key: str | None
    kind: Literal['section', 'semantic']
    label: str
    ordinal: _Index


class DraftBlock(_Strict):
    unit_first: _Index
    unit_last: _Index
    start: _Index
    end: _Index
    label: _Label
    locators: list[dict]
    chapter_key: str | None
    section_key: str | None = None


class DraftTree(_Strict):
    sections: list[DraftSection]
    blocks: list[DraftBlock]
    missing_pages: _Index


def boundary_batches(source: MapSource) -> list[tuple[int, ...]]:
    batches = []
    first = 0
    for i, unit in enumerate(source.units):
        head = source.units[first]
        if head.chapter_key != unit.chapter_key or unit.end - head.start > MAX_BATCH_CHARS:
            batches.append(tuple(range(first, i)))
            first = i
    if first < len(source.units):
        batches.append(tuple(range(first, len(source.units))))
    return batches


def _validated_blocks(source: MapSource, boundaries: Iterable[Boundary], first: int, stop: int) -> list[DraftBlock]:
    blocks = []
    cursor = first
    for item in boundaries:
        if item.first != cursor or item.last < cursor or item.last >= stop:
            raise ValueError('invalid_boundaries')
        units = source.units[cursor:item.last + 1]
        head = units[0]
        if any(unit.chapter_key != head.chapter_key for unit in units):
            raise ValueError('cross_chapter')
        blocks.append(DraftBlock(unit_first=cursor, unit_last=item.last, start=head.start,
                                 end=units[-1].end, label=item.label, locators=[unit.locator for unit in units],
                                 chapter_key=head.chapter_key))
        cursor = item.last + 1
    if not blocks or cursor != stop:
        raise ValueError('invalid_boundaries')
    return blocks


def validate_boundaries(source: MapSource, boundaries: Iterable[Boundary]) -> list[DraftBlock]:
    """Verify aggregate coverage after each response has passed batch validation."""
    return _validated_blocks(source, boundaries, 0, len(source.units))


def validate_batch_boundaries(source: MapSource, unit_ids: Sequence[int],
                              boundaries: Iterable[Boundary]) -> list[DraftBlock]:
    if not unit_ids:
        raise ValueError('invalid_boundaries')
    first, last = unit_ids[0], unit_ids[-1]
    if first < 0 or last >= len(source.units) or tuple(unit_ids) != tuple(range(first, last + 1)):
        raise ValueError('invalid_boundaries')
    return _validated_blocks(source, boundaries, first, last + 1)


def validate_organization(item_ids: Iterable[int], output: Organization) -> Organization:
    sent = set(item_ids)
    sections = {section.key: section for section in output.sections}
    if not sent or len(sent) > MAX_ORGANIZE_ITEMS or len(sections) != len(output.sections):
        raise ValueError('invalid_organization')
    assigned = set()
    occupied = set()
    for assignment in output.assignments:
        item = assignment.block_number
        if item not in sent or item in assigned:
            raise ValueError('invalid_organization')
        assigned.add(item)
        key = assignment.section_key
        chain = set()
        while key is not None:
            if key not in sections or key in chain or len(chain) >= MAX_HIERARCHY_DEPTH:
                raise ValueError('invalid_organization')
            chain.add(key)
            key = sections[key].parent_key
        occupied.update(chain)
    if assigned != sent or occupied != sections.keys():
        raise ValueError('invalid_organization')
    return output


class _Assembler:
    def __init__(self, source: MapSource, blocks: Sequence[DraftBlock],
                 organize: Callable[[list[dict]], Awaitable[Organization]]):
        self.organize = organize
        self.sections = {
            chapter.key: DraftSection(key=chapter.key, parent_key=chapter.parent_key, kind='section',
                                      label=chapter.label, ordinal=chapter.start)
            for chapter in source.sections
        }
        self.block_parents = {i: block.chapter_key for i, block in enumerate(blocks)}
        self.next_key = 0
        self.next_item = len(blocks)

    def new_section(self, label, parent, ordinal):
        key = f'm:{self.next_key}'
        self.next_key += 1
        self.sections[key] = DraftSection(key=key, parent_key=parent, kind='semantic', label=label, ordinal=ordinal)
        return key

    def attach(self, item, parent):
        if item['roots'] is None:
            self.block_parents[item['id']] = parent
        else:
            for root in item['roots']:
                self.sections[root] = self.sections[root].model_copy(update={'parent_key': parent})

    async def organize_batch(self, batch, chapter_key):
        output = await self.organize([{key: item[key] for key in ('id', 'label', 'summary')} for item in batch])
        by_id = {item['id']: item for item in batch}
        validate_organization(by_id, output)
        parents = {section.key: section.parent_key for section in output.sections}
        order = {}
        for assignment in output.assignments:
            ordinal = by_id[assignment.block_number]['ordinal']
            key = assignment.section_key
            while key is not None:
                order[key] = min(order.get(key, ordinal), ordinal)
                key = parents[key]
        keys = {section.key: self.new_section(section.label, chapter_key, order[section.key])
                for section in output.sections}
        roots = []
        for section in output.sections:
            key = keys[section.key]
            if section.parent_key is None:
                roots.append(self.sections[key])
            else:
                self.sections[key] = self.sections[key].model_copy(update={'parent_key': keys[section.parent_key]})
        for assignment in output.assignments:
            self.attach(by_id[assignment.block_number], keys.get(assignment.section_key, chapter_key))
        roots.sort(key=lambda node: (node.ordinal, node.key))
        return roots

    async def organize_group(self, items, chapter_key):
        # A batch becomes one bounded summary even if the provider returns 40
        # singleton groups. Keep each subtree server-side for the next round.
        while len(items) > MAX_ORGANIZE_ITEMS:
            reduced = []
            for start in range(0, len(items), MAX_ORGANIZE_ITEMS):
                batch = items[start:start + MAX_ORGANIZE_ITEMS]
                if len(batch) == 1:
                    reduced.extend(batch)
                    continue
                roots = await self.organize_batch(batch, chapter_key)
                reduced.append({'id': self.next_item, 'label': roots[0].label,
                                'summary': ' / '.join(root.label for root in roots)[:600],
                                'roots': [root.key for root in roots], 'ordinal': roots[0].ordinal})
                self.next_item += 1
            items = reduced
        if len(items) > 1:
            await self.organize_batch(items, chapter_key)

    def ordered_sections(self):
        children = defaultdict(list)
        for section in self.sections.values():
            children[section.parent_key].append(section)

        def ordered_siblings(parent):
            return sorted(children[parent], key=lambda node: (node.ordinal, node.kind != 'section', node.key),
                          reverse=True)

        result = []
        stack = ordered_siblings(None)
        while stack:
            section = stack.pop()
            result.append(section)
            stack.extend(ordered_siblings(section.key))
        return result


async def assemble_draft(source: MapSource, blocks: Sequence[DraftBlock],
                         organize: Callable[[list[dict]], Awaitable[Organization]]) -> DraftTree:
    """Build a ready-to-serialize tree using the caller's asynchronous organizing callback."""
    # Regenerate intervals and locators from the source, not from the caller's copy.
    blocks = validate_boundaries(source, (Boundary(first=block.unit_first, last=block.unit_last, label=block.label)
                                          for block in blocks))
    assembly = _Assembler(source, blocks, organize)
    groups = defaultdict(list)
    for i, block in enumerate(blocks):
        groups[block.chapter_key].append({'id': i, 'label': block.label,
                                         'summary': source.text[block.start:min(block.end, block.start + 600)],
                                         'roots': None, 'ordinal': block.start})
    for chapter_key, items in groups.items():
        if chapter_key is not None and chapter_key not in assembly.sections:
            raise ValueError('invalid_organization')
        await assembly.organize_group(items, chapter_key)
    return DraftTree(sections=assembly.ordered_sections(),
                     blocks=[block.model_copy(update={'section_key': assembly.block_parents[i]})
                             for i, block in enumerate(blocks)], missing_pages=source.unsearchable_pages)
