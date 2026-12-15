import functools
import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone

import gspread
import requests
from google.auth.exceptions import TransportError
from gspread.exceptions import APIError, WorksheetNotFound
from gspread.utils import a1_to_rowcol

from config import SHEET_ID
from google_akses import muat_kunci

WIB = timezone(timedelta(hours=7))

# Nama tab bulan di spreadsheet. Harus sama persis dengan nama tab
# (di spreadsheetmu: Agustus, September, Oktober, dst).
BULAN = ['Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni', 'Juli',
         'Agustus', 'September', 'Oktober', 'November', 'Desember']

# Posisi tabel pengeluaran di tab bulanan.
# Nama tabel -> (kolom nama barang, kolom nilai). Kolom Date ada di tengahnya.
KATEGORI = {
    'Jajan': ('B', 'D'),
    'Alat': ('G', 'I'),
    'Mingguan&Bulanan': ('K', 'M'),
    'Hiburan': ('P', 'R'),
}
BARIS_AWAL = 36     # baris data pertama tabel pengeluaran (baris 35 = TOTAL)
BARIS_AKHIR = 1000  # batas bawah saat membaca data (sesuai rumus SUM D36:D1000 di sheet)
BARIS_TOTAL = BARIS_AWAL - 1   # baris TOTAL tiap tabel pengeluaran, dibaca oleh /rekap

# Tabel Pemasukan (kolom B-D: Source/Date/Nilai).
PEMASUKAN_BARIS_AWAL = 10    # baris 9 = "Sisa Bulanan", jangan ditimpa
PEMASUKAN_BARIS_AKHIR = 31   # batas rumus saldo BNI & Mandiri (B10:B31)

# Tabel Pemasukan Bank (kolom T-V: Source/Date/Nilai).
PEMASUKAN_BANK_BARIS_AWAL = 10
PEMASUKAN_BANK_BARIS_AKHIR = 31

# Dua blok angka yang dibaca /saldo: label di kolom kiri, nilai di kolom kanan.
# Kalau tabelnya bergeser, cukup ubah dua baris ini.
RENTANG_HASIL_AKHIR = 'G9:H12'   # Pemasukan, Pengeluaran, Sisa Uang
RENTANG_SALDO_BANK = 'K9:L12'    # Total, BNI, Mandiri

# Riwayat catatan untuk /undo. Disimpan di file supaya tetap ada
# walaupun bot dimatikan, dan hanya menyimpan RIWAYAT_MAKS catatan terakhir.
_DIREKTORI = os.path.dirname(os.path.abspath(__file__))
RIWAYAT_FILE = os.path.join(_DIREKTORI, 'riwayat.json')
RIWAYAT_MAKS = 20

# Status kecil yang harus selamat dari restart bot. Sekarang isinya tanggal terakhir
# pengingat "belum catat pengeluaran" dicek, supaya tidak terkirim dua kali sehari.
STATUS_FILE = os.path.join(_DIREKTORI, 'status.json')

# Pengaturan yang diubah lewat chat (daftar pintasan dan batas bulanan per kategori).
PENGATURAN_FILE = os.path.join(_DIREKTORI, 'pengaturan.json')

# Daftar /deadline beserta tingkat pengingat yang sudah terkirim untuk masing-masing.
DEADLINE_FILE = os.path.join(_DIREKTORI, 'deadline.json')

# Daftar pengingat cepat sekali jalan (/ingatkan).
PENGINGAT_CEPAT_FILE = os.path.join(_DIREKTORI, 'pengingat_cepat.json')

# Daftar tagihan / pengeluaran rutin bulanan (/tagihan).
TAGIHAN_FILE = os.path.join(_DIREKTORI, 'tagihan.json')

# Draft menunggu konfirmasi (hasil scan struk foto atau transkrip voice note).
KONFIRMASI_FILE = os.path.join(_DIREKTORI, 'konfirmasi.json')

# Daftar deadline tugas yang disinkronkan dari Morgana Companion + antrean outbox selesai.
MORGANA_SYNC_FILE = os.path.join(_DIREKTORI, 'morgana_sync.json')

# State & riwayat sinkronisasi Gmail Bank Monitor (gmail_sync.json).
GMAIL_SYNC_FILE = os.path.join(_DIREKTORI, 'gmail_sync.json')

# Gangguan jaringan sesaat: koneksi di-reset, sinyal HP pindah, timeout, dan sejenisnya.
# Panggilan ke Google yang gagal karena ini aman diulang, sebab semua panggilan di file
# ini idempotent (membaca, menulis ke rentang yang sama persis, atau mengosongkan rentang),
# jadi mengulangnya tidak membuat catatan dobel.
GAGAL_JARINGAN = (TransportError, requests.exceptions.RequestException,
                  ConnectionError, TimeoutError)
JEDA_ULANG = (1, 2, 4)    # detik menunggu sebelum percobaan ke-2, ke-3, dan ke-4


def _layak_diulang(e):
    if isinstance(e, APIError):               # error dari server Google: ulangi hanya kalau 5xx
        return e.response.status_code in (500, 502, 503, 504)
    return isinstance(e, GAGAL_JARINGAN)


def _coba(fungsi, *args, **kwargs):
    """Jalankan satu panggilan ke Google; kalau gagal karena jaringan, ulangi."""
    for jeda in JEDA_ULANG:
        try:
            return fungsi(*args, **kwargs)
        except (APIError,) + GAGAL_JARINGAN as e:
            if not _layak_diulang(e):
                raise
            print('[jaringan] ' + type(e).__name__ + ', mengulang dalam ' + str(jeda) + ' detik')
            time.sleep(jeda)
    return fungsi(*args, **kwargs)            # percobaan terakhir: kalau gagal lagi, errornya naik


