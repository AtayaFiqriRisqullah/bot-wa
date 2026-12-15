"""Generator file outbox terisolasi (PDF, PNG/JPG, DOCX, XLSX, TXT/CSV/JSON).

Seluruh penulisan file dibatasi di dalam direktori outbox/<req_id>/ dengan sanitasi nama file ketat.
Memiliki fallback pure-Python/Pillow sehingga tetap berfungsi walau paket opsional (fpdf2/python-docx/openpyxl)
belum terpasang.
"""
import io
import json
import mimetypes
import os
import re
import textwrap
import zipfile
from xml.sax.saxutils import escape as xml_escape

MAKS_FILE_OUTBOX = 3
EXT_DIIZINKAN = {'.pdf', '.png', '.jpg', '.jpeg', '.txt', '.csv', '.json', '.md', '.docx', '.xlsx'}

MIME_MAP = {
    '.pdf': 'application/pdf',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.txt': 'text/plain; charset=utf-8',
    '.md': 'text/markdown; charset=utf-8',
    '.csv': 'text/csv; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
}


def sanitasi_nama_file(nama, ekstensi_default='.txt'):
    dasar = os.path.basename(str(nama or '').strip() or f'output{ekstensi_default}')
    dasar = re.sub(r'[^a-zA-Z0-9._-]+', '_', dasar).strip('._')
    if not dasar:
        dasar = f'output{ekstensi_default}'
    akar, ext = os.path.splitext(dasar)
    ext_low = ext.lower()
    if ext_low not in EXT_DIIZINKAN:
        ext_low = ekstensi_default if ekstensi_default in EXT_DIIZINKAN else '.txt'
        dasar = (akar or 'output') + ext_low
    else:
        dasar = (akar or 'output') + ext_low
    return dasar[:80], ext_low


def _wrap_paragraf(konten, lebar=85):
    baris_hasil = []
    for baris in (konten or '').replace('\r\n', '\n').split('\n'):
        if not baris.strip():
            baris_hasil.append('')
            continue
        potongan = textwrap.wrap(baris, width=lebar, replace_whitespace=False)
        baris_hasil.extend(potongan or [''])
    return baris_hasil


def _pdf_escape(s):
    # Konversi karakter non-latin-1 ke ASCII agar PDF Helvetica standar selalu valid
    s_safe = s.encode('latin-1', errors='replace').decode('latin-1')
    return s_safe.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')


def _buat_pdf_bytes(judul, konten):
    try:
        from fpdf import FPDF  # type: ignore

        pdf = FPDF()
        pdf.set_auto_page_break(auto=True, margin=15)
        pdf.add_page()
        if judul:
            pdf.set_font('Helvetica', 'B', 14)
            pdf.multi_cell(0, 8, judul.encode('latin-1', errors='replace').decode('latin-1'))
            pdf.ln(3)
        pdf.set_font('Helvetica', size=11)
        isi = (konten or '').encode('latin-1', errors='replace').decode('latin-1')
        pdf.multi_cell(0, 6, isi)
        out = pdf.output()
        return bytes(out) if isinstance(out, (bytes, bytearray)) else str(out).encode('latin-1')
    except Exception:
        pass

    # Fallback pure-Python multi-page PDF 1.4
    semua_baris = []
    if judul:
        semua_baris.extend(_wrap_paragraf(judul, lebar=75))
        semua_baris.append('-' * min(60, max(12, len(judul))))
        semua_baris.append('')
    semua_baris.extend(_wrap_paragraf(konten, lebar=88))
    if not semua_baris:
        semua_baris = ['(Kosong)']

    baris_per_halaman = 48
    halaman_chunks = [
        semua_baris[i:i + baris_per_halaman]
        for i in range(0, len(semua_baris), baris_per_halaman)
    ]

    # Nomor objek:
    # 1: Catalog, 2: Pages, 3: Font Helvetica, lalu tiap halaman butuh Page + Content stream
    objek = {
        1: b'<< /Type /Catalog /Pages 2 0 R >>',
        3: b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    }
    kids_refs = []
    next_id = 4
    for chunk in halaman_chunks:
        page_id = next_id
        content_id = next_id + 1
        next_id += 2
        kids_refs.append(f'{page_id} 0 R')

        stream_lines = ['BT', '/F1 11 Tf', '14 TL', '50 770 Td']
        for idx, line in enumerate(chunk):
            esc = _pdf_escape(line)
            if idx == 0:
                stream_lines.append(f'({esc}) Tj')
            else:
                stream_lines.append('T*')
                stream_lines.append(f'({esc}) Tj')
        stream_lines.append('ET')
        stream_bytes = '\n'.join(stream_lines).encode('latin-1', errors='replace')
        objek[content_id] = (
            f'<< /Length {len(stream_bytes)} >>\nstream\n'.encode('ascii')
            + stream_bytes
            + b'\nendstream'
        )
        objek[page_id] = (
            f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] '
            f'/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>'
        ).encode('ascii')

    objek[2] = f'<< /Type /Pages /Kids [{" ".join(kids_refs)}] /Count {len(kids_refs)} >>'.encode('ascii')

    out = bytearray(b'%PDF-1.4\n')
    offsets = {}
    for oid in sorted(objek):
        offsets[oid] = len(out)
        out.extend(f'{oid} 0 obj\n'.encode('ascii'))
        out.extend(objek[oid])
        out.extend(b'\nendobj\n')
    xref_pos = len(out)
    maks_id = max(objek)
    out.extend(f'xref\n0 {maks_id + 1}\n'.encode('ascii'))
    out.extend(b'0000000000 65535 f \n')
    for oid in range(1, maks_id + 1):
        out.extend(f'{offsets[oid]:010d} 00000 n \n'.encode('ascii'))
    out.extend(
        f'trailer\n<< /Size {maks_id + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n'.encode('ascii')
    )
    return bytes(out)


