"""BM25 and literal phrase evidence over the same published chunk snapshot."""

import json
import math
import re
from bisect import bisect_left
from collections import Counter
from itertools import islice
from pathlib import PurePath
from string import ascii_lowercase, digits
from unicodedata import normalize

from backend.app.kb.chunking import lexical_terms

_K1, _B = 1.5, .75
_CODE = frozenset(ascii_lowercase + digits + '_')
_CJK = re.compile('[㐀-鿿]')
# Keep the literal space first so the regex engine can skip non-space runs.
_CJK_SPACE = re.compile(r' (?<=[㐀-鿿] )(?=[㐀-鿿])')
_FRAGMENT_BREAK = re.compile(r'[\s《》〈〉“”‘’"、,;。!?()\[\]:]+')
_MAX_FRAGMENTS = 8
_MAX_POSITIONS = 32


def _normalized(text):
    return ' '.join(normalize('NFKC', text).casefold().split())


def _one_copy(text):
    # Do not treat a contiguous code such as AB12AB12 as a pasted duplicate.
    if ' ' not in text and not _CJK.search(text):
        return text
    offsets = [i for i, char in enumerate(text) if char != ' ']
    compact = text.replace(' ', '')
    for size in range(4, len(compact) // 2 + 1):
        if len(compact) % size or compact != compact[:size] * (len(compact) // size):
            continue
        copy = text[:offsets[size - 1] + 1]
        if all(text[offsets[i]:offsets[i + size - 1] + 1] == copy
               for i in range(size, len(compact), size)):
            return copy
    return text


def _positions(text, phrase):
    # The same identifier boundaries as lexical_terms: dot and hyphen join
    # code pieces only between ASCII word characters, not at sentence ends.
    first_is_code, last_is_code = phrase[0] in _CODE, phrase[-1] in _CODE
    start = text.find(phrase)
    while start != -1:
        end = start + len(phrase)
        left = first_is_code and start > 0 and (text[start - 1] in _CODE or
                start > 1 and text[start - 1] in '.-' and text[start - 2] in _CODE)
        right = last_is_code and end < len(text) and (text[end] in _CODE or
                 end + 1 < len(text) and text[end] in '.-' and text[end + 1] in _CODE)
        if not left and not right:
            yield start
        start = text.find(phrase, start + 1)


def _phrase_evidence(text, phrase, fragments):
    if next(_positions(text, phrase), None) is not None:
        return True, 1., 1.
    if not fragments:
        return False, 0., 0.
    found = [(len(piece), positions) for piece in fragments
             if (positions := list(islice(_positions(text, piece), _MAX_POSITIONS)))]
    coverage = sum(size for size, _ in found) / sum(map(len, fragments))
    if len(found) < 2:
        return False, coverage, 0.
    total_length = sum(size for size, _ in found)
    first_size, starts = found[0]
    shortest_gap = math.inf
    for start in starts:
        end = start + first_size
        for size, positions in found[1:]:
            i = bisect_left(positions, end)
            if i == len(positions):
                break
            end = positions[i] + size
        else:
            shortest_gap = min(shortest_gap, end - start - total_length)
    return False, coverage, coverage / (1 + shortest_gap / 24)


def rank_lexical(rows, query, limit):
    """Combine BM25, exact phrase, coverage and order before applying top K."""
    if not rows:
        return []
    query = _one_copy(_normalized(query))
    if not query or not any(char.isalnum() for char in query):
        return []
    terms = set(lexical_terms(query))
    indexed = [{term: count for term, count in json.loads(row['terms_json']).items() if term in terms}
               for row in rows]
    df = Counter(term for matches in indexed for term in matches)
    idf = {term: math.log1p((len(rows) - count + .5) / (count + .5)) for term, count in df.items()}
    sum_idf = sum(idf.values()) or 1.
    average = sum(row['term_count'] for row in rows) / len(rows) or 1.
    compact_cjk = _CJK.search(query) is not None
    phrase = _CJK_SPACE.sub('', query) if compact_cjk else query
    # Keep the longest fragments within a fixed budget, in original query order.
    pieces = list(dict.fromkeys(piece for piece in _FRAGMENT_BREAK.split(query) if len(piece) >= 2))
    selected = sorted(sorted(range(len(pieces)), key=lambda i: -len(pieces[i]))[:_MAX_FRAGMENTS])
    fragments = [pieces[i] for i in selected if pieces[i] != phrase]
    candidates = {}
    title_matches = {}
    title_representatives = {}
    for row, matches in zip(rows, indexed):
        denominator = _K1 * (1 - _B + _B * row['term_count'] / average)
        bm25 = sum(idf[term] * count / (count + denominator) for term, count in matches.items()) / sum_idf
        term_coverage = sum(idf[term] for term in matches) / sum_idf
        text = _normalized(row['body'])
        if compact_cjk and ' ' in text:
            text = _CJK_SPACE.sub('', text)
        exact, phrase_coverage, proximity = _phrase_evidence(text, phrase, fragments)
        score = .35 * bm25 + .22 * term_coverage + .23 * phrase_coverage + .32 * proximity
        chunk_id, doc_id = row['id'], row['document_id']
        rank = (2 if exact else 0, score)
        if exact or score:
            candidates[chunk_id] = rank
        if doc_id not in title_matches:
            title = _CJK_SPACE.sub('', _normalized(PurePath(row['filename']).stem))
            title_matches[doc_id] = next(_positions(title, phrase), None) is not None
        if title_matches[doc_id]:
            previous = title_representatives.get(doc_id)
            if previous is None or rank > previous[0]:
                title_representatives[doc_id] = (rank, chunk_id)
    for (exact_rank, score), chunk_id in title_representatives.values():
        candidates[chunk_id] = (max(1, exact_rank), score)
    return sorted(candidates, key=lambda chunk_id: (-candidates[chunk_id][0], -candidates[chunk_id][1], chunk_id))[:limit]