class _WsAman:
    """Pembungkus worksheet: setiap panggilan ke Google (col_values, update, get, ...)
    otomatis lewat _coba. Atribut biasa seperti .title diteruskan apa adanya."""

    def __init__(self, ws):
        self._ws = ws

    def __getattr__(self, nama):
        atribut = getattr(self._ws, nama)
        if not callable(atribut):
            return atribut

        def panggil(*args, **kwargs):
            return _coba(atribut, *args, **kwargs)
        return panggil


_kunci_buku = threading.Lock()
_akun = None
_buku = None
_kunci_riwayat = threading.Lock()
_kunci_status = threading.Lock()
_kunci_pengaturan = threading.Lock()
_kunci_deadline = threading.Lock()
_kunci_pengingat_cepat = threading.Lock()
_kunci_tagihan = threading.Lock()
_kunci_konfirmasi = threading.Lock()
_kunci_morgana = threading.Lock()
_kunci_gmail = threading.Lock()


def _dapatkan_buku():
    """Buka koneksi Google Sheets saat pertama kali dibutuhkan (lazy init)."""
    global _akun, _buku
    if _buku is not None:
        return _buku
    with _kunci_buku:
        if _buku is None:
            _akun = gspread.service_account_from_dict(muat_kunci())
            _buku = _coba(_akun.open_by_key, SHEET_ID)
        return _buku


# Satu penulisan ke sheet pada satu waktu. Tanpa ini, dua pesan yang masuk hampir
# bersamaan sama-sama membaca "baris kosong pertama" yang sama, lalu yang kedua menimpa
# yang pertama dan catatan yang pertama hilang. RLock supaya fungsi bertanda kunci ini
# boleh memanggil satu sama lain.
_kunci_tulis = threading.RLock()


def _satu_per_satu(fungsi):
    """Dekorator: jalankan fungsi sambil memegang _kunci_tulis."""
    @functools.wraps(fungsi)
    def bungkus(*args, **kwargs):
        with _kunci_tulis:
            return fungsi(*args, **kwargs)
    return bungkus


class TabTidakAda(Exception):
    """Dilempar kalau ada tab yang tidak ditemukan di spreadsheet."""


class TabelPenuh(Exception):
    """Dilempar kalau sebuah tabel sudah terisi sampai baris terakhir yang dihitung rumus.
    Isi pesannya adalah nama tabelnya, misalnya 'Pemasukan'."""


class RiwayatBerubah(Exception):
    """Dilempar kalau isi sel sudah tidak sama dengan yang ditulis bot,
    jadi /undo tidak berani menghapusnya. Isi pesannya adalah ringkasan catatannya."""


def sekarang():
    return datetime.now(WIB)


def _tanggal(tanggal=None):
    """Teks 'YYYY-MM-DD' untuk `tanggal` (date), atau untuk hari ini kalau kosong."""
    return (tanggal or sekarang().date()).strftime('%Y-%m-%d')


def _tab(nama):
    try:
        return _WsAman(_coba(_dapatkan_buku().worksheet, nama))
    except WorksheetNotFound:
        raise TabTidakAda(nama)


def _tab_bulan():
    """Tab untuk bulan berjalan, misalnya 'Oktober'."""
    return _tab(BULAN[sekarang().month - 1])


def _tab_untuk(tanggal=None):
    """Tab bulan dari `tanggal` (date); kosong berarti bulan berjalan.
    Nama tab hanya berisi bulan tanpa tahun, jadi tahun tidak ikut menentukan tab."""
    if tanggal is None:
        return _tab_bulan()
    return _tab(BULAN[tanggal.month - 1])


def _baris_kosong(ws, kolom):
    """Cari baris pertama yang masih kosong di kolom nama barang."""
    nomor_kolom = a1_to_rowcol(kolom + '1')[1]
    isi = ws.col_values(nomor_kolom)      # isi kolom; indeks 0 = baris 1
    baris = BARIS_AWAL
    while baris <= len(isi) and isi[baris - 1].strip() != '':
        baris += 1
    return baris


def _catat_jejak(jejak, ws, rentang, nama, nominal):
    """Kalau pemanggil menyiapkan daftar jejak, catat apa yang baru ditulis
    (dipakai /undo untuk tahu sel mana yang harus dikosongkan)."""
    if jejak is not None:
        jejak.append({'tab': ws.title, 'rentang': rentang,
                      'nama': str(nama), 'nominal': nominal})


@_satu_per_satu
def simpan_pengeluaran(kategori, nama, nominal, jejak=None, tanggal=None):
    """Tulis satu pengeluaran ke tabel kategori.

    `tanggal` (date) kosong berarti hari ini, di tab bulan ini. Kalau diisi, tanggal
    itu yang ditulis dan barisnya masuk ke tab bulan dari tanggal tersebut.

    Mengembalikan (nama tab, nomor baris) supaya bisa dilaporkan ke pengguna.
    """
    ws = _tab_untuk(tanggal)
    kolom_awal, kolom_akhir = KATEGORI[kategori]
    baris = _baris_kosong(ws, kolom_awal)
    nama_tulis = nama
    if nama and nama[0] in '=+-@':
        nama_tulis = "'" + nama     # cegah teks dibaca sebagai rumus
    rentang = f'{kolom_awal}{baris}:{kolom_akhir}{baris}'
    # raw=False: tanggal '2026-10-13' dibaca Sheets sebagai tanggal asli,
    # dan formatnya mengikuti format sel (misalnya 13/10/2026).
    ws.update(range_name=rentang,
              values=[[nama_tulis, _tanggal(tanggal), nominal]], raw=False)
    _catat_jejak(jejak, ws, rentang, nama, nominal)
    return ws.title, baris


