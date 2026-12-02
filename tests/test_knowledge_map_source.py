import io

import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, Fit, NameObject

from backend.app.knowledge_maps.source import SourceError, extract_source, normalize_upload, source_metadata


def test_markdown_has_stable_real_heading_path_and_source():
    raw = '# 重复\n引言\n## 子章\n```md\n# 不是目录\n```\n正文\n# 重复\n第二段\n'
    source = extract_source('manual.md', raw.encode())
    assert [(s.label, s.parent_key) for s in source.sections] == [
        ('重复', None), ('子章', source.sections[0].key), ('重复', None),
    ]
    assert len({s.key for s in source.sections}) == 3
    assert [s.end for s in source.sections] == [raw.rindex('# 重复'), raw.rindex('# 重复'), len(raw)]
    assert source.text == raw
    assert source.units[1].chapter_key == source.sections[0].key
    assert any(source.text[u.start:u.end].startswith('正文') and u.locator == {'line': 7} for u in source.units)


def test_setext_headings_preserve_the_outline_but_horizontal_rules_do_not():
    raw = 'Chapter\n=======\n\nIntroduction\n\n---\n\nSection\n-------\nBody\n\n```\nNot a section\n-------------\n```\n'
    source = extract_source('manual.md', raw.encode())
    parent, child = source.sections
    assert (parent.label, child.label, child.parent_key) == ('Chapter', 'Section', parent.key)
    assert child.start == raw.index('Section')
    assert source.text == raw


def test_source_counts_unicode_and_splits_large_located_units():
    raw = '原文\\n🧭。' + '长' * 2100 + '\r\n'
    source = extract_source('a.txt', raw.encode())
    assert ''.join(source.text[u.start:u.end] for u in source.units) == raw
    assert source.units[0].end == 6
    assert all(u.end - u.start <= 1000 and u.locator == {'line': 1} for u in source.units)
    assert source_metadata(source)['units'][0]['end'] == 6
    upload = normalize_upload(r'..\private\手册.TXT', raw.encode())
    assert upload.filename == '手册.TXT' and upload.extension == '.txt' and len(upload.sha256) == 64


def test_docx_outline_direct_and_inherited_styles_preserve_locations():
    doc = Document()
    doc.add_heading('父章', level=1)
    dc_style = doc.styles.add_style('Child outline', WD_STYLE_TYPE.PARAGRAPH)
    dc_style.base_style = doc.styles['Heading 3']
    doc.add_paragraph('导言').add_run('bold').bold = True
    doc.add_paragraph('子章', style=dc_style)
    table = doc.add_table(rows=2, cols=1)
    table.cell(0, 0).text = '键'
    table.cell(1, 0).text = '值'
    p = doc.add_paragraph('第二章', style=dc_style)
    level = OxmlElement('w:outlineLvl')
    level.set(qn('w:val'), '0')
    p._p.get_or_add_pPr().append(level)
    buf = io.BytesIO()
    doc.save(buf)
    source = extract_source('manual.docx', buf.getvalue())
    first, child, last = source.sections
    assert [(s.label, s.parent_key) for s in source.sections] == [('父章', None), ('子章', first.key), ('第二章', None)]
    u = next(u for u in source.units if u.locator.get('row') == 2)
    assert u.locator['table'] == 1 and source.text[u.start:u.end] == '键: 值' and u.chapter_key == child.key
    assert source.units[-1].locator['paragraph'] == 4 and source.units[-1].chapter_key == last.key


def _pdf(kind):
    writer = PdfWriter()
    for index in range(4):
        page = writer.add_blank_page(width=200, height=200)
        if index == 1:
            continue
        font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                                 NameObject('/BaseFont'): NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        stream = DecodedStreamObject()
        stream.set_data(f'BT /F1 12 Tf 20 150 Td (page {index + 1}) Tj ET'.encode())
        page[NameObject('/Contents')] = writer._add_object(stream)
    root = writer.add_outline_item(title='Parent', page_number=0, fit=Fit.fit())
    writer.add_outline_item(title='Child', page_number=2, parent=root, fit=Fit.fit())
    if kind == 'duplicate':
        writer.add_outline_item(title='Same page', page_number=2, fit=Fit.fit())
    if kind == 'mid-page':
        writer.add_outline_item(title='Not at the start', page_number=3, fit=Fit.fit_horizontally(top=125))
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


@pytest.mark.parametrize('kind', ['valid', 'duplicate', 'mid-page'])
def test_pdf_outline_is_used_only_when_boundaries_are_reliable(kind):
    source = extract_source('book.pdf', _pdf(kind))
    assert source.unsearchable_pages == 1
    assert [u.locator['page'] for u in source.units] == [1, 3, 4]
    if kind == 'valid':
        first, second = source.sections
        assert second.parent_key == first.key
        assert [u.chapter_key for u in source.units] == [first.key, second.key, second.key]
    else:
        assert not source.sections
        assert all(u.chapter_key is None for u in source.units)


@pytest.mark.parametrize(('name', 'data', 'code'), [
    ('a.txt', b'  \n', 'empty_source'), ('a.txt', b'\xff', 'parse_failed'),
    ('a.pdf', b'not a pdf', 'parse_failed'), ('a.docx', b'not a docx', 'parse_failed'),
    ('a.csv', b'a,b', 'unsupported_format'),
    pytest.param('a.txt', b'x' * 2_000_001, 'parse_failed', id='too-many-code-points'),
])
def test_invalid_source_has_stable_error(name, data, code):
    with pytest.raises(SourceError, match=f'^{code}$'):
        extract_source(name, data)
