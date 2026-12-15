"""Monitor Gmail bank (BNI & Mandiri) via OAuth 2.0 read-only dan catat otomatis ke Monthly Budget.

Desain:
- Menggunakan gmail.readonly melalui gmail_token.json (atau GMAIL_TOKEN_JSON).
- Parser hybrid: regex lokal terlebih dahulu (0 biaya API), fallback ke Gemini bila format baru.
- Deduplikasi berlapis: Gmail message_id + batas waktu aktif + riwayat manual (+/-30 menit).
- Setiap entri yang dicatat masuk ke riwayat.json (bisa /undo) dan diberi ID #gN (bisa /koreksi).
"""
import base64
import email.utils
import html
import json
import os
import re
import threading
import traceback
from datetime import datetime, timedelta
from time import monotonic as _waktu_mono

from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

import config
from ai_input import (KATEGORI_VALID, InputAIGagal, _deteksi_kategori, _ekstrak_json,
                      _panggil_gemini, ai_tersedia)
from google_akses import muat_token_gmail, simpan_token_gmail
from penyimpanan import (GAGAL_JARINGAN, TabTidakAda, WIB,
                         ambil_saldo, baca_gmail_sync, cari_kemiripan_riwayat,
                         sekarang, simpan_pemasukan_bank, simpan_pengeluaran,
                         simpan_riwayat, simpan_transfer, tambah_pemasukan,
                         ubah_gmail_sync)

_SUMBER_QRIS_BANK = {
    'BNI': 'QRIS BNI',
    'Mandiri': 'QRIS Mandiri',
}

GMAIL_SCOPES = ['https://www.googleapis.com/auth/gmail.readonly']

_PENGIRIM_BANK_BAWAAN = ('bni.co.id', 'wondr.bni.co.id', 'bankmandiri.co.id', 'mandiri.co.id')

_EMAIL_ABAIKAN_RE = re.compile(
    r'\b(kode\s*otp|one[\s-]*time\s*password|otp\b|kode\s*verifikasi|verification\s*code|'
    r'pin\s*dinamis|login\s*berhasil|perangkat\s*baru|ganti\s*password|reset\s*password|'
    r'aktivasi\s*kartu|e-statement|ringkasan\s*rekening|promo\b|diskon\b|cashback\s*hingga|'
    r'transaksi\s*gagal|tidak\s*berhasil|pembayaran\s*gagal|ditolak|kadaluarsa|kedaluwarsa)\b',
    re.IGNORECASE,
)

_POLA_MASUK_RE = re.compile(
    r'(?:uang\s*masuk|dana\s*masuk|transfer\s*masuk|penerimaan\s*dana|masuk\s*ke\s*rekening|'
    r'transaksi\s*kredit|mutasi\s*kredit|kredit\s*rekening|telah\s*menerima|anda\s*menerima)',
    re.IGNORECASE,
)
_POLA_TARIK_RE = re.compile(
    r'(?:tarik\s*tunai|penarikan\s*tunai|cash\s*withdrawal|tarik\s*tanpa\s*kartu|cardless\s*withdrawal)',
    re.IGNORECASE,
)
_POLA_QRIS_DEBIT_RE = re.compile(
    r'(?:\bqris\b|pembayaran\s*qr|bayar\s*qr|transaksi\s*debit|kartu\s*debit|edc\b|\bpos\b|merchant)',
    re.IGNORECASE,
)
_POLA_KELUAR_RE = re.compile(
    r'(?:transfer\s*ke\b|transfer\s*keluar|bi-?fast|virtual\s*account|pembayaran\s*va|'
    r'top\s*up|pembayaran\b|pembelian\b|transaksi\s*berhasil|mutasi\s*debit|transaksi\s*debit)',
    re.IGNORECASE,
)