def _buat_gambar_bytes(judul, konten, ext='.png'):
    from PIL import Image, ImageDraw, ImageFont

    lebar = 960
    baris_teks = []
    if judul:
        baris_teks.extend(_wrap_paragraf(judul, lebar=68))
        baris_teks.append('')
    baris_teks.extend(_wrap_paragraf(konten, lebar=72))
    baris_teks = baris_teks[:45] or ['(Kosong)']

    font = ImageFont.load_default()
    tinggi = max(360, 80 + len(baris_teks) * 20)
    img = Image.new('RGB', (lebar, tinggi), '#12131A')
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, lebar, 10), fill='#E60012')

    y = 32
    for idx, line in enumerate(baris_teks):
        warna = '#F5C400' if (judul and idx == 0) else '#F2F4F8'
        draw.text((36, y), line, fill=warna, font=font)
        y += 20

    buf = io.BytesIO()
    fmt = 'JPEG' if ext in ('.jpg', '.jpeg') else 'PNG'
    img.save(buf, format=fmt)
    return buf.getvalue()


def _buat_docx_bytes(judul, konten):
    try:
        import docx  # type: ignore

        doc = docx.Document()
        if judul:
            doc.add_heading(judul, level=1)
        for baris in (konten or '').replace('\r\n', '\n').split('\n'):
            doc.add_paragraph(baris)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()
    except ImportError:
        pass

    # Fallback minimal valid OOXML .docx
    paragraf = []
    if judul:
        paragraf.append(f'<w:p><w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">{xml_escape(judul)}</w:t></w:r></w:p>')
    for baris in (konten or '').replace('\r\n', '\n').split('\n'):
        paragraf.append(f'<w:p><w:r><w:t xml:space="preserve">{xml_escape(baris)}</w:t></w:r></w:p>')
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>' + ''.join(paragraf) + '<w:sectPr/></w:body></w:document>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '</Relationships>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', content_types)
        zf.writestr('_rels/.rels', rels)
        zf.writestr('word/document.xml', doc_xml)
    return buf.getvalue()


def _buat_xlsx_bytes(judul, konten):
    baris_data = []
    if judul:
        baris_data.append([judul])
    for line in (konten or '').replace('\r\n', '\n').split('\n'):
        if '\t' in line:
            baris_data.append([c.strip() for c in line.split('\t')])
        elif ',' in line:
            baris_data.append([c.strip() for c in line.split(',')])
        else:
            baris_data.append([line])

    try:
        import openpyxl  # type: ignore

        wb = openpyxl.Workbook()
        ws = wb.active
        for row in baris_data:
            ws.append(row)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
    except ImportError:
        pass

    # Fallback minimal valid OOXML .xlsx menggunakan inlineStr
    def _col_name(idx):
        s = ''
        while idx > 0:
            idx, rem = divmod(idx - 1, 26)
            s = chr(65 + rem) + s
        return s

    rows_xml = []
    for r_idx, row in enumerate(baris_data, 1):
        cells = []
        for c_idx, val in enumerate(row, 1):
            ref = f'{_col_name(c_idx)}{r_idx}'
            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{xml_escape(str(val))}</t></is></c>')
        rows_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData>' + ''.join(rows_xml) + '</sheetData></worksheet>'
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    ctypes = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', ctypes)
        zf.writestr('_rels/.rels', rels)
        zf.writestr('xl/workbook.xml', workbook_xml)
        zf.writestr('xl/_rels/workbook.xml.rels', wb_rels)
        zf.writestr('xl/worksheets/sheet1.xml', sheet_xml)
    return buf.getvalue()


def tulis_file_outbox(outbox_root, req_id, filename, konten, judul=''):
    """Hasilkan file aman di outbox_root/<req_id>/<filename>. Mengembalikan dict metadata & bytes."""
    req_aman = re.sub(r'[^a-zA-Z0-9_-]+', '', str(req_id or 'req'))[:32] or 'req'
    nama_aman, ext = sanitasi_nama_file(filename)
    dir_req = os.path.abspath(os.path.join(outbox_root, req_aman))
    root_abs = os.path.abspath(outbox_root)
    if os.path.commonpath([root_abs, dir_req]) != root_abs:
        raise ValueError('Path outbox tidak valid.')
    os.makedirs(dir_req, exist_ok=True)
    path_file = os.path.abspath(os.path.join(dir_req, nama_aman))
    if os.path.commonpath([dir_req, path_file]) != dir_req:
        raise ValueError('Nama file outbox tidak valid.')

    if ext == '.pdf':
        raw = _buat_pdf_bytes(judul, konten)
    elif ext in ('.png', '.jpg', '.jpeg'):
        raw = _buat_gambar_bytes(judul, konten, ext=ext)
    elif ext == '.docx':
        raw = _buat_docx_bytes(judul, konten)
    elif ext == '.xlsx':
        raw = _buat_xlsx_bytes(judul, konten)
    elif ext == '.json':
        if isinstance(konten, str):
            raw = konten.encode('utf-8')
        else:
            raw = json.dumps(konten, ensure_ascii=False, indent=2).encode('utf-8')
    else:
        raw = str(konten or '').encode('utf-8')

    tmp_path = path_file + '.tmp'
    with open(tmp_path, 'wb') as f:
        f.write(raw)
    os.replace(tmp_path, path_file)

    mime = MIME_MAP.get(ext) or mimetypes.guess_type(nama_aman)[0] or 'application/octet-stream'
    return {
        'filename': nama_aman,
        'path': path_file,
        'mime_type': mime,
        'bytes': raw,
        'size': len(raw),
    }
