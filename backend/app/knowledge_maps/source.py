"""Freeze shared document extraction and recover map-specific chapter boundaries."""

import hashlib
import io
import re
from dataclasses import asdict, dataclass

from docx import Document
from docx.oxml.ns import qn
from pypdf import PdfReader

from backend.app.knowledge_documents import (
    MAX_UPLOAD_BYTES,
    DocumentParseError,
    extract_document,
    safe_storage_extension,
)

ALLOWED_EXTENSIONS = frozenset({'.md', '.markdown', '.txt', '.docx', '.pdf'})
MAX_UNIT_CHARS = 1_000
_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})([^\r\n]*)')
_ATX = re.compile(r'^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)')
_SENTENCE_END = re.compile(r'[。！？.!?；;](?:[ \t]*|$)|\r\n|[\r\n]')


class SourceError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class OriginalMetadata:
    filename: str
    extension: str
    sha256: str


@dataclass(frozen=True)
class Chapter:
    key: str
    parent_key: str | None
    label: str
    start: int
    end: int


@dataclass(frozen=True)
class Unit:
    start: int
    end: int
    chapter_key: str | None
    locator: dict


@dataclass(frozen=True)
class MapSource:
    text: str
    sections: tuple[Chapter, ...]
    units: tuple[Unit, ...]
    unsearchable_pages: int = 0


def _safe_filename(filename: str) -> tuple[str, str]:
    basename = filename.replace('\\', '/').rsplit('/', 1)[-1]
    basename = re.sub(r'[\x00-\x1f\x7f]', '', basename).strip()
    try:
        extension = safe_storage_extension(basename)
    except DocumentParseError:
        raise SourceError('unsupported_format') from None
    if extension not in ALLOWED_EXTENSIONS:
        raise SourceError('unsupported_format')
    return basename, extension


def _check_bytes(data: bytes) -> None:
    if not isinstance(data, bytes):
        raise SourceError('parse_failed')
    if len(data) > MAX_UPLOAD_BYTES:
        raise SourceError('file_too_large')


def normalize_upload(filename: str, data: bytes) -> OriginalMetadata:
    basename, extension = _safe_filename(filename)
    _check_bytes(data)
    return OriginalMetadata(basename, extension, hashlib.sha256(data).hexdigest())


def source_metadata(source: MapSource) -> dict:
    return {
        'sections': [asdict(section) for section in source.sections],
        'units': [asdict(unit) for unit in source.units],
        'unsearchable_pages': source.unsearchable_pages,
    }


def _markdown_headings(text):
    fence = None
    paragraph = []
    start = 0
    for line in text.splitlines(keepends=True):
        value = line.rstrip('\r\n')
        marker = _FENCE.match(value)
        if fence is not None:
            if (marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                    and not marker[2].strip(' \t')):
                fence = None
        elif marker and (marker[1][0] == '~' or '`' not in marker[2]):
            fence = marker[1]
            paragraph.clear()
        elif title := _ATX.fullmatch(value):
            paragraph.clear()
            label = (title[2] or '').strip(' \t')
            label = re.sub(r'(?:^|[ \t]+)#+$', '', label).rstrip(' \t')
            if label:
                yield start, len(title[1]), label
        elif underline := re.fullmatch(r' {0,3}(=+|-+)[ \t]*', value):
            if paragraph:
                label = ' '.join(entry[1] for entry in paragraph)
                yield paragraph[0][0], 1 if underline[1][0] == '=' else 2, label
            paragraph.clear()
        elif (not value.strip() or value.startswith(('    ', '\t'))
              or re.match(r' {0,3}(?:>|<|[-+*][ \t]|\d{1,9}[.)][ \t]|(?:[*_-][ \t]*){3,}$)', value)):
            paragraph.clear()
        else:
            paragraph.append((start, value.strip()))
        start += len(line)


def _explicit_outline(properties):
    if properties is not None:
        outline = properties.find(qn('w:outlineLvl'))
        if outline is not None:
            raw = outline.get(qn('w:val'), '')
            # Level 9 explicitly opts out of the outline (body text).
            return int(raw) if raw in '0 1 2 3 4 5 6 7 8 9'.split() else 9
    return None


def _paragraph_outline(paragraph):
    direct = _explicit_outline(paragraph._p.pPr)
    if direct is not None:
        return direct
    style = paragraph.style
    seen = set()
    while style is not None and style.style_id not in seen:
        seen.add(style.style_id)
        level = _explicit_outline(style._element.pPr)
        if level is not None:
            return level
        if style.builtin and (heading := re.fullmatch(r'Heading\s*([1-9])', style.style_id or '')):
            return int(heading[1]) - 1
        style = style.base_style
    return 9