_KATA_JAJAN_BANK = (
    'gofood', 'grabfood', 'shopeefood', 'kopi', 'coffee', 'kenangan', 'fore', 'starbucks',
    'chatime', 'mixue', 'janji jiwa', 'kafe', 'cafe', 'resto', 'restaurant', 'warung',
    'warteg', 'kantin', 'bakso', 'mie', 'nasi', 'ayam', 'soto', 'kfc', 'mcd', 'hokben',
    'rotiboy', 'bakery', 'boba', 'minum', 'makan', 'snack', 'burger', 'pizza', 'martabak',
)
_KATA_HIBURAN_BANK = (
    'cinema', 'xxi', 'cgv', 'cinepolis', 'steam', 'playstation', 'nintendo', 'xbox',
    'netflix', 'spotify', 'youtube', 'disney', 'vidio', 'billiard', 'karaoke', 'timezone',
    'bowling', 'tiket konser', 'bioskop', 'game',
)
_KATA_BULANAN_BANK = (
    'indomaret', 'alfamart', 'alfamidi', 'superindo', 'hypermart', 'transmart', 'lotte',
    'pln', 'listrik', 'token', 'pdam', 'bpjs', 'telkom', 'indihome', 'biznet', 'myrepublic',
    'wifi', 'pulsa', 'paket data', 'telkomsel', 'indosat', 'xl ', 'axis', 'by.u', 'tri ',
    'pertamina', 'spbu', 'shell', 'vivo', 'bp ', 'bensin', 'laundry', 'galon', 'kos', 'kost',
    'gopay', 'ovo', 'dana', 'shopeepay', 'linkaja', 'biaya admin', 'pajak',
)
_KATA_ALAT_BANK = (
    'gramedia', 'apotek', 'kimia farma', 'k24', 'klinik', 'rumah sakit', 'halodoc',
    'tokopedia', 'shopee', 'lazada', 'blibli', 'ace hardware', 'ikea', 'mr diy',
    'uniklo', 'uniqlo', 'buku', 'elektronik', 'decathlon', 'guardian', 'watsons',
)

_kunci_layanan_gmail = threading.Lock()
_layanan_gmail = None
_terakhir_poll_mono = 0.0
_lock_poll_gmail = threading.Lock()


def gmail_tersedia():
    """True jika GMAIL_AKTIF menyala dan token OAuth Gmail tersedia."""
    if not getattr(config, 'GMAIL_AKTIF', True):
        return False
    return muat_token_gmail() is not None


def reset_layanan_gmail():
    """Reset cache client & throttle polling (berguna untuk pengujian/re-auth)."""
    global _layanan_gmail, _terakhir_poll_mono
    with _kunci_layanan_gmail:
        _layanan_gmail = None
    _terakhir_poll_mono = 0.0


def _dapatkan_layanan_gmail():
    global _layanan_gmail
    with _kunci_layanan_gmail:
        if _layanan_gmail is None:
            info = muat_token_gmail()
            if not info:
                return None
            cred = Credentials.from_authorized_user_info(info, scopes=GMAIL_SCOPES)
            if cred.expired and cred.refresh_token:
                cred.refresh(GoogleAuthRequest())
                if not getattr(config, 'GMAIL_TOKEN_JSON', ''):
                    simpan_token_gmail(json.loads(cred.to_json()))
            _layanan_gmail = build('gmail', 'v1', credentials=cred, cache_discovery=False)
        return _layanan_gmail


def _bangun_query_gmail():
    kustom = [s.strip() for s in (getattr(config, 'GMAIL_BANK_SENDERS', '') or '').split(',') if s.strip()]
    semua = list(dict.fromkeys(list(_PENGIRIM_BANK_BAWAAN) + kustom))
    klausa = ' OR '.join(f'from:{s}' for s in semua)
    hari = max(1, int(getattr(config, 'GMAIL_QUERY_HARI', 2) or 2))
    return f'({klausa}) newer_than:{hari}d'


def _decode_base64url(data_str):
    if not data_str:
        return ''
    pad = '=' * (-len(data_str) % 4)
    try:
        raw = base64.urlsafe_b64decode((data_str + pad).encode('ascii'))
    except Exception:
        return ''
    return raw.decode('utf-8', errors='replace')