def _cari_baris_kosong_tabel(ws, kolom_awal, baris_awal, baris_akhir, jumlah=1, nama_tabel='Pemasukan'):
    """Cari `jumlah` baris kosong pertama di rentang [baris_awal, baris_akhir].
    Melempar TabelPenuh(nama_tabel) kalau baris kosong tidak cukup."""
    nomor_kolom = a1_to_rowcol(kolom_awal + '1')[1]
    isi = ws.col_values(nomor_kolom)      # indeks 0 = baris 1; sel kosong = ''
    kosong = []
    for baris in range(baris_awal, baris_akhir + 1):
        if baris > len(isi) or isi[baris - 1].strip() == '':
            kosong.append(baris)
            if len(kosong) == jumlah:
                return kosong
    raise TabelPenuh(nama_tabel)


def _aman_teks_sel(nama):
    if nama and nama[0] in '=+-@':
        return "'" + nama                 # cegah teks dibaca sebagai rumus di Google Sheets
    return nama


@_satu_per_satu
def _tulis_baris_tabel(ws, kolom_awal, kolom_akhir, baris, nama, nominal, jejak, tanggal=None):
    rentang = f'{kolom_awal}{baris}:{kolom_akhir}{baris}'
    ws.update(range_name=rentang,
              values=[[_aman_teks_sel(nama), _tanggal(tanggal), nominal]], raw=False)
    _catat_jejak(jejak, ws, rentang, nama, nominal)
    return baris


@_satu_per_satu
def _tulis_ke_tabel(ws, kolom_awal, kolom_akhir, baris_awal, baris_akhir,
                    nama_tabel, nama, nominal, jejak, tanggal=None):
    """Isi baris kosong pertama di tabel (nama / tanggal / nominal).
    `tanggal` (date) kosong berarti hari ini."""
    baris = _cari_baris_kosong_tabel(ws, kolom_awal, baris_awal, baris_akhir,
                                     jumlah=1, nama_tabel=nama_tabel)[0]
    return _tulis_baris_tabel(ws, kolom_awal, kolom_akhir, baris, nama, nominal,
                              jejak, tanggal=tanggal)


def simpan_pemasukan(sumber, nominal, jejak=None, tanggal=None):
    """Tulis satu baris ke tabel Pemasukan (B-D). `tanggal` (date) kosong berarti
    hari ini di tab bulan ini; kalau diisi, tab dan tanggalnya mengikuti tanggal itu.

    Mengembalikan (nama tab, nomor baris).
    """
    ws = _tab_untuk(tanggal)                     # melempar TabTidakAda kalau tab belum ada
    baris = _tulis_ke_tabel(ws, 'B', 'D', PEMASUKAN_BARIS_AWAL, PEMASUKAN_BARIS_AKHIR,
                            'Pemasukan', sumber, nominal, jejak, tanggal=tanggal)
    return ws.title, baris


@_satu_per_satu
def tambah_pemasukan(sumber, nominal, jejak=None, tanggal=None):
    """Tambahkan `nominal` ke baris `sumber` di tabel Pemasukan (misalnya 'QRIS BNI').

    Satu baris per sumber per bulan, jadi pembayaran QRIS yang banyak tidak menghabiskan
    tabel. Kalau di tab itu belum ada baris untuk sumber tersebut, baris baru dibuat
    (tanggalnya tanggal pencatatan pertama). Kalau ada beberapa baris dengan sumber yang
    sama, yang paling atas yang ditambah.

    `tanggal` (date) kosong berarti hari ini di tab bulan ini.
    Mengembalikan (nama tab, nomor baris, total semua baris sumber itu di tab ini).
    """
    ws = _tab_untuk(tanggal)
    isi = ws.get(f'B{PEMASUKAN_BARIS_AWAL}:D{PEMASUKAN_BARIS_AKHIR}',
                 value_render_option='UNFORMATTED_VALUE')
    cocok = []                                   # (nomor baris, nama di sel, nilai) sumber ini
    for i, baris in enumerate(isi):
        if (len(baris) >= 3 and str(baris[0]).strip().lower() == sumber.lower()
                and _angka(baris[2])):
            nilai = int(baris[2]) if float(baris[2]).is_integer() else baris[2]
            cocok.append((PEMASUKAN_BARIS_AWAL + i, str(baris[0]).strip(), nilai))
    if not cocok:
        baris_baru = _tulis_ke_tabel(ws, 'B', 'D', PEMASUKAN_BARIS_AWAL, PEMASUKAN_BARIS_AKHIR,
                                     'Pemasukan', sumber, nominal, jejak, tanggal=tanggal)
        return ws.title, baris_baru, nominal
    nomor, nama_sel, lama = cocok[0]
    baru = lama + nominal
    ws.update(range_name=f'D{nomor}', values=[[baru]], raw=False)
    if jejak is not None:
        # 'sebelum' = nilai sebelum ditambah: /undo mengembalikan nilainya, bukan mengosongkan baris.
        jejak.append({'tab': ws.title, 'rentang': f'B{nomor}:D{nomor}', 'nama': nama_sel,
                      'nominal': baru, 'sebelum': lama, 'jenis': 'tambah'})
    return ws.title, nomor, sum(n for _, _, n in cocok) + nominal


def simpan_pemasukan_bank(bank, nominal, jejak=None, tanggal=None):
    """Tulis satu baris ke tabel Pemasukan Bank (T-V), misalnya bank='BNI' atau 'BNI - gaji'.
    `tanggal` (date) kosong berarti hari ini di tab bulan ini.

    Mengembalikan (nama tab, nomor baris).
    """
    ws = _tab_untuk(tanggal)
    baris = _tulis_ke_tabel(ws, 'T', 'V', PEMASUKAN_BANK_BARIS_AWAL, PEMASUKAN_BANK_BARIS_AKHIR,
                            'Pemasukan Bank', bank, nominal, jejak, tanggal=tanggal)
    return ws.title, baris