def _docx_headings(data, spans):
    # The shared extractor has already validated the archive. Paragraph numbers
    # here count the same top-level paragraphs, including blank paragraphs.
    offsets = {span.locator['paragraph']: span.start for span in spans if 'paragraph' in span.locator}
    for index, paragraph in enumerate(Document(io.BytesIO(data)).paragraphs, 1):
        if index in offsets and (depth := _paragraph_outline(paragraph)) < 9:
            yield offsets[index], depth + 1, paragraph.text.strip()


def _pdf_headings(data, spans):
    offsets = {span.locator['page']: span.start for span in spans}
    try:
        reader = PdfReader(io.BytesIO(data), strict=True)
        bookmarks = []
        last_page = -1
        # pypdf represents children in a list following the parent bookmark.
        entries = [(iter(reader.outline), 1)]
        while entries:
            iterator, depth = entries[-1]
            item = next(iterator, None)
            if item is None:
                entries.pop()
                continue
            if isinstance(item, list):
                entries.append((iter(item), depth + 1))
                continue
            index = reader.get_destination_page_number(item)
            if index is None or index <= last_page or index + 1 not in offsets or not item.title.strip():
                return []
            if item.typ != '/Fit':
                page = reader.pages[index]
                if (item.typ not in ('/XYZ', '/FitH') or item.top is None or page.rotation
                        or not isinstance(item.top, (int, float)) or float(item.top) != float(page.cropbox.top)):
                    return []
            bookmarks.append((offsets[index + 1], depth, item.title.strip()))
            last_page = index
        return bookmarks
    except Exception:
        # Malformed or unsupported optional outline metadata must not discard
        # otherwise valid extracted text.
        return []


def _chapters(headings, text_end: int) -> tuple[Chapter, ...]:
    starts = []
    ends = {}
    stack = []
    for start, depth, label in headings:
        while stack and stack[-1][0] >= depth:
            _, previous = stack.pop()
            ends[previous] = start
        parent = stack[-1][1] if stack else None
        starts.append((start, parent, label))
        stack.append((depth, start))
    return tuple(Chapter(f'c:{start}', f'c:{parent}' if parent is not None else None, label, start,
                         ends.get(start, text_end)) for start, parent, label in starts)


def _split_unit(text, start, end, key, locator):
    while end - start > MAX_UNIT_CHARS:
        limit = start + MAX_UNIT_CHARS
        stop = limit
        for match in _SENTENCE_END.finditer(text, start, limit):
            stop = match.end()
        # Do not split the CR and LF of one original line ending.
        if text[stop - 1:stop + 1] == '\r\n':
            stop -= 1
        if text[start:stop].strip():
            yield Unit(start, stop, key, locator)
        start = stop
    if start < end and text[start:end].strip():
        yield Unit(start, end, key, locator)


def _units(text, spans, chapters):
    units = []
    stack = []
    next_chapter = iter(chapters)
    chapter = next(next_chapter, None)
    cursor = 0
    for span in spans:
        while chapter is not None and chapter.start <= span.start:
            while stack and stack[-1].end <= chapter.start:
                stack.pop()
            stack.append(chapter)
            chapter = next(next_chapter, None)
        key = stack[-1].key if stack else None
        # Existing extractors omit only whitespace between spans; if a future
        # extractor leaves a substantive gap, retain it with the nearest locator.
        if text[cursor:span.start].strip():
            previous = units[-1] if units else None
            units.extend(_split_unit(text, cursor, span.start, previous.chapter_key if previous else key,
                                     previous.locator if previous else dict(span.locator)))
        locator = {k: v for k, v in span.locator.items() if k != 'heading'}
        units.extend(_split_unit(text, span.start, span.end, key, locator))
        cursor = span.end
    if text[cursor:].strip() and units:
        units.extend(_split_unit(text, cursor, len(text), units[-1].chapter_key, units[-1].locator))
    return tuple(units)


def extract_source(filename: str, data: bytes) -> MapSource:
    basename, extension = _safe_filename(filename)
    _check_bytes(data)
    try:
        document = extract_document(basename, data)
        if not document.text.strip():
            raise SourceError('empty_source')
        if extension in {'.md', '.markdown'}:
            headings = list(_markdown_headings(document.text))
        elif extension == '.docx':
            headings = list(_docx_headings(data, document.spans))
        elif extension == '.pdf':
            headings = _pdf_headings(data, document.spans)
        else:
            headings = []
    except DocumentParseError:
        raise SourceError('parse_failed') from None
    sections = _chapters(headings, len(document.text))
    return MapSource(document.text, sections, _units(document.text, document.spans, sections), document.unsearchable_pages)