def _html_ke_teks(isi_html):
    teks = re.sub(r'<(script|style)\b[^>]*>.*?</\1>', ' ', isi_html, flags=re.IGNORECASE | re.DOTALL)
    teks = re.sub(r'<br\s*/?>', '\n', teks, flags=re.IGNORECASE)
    teks = re.sub(r'</(p|div|tr|li|h[1-6])>', '\n', teks, flags=re.IGNORECASE)
    teks = re.sub(r'</td>', ' ', teks, flags=re.IGNORECASE)
    teks = re.sub(r'<[^>]+>', ' ', teks)
    teks = html.unescape(teks)
    baris = [' '.join(b.split()) for b in teks.splitlines()]
    return '\n'.join(b for b in baris if b)


def ekstrak_teks_email(payload):
    """Ekstrak teks bersih dari payload message Gmail API (text/plain prioritas, fallback HTML)."""
    if not isinstance(payload, dict):
        return ''
    teks_plain = []
    teks_html = []

    def telusuri(part):
        if not isinstance(part, dict):
            return
        mime = str(part.get('mimeType') or '').lower()
        body = part.get('body') or {}
        data = body.get('data')
        if data:
            isi = _decode_base64url(data)
            if 'text/plain' in mime or not mime:
                teks_plain.append(isi)
            elif 'text/html' in mime:
                teks_html.append(isi)
        for sub in part.get('parts') or []:
            telusuri(sub)

    telusuri(payload)
    if teks_plain:
        gabung = '\n'.join(t.strip() for t in teks_plain if t and t.strip())
        if gabung:
            return gabung
    if teks_html:
        return _html_ke_teks('\n'.join(teks_html))
    return ''


def _ambil_header(headers, nama):
    target = nama.lower()
    for h in headers or []:
        if str(h.get('name') or '').lower() == target:
            return str(h.get('value') or '').strip()
    return ''


def _waktu_email_wib(msg):
    ms_str = msg.get('internalDate')
    if ms_str is not None:
        try:
            return datetime.fromtimestamp(int(ms_str) / 1000.0, tz=WIB)
        except (TypeError, ValueError, OSError):
            pass
    hdr_date = _ambil_header((msg.get('payload') or {}).get('headers'), 'Date')
    if hdr_date:
        try:
            dt = email.utils.parsedate_to_datetime(hdr_date)
            if dt.tzinfo is None:
                return dt.replace(tzinfo=WIB)
            return dt.astimezone(WIB)
        except (TypeError, ValueError):
            pass
    return sekarang()


def _bersihkan_angka_mata_uang(raw):
    s = str(raw or '').strip()
    if not s:
        return None
    # Hapus sufiks sen 2 digit (",00" atau ".00")
    s = re.sub(r'[.,]\d{2}$', '', s)
    digit = re.sub(r'[^\d]', '', s)
    if not digit:
        return None
    nilai = int(digit)
    return nilai if 0 < nilai <= 1_000_000_000 else None


def parse_nominal_email(teks):
    """Ekstrak nominal Rupiah dari teks email bank (mendukung Rp 25.000, IDR 25,000.00, dst.)."""
    isi = teks or ''
    # 1. Utamakan angka yang didahului label nilai transaksi (hindari menangkap sisa saldo)
    pola_berlabel = re.compile(
        r'\b(?:nominal(?:\s+transaksi)?|jumlah(?:\s+transaksi)?|total\s*(?:transaksi|pembayaran|bayar)?|'
        r'sebesar|nilai\s+transaksi|amount)\s*[:=]?\s*(?:rp|idr)?\.?\s*'
        r'(\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{2})?|\d+(?:[.,]\d{2})?)',
        re.IGNORECASE,
    )
    for m in pola_berlabel.finditer(isi):
        nilai = _bersihkan_angka_mata_uang(m.group(1))
        if nilai is not None:
            return nilai

    # 2. Fallback: token Rp/IDR pada baris yang bukan informasi saldo/limit/poin
    pola_mata_uang = re.compile(
        r'(?:\b(?:rp|idr)\.?\s*)(\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{2})?|\d+(?:[.,]\d{2})?)',
        re.IGNORECASE,
    )
    for baris in isi.splitlines():
        if re.search(r'\b(saldo|balance|limit|poin|point)\b', baris, re.IGNORECASE):
            continue
        for m in pola_mata_uang.finditer(baris):
            nilai = _bersihkan_angka_mata_uang(m.group(1))
            if nilai is not None:
                return nilai
    return None