@_satu_per_satu
def simpan_transfer(asal, tujuan, nominal, catatan='', jejak=None, tanggal=None):
    """Catat transfer antar dompet ('BNI', 'Mandiri', 'Tunai') sesuai rumus Monthly_Budget:
    - BNI/Mandiri -> Tunai : 1 baris 'Tarik Uang <Bank>' (+nominal) di Pemasukan (B-D).
    - Tunai -> BNI/Mandiri : 1 baris 'Setor Tunai' (-nominal) di Pemasukan (B-D) dan
                             1 baris '<Bank> (setor tunai)' (+nominal) di Pemasukan Bank (T-V).
    - BNI <-> Mandiri      : 2 baris di Pemasukan Bank (T-V):
                             '<Asal> (tf keluar)' (-nominal) dan '<Tujuan> (tf masuk)' (+nominal).

    Kapasitas baris dicek lebih dulu supaya tidak pernah tertulis setengah.
    Mengembalikan (nama tab, daftar_baris), dengan tiap item (nama_tabel, nomor_baris, label, nilai).
    """
    ws = _tab_untuk(tanggal)
    ekstra = (' - ' + catatan.strip()) if catatan and catatan.strip() else ''

    if asal in ('BNI', 'Mandiri') and tujuan == 'Tunai':
        label = 'Tarik Uang ' + asal + ekstra
        baris = _cari_baris_kosong_tabel(ws, 'B', PEMASUKAN_BARIS_AWAL, PEMASUKAN_BARIS_AKHIR,
                                         jumlah=1, nama_tabel='Pemasukan')[0]
        _tulis_baris_tabel(ws, 'B', 'D', baris, label, nominal, jejak, tanggal=tanggal)
        return ws.title, [('Pemasukan', baris, label, nominal)]

    if asal == 'Tunai' and tujuan in ('BNI', 'Mandiri'):
        # Pastikan kedua tabel masih punya ruang sebelum menulis baris pertama.
        baris_tunai = _cari_baris_kosong_tabel(
            ws, 'B', PEMASUKAN_BARIS_AWAL, PEMASUKAN_BARIS_AKHIR,
            jumlah=1, nama_tabel='Pemasukan')[0]
        baris_bank = _cari_baris_kosong_tabel(
            ws, 'T', PEMASUKAN_BANK_BARIS_AWAL, PEMASUKAN_BANK_BARIS_AKHIR,
            jumlah=1, nama_tabel='Pemasukan Bank')[0]
        label_tunai = 'Setor Tunai' + ekstra
        label_bank = tujuan + ' (setor tunai' + ekstra + ')'
        _tulis_baris_tabel(ws, 'B', 'D', baris_tunai, label_tunai, -nominal, jejak, tanggal=tanggal)
        _tulis_baris_tabel(ws, 'T', 'V', baris_bank, label_bank, nominal, jejak, tanggal=tanggal)
        return ws.title, [
            ('Pemasukan', baris_tunai, label_tunai, -nominal),
            ('Pemasukan Bank', baris_bank, label_bank, nominal),
        ]

    if asal in ('BNI', 'Mandiri') and tujuan in ('BNI', 'Mandiri') and asal != tujuan:
        # Pastikan Pemasukan Bank punya minimal 2 baris kosong sekaligus.
        baris_keluar, baris_masuk = _cari_baris_kosong_tabel(
            ws, 'T', PEMASUKAN_BANK_BARIS_AWAL, PEMASUKAN_BANK_BARIS_AKHIR,
            jumlah=2, nama_tabel='Pemasukan Bank')
        label_keluar = asal + ' (tf keluar' + ekstra + ')'
        label_masuk = tujuan + ' (tf masuk' + ekstra + ')'
        _tulis_baris_tabel(ws, 'T', 'V', baris_keluar, label_keluar, -nominal, jejak, tanggal=tanggal)
        _tulis_baris_tabel(ws, 'T', 'V', baris_masuk, label_masuk, nominal, jejak, tanggal=tanggal)
        return ws.title, [
            ('Pemasukan Bank', baris_keluar, label_keluar, -nominal),
            ('Pemasukan Bank', baris_masuk, label_masuk, nominal),
        ]

    raise ValueError('Pasangan dompet transfer tidak valid: ' + str(asal) + ' -> ' + str(tujuan))


def ambil_saldo():
    """Baca angka ringkasan dari tab bulan ini.

    Mengembalikan (nama tab, {label: nilai}), misalnya
    {'Pemasukan': 2054700, 'Sisa Uang': 235000, 'BNI': 808489, 'Mandiri': 21286, ...}.
    """
    ws = _tab_bulan()
    blok = ws.batch_get([RENTANG_HASIL_AKHIR, RENTANG_SALDO_BANK],
                        value_render_option='UNFORMATTED_VALUE')
    hasil = {}
    for isi in blok:
        for baris in isi:
            # hanya baris "label | angka"; baris judul ("Total | Nilai") terlewati
            if len(baris) >= 2 and isinstance(baris[1], (int, float)):
                hasil[str(baris[0]).strip()] = baris[1]
    return ws.title, hasil


def _tanggal_dari_sel(sel):
    """Isi sel tanggal -> date, atau None kalau tidak terbaca.

    Sel bisa berisi angka (kalau berformat tanggal, Google Sheets menyimpannya sebagai jumlah
    hari sejak 30/12/1899) atau teks seperti '2026-10-30' dan '30/10/2026' (kalau kolomnya
    berformat teks biasa, tanggal yang ditulis bot tetap berupa teks). Keduanya dikenali.
    """
    if isinstance(sel, bool):
        return None
    if isinstance(sel, (int, float)):
        try:
            return date(1899, 12, 30) + timedelta(days=int(sel))
        except (OverflowError, ValueError):
            return None
    if isinstance(sel, str):
        for pola in ('%Y-%m-%d', '%d/%m/%Y'):
            try:
                return datetime.strptime(sel.strip(), pola).date()
            except ValueError:
                pass
    return None


