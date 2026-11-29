import io

import pytest
from docx import Document

from backend.app import knowledge_documents as par
from backend.app.kb.chunking import lexical_terms, make_chunks, split_symbols, token_windows
from backend.app.kb.tokenizer import token_offsets
from backend.app.kb.types import ChunkSettings


def characters(text):
    return [(i, i + 1) for i in range(len(text))]


def test_fixed_windows_stop_at_eof_and_keep_overlap():
    assert list(token_windows(characters('abcdefghij'), size=6, overlap=2)) == [(0, 6), (4, 10)]
    assert list(token_windows(characters('abcdefg'), size=6, overlap=2)) == [(0, 6), (4, 7)]


def test_literal_symbols_keep_separator_and_never_overlap_across_segments():
    text = 'A---B。C'
    assert [text[a:b] for a, b in split_symbols(text, ('-', '---', '。'))] == ['A---', 'B。', 'C']
    doc = par.extract_document('f.txt', b'abcdefgh--xyz')
    cfg = ChunkSettings(strategy='symbols', chunk_tokens=6, overlap_tokens=2, separators=('--',))
    assert [c.body for c in make_chunks(doc, cfg, characters)] == ['abcdef', 'efgh--', 'xyz']


def test_chunk_validation_and_runtime_only_settings():
    with pytest.raises(ValueError):
        ChunkSettings(chunk_tokens=64, overlap_tokens=64)
    with pytest.raises(ValueError):
        ChunkSettings(strategy='symbols', separators=('',))
    initial = ChunkSettings()
    assert initial.fingerprint() == ChunkSettings(neighbor_blocks=2, lexical_weight=10).fingerprint()
    assert initial.fingerprint() != ChunkSettings(chunk_tokens=256).fingerprint()


def test_preserves_real_pdf_page_numbers(monkeypatch):
    class Page:
        def __init__(self, text):
            self.text = text

        def extract_text(self):
            return self.text

    monkeypatch.setattr(par, 'PdfReader', lambda *_a, **_k: type('PDF', (), {'pages': [Page(''), Page('hello'), Page('world')]})())
    doc = par.extract_document('f.pdf', b'stub')
    assert doc.unsearchable_pages == 1
    assert [(c.body, c.locator) for c in make_chunks(doc, ChunkSettings(strategy='auto'), characters)] == [
        ('hello', {'page': 2}), ('world', {'page': 3}),
    ]


def test_extracts_docx_table_in_original_order():
    document = Document()
    document.add_heading('Guide')
    document.add_table(rows=1, cols=1).cell(0, 0).text = 'Table row'
    document.add_paragraph('After table')
    buffer = io.BytesIO()
    document.save(buffer)
    extracted = par.extract_document('guide.docx', buffer.getvalue())
    assert extracted.text.index('Table row') < extracted.text.index('After table')
    assert any(span.locator.get('table') == 1 and span.locator.get('heading') == 'Guide' for span in extracted.spans)


def test_tokenization_retains_exact_identifiers_and_does_not_join_han_across_punctuation():
    assert lexical_terms('报销。期限 ERR_42 v1.2.3 A') == ['报销', '期限', 'err_42', 'v1.2.3', 'a']


def test_pinned_tokenizer_supports_chinese_without_a_model_install():
    text = '报销期限 30 days'
    offsets = token_offsets(text)
    assert 0 < len(offsets) < len(text)
    assert offsets[0][0] == 0 and offsets[-1][1] == len(text)