def deteksi_bank_email(pengirim, subjek, isi):
    """Deteksi bank resmi ('BNI' atau 'Mandiri'), atau None jika bukan dari keduanya."""
    pengirim_low = (pengirim or '').lower()
    gabung_low = f'{subjek}\n{isi}'.lower()
    if any(k in pengirim_low for k in ('bni.co.id', 'wondr', 'bni')):
        return 'BNI'
    if any(k in pengirim_low for k in ('bankmandiri.co.id', 'mandiri', 'livin')):
        return 'Mandiri'
    if any(k in gabung_low for k in ('wondr by bni', 'bni mobile', 'bank negara indonesia', 'rekening bni', 'qris bni')):
        return 'BNI'
    if any(k in gabung_low for k in ("livin' by mandiri", 'livin by mandiri', 'bank mandiri', 'rekening mandiri', 'qris mandiri')):
        return 'Mandiri'
    return None


def _sanitasi_teks_bank(teks, bank=None, untuk_pemasukan_bank=False):
    """Jaga agar keterangan memenuhi aturan SUMIF('*BNI*') / SUMIF('*Mandiri*') di Monthly Budget."""
    hasil = ' '.join(str(teks or '').split()).strip()
    if untuk_pemasukan_bank:
        bank_lain = 'Mandiri' if bank == 'BNI' else 'BNI'
        hasil = re.sub(bank_lain, 'Bank Lain', hasil, flags=re.IGNORECASE)
    else:
        hasil = re.sub(r'\b(wondr|livin)\b', '', hasil, flags=re.IGNORECASE)
        hasil = re.sub(r'bni|mandiri', '', hasil, flags=re.IGNORECASE)
        hasil = re.sub(r'\s+', ' ', hasil).strip(' -:|,/')
    return hasil[:60]


def _pilih_kategori_bank(jenis, merchant, subjek, isi):
    teks_low = f'{merchant} {subjek} {isi[:400]}'.lower()
    for kata in _KATA_JAJAN_BANK:
        if kata in teks_low:
            return 'Jajan'
    for kata in _KATA_HIBURAN_BANK:
        if kata in teks_low:
            return 'Hiburan'
    for kata in _KATA_BULANAN_BANK:
        if kata in teks_low:
            return 'Mingguan&Bulanan'
    for kata in _KATA_ALAT_BANK:
        if kata in teks_low:
            return 'Alat'
    alias = _deteksi_kategori(teks_low)
    peta_alias = {
        'jajan': 'Jajan',
        'alat': 'Alat',
        'bulanan': 'Mingguan&Bulanan',
        'hiburan': 'Hiburan',
    }
    if alias in peta_alias:
        return peta_alias[alias]
    if jenis == 'transfer_keluar' and re.search(r'\b(pln|listrik|kos|kost|tagihan|admin|va)\b', teks_low):
        return 'Mingguan&Bulanan'
    return 'Jajan'