def ambil_semua_pengeluaran(nama_tab=None):
    """Daftar semua pengeluaran di tab `nama_tab` (atau tab bulan ini jika None):
    [(kategori, nama barang, tanggal_date_atau_None, nilai_int, nomor_baris), ...]."""
    ws = _tab_bulan() if nama_tab is None else _tab(nama_tab)
    rentang = [f'{a}{BARIS_AWAL}:{b}{BARIS_AKHIR}' for a, b in KATEGORI.values()]
    hasil = ws.batch_get(rentang, value_render_option='UNFORMATTED_VALUE')
    daftar = []
    for kategori, blok in zip(KATEGORI, hasil):
        for indeks, baris in enumerate(blok):
            nama, tgl, nilai = (list(baris) + ['', '', ''])[:3]
            nama_str = str(nama).strip()
            if not nama_str and not _angka(nilai):
                continue
            try:
                nilai_int = int(round(float(nilai)))
            except (TypeError, ValueError):
                continue
            daftar.append((kategori, nama_str, _tanggal_dari_sel(tgl), nilai_int, BARIS_AWAL + indeks))
    return daftar


def ambil_pengeluaran_hari_ini():
    """Daftar (kategori, nama barang, nilai) untuk hari ini dari semua tabel."""
    hari_ini = sekarang().date()
    return [(kategori, nama, nilai)
            for kategori, nama, tgl, nilai, _ in ambil_semua_pengeluaran()
            if tgl == hari_ini]


def nama_bulan(mundur=0):
    """Nama tab bulan berjalan. mundur=1 berarti bulan lalu."""
    return BULAN[(sekarang().month - 1 - mundur) % 12]


