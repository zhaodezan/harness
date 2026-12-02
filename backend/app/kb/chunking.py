import re
from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence

from backend.app.kb.types import ChunkDraft, ChunkSettings, ExtractedDocument

Offsets = Callable[[str], Sequence[tuple[int, int]]]
_TERMS = re.compile(r"[㐀-鿿]+|[A-Za-z0-9_]+(?:[.-][A-Za-z0-9_]+)*")
_PARAGRAPH_END = re.compile(r"\n\s*\n")
_SENTENCE_END = re.compile(r"[。！？；.!?;]+(?:\s+|(?<=[。！？；]))")


def lexical_terms(text: str) -> list[str]:
    result = []
    for match in _TERMS.finditer(text.lower()):
        word = match[0]
        if '㐀' <= word[0] <= '鿿' and len(word) > 1:
            result.extend(word[i:i + 2] for i in range(len(word) - 1))
        else:
            result.append(word)
    return result


def token_windows(offsets, *, size: int, overlap: int):
    for start in range(0, len(offsets), size - overlap):
        stop = min(len(offsets), start + size)
        yield offsets[start][0], offsets[stop - 1][1]
        if stop == len(offsets):
            return


def split_symbols(text: str, separators: tuple[str, ...]):
    pattern = re.compile('|'.join(re.escape(s) for s in sorted(separators, key=len, reverse=True)))
    start = 0
    for match in pattern.finditer(text):
        if text[start:match.start()].strip():
            yield start, match.end()
        start = match.end()
    if text[start:].strip():
        yield start, len(text)


def _bounded(text, start, end, settings, tokenizer):
    offsets = tokenizer(text[start:end])
    if not offsets:
        return
    if len(offsets) <= settings.chunk_tokens:
        yield start, end
    else:
        for a, b in token_windows(offsets, size=settings.chunk_tokens, overlap=settings.overlap_tokens):
            yield start + a, start + b


def _structural(text, ranges, settings, tokenizer, levels):
    pending = None
    for start, stop in ranges:
        if not text[start:stop].strip():
            continue
        if pending and (stop - pending[0] > settings.chunk_tokens * 32 or
                        len(tokenizer(text[pending[0]:stop])) > settings.chunk_tokens):
            yield pending
            pending = None
        if len(tokenizer(text[start:stop])) <= settings.chunk_tokens:
            pending = (pending[0] if pending else start, stop)
            continue
        if not levels:
            yield from _bounded(text, start, stop, settings, tokenizer)
            continue
        pattern, *remaining = levels
        boundaries = [start] + [start + m.end() for m in pattern.finditer(text[start:stop])] + [stop]
        yield from _structural(text, zip(boundaries, boundaries[1:]), settings, tokenizer, remaining)
    if pending:
        yield pending


def _auto_ranges(document, settings, tokenizer):
    from itertools import groupby

    groups = groupby(document.spans, key=lambda span: span.section)
    if not document.spans:
        yield from _structural(document.text, [(0, len(document.text))], settings, tokenizer,
                               [_PARAGRAPH_END, _SENTENCE_END])
    for _, group in groups:
        yield from _structural(document.text, ((s.start, s.end) for s in group), settings, tokenizer,
                               [_PARAGRAPH_END, _SENTENCE_END])


def _locator(spans):
    if not spans:
        return {}
    first, last = spans[0].locator, spans[-1].locator
    result = dict(first)
    for key, end_key in (('page', 'page_end'), ('line', 'line_end'), ('paragraph', 'paragraph_end'), ('row', 'row_end'), ('table', 'table_end')):
        end = last.get(end_key, last.get(key))
        if key in first and end is not None and first[key] != end:
            result[end_key] = end
    if 'json_path' in first and 'json_path' in last and first['json_path'] != last['json_path']:
        result['json_path_end'] = last['json_path']
    return result


def iter_chunks(document: ExtractedDocument, settings: ChunkSettings, tokenizer: Offsets) -> Iterator[ChunkDraft]:
    text = document.text
    if settings.strategy == 'symbols':
        ranges = (window for a, b in split_symbols(text, settings.separators)
                  for window in _bounded(text, a, b, settings, tokenizer))
    elif settings.strategy == 'auto':
        ranges = _auto_ranges(document, settings, tokenizer)
    else:
        ranges = _bounded(text, 0, len(text), settings, tokenizer)
    ends = [span.end for span in document.spans]
    ordinal = 0
    for start, end in ranges:
        if not text[start:end].strip():
            continue
        aligned = []
        for index in range(bisect_right(ends, start), len(ends)):
            span = document.spans[index]
            if span.start >= end:
                break
            aligned.append(span)
        yield ChunkDraft(ordinal, start, end, text[start:end], _locator(aligned))
        ordinal += 1


def overlap_prefix_length(start: int, end: int, previous_end: int) -> int:
    return max(0, min(previous_end, end) - start)


def make_chunks(document: ExtractedDocument, settings: ChunkSettings, tokenizer: Offsets) -> list[ChunkDraft]:
    return list(iter_chunks(document, settings, tokenizer))