def _ekstrak_pihak_email(isi, subjek, jenis):
    pola_field = (
        r'(?:nama\s*merchant|merchant|toko|penerima|tujuan\s*(?:transfer)?|'
        r'pengirim|asal\s*dana|dari|keterangan|berita|produk|pembayaran\s*ke)\s*[:\-]\s*([^\n\r|]{2,70})'
    )
    m = re.search(pola_field, isi or '', flags=re.IGNORECASE)
    if m:
        kandidat = re.sub(r'\s+', ' ', m.group(1)).strip(' .:-')
        kandidat = re.sub(r'\b\d{6,}\b', '', kandidat).strip(' -/')
        if kandidat and not re.fullmatch(r'[\d\s*xX-]+', kandidat):
            return kandidat[:60]

    sub_bersih = re.sub(
        r'^(?:notifikasi|info|informasi|bukti|konfirmasi)\s+(?:transaksi|pembayaran|transfer)\s*[:\-]?\s*',
        '',
        (subjek or '').strip(),
        flags=re.IGNORECASE,
    ).strip()
    if sub_bersih and len(sub_bersih) >= 3:
        return sub_bersih[:60]

    default_label = {
        'qris_debit': 'Merchant QRIS',
        'transfer_keluar': 'Transfer Keluar',
        'tarik_tunai': 'ATM',
        'pemasukan_bank': 'Dana Masuk',
    }
    return default_label.get(jenis, 'Transaksi Bank')


def parse_email_bank_lokal(pengirim, subjek, isi):
    """Parse email transaksi bank BNI/Mandiri secara lokal tanpa API LLM.

    Mengembalikan dict {'bank', 'jenis', 'nominal', 'merchant', 'kategori', 'sumber_parse'}
    atau None jika email harus diabaikan atau formatnya belum dikenali regex.
    """
    bank = deteksi_bank_email(pengirim, subjek, isi)
    if not bank:
        return None
    gabungan = f'{subjek or ""}\n{isi or ""}'
    if _EMAIL_ABAIKAN_RE.search(gabungan[:1000]):
        return None

    nominal = parse_nominal_email(gabungan)
    if not nominal:
        return None

    if _POLA_TARIK_RE.search(gabungan):
        jenis = 'tarik_tunai'
    elif _POLA_MASUK_RE.search(gabungan):
        jenis = 'pemasukan_bank'
    elif _POLA_QRIS_DEBIT_RE.search(gabungan):
        jenis = 'qris_debit'
    elif _POLA_KELUAR_RE.search(gabungan):
        jenis = 'transfer_keluar'
    else:
        return None

    merchant = _ekstrak_pihak_email(isi, subjek, jenis)
    kategori = _pilih_kategori_bank(jenis, merchant, subjek, isi)
    return {
        'bank': bank,
        'jenis': jenis,
        'nominal': nominal,
        'merchant': merchant,
        'kategori': kategori,
        'sumber_parse': 'regex',
    }


def parse_email_bank_ai(pengirim, subjek, isi):
    """Fallback parser Gemini untuk email notifikasi bank berformat baru/tidak standar."""
    if not ai_tersedia() or not getattr(config, 'GEMINI_API_KEY', ''):
        return None
    bank_awal = deteksi_bank_email(pengirim, subjek, isi)
    if not bank_awal:
        return None
    if _EMAIL_ABAIKAN_RE.search(f'{subjek}\n{isi}'[:1000]):
        return None

    cuplikan = (isi or '')[:2200]
    prompt = (
        'Kamu parser email notifikasi transaksi bank Indonesia (BNI dan Mandiri).\n'
        'Analisis email di bawah dan kembalikan JSON SAJA:\n'
        '{\n'
        '  "cocok": true,\n'
        '  "bank": "BNI" | "Mandiri",\n'
        '  "jenis": "qris_debit" | "transfer_keluar" | "tarik_tunai" | "pemasukan_bank",\n'
        '  "nominal": 25000,\n'
        '  "merchant": "nama merchant/pengirim/tujuan singkat maks 40 karakter",\n'
        '  "kategori": "Jajan" | "Alat" | "Mingguan&Bulanan" | "Hiburan"\n'
        '}\n'
        'Jika email ini BUKAN notifikasi transaksi berhasil (misal OTP, gagal, promo, e-statement), '
        'kembalikan {"cocok": false}.\n\n'
        f'Pengirim: {pengirim}\nSubjek: {subjek}\nIsi:\n{cuplikan}'
    )
    try:
        jawaban = _panggil_gemini([{'text': prompt}], minta_json=True, timeout=30)
        data = _ekstrak_json(jawaban)
    except (InputAIGagal, ValueError):
        return None
    if not isinstance(data, dict) or not data.get('cocok'):
        return None

    bank = str(data.get('bank') or bank_awal).strip()
    if bank not in ('BNI', 'Mandiri'):
        bank = bank_awal
    jenis = str(data.get('jenis') or '').strip().lower()
    if jenis not in ('qris_debit', 'transfer_keluar', 'tarik_tunai', 'pemasukan_bank'):
        return None
    try:
        nominal = int(round(float(data.get('nominal') or 0)))
    except (TypeError, ValueError):
        return None
    if nominal <= 0:
        return None
    kategori = str(data.get('kategori') or 'Jajan').strip()
    if kategori not in KATEGORI_VALID:
        kategori = 'Jajan'
    merchant = str(data.get('merchant') or 'Transaksi Bank').strip()[:60] or 'Transaksi Bank'
    return {
        'bank': bank,
        'jenis': jenis,
        'nominal': nominal,
        'merchant': merchant,
        'kategori': kategori,
        'sumber_parse': 'gemini',
    }