def _angka(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def ambil_total_kategori(nama_tab):
    """Total tiap tabel pengeluaran di tab `nama_tab`, dibaca dari baris TOTAL.

    Mengembalikan {'Jajan': 420000, 'Alat': 0, ...}. Kalau sel TOTAL kosong atau
    bukan angka, totalnya dijumlahkan dari baris datanya.
    Melempar TabTidakAda kalau tabnya tidak ada.
    """
    ws = _tab(nama_tab)
    rentang = [f'{b}{BARIS_TOTAL}:{b}{BARIS_AKHIR}' for _, b in KATEGORI.values()]
    hasil = ws.batch_get(rentang, value_render_option='UNFORMATTED_VALUE')
    total = {}
    for kategori, blok in zip(KATEGORI, hasil):
        # satu nilai per baris; elemen pertama = baris TOTAL
        sel = [baris[0] if baris else '' for baris in blok]
        if sel and _angka(sel[0]):
            nilai = sel[0]
        else:
            nilai = sum(x for x in sel[1:] if _angka(x))
        total[kategori] = int(round(nilai))
    return total


# ---------------------------------------------------------------------------
# Status pengingat
# ---------------------------------------------------------------------------

def _baca_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _tulis_json_atomik(path, data):
    sementara = path + '.tmp'
    with open(sementara, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(sementara, path)


def _baca_status():
    return _baca_json(STATUS_FILE)


def pengingat_sudah_dicek(tanggal):
    """True kalau pengingat pengeluaran untuk `tanggal` ('2026-10-24') sudah ditangani."""
    with _kunci_status:
        return _baca_status().get('pengingat_pengeluaran') == tanggal


def tandai_pengingat_dicek(tanggal):
    with _kunci_status:
        status = _baca_status()
        status['pengingat_pengeluaran'] = tanggal
        _tulis_json_atomik(STATUS_FILE, status)


def status_sudah(kunci, tanggal):
    """True kalau status `kunci` (misalnya 'pesan_pagi') sudah ditandai untuk `tanggal`."""
    with _kunci_status:
        return _baca_status().get(kunci) == tanggal


def status_tandai(kunci, tanggal):
    with _kunci_status:
        status = _baca_status()
        status[kunci] = tanggal
        _tulis_json_atomik(STATUS_FILE, status)


# ---------------------------------------------------------------------------
# Daftar deadline, pengingat cepat, dan tagihan rutin
# ---------------------------------------------------------------------------

def _ubah_daftar_json(path, kunci_lock, ubah):
    with kunci_lock:
        data = _baca_json(path)
        daftar = data.get('daftar', [])
        sebelum = json.dumps(daftar, ensure_ascii=False, sort_keys=True)
        hasil = ubah(daftar)
        if json.dumps(daftar, ensure_ascii=False, sort_keys=True) != sebelum:
            data['daftar'] = daftar
            _tulis_json_atomik(path, data)
        return hasil


def baca_deadline():
    """Daftar deadline: [{'judul': ..., 'waktu': '2026-10-30T23:59:00+07:00',
    'terkirim': ['h3'], 'calendar_event_ids': [...]}, ...]. Hanya untuk dibaca;
    ubah lewat ubah_deadline."""
    with _kunci_deadline:
        return list(_baca_json(DEADLINE_FILE).get('daftar', []))


def ubah_deadline(ubah):
    """Baca daftar deadline, jalankan ubah(daftar) (boleh mengubah daftar di tempat),
    lalu simpan kalau isinya berubah. Mengembalikan apa yang dikembalikan ubah().
    Ditulis ke file sementara dulu lalu ditukar, supaya file tidak rusak kalau bot mati."""
    return _ubah_daftar_json(DEADLINE_FILE, _kunci_deadline, ubah)


def baca_pengingat_cepat():
    """Daftar pengingat cepat: [{'pesan': ..., 'waktu': '2026-10-30T21:00:00+07:00'}, ...]."""
    with _kunci_pengingat_cepat:
        return list(_baca_json(PENGINGAT_CEPAT_FILE).get('daftar', []))


def ubah_pengingat_cepat(ubah):
    """Ubah daftar pengingat cepat secara atomik."""
    return _ubah_daftar_json(PENGINGAT_CEPAT_FILE, _kunci_pengingat_cepat, ubah)


def baca_tagihan():
    """Daftar tagihan / pengeluaran rutin bulanan."""
    with _kunci_tagihan:
        return list(_baca_json(TAGIHAN_FILE).get('daftar', []))


def ubah_tagihan(ubah):
    """Ubah daftar tagihan rutin secara atomik."""
    return _ubah_daftar_json(TAGIHAN_FILE, _kunci_tagihan, ubah)


# ---------------------------------------------------------------------------
# Sinkronisasi tugas Morgana Companion via Google Sheets (morgana_sync.json)
# ---------------------------------------------------------------------------

def _normalisasi_morgana_state(data):
    if not isinstance(data, dict):
        data = {}
    tasks = data.get('tasks')
    selesai_wa = data.get('selesai_wa')
    return {
        'tasks': list(tasks) if isinstance(tasks, list) else [],
        'selesai_wa': dict(selesai_wa) if isinstance(selesai_wa, dict) else {},
        'last_sync': str(data.get('last_sync') or ''),
    }


def baca_morgana_sync():
    """Salinan state sinkronisasi Morgana: {'tasks': [...], 'selesai_wa': {...}, 'last_sync': str}."""
    with _kunci_morgana:
        state = _normalisasi_morgana_state(_baca_json(MORGANA_SYNC_FILE))
        return {
            'tasks': [dict(t) for t in state['tasks'] if isinstance(t, dict)],
            'selesai_wa': dict(state['selesai_wa']),
            'last_sync': state['last_sync'],
        }


def ubah_morgana_sync(ubah):
    """Baca state sinkronisasi Morgana, jalankan ubah(state) di tempat, lalu simpan
    secara atomik jika isinya berubah. Mengembalikan nilai balik ubah(state)."""
    with _kunci_morgana:
        state = _normalisasi_morgana_state(_baca_json(MORGANA_SYNC_FILE))
        sebelum = json.dumps(state, ensure_ascii=False, sort_keys=True)
        hasil = ubah(state)
        if json.dumps(state, ensure_ascii=False, sort_keys=True) != sebelum:
            _tulis_json_atomik(MORGANA_SYNC_FILE, state)
        return hasil


def ambil_tugas_morgana_sheet(nama_tab='Morgana'):
    """Baca daftar deadline tugas dari tab `nama_tab` di Google Sheet utama (SHEET_ID).

    Mengembalikan list[dict] jika tab tersedia, atau None jika tab belum dibuat.
    Kolom header yang didukung: id, title, deadline, priority, stat, updated_at.
    """
    if not SHEET_ID:
        return None
    try:
        ws = _tab(nama_tab)
    except TabTidakAda:
        return None
    baris_semua = ws.get_all_values()
    if not baris_semua:
        return []

    header = [str(c).strip().lower() for c in baris_semua[0]]
    peta = {nama: idx for idx, nama in enumerate(header) if nama}
    mulai = 1 if ('title' in peta and 'deadline' in peta) else 0

    def _kolom(row, nama, posisi_bawaan):
        idx = peta.get(nama, posisi_bawaan) if mulai == 1 else posisi_bawaan
        return str(row[idx]).strip() if idx < len(row) else ''

    hasil = []
    for row in baris_semua[mulai:]:
        if not any(str(c).strip() for c in row):
            continue
        tid = _kolom(row, 'id', 0)
        title = _kolom(row, 'title', 1)
        deadline = _kolom(row, 'deadline', 2)
        if not tid or not title or not deadline:
            continue
        hasil.append({
            'id': tid,
            'title': title,
            'deadline': deadline,
            'priority': _kolom(row, 'priority', 3) or 'normal',
            'stat': _kolom(row, 'stat', 4) or 'proficiency',
            'updated_at': _kolom(row, 'updated_at', 5),
        })
    return hasil


# ---------------------------------------------------------------------------
# Draft menunggu konfirmasi (scan struk / voice note)
# ---------------------------------------------------------------------------

def ambil_konfirmasi(pengirim):
    """Baca draft konfirmasi milik `pengirim`, atau None kalau tidak ada."""
    with _kunci_konfirmasi:
        return _baca_json(KONFIRMASI_FILE).get(str(pengirim))


def simpan_konfirmasi(pengirim, draft):
    """Simpan draft konfirmasi milik `pengirim` secara atomik."""
    with _kunci_konfirmasi:
        data = _baca_json(KONFIRMASI_FILE)
        data[str(pengirim)] = draft
        _tulis_json_atomik(KONFIRMASI_FILE, data)


def hapus_konfirmasi(pengirim):
    """Hapus draft konfirmasi milik `pengirim` jika ada."""
    with _kunci_konfirmasi:
        data = _baca_json(KONFIRMASI_FILE)
        if str(pengirim) in data:
            del data[str(pengirim)]
            _tulis_json_atomik(KONFIRMASI_FILE, data)


# ---------------------------------------------------------------------------
# Pengaturan yang diubah lewat chat
# ---------------------------------------------------------------------------

def baca_pengaturan(kunci):
    """Nilai pengaturan `kunci` ('pintasan' atau 'batas'), atau None kalau belum
    pernah disimpan."""
    with _kunci_pengaturan:
        return _baca_json(PENGATURAN_FILE).get(kunci)


def tulis_pengaturan(kunci, nilai):
    """Simpan `nilai` untuk `kunci`, pengaturan lain tidak disentuh. Ditulis ke file
    sementara dulu lalu ditukar, supaya file tidak rusak kalau bot mati di tengah."""
    with _kunci_pengaturan:
        data = _baca_json(PENGATURAN_FILE)
        data[kunci] = nilai
        _tulis_json_atomik(PENGATURAN_FILE, data)


# ---------------------------------------------------------------------------
# Riwayat untuk /undo
# ---------------------------------------------------------------------------

def _baca_riwayat():
    try:
        with open(RIWAYAT_FILE, encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _tulis_riwayat(daftar):
    with open(RIWAYAT_FILE, 'w', encoding='utf-8') as f:
        json.dump(daftar[-RIWAYAT_MAKS:], f, ensure_ascii=False, indent=1)


def simpan_riwayat(ringkasan, jejak):
    """Simpan satu catatan (bisa terdiri dari beberapa sel) supaya bisa dibatalkan."""
    with _kunci_riwayat:
        daftar = _baca_riwayat()
        daftar.append({'waktu': sekarang().isoformat(timespec='seconds'),
                       'ringkasan': ringkasan,
                       'tulisan': jejak})
        _tulis_riwayat(daftar)


def ambil_riwayat(jumlah):
    """`jumlah` catatan terakhir, yang terbaru di depan: [{'waktu', 'ringkasan', 'tulisan'}].
    Urutannya sama dengan urutan /undo membatalkan."""
    with _kunci_riwayat:
        daftar = _baca_riwayat()
    return daftar[::-1][:jumlah]


def _sel_masih_sama(ws, tulisan):
    """True kalau isi sel masih sama dengan yang ditulis bot (nama dan nominal)."""
    sel = ws.get(tulisan['rentang'], value_render_option='UNFORMATTED_VALUE')
    nilai = list(sel[0]) if sel else []
    if len(nilai) < 3:
        return False
    try:
        # tanda ' di depan hanya penanda "ini teks" dari simpan_pengeluaran, abaikan saat membandingkan
        nama_sel = str(nilai[0]).strip().lstrip("'").lower()
        nama_tulis = tulisan['nama'].strip().lstrip("'").lower()
        return nama_sel == nama_tulis and float(nilai[2]) == float(tulisan['nominal'])
    except (TypeError, ValueError):
        return False


def _sel_kosong(ws, tulisan):
    sel = ws.get(tulisan['rentang'], value_render_option='UNFORMATTED_VALUE')
    return not any(str(x).strip() for baris in sel for x in baris)


@_satu_per_satu
def batalkan_terakhir():
    """Kosongkan sel-sel dari catatan terakhir.

    Mengembalikan (ringkasan, waktu) catatan yang dibatalkan, atau None kalau
    riwayat kosong. Melempar RiwayatBerubah kalau isi sel sudah berbeda dari yang
    ditulis bot (misalnya kamu sudah mengeditnya); catatan itu tetap dikeluarkan
    dari riwayat, tapi selnya tidak disentuh.
    """
    with _kunci_riwayat:
        daftar = _baca_riwayat()
        if not daftar:
            return None
        entri = daftar[-1]

        # Cek semuanya dulu; hapus hanya kalau semua sel aman.
        yang_dihapus = []                 # (ws, rentang, nilai sebelum ditambah atau None)
        aman = True
        for t in entri['tulisan']:
            ws = _tab(t['tab'])
            if _sel_kosong(ws, t):
                continue                  # sudah dikosongkan manual
            if _sel_masih_sama(ws, t):
                yang_dihapus.append((ws, t['rentang'], t.get('sebelum')))
            else:
                aman = False
                break

        if aman:
            for ws, rentang, sebelum in yang_dihapus:
                if sebelum is None:
                    ws.batch_clear([rentang])     # hanya isi, format sel tetap
                else:
                    # catatan ini hanya menambah nilai di baris yang sudah ada (tambah_pemasukan):
                    # kembalikan nilainya, jangan hapus barisnya.
                    ws.update(range_name=rentang.split(':')[1], values=[[sebelum]], raw=False)

        _tulis_riwayat(daftar[:-1])           # keluarkan dari riwayat
        if not aman:
            raise RiwayatBerubah(entri['ringkasan'])
        return entri['ringkasan'], entri['waktu']


# ---------------------------------------------------------------------------
# Gmail Bank Monitor state, deduplikasi riwayat, dan koreksi kategori
# ---------------------------------------------------------------------------

def _normalisasi_gmail_state(data):
    if not isinstance(data, dict):
        data = {}
    processed = data.get('processed_ids')
    entries = data.get('entries')
    try:
        next_seq = max(1, int(data.get('next_seq') or 1))
    except (TypeError, ValueError):
        next_seq = 1
    return {
        'processed_ids': [str(x) for x in processed if str(x).strip()][-500:] if isinstance(processed, list) else [],
        'mulai_sejak': str(data.get('mulai_sejak') or ''),
        'last_poll': str(data.get('last_poll') or ''),
        'entries': [dict(e) for e in entries if isinstance(e, dict)][-50:] if isinstance(entries, list) else [],
        'next_seq': next_seq,
    }


def baca_gmail_sync():
    """Salinan state Gmail Bank Monitor."""
    with _kunci_gmail:
        return _normalisasi_gmail_state(_baca_json(GMAIL_SYNC_FILE))


def ubah_gmail_sync(ubah):
    """Baca state Gmail Bank Monitor, jalankan ubah(state), dan simpan secara atomik jika berubah."""
    with _kunci_gmail:
        state = _normalisasi_gmail_state(_baca_json(GMAIL_SYNC_FILE))
        sebelum = json.dumps(state, ensure_ascii=False, sort_keys=True)
        hasil = ubah(state)
        state['processed_ids'] = state['processed_ids'][-500:]
        state['entries'] = state['entries'][-50:]
        if json.dumps(state, ensure_ascii=False, sort_keys=True) != sebelum:
            _tulis_json_atomik(GMAIL_SYNC_FILE, state)
        return hasil


def _cocok_jenis_riwayat(tulisan, ringkasan_low, jenis):
    if not jenis:
        return True
    if jenis == 'pemasukan_bank':
        return any(str(t.get('rentang', '')).upper().startswith('T') for t in tulisan)
    if jenis == 'tarik_tunai':
        return 'tarik' in ringkasan_low or any('tarik uang' in str(t.get('nama', '')).lower() for t in tulisan)
    # qris_debit / transfer_keluar -> pengeluaran dari rekening bank
    ada_pengeluaran = any(
        any(str(t.get('rentang', '')).upper().startswith(col) for col, _ in KATEGORI.values())
        for t in tulisan
    )
    return ada_pengeluaran or 'qris' in ringkasan_low


def cari_kemiripan_riwayat(bank, nominal, waktu_ref=None, jenis=None, toleransi_menit=30):
    """Kembalikan ringkasan entri riwayat yang mirip (bank & nominal sama dalam +/-30 menit), atau None."""
    try:
        nominal_int = int(round(float(nominal)))
    except (TypeError, ValueError):
        return None
    if nominal_int <= 0:
        return None
    ref = waktu_ref or sekarang()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=WIB)
    else:
        ref = ref.astimezone(WIB)
    bank_low = (bank or '').strip().lower()
    batas_detik = max(1, int(toleransi_menit)) * 60

    with _kunci_riwayat:
        daftar = _baca_riwayat()

    for entri in reversed(daftar):
        try:
            wt = datetime.fromisoformat(str(entri.get('waktu') or ''))
        except ValueError:
            continue
        if wt.tzinfo is None:
            wt = wt.replace(tzinfo=WIB)
        else:
            wt = wt.astimezone(WIB)
        if abs((ref - wt).total_seconds()) > batas_detik:
            continue

        tulisan = entri.get('tulisan') or []
        ringkasan = str(entri.get('ringkasan') or '')
        gabungan = (ringkasan + ' ' + ' '.join(str(t.get('nama', '')) for t in tulisan)).lower()
        if bank_low and bank_low not in gabungan:
            continue
        if not _cocok_jenis_riwayat(tulisan, ringkasan.lower(), jenis):
            continue

        for t in tulisan:
            try:
                if t.get('jenis') == 'tambah':
                    delta = float(t['nominal']) - float(t.get('sebelum') or 0)
                else:
                    delta = abs(float(t.get('nominal') or 0))
            except (KeyError, TypeError, ValueError):
                continue
            if int(round(delta)) == nominal_int:
                return ringkasan
    return None


def _cari_tulisan_pengeluaran(tulisan):
    """Cari entri tulis milik tabel pengeluaran (salah satu dari 4 kategori KATEGORI)."""
    for idx, t in enumerate(tulisan):
        rentang = str(t.get('rentang') or '').strip().upper()
        m = re.match(r'^([A-Z]+)(\d+):([A-Z]+)(\d+)$', rentang)
        if not m:
            continue
        kol_awal, baris_awal = m.group(1), int(m.group(2))
        if baris_awal < BARIS_AWAL:
            continue
        for kat, (ka, kb) in KATEGORI.items():
            if kol_awal == ka:
                return idx, kat, t
    return None, None, None


@_satu_per_satu
def ubah_kategori_pengeluaran(tulisan, kategori_baru, ringkasan_lama=None, ringkasan_baru=None):
    """Pindahkan baris pengeluaran pada `tulisan` ke `kategori_baru` di sheet yang sama.

    Mengembalikan (tab, kategori_lama, baris_baru, rentang_baru).
    """
    if kategori_baru not in KATEGORI:
        raise ValueError('Kategori tidak valid: ' + str(kategori_baru))
    idx_exp, kat_lama, t_exp = _cari_tulisan_pengeluaran(tulisan)
    if t_exp is None:
        raise ValueError('Catatan ini tidak memiliki baris pengeluaran untuk dikoreksi.')
    if kat_lama == kategori_baru:
        return t_exp['tab'], kat_lama, int(re.search(r'(\d+)$', t_exp['rentang']).group(1)), t_exp['rentang']

    ws = _tab(t_exp['tab'])
    if not _sel_masih_sama(ws, t_exp):
        raise RiwayatBerubah(str(t_exp.get('nama') or ''))

    sel = ws.get(t_exp['rentang'], value_render_option='UNFORMATTED_VALUE')
    nilai_baris = list(sel[0]) if sel else []
    tgl_obj = _tanggal_dari_sel(nilai_baris[1]) if len(nilai_baris) >= 2 else None

    kol_awal, kol_akhir = KATEGORI[kategori_baru]
    baris_baru = _baris_kosong(ws, kol_awal)
    rentang_baru = f'{kol_awal}{baris_baru}:{kol_akhir}{baris_baru}'
    nama_asli = str(t_exp['nama']).lstrip("'")
    nominal = t_exp['nominal']
    ws.update(
        range_name=rentang_baru,
        values=[[_aman_teks_sel(nama_asli), _tanggal(tgl_obj), nominal]],
        raw=False,
    )
    ws.batch_clear([t_exp['rentang']])

    t_baru = {
        'tab': ws.title,
        'rentang': rentang_baru,
        'nama': nama_asli,
        'nominal': nominal,
    }
    rentang_lama = t_exp['rentang']
    tulisan[idx_exp] = t_baru

    with _kunci_riwayat:
        daftar = _baca_riwayat()
        berubah = False
        for entri in reversed(daftar):
            for i, tw in enumerate(entri.get('tulisan') or []):
                if tw.get('tab') == ws.title and tw.get('rentang') == rentang_lama:
                    entri['tulisan'][i] = dict(t_baru)
                    if ringkasan_baru and (not ringkasan_lama or entri.get('ringkasan') == ringkasan_lama):
                        entri['ringkasan'] = ringkasan_baru
                    berubah = True
                    break
            if berubah:
                break
        if berubah:
            _tulis_riwayat(daftar)

    return ws.title, kat_lama, baris_baru, rentang_baru