def parse_email_bank(pengirim, subjek, isi):
    """Parse email bank: regex lokal dulu, fallback Gemini hanya jika regex belum mengenali."""
    hasil = parse_email_bank_lokal(pengirim, subjek, isi)
    if hasil is not None:
        return hasil
    return parse_email_bank_ai(pengirim, subjek, isi)


def _rupiah(angka):
    tanda = '-' if angka < 0 else ''
    return tanda + 'Rp' + f'{abs(int(round(angka))):,}'.replace(',', '.')


def _cek_duplikat_recent_email(state, bank, nominal, jenis, waktu_email):
    for entri in reversed(state.get('entries') or []):
        if entri.get('bank') != bank or int(entri.get('nominal') or 0) != nominal:
            continue
        if entri.get('jenis') != jenis:
            continue
        try:
            wt = datetime.fromisoformat(str(entri.get('waktu_email') or ''))
        except ValueError:
            continue
        if wt.tzinfo is None:
            wt = wt.replace(tzinfo=WIB)
        if abs((waktu_email - wt).total_seconds()) <= 600:
            return entri.get('id')
    return None


def catat_transaksi_email(tx, waktu_email=None, msg_id=''):
    """Tulis satu transaksi hasil parse email bank ke Google Sheets & kirim laporan WA.

    Mengembalikan string laporan WA, atau None jika sudah tercatat sebelumnya.
    """
    bank = tx['bank']
    jenis = tx['jenis']
    nominal = int(tx['nominal'])
    waktu_ref = waktu_email or sekarang()
    if waktu_ref.tzinfo is None:
        waktu_ref = waktu_ref.replace(tzinfo=WIB)
    else:
        waktu_ref = waktu_ref.astimezone(WIB)

    hari_ini = sekarang().date()
    tgl_sheet = None if waktu_ref.date() == hari_ini else waktu_ref.date()

    # 1. Deduplikasi terhadap entri email berurutan dalam +/-10 menit
    state_awal = baca_gmail_sync()
    dup_email = _cek_duplikat_recent_email(state_awal, bank, nominal, jenis, waktu_ref)
    if dup_email:
        return None

    # 2. Deduplikasi terhadap pencatatan manual di riwayat.json (+/-30 menit)
    mirip = cari_kemiripan_riwayat(bank, nominal, waktu_ref=waktu_ref, jenis=jenis, toleransi_menit=30)
    if mirip:
        return (f'ℹ️ Email {bank} {_rupiah(nominal)} dilewati karena mirip catatan manual '
                f'baru-baru ini ("{mirip}").')

    jejak = []
    kategori = tx.get('kategori') or 'Jajan'
    if kategori not in KATEGORI_VALID:
        kategori = 'Jajan'

    if jenis == 'pemasukan_bank':
        ket_bersih = _sanitasi_teks_bank(tx.get('merchant') or '', bank=bank, untuk_pemasukan_bank=True)
        label = f'{bank} - {ket_bersih}' if ket_bersih else bank
        ringkasan = f'Email Pemasukan {label} {_rupiah(nominal)}'
        tab, baris = simpan_pemasukan_bank(label, nominal, jejak=jejak, tanggal=tgl_sheet)
        simpan_riwayat(ringkasan, jejak)
        detail_baris = f'Pemasukan Bank ({tab} baris {baris}): {label}'
        nama_simpan = label
        bisa_koreksi = False
    elif jenis == 'tarik_tunai':
        ket_bersih = _sanitasi_teks_bank(tx.get('merchant') or 'ATM') or 'ATM'
        ringkasan = f'Email Tarik tunai {bank} {_rupiah(nominal)}'
        tab, baris_tercatat = simpan_transfer(bank, 'Tunai', nominal, catatan=ket_bersih, jejak=jejak, tanggal=tgl_sheet)
        simpan_riwayat(ringkasan, jejak)
        detail_baris = f'Transfer {bank} → Tunai ({tab} baris {baris_tercatat[0][1]})'
        nama_simpan = ket_bersih
        bisa_koreksi = False
    else:
        # qris_debit dan transfer_keluar -> potong saldo bank lewat QRIS BNI/Mandiri + catat pengeluaran
        sumber_qris = _SUMBER_QRIS_BANK[bank]
        default_nama = 'Transfer Keluar' if jenis == 'transfer_keluar' else 'Merchant QRIS'
        nama_bersih = _sanitasi_teks_bank(tx.get('merchant') or default_nama) or default_nama
        ringkasan = f'Email {sumber_qris} {kategori} {nama_bersih} {_rupiah(nominal)}'
        try:
            tambah_pemasukan(sumber_qris, nominal, jejak=jejak, tanggal=tgl_sheet)
            tab, baris = simpan_pengeluaran(kategori, nama_bersih, nominal, jejak=jejak, tanggal=tgl_sheet)
        finally:
            if jejak:
                simpan_riwayat(ringkasan, jejak)
        detail_baris = f'{kategori}: {nama_bersih} ({tab} baris {baris})'
        nama_simpan = nama_bersih
        bisa_koreksi = True

    def catat_entri(state):
        seq = int(state.get('next_seq') or 1)
        eid = f'g{seq}'
        state['next_seq'] = seq + 1
        state['entries'].append({
            'id': eid,
            'msg_id': msg_id,
            'bank': bank,
            'jenis': jenis,
            'nominal': nominal,
            'kategori': kategori if bisa_koreksi else '',
            'nama': nama_simpan,
            'tab': tab,
            'waktu_email': waktu_ref.isoformat(timespec='seconds'),
            'ringkasan': ringkasan,
            'tulisan': list(jejak),
        })
        return eid

    entry_id = ubah_gmail_sync(catat_entri)

    info_saldo = ''
    try:
        _, angka = ambil_saldo()
        potongan = []
        if bank in angka:
            potongan.append(f'{bank} {_rupiah(angka[bank])}')
        if 'Sisa Uang' in angka:
            potongan.append(f'Tunai {_rupiah(angka["Sisa Uang"])}')
        if potongan:
            info_saldo = '\n💰 ' + ' · '.join(potongan)
    except Exception:
        pass

    label_jenis = {
        'qris_debit': 'QRIS/Debit',
        'transfer_keluar': 'Transfer Keluar',
        'tarik_tunai': 'Tarik Tunai',
        'pemasukan_bank': 'Uang Masuk',
    }.get(jenis, jenis)
    aksi_koreksi = f'Salah kategori? /koreksi #{entry_id} <jajan|alat|bulanan|hiburan> · ' if bisa_koreksi else ''
    return (
        f'🏦 [Gmail {bank}] #{entry_id} {label_jenis}\n'
        f'• {detail_baris}\n'
        f'• Nominal: {_rupiah(nominal)}'
        f'{info_saldo}\n'
        f'ℹ️ {aksi_koreksi}Batalkan? /undo'
    )


def periksa_email_bank(paksa=False, batas_pesan=20):
    """Untuk penjadwal berkala: periksa email transaksi bank baru di Gmail dan catat ke Sheets."""
    global _terakhir_poll_mono
    if not gmail_tersedia():
        return None

    interval_detik = max(60, int(getattr(config, 'GMAIL_POLL_INTERVAL_MENIT', 3) or 3) * 60)
    mono_kini = _waktu_mono()
    if not paksa and _terakhir_poll_mono > 0 and (mono_kini - _terakhir_poll_mono) < interval_detik:
        return None

    if not _lock_poll_gmail.acquire(blocking=False):
        return None
    try:
        _terakhir_poll_mono = mono_kini
        layanan = _dapatkan_layanan_gmail()
        if layanan is None:
            return None

        kini = sekarang()
        kini_iso = kini.isoformat(timespec='seconds')

        def inisialisasi_atau_baca(state):
            if not state['mulai_sejak']:
                # Toleransi 2 menit mundur agar email yang baru saja masuk saat setup tetap tertangkap
                awal = kini - timedelta(minutes=2)
                state['mulai_sejak'] = awal.isoformat(timespec='seconds')
            return dict(state), set(state['processed_ids'])

        state_snap, sudah_ids = ubah_gmail_sync(inisialisasi_atau_baca)
        try:
            mulai_dt = datetime.fromisoformat(state_snap['mulai_sejak'])
            if mulai_dt.tzinfo is None:
                mulai_dt = mulai_dt.replace(tzinfo=WIB)
        except ValueError:
            mulai_dt = kini - timedelta(minutes=2)

        query = _bangun_query_gmail()
        res_list = layanan.users().messages().list(
            userId='me', q=query, maxResults=batas_pesan,
        ).execute()
        kandidat = list(reversed(res_list.get('messages') or []))

        baru_selesai = []
        pesan_keluar = []

        for item in kandidat:
            mid = str(item.get('id') or '').strip()
            if not mid or mid in sudah_ids:
                continue
            try:
                msg = layanan.users().messages().get(userId='me', id=mid, format='full').execute()
                waktu_email = _waktu_email_wib(msg)
                if waktu_email < mulai_dt:
                    baru_selesai.append(mid)
                    sudah_ids.add(mid)
                    continue

                payload = msg.get('payload') or {}
                headers = payload.get('headers') or []
                pengirim = _ambil_header(headers, 'From')
                subjek = _ambil_header(headers, 'Subject')
                isi = ekstrak_teks_email(payload)

                tx = parse_email_bank(pengirim, subjek, isi)
                if tx:
                    laporan = catat_transaksi_email(tx, waktu_email=waktu_email, msg_id=mid)
                    if laporan:
                        pesan_keluar.append(laporan)
                baru_selesai.append(mid)
                sudah_ids.add(mid)
            except TabTidakAda as e:
                pesan_keluar.append(
                    f'⚠️ Email bank terdeteksi, tetapi tab bulan "{e}" belum ada di spreadsheet.'
                )
            except GAGAL_JARINGAN:
                raise
            except Exception as e:
                traceback.print_exc()
                print(f'[gmail] Gagal memproses email {mid}: {type(e).__name__}: {e}')
                if type(e).__name__ == 'TabelPenuh':
                    pesan_keluar.append(
                        f'⚠️ Email bank terdeteksi, tetapi tabel {e} bulan ini sudah penuh (baris 10-31).'
                    )

        def simpan_state_akhir(state):
            for mid in baru_selesai:
                if mid not in state['processed_ids']:
                    state['processed_ids'].append(mid)
            state['last_poll'] = kini_iso

        ubah_gmail_sync(simpan_state_akhir)
        return '\n\n'.join(pesan_keluar) if pesan_keluar else None
    except Exception:
        traceback.print_exc()
        # Saat jaringan gagal, coba lagi dalam 60 detik (bukan menunggu interval penuh)
        _terakhir_poll_mono = mono_kini - max(0, interval_detik - 60)
        return None
    finally:
        _lock_poll_gmail.release()
