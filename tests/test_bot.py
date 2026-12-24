"""Pengujian otomatis menyeluruh untuk seluruh fitur Bot WA.

Menjalankan simulasi formula persis seperti Monthly_Budget.xlsx (Hasil Akhir,
Sisa Saldo Bank BNI & Mandiri, tabel Pemasukan, Pemasukan Bank, dan 4 tabel Pengeluaran).
"""
import base64
import os
import re
import sys
import tempfile
import types
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _pasang_stub_jika_perlu():
    """Sediakan stub ringan jika dependensi Google/requests belum terpasang di lingkungan test."""
    if 'requests' not in sys.modules:
        try:
            import requests  # noqa: F401
        except ImportError:
            mod_req = types.ModuleType('requests')
            mod_exc = types.ModuleType('requests.exceptions')

            class RequestException(Exception):
                pass

            class Timeout(RequestException):
                pass

            class ReadTimeout(Timeout):
                pass

            class InvalidURL(RequestException):
                pass

            class MissingSchema(RequestException):
                pass

            class InvalidSchema(RequestException):
                pass

            mod_exc.RequestException = RequestException
            mod_exc.Timeout = Timeout
            mod_exc.ReadTimeout = ReadTimeout
            mod_exc.InvalidURL = InvalidURL
            mod_exc.MissingSchema = MissingSchema
            mod_exc.InvalidSchema = InvalidSchema
            mod_req.exceptions = mod_exc
            mod_req.get = lambda *a, **kw: None
            mod_req.post = lambda *a, **kw: None
            sys.modules['requests'] = mod_req
            sys.modules['requests.exceptions'] = mod_exc

    if 'httplib2' not in sys.modules:
        try:
            import httplib2  # noqa: F401
        except ImportError:
            mod_h = types.ModuleType('httplib2')

            class HttpLib2Error(Exception):
                pass

            mod_h.HttpLib2Error = HttpLib2Error
            sys.modules['httplib2'] = mod_h

    if 'google.auth.exceptions' not in sys.modules or 'google.oauth2.credentials' not in sys.modules:
        try:
            import google.auth.exceptions  # noqa: F401
            import google.auth.transport.requests  # noqa: F401
            import google.oauth2.credentials  # noqa: F401
        except ImportError:
            for nama in ('google', 'google.auth', 'google.auth.exceptions',
                         'google.auth.transport', 'google.auth.transport.requests',
                         'google.oauth2', 'google.oauth2.service_account',
                         'google.oauth2.credentials'):
                sys.modules.setdefault(nama, types.ModuleType(nama))

            class TransportError(Exception):
                pass

            class _FakeCredentials:
                def __init__(self, expired=False, refresh_token='rt'):
                    self.expired = expired
                    self.refresh_token = refresh_token

                @classmethod
                def from_authorized_user_info(cls, info, scopes=None):
                    return cls(expired=False, refresh_token=info.get('refresh_token', ''))

                def refresh(self, req):
                    self.expired = False

                def to_json(self):
                    return '{"token":"t","refresh_token":"rt"}'

            sys.modules['google.auth.exceptions'].TransportError = TransportError
            sys.modules['google.auth.transport'].requests = sys.modules['google.auth.transport.requests']
            sys.modules['google.auth.transport.requests'].Request = type('Request', (), {})
            sys.modules['google.oauth2'].service_account = sys.modules['google.oauth2.service_account']
            sys.modules['google.oauth2'].credentials = sys.modules['google.oauth2.credentials']
            sys.modules['google.oauth2.credentials'].Credentials = _FakeCredentials
            sys.modules['google.oauth2.service_account'].Credentials = type(
                'Credentials', (), {'from_service_account_info': staticmethod(lambda *a, **kw: object())}
            )

    if 'googleapiclient.discovery' not in sys.modules:
        try:
            import googleapiclient.discovery  # noqa: F401
        except ImportError:
            for nama in ('googleapiclient', 'googleapiclient.discovery', 'googleapiclient.errors'):
                sys.modules.setdefault(nama, types.ModuleType(nama))

            class HttpError(Exception):
                def __init__(self, status=500, msg='error'):
                    super().__init__(msg)
                    self.resp = types.SimpleNamespace(status=status)

            sys.modules['googleapiclient.discovery'].build = lambda *a, **kw: object()
            sys.modules['googleapiclient.errors'].HttpError = HttpError

    if 'gspread' not in sys.modules:
        try:
            import gspread  # noqa: F401
        except ImportError:
            for nama in ('gspread', 'gspread.exceptions', 'gspread.utils'):
                sys.modules.setdefault(nama, types.ModuleType(nama))

            class APIError(Exception):
                def __init__(self, status=500):
                    self.response = types.SimpleNamespace(status_code=status)

            class WorksheetNotFound(Exception):
                pass

            def a1_to_rowcol(label):
                m = re.fullmatch(r'([A-Za-z]+)(\d+)', label)
                col = 0
                for ch in m.group(1).upper():
                    col = col * 26 + (ord(ch) - ord('A') + 1)
                return int(m.group(2)), col

            sys.modules['gspread'].service_account_from_dict = lambda *a, **kw: object()
            sys.modules['gspread.exceptions'].APIError = APIError
            sys.modules['gspread.exceptions'].WorksheetNotFound = WorksheetNotFound
            sys.modules['gspread.utils'].a1_to_rowcol = a1_to_rowcol


_pasang_stub_jika_perlu()

import api_lokal  # noqa: E402
import config  # noqa: E402
import game_engine  # noqa: E402
import gmail_monitor  # noqa: E402
import grafik  # noqa: E402
import kalender  # noqa: E402
import otak  # noqa: E402
import parser_lokal  # noqa: E402
import penyimpanan  # noqa: E402


def _kol_ke_idx(kol):
    idx = 0
    for ch in kol.upper():
        idx = idx * 26 + (ord(ch) - ord('A') + 1)
    return idx


def _parse_a1(sel):
    m = re.fullmatch(r'([A-Za-z]+)(\d+)', sel.strip())
    return int(m.group(2)), _kol_ke_idx(m.group(1))


class SheetPalsu:
    """Simulator worksheet yang menghitung rumus persis seperti Monthly_Budget.xlsx."""

    def __init__(self, title, sisa_bulanan=160000, modal_bni=4000000, modal_mandiri=500000):
        self.title = title
        self.cells = {}
        # Baris 9: Sisa Bulanan di Pemasukan (B9:D9)
        self._set(9, 2, 'Sisa Bulanan')
        self._set(9, 3, '2026-11-01')
        self._set(9, 4, sisa_bulanan)
        # Modal awal bank di Pemasukan Bank (T10:V11)
        if modal_bni:
            self._set(10, 20, 'BNI')
            self._set(10, 21, '2026-11-01')
            self._set(10, 22, modal_bni)
        if modal_mandiri:
            self._set(11, 20, 'Mandiri')
            self._set(11, 21, '2026-11-01')
            self._set(11, 22, modal_mandiri)

    def _set(self, r, c, val):
        self.cells[(r, c)] = val

    def _get(self, r, c):
        return self.cells.get((r, c), '')

    def _num(self, r, c):
        v = self._get(r, c)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0

    def _sum_range(self, c, r1, r2):
        return sum(self._num(r, c) for r in range(r1, r2 + 1))

    def _sumif_contains(self, c_krit, r1, r2, kata, c_val):
        k = kata.lower()
        total = 0.0
        for r in range(r1, r2 + 1):
            teks = str(self._get(r, c_krit)).lower()
            if k in teks:
                total += self._num(r, c_val)
        return total

    def hitung_rumus(self):
        """Hitung nilai sel rumus persis seperti tab November di Monthly_Budget.xlsx."""
        pemasukan = self._sum_range(4, 9, 31)                         # H10 = SUM(D9:D31)
        tot_jajan = self._sum_range(4, 36, 1000)                      # D35
        tot_alat = self._sum_range(9, 36, 1000)                       # I35
        tot_mb = self._sum_range(13, 36, 1000)                        # M35
        tot_hiburan = self._sum_range(18, 36, 1000)                   # R35
        pengeluaran = tot_jajan + tot_alat + tot_mb + tot_hiburan     # H11
        sisa_uang = pemasukan - pengeluaran                           # H12

        def saldo_bank(nama):
            masuk = self._sumif_contains(20, 10, 31, nama, 22)
            keluar = (
                self._sumif_contains(2, 10, 31, nama, 4)
                + self._sumif_contains(2, 36, 1000, nama, 4)
                + self._sumif_contains(7, 36, 1000, nama, 9)
                + self._sumif_contains(11, 36, 1000, nama, 13)
                + self._sumif_contains(16, 36, 1000, nama, 18)
            )
            return masuk - keluar

        bni = saldo_bank('BNI')                                       # L11
        mandiri = saldo_bank('Mandiri')                               # L12
        return {
            'Pemasukan': pemasukan,
            'Pengeluaran': pengeluaran,
            'Sisa Uang': sisa_uang,
            'BNI': bni,
            'Mandiri': mandiri,
            'Total Bank': bni + mandiri,
            'D35': tot_jajan,
            'I35': tot_alat,
            'M35': tot_mb,
            'R35': tot_hiburan,
        }

    def col_values(self, nomor_kolom):
        baris_maks = max((r for r, c in self.cells if c == nomor_kolom and str(self.cells[(r, c)]) != ''), default=0)
        return [str(self._get(r, nomor_kolom)) for r in range(1, baris_maks + 1)]

    def update(self, range_name, values, raw=False):
        awal = range_name.split(':')[0]
        r0, c0 = _parse_a1(awal)
        for dr, baris in enumerate(values):
            for dc, val in enumerate(baris):
                self._set(r0 + dr, c0 + dc, val)

    def batch_clear(self, ranges):
        for rg in ranges:
            bagian = rg.split(':')
            r1, c1 = _parse_a1(bagian[0])
            r2, c2 = _parse_a1(bagian[1]) if len(bagian) > 1 else (r1, c1)
            for r in range(r1, r2 + 1):
                for c in range(c1, c2 + 1):
                    self.cells.pop((r, c), None)

    def get(self, range_name, value_render_option=None):
        rumus = self.hitung_rumus()
        if range_name == penyimpanan.RENTANG_HASIL_AKHIR:
            return [
                ['Total', 'Nilai'],
                ['Pemasukan', rumus['Pemasukan']],
                ['Pengeluaran', rumus['Pengeluaran']],
                ['Sisa Uang', rumus['Sisa Uang']],
            ]
        if range_name == penyimpanan.RENTANG_SALDO_BANK:
            return [
                ['Source', 'Nilai'],
                ['Total', rumus['Total Bank']],
                ['BNI', rumus['BNI']],
                ['Mandiri', rumus['Mandiri']],
            ]

        bagian = range_name.split(':')
        r1, c1 = _parse_a1(bagian[0])
        r2, c2 = _parse_a1(bagian[1]) if len(bagian) > 1 else (r1, c1)

        # Injeksi baris TOTAL (baris 35)
        hasil = []
        baris_akhir_terisi = r1 - 1
        for r in range(r1, r2 + 1):
            row_vals = []
            ada_isi = False
            for c in range(c1, c2 + 1):
                if r == 35 and c == 4:
                    v = rumus['D35']
                elif r == 35 and c == 9:
                    v = rumus['I35']
                elif r == 35 and c == 13:
                    v = rumus['M35']
                elif r == 35 and c == 18:
                    v = rumus['R35']
                else:
                    v = self._get(r, c)
                if v != '':
                    ada_isi = True
                row_vals.append(v)
            hasil.append(row_vals)
            if ada_isi:
                baris_akhir_terisi = r
        panjang = max(0, baris_akhir_terisi - r1 + 1)
        return hasil[:panjang]

    def batch_get(self, ranges, value_render_option=None):
        return [self.get(rg, value_render_option=value_render_option) for rg in ranges]


class BukuPalsu:
    def __init__(self, sheets):
        self.sheets = sheets

    def worksheet(self, nama):
        if nama not in self.sheets:
            raise penyimpanan.WorksheetNotFound(nama)
        return self.sheets[nama]


class TestBotWA(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.kini = datetime(2026, 11, 24, 10, 0, 0, tzinfo=penyimpanan.WIB)

        self.sheet_nov = SheetPalsu('November', sisa_bulanan=200_000, modal_bni=3_000_000, modal_mandiri=500_000)
        self.sheet_okt = SheetPalsu('Oktober', sisa_bulanan=100_000, modal_bni=2_000_000, modal_mandiri=100_000)
        self.buku = BukuPalsu({'November': self.sheet_nov, 'Oktober': self.sheet_okt})

        self.patchers = [
            patch.object(penyimpanan, '_buku', self.buku),
            patch.object(penyimpanan, 'RIWAYAT_FILE', os.path.join(self.tmpdir.name, 'riwayat.json')),
            patch.object(penyimpanan, 'STATUS_FILE', os.path.join(self.tmpdir.name, 'status.json')),
            patch.object(penyimpanan, 'PENGATURAN_FILE', os.path.join(self.tmpdir.name, 'pengaturan.json')),
            patch.object(penyimpanan, 'DEADLINE_FILE', os.path.join(self.tmpdir.name, 'deadline.json')),
            patch.object(penyimpanan, 'PENGINGAT_CEPAT_FILE', os.path.join(self.tmpdir.name, 'pengingat_cepat.json')),
            patch.object(penyimpanan, 'TAGIHAN_FILE', os.path.join(self.tmpdir.name, 'tagihan.json')),
            patch.object(penyimpanan, 'KONFIRMASI_FILE', os.path.join(self.tmpdir.name, 'konfirmasi.json')),
            patch.object(penyimpanan, 'MORGANA_SYNC_FILE', os.path.join(self.tmpdir.name, 'morgana_sync.json')),
            patch.object(penyimpanan, 'GMAIL_SYNC_FILE', os.path.join(self.tmpdir.name, 'gmail_sync.json')),
            patch.object(penyimpanan, 'sekarang', side_effect=lambda: self.kini),
            patch.object(otak, 'sekarang', side_effect=lambda: self.kini),
            patch.object(config, 'CALENDAR_ID', 'test-cal@group.calendar.google.com'),
            patch.object(config, 'DEADLINE_KE_KALENDER', True),
        ]
        for p in self.patchers:
            p.start()
        self._test_db = game_engine.MemoriDB(os.path.join(self.tmpdir.name, 'arsip_test.db'))
        api_lokal.set_game_engine(self._test_db)

    def tearDown(self):
        api_lokal.set_game_engine(None)
        for p in reversed(self.patchers):
            p.stop()
        self.tmpdir.cleanup()

    # ------------------------------------------------------------------
    # Area 1: Keamanan config & Endpoint API
    # ------------------------------------------------------------------

    def test_config_tidak_ada_rahasia_hardcoded(self):
        with open(os.path.join(ROOT, 'config.py'), encoding='utf-8') as f:
            isi = f.read()
        self.assertNotIn('AKfycbyi', isi)
        self.assertNotIn('1DFHCt1NPUBjcsJukxQQO7inKHBgYujTYl2X70_wJv34', isi)
        self.assertNotIn("'12345'", isi)
        self.assertNotIn('gsk_', isi)
        self.assertNotIn('AIza', isi)

    def test_api_lokal_endpoints(self):
        hlt = api_lokal.health()
        self.assertTrue(hlt['ok'])
        self.assertEqual(hlt['mode'], 'command_and_game_hybrid')
        self.assertEqual(hlt['max_history_per_chat'], 50000)
        self.assertIn('ai_parser', hlt)

        res = api_lokal.proses(api_lokal.PesanMasuk(teks='/saldo', pengirim='628111'))
        self.assertIn('BNI: Rp3.000.000', res['balasan'])
        self.assertIsNone(res['gambar_base64'])
        self.assertTrue(res['dikenal'])

        res_unk = api_lokal.proses(api_lokal.PesanMasuk(teks='obrolan santai biasa', pengirim='628111'))
        self.assertIn('Pesan tidak dikenali', res_unk['balasan'])
        self.assertFalse(res_unk['dikenal'])

        res_unk_slash = api_lokal.proses(api_lokal.PesanMasuk(teks='/roulette 100 merah', pengirim='628111'))
        self.assertFalse(res_unk_slash['dikenal'])

        with patch.object(otak, 'event_hari_ini', return_value=[('09:00', 'Kuliah')]), \
             patch.object(otak, 'ambil_cuaca', return_value='☀️ Cuaca Yogyakarta: cerah, 25–32°C'):
            res_peng = api_lokal.pengingat()
            self.assertIn('Selamat pagi!', res_peng['pesan'])
            # Panggilan kedua di hari yang sama tidak mengirim pesan pagi lagi
            res_peng2 = api_lokal.pengingat()
            self.assertIsNone(res_peng2['pesan'])

    # ------------------------------------------------------------------
    # Area 3: Keuangan Lengkap sesuai rumus Monthly_Budget.xlsx
    # ------------------------------------------------------------------

    def test_qris_bni_dan_mandiri_serta_tarik_mandiri(self):
        # Awal: Tunai 200rb, BNI 3jt, Mandiri 500rb (Total 3.7jt)
        r1 = otak.proses_pesan('/qris 25rb kopi')
        self.assertIn('QRIS BNI', r1)
        rumus = self.sheet_nov.hitung_rumus()
        self.assertEqual(rumus['Sisa Uang'], 200_000)
        self.assertEqual(rumus['BNI'], 2_975_000)
        self.assertEqual(rumus['Mandiri'], 500_000)

        r2 = otak.proses_pesan('/qris mandiri 15rb tempe')
        self.assertIn('QRIS Mandiri', r2)
        rumus = self.sheet_nov.hitung_rumus()
        self.assertEqual(rumus['Sisa Uang'], 200_000)
        self.assertEqual(rumus['BNI'], 2_975_000)
        self.assertEqual(rumus['Mandiri'], 485_000)

        # Free-text QRIS Mandiri juga dikenali
        r3 = otak.proses_pesan('qris mandiri 10rb es teh')
        self.assertIn('QRIS Mandiri', r3)
        self.assertEqual(self.sheet_nov.hitung_rumus()['Mandiri'], 475_000)

        # Tarik tunai Mandiri -> Mandiri berkurang, Tunai bertambah
        r4 = otak.proses_pesan('/tarik mandiri 100rb')
        self.assertIn('Tarik Uang Mandiri', r4)
        rumus = self.sheet_nov.hitung_rumus()
        self.assertEqual(rumus['Mandiri'], 375_000)
        self.assertEqual(rumus['Sisa Uang'], 300_000)

    def test_pemasukan_umum_tunai_dan_bank(self):
        # Pemasukan tunai tidak mengurangi saldo bank
        r1 = otak.proses_pesan('/in 150rb uang saku')
        self.assertIn('Pemasukan tunai', r1)
        rumus = self.sheet_nov.hitung_rumus()
        self.assertEqual(rumus['Sisa Uang'], 350_000)
        self.assertEqual(rumus['BNI'], 3_000_000)
        self.assertEqual(rumus['Mandiri'], 500_000)

        # Perlindungan kata bank pada pemasukan tunai
        r_warn = otak.proses_pesan('/in 100rb kiriman bni')
        self.assertIn('tidak boleh mengandung kata "BNI"', r_warn)

        # Pemasukan bank BNI + keterangan
        r2 = otak.proses_pesan('/in bni 1,5jt gaji freelance')
        self.assertIn('BNI - gaji freelance', r2)
        rumus = self.sheet_nov.hitung_rumus()
        self.assertEqual(rumus['BNI'], 4_500_000)
        self.assertEqual(rumus['Sisa Uang'], 350_000)

        # Undo pemasukan bank
        r_undo = otak.proses_pesan('/undo')
        self.assertIn('Dibatalkan', r_undo)
        self.assertEqual(self.sheet_nov.hitung_rumus()['BNI'], 3_000_000)

    def test_transfer_semua_arah_dan_undo_atomik(self):
        # Awal: Tunai 200rb, BNI 3.000rb, Mandiri 500rb -> Total 3.700rb
        def cek_total():
            rm = self.sheet_nov.hitung_rumus()
            self.assertEqual(rm['Sisa Uang'] + rm['BNI'] + rm['Mandiri'], 3_700_000)
            return rm

        # 1. BNI -> Mandiri (200rb)
        r = otak.proses_pesan('/transfer bni mandiri 200rb')
        self.assertIn('BNI → Mandiri', r)
        rm = cek_total()
        self.assertEqual((rm['Sisa Uang'], rm['BNI'], rm['Mandiri']), (200_000, 2_800_000, 700_000))

        # 2. Mandiri -> BNI (50rb)
        otak.proses_pesan('/tf mandiri bni 50rb')
        rm = cek_total()
        self.assertEqual((rm['Sisa Uang'], rm['BNI'], rm['Mandiri']), (200_000, 2_850_000, 650_000))

        # 3. Tunai -> BNI (100rb)
        otak.proses_pesan('/transfer tunai bni 100rb')
        rm = cek_total()
        self.assertEqual((rm['Sisa Uang'], rm['BNI'], rm['Mandiri']), (100_000, 2_950_000, 650_000))

        # 4. BNI -> Tunai (150rb)
        otak.proses_pesan('/transfer bni tunai 150rb')
        rm = cek_total()
        self.assertEqual((rm['Sisa Uang'], rm['BNI'], rm['Mandiri']), (250_000, 2_800_000, 650_000))

        # 5. Mandiri -> Tunai (50rb)
        otak.proses_pesan('/transfer mandiri tunai 50rb')
        rm = cek_total()
        self.assertEqual((rm['Sisa Uang'], rm['BNI'], rm['Mandiri']), (300_000, 2_800_000, 600_000))

        # 6. Tunai -> Mandiri (80rb) lalu /undo (2 baris sekaligus dibatalkan!)
        otak.proses_pesan('/transfer tunai mandiri 80rb')
        rm = cek_total()
        self.assertEqual((rm['Sisa Uang'], rm['BNI'], rm['Mandiri']), (220_000, 2_800_000, 680_000))
        otak.proses_pesan('/undo')
        rm = cek_total()
        self.assertEqual((rm['Sisa Uang'], rm['BNI'], rm['Mandiri']), (300_000, 2_800_000, 600_000))

    def test_cari_transaksi_dan_grafik(self):
        otak.proses_pesan('/out 15rb kopi kenangan')
        otak.proses_pesan('/out 22rb kopi susu')
        otak.proses_pesan('/out 65rb alat kabel usb')
        otak.proses_pesan('/out kemarin 30rb bulanan laundry')

        r_cari = otak.proses_pesan('/cari_transaksi kopi')
        self.assertIn('2 transaksi', r_cari)
        self.assertIn('Rp37.000', r_cari)

        # Grafik bulanan menghasilkan PNG valid base64
        res_g = otak.proses_pesan_lengkap('/grafik')
        self.assertIsNotNone(res_g['gambar_base64'])
        png_bytes = base64.b64decode(res_g['gambar_base64'])
        self.assertTrue(png_bytes.startswith(b'\x89PNG\r\n\x1a\n'))
        self.assertIn('Rp132.000', res_g['teks'])

        # Grafik mingguan juga valid
        res_m = otak.proses_pesan_lengkap('/grafik mingguan')
        self.assertTrue(base64.b64decode(res_m['gambar_base64']).startswith(b'\x89PNG\r\n\x1a\n'))

    def test_tagihan_rutin_manual_dan_auto(self):
        # Tambah tagihan manual & tagihan auto
        r1 = otak.proses_pesan('/tagihan tambah 24 100rb bulanan qris WiFi Kos')
        self.assertIn('Tagihan rutin ditambah', r1)
        r2 = otak.proses_pesan('/tagihan tambah 20 50rb hiburan qris auto Spotify')
        self.assertIn('otomatis dicatat', r2)

        # Penjadwal pada jam 10:00 WIB: WiFi diingatkan, Spotify dicatat otomatis
        ingat = otak.pengingat_tagihan()
        self.assertIn('Pengingat tagihan rutin', ingat)
        self.assertIn('WiFi Kos', ingat)
        self.assertIn('Tagihan otomatis dicatat', ingat)
        self.assertIn('Spotify', ingat)

        # Pemanggilan ulang di bulan yang sama tidak mengirim ganda
        self.assertIsNone(otak.pengingat_tagihan())

        # Bayar WiFi Kos manual
        r_bayar = otak.proses_pesan('/tagihan bayar wifi')
        self.assertIn('Tagihan dibayar', r_bayar)
        self.assertIn('QRIS BNI', r_bayar)

        daftar = otak.proses_pesan('/tagihan')
        self.assertEqual(daftar.count('✅'), 2)

        # Hapus tagihan
        r_hps = otak.proses_pesan('/tagihan hapus spotify')
        self.assertIn('dihapus', r_hps)

    # ------------------------------------------------------------------
    # Area 4: /ingatkan dan sinkronisasi /deadline <-> Google Calendar
    # ------------------------------------------------------------------

    def test_ingatkan_cepat_dan_pemicu(self):
        r1 = otak.proses_pesan('/ingatkan 30m angkat jemuran')
        self.assertIn('Pengingat disimpan: angkat jemuran', r1)
        r2 = otak.proses_pesan('/ingatkan 21:00 matikan kompor')
        self.assertIn('21:00', r2)

        # Belum jatuh tempo pada jam 10:00
        self.assertIsNone(otak.pengingat_cepat())
        self.assertIn('angkat jemuran', otak.proses_pesan('/ingatkan'))

        # Maju 35 menit -> angkat jemuran jatuh tempo, matikan kompor belum
        self.kini = datetime(2026, 11, 24, 10, 35, 0, tzinfo=penyimpanan.WIB)
        terkirim = otak.pengingat_cepat()
        self.assertIn('angkat jemuran', terkirim)
        self.assertNotIn('matikan kompor', terkirim)

        # Sudah terhapus setelah terkirim, jadi tidak dikirim dua kali
        self.assertIsNone(otak.pengingat_cepat())
        self.assertNotIn('angkat jemuran', otak.proses_pesan('/ingatkan'))

        # Hapus pengingat yang tersisa
        r_hps = otak.proses_pesan('/ingatkan hapus 1')
        self.assertIn('dihapus', r_hps)

    def test_deadline_sinkron_google_calendar(self):
        dibuat_penanda = []
        dibuat_event = []
        dihapus = []

        def fake_penanda(judul, tgl, deskripsi=''):
            eid = 'penanda-1'
            dibuat_penanda.append((judul, tgl, deskripsi))
            return eid

        def fake_event(judul, mulai, durasi_menit=60, warna_id=None, deskripsi=''):
            eid = 'event-1'
            dibuat_event.append((judul, mulai, durasi_menit, warna_id))
            return eid

        def fake_hapus(eid):
            dihapus.append(eid)
            return True

        with patch.object(otak, 'tambah_penanda_deadline', side_effect=fake_penanda), \
             patch.object(otak, 'tambah_event', side_effect=fake_event), \
             patch.object(otak, 'hapus_event', side_effect=fake_hapus):
            r = otak.proses_pesan('/deadline DML 3 jumat 23:59')
            self.assertIn('Tersinkron ke Google Calendar', r)
            self.assertEqual(len(dibuat_penanda), 1)
            self.assertEqual(len(dibuat_event), 1)
            self.assertEqual(dibuat_event[0][2], 30)  # durasi 30 menit sebelum deadline

            # --lokal tidak memanggil kalender
            r_lokal = otak.proses_pesan('/deadline Tugas Lokal besok 18:00 --lokal')
            self.assertNotIn('Tersinkron', r_lokal)
            self.assertEqual(len(dibuat_penanda), 1)

            # /deadline selesai ikut menghapus kedua event di Google Calendar
            r_done = otak.proses_pesan('/deadline selesai DML 3')
            self.assertIn('Penanda di Google Calendar ikut dihapus', r_done)
            self.assertEqual(dihapus, ['penanda-1', 'event-1'])

            # /deadline sinkron menyinkronkan deadline lokal yang tersisa
            r_sync = otak.proses_pesan('/deadline sinkron')
            self.assertIn('1 deadline ditambahkan', r_sync)
            self.assertEqual(len(dibuat_penanda), 2)

    # ------------------------------------------------------------------
    # Area 2: Bahasa Natural Lokal, Scan Struk Foto, & Voice Note
    # ------------------------------------------------------------------

    def test_bahasa_natural_lokal(self):
        # Pengeluaran QRIS
        r1 = otak.proses_pesan('tadi bayar parkir 5rb pakai qris')
        self.assertIn('Dipahami: /qris 5000 parkir', r1)
        self.assertIn('QRIS BNI', r1)

        # Pengeluaran dengan angka kata (seperti hasil voice note) + QRIS Mandiri
        r2 = otak.proses_pesan('beli kopi dua puluh lima ribu qris mandiri')
        self.assertIn('/qris mandiri 25000 kopi', r2)
        self.assertEqual(self.sheet_nov.hitung_rumus()['Mandiri'], 475_000)

        # Pengingat cepat natural
        r3 = otak.proses_pesan('ingetin 45 menit lagi angkat jemuran')
        self.assertIn('Dipahami: /ingatkan 45m angkat jemuran', r3)
        self.assertIn('Pengingat disimpan', r3)

        # Deadline natural
        with patch.object(config, 'DEADLINE_KE_KALENDER', False):
            r4 = otak.proses_pesan('ingetin kumpul tugas DML hari jumat jam 5 sore')
            self.assertIn('Dipahami: /deadline kumpul tugas DML jumat 17:00', r4)
            self.assertIn('Deadline dicatat', r4)

        # Transfer natural
        r5 = otak.proses_pesan('transfer 100rb dari bni ke mandiri')
        self.assertIn('Dipahami: /transfer bni mandiri 100000', r5)

        # Obrolan biasa TIDAK dicatat sebagai transaksi
        r_chat = otak.proses_pesan('halo apa kabar hari ini')
        self.assertIn('Pesan tidak dikenali', r_chat)

    def test_gmail_bank_monitor_dan_koreksi(self):
        # 1. Parsing nominal Rupiah / IDR & prioritas label transaksi di atas saldo
        self.assertEqual(gmail_monitor.parse_nominal_email('Saldo: Rp 5.000.000\nNominal Transaksi: Rp 27.500,00'), 27500)
        self.assertEqual(gmail_monitor.parse_nominal_email('Pembayaran QRIS sebesar IDR 125,000.00 berhasil'), 125000)
        self.assertIsNone(gmail_monitor.parse_nominal_email('Sisa Saldo Anda Rp 4.000.000'))

        # 2. Ekstraksi payload MIME HTML + abaikan OTP/promo
        html_raw = base64.urlsafe_b64encode(
            '<html><body><p>Transaksi QRIS BNI berhasil!</p><p>Merchant: Kopi Kenangan</p>'
            '<p>Nominal: Rp 24.000</p></body></html>'.encode('utf-8')
        ).decode('ascii')
        teks_ekstrak = gmail_monitor.ekstrak_teks_email({'mimeType': 'text/html', 'body': {'data': html_raw}})
        self.assertIn('Kopi Kenangan', teks_ekstrak)

        self.assertIsNone(gmail_monitor.parse_email_bank_lokal(
            'notifikasi@bni.co.id', 'Kode OTP wondr', 'Kode verifikasi OTP Anda 123456 Rp 10.000'
        ))
        self.assertIsNone(gmail_monitor.parse_email_bank_lokal(
            'livin@bankmandiri.co.id', 'Transaksi Gagal', 'Pembayaran QRIS Rp 50.000 ditolak'
        ))

        # 3. Klasifikasi lokal QRIS BNI, Transfer Keluar Mandiri, Pemasukan Bank, Tarik Tunai
        tx_qris = gmail_monitor.parse_email_bank_lokal(
            'wondr@bni.co.id',
            'Notifikasi Transaksi QRIS BNI',
            'Pembayaran QRIS berhasil.\nMerchant: Kopi Kenangan BNI Mall\nNominal: Rp 24.000',
        )
        self.assertEqual(tx_qris['bank'], 'BNI')
        self.assertEqual(tx_qris['jenis'], 'qris_debit')
        self.assertEqual(tx_qris['nominal'], 24000)
        self.assertEqual(tx_qris['kategori'], 'Jajan')

        tx_masuk = gmail_monitor.parse_email_bank_lokal(
            'noreply@bankmandiri.co.id',
            'Dana Masuk ke Rekening Mandiri',
            'Anda menerima transfer masuk sebesar IDR 500,000.00\nPengirim: BNI Payroll',
        )
        self.assertEqual(tx_masuk['bank'], 'Mandiri')
        self.assertEqual(tx_masuk['jenis'], 'pemasukan_bank')
        self.assertEqual(tx_masuk['nominal'], 500000)

        # 4. Integrasi penuh dengan SheetPalsu: poll Gmail, sanitasi SUMIF, dedup manual, /koreksi, /undo
        kini = datetime(2026, 11, 15, 10, 0, tzinfo=penyimpanan.WIB)
        sheet_nov = SheetPalsu('November', sisa_bulanan=160000, modal_bni=4000000, modal_mandiri=500000)
        buku = BukuPalsu({'November': sheet_nov})

        def _b64(txt):
            return base64.urlsafe_b64encode(txt.encode('utf-8')).decode('ascii')

        pesan_gmail = {
            'm1': {
                'id': 'm1',
                'internalDate': str(int(kini.timestamp() * 1000)),
                'payload': {
                    'headers': [
                        {'name': 'From', 'value': 'wondr@bni.co.id'},
                        {'name': 'Subject', 'value': 'Notifikasi Transaksi QRIS BNI'},
                    ],
                    'mimeType': 'text/plain',
                    'body': {'data': _b64('Pembayaran QRIS\nMerchant: Toko Buku BNI Corner\nNominal: Rp 40.000')},
                },
            },
            'm2': {
                'id': 'm2',
                'internalDate': str(int((kini + timedelta(minutes=1)).timestamp() * 1000)),
                'payload': {
                    'headers': [
                        {'name': 'From', 'value': 'livin@bankmandiri.co.id'},
                        {'name': 'Subject', 'value': 'Dana Masuk Livin Mandiri'},
                    ],
                    'mimeType': 'text/plain',
                    'body': {'data': _b64('Transfer masuk ke rekening Mandiri\nPengirim: PT BNI Bonus\nNominal: IDR 300,000.00')},
                },
            },
            'm_lama': {
                'id': 'm_lama',
                'internalDate': str(int((kini - timedelta(hours=3)).timestamp() * 1000)),
                'payload': {
                    'headers': [
                        {'name': 'From', 'value': 'wondr@bni.co.id'},
                        {'name': 'Subject', 'value': 'QRIS BNI'},
                    ],
                    'mimeType': 'text/plain',
                    'body': {'data': _b64('Pembayaran QRIS\nMerchant: Kopi Lama\nNominal: Rp 15.000')},
                },
            },
        }

        class FakeGmailService:
            def users(self):
                return self

            def messages(self):
                return self

            def list(self, userId='me', q='', maxResults=20):
                return types.SimpleNamespace(
                    execute=lambda: {'messages': [{'id': 'm2'}, {'id': 'm1'}, {'id': 'm_lama'}]}
                )

            def get(self, userId='me', id='', format='full'):
                return types.SimpleNamespace(execute=lambda mid=id: pesan_gmail[mid])

        gmail_monitor.reset_layanan_gmail()
        with patch.object(penyimpanan, '_dapatkan_buku', return_value=buku), \
             patch.object(penyimpanan, 'sekarang', return_value=kini), \
             patch.object(otak, 'sekarang', return_value=kini), \
             patch.object(gmail_monitor, 'sekarang', return_value=kini), \
             patch.object(config, 'GMAIL_AKTIF', True), \
             patch.object(gmail_monitor, 'muat_token_gmail', return_value={'token': 'ok', 'refresh_token': 'rt'}), \
             patch.object(gmail_monitor, '_dapatkan_layanan_gmail', return_value=FakeGmailService()):
            # Poll pertama memproses m1 & m2, melewati m_lama (< mulai_sejak)
            laporan = gmail_monitor.periksa_email_bank(paksa=True)
            self.assertIn('#g1', laporan)
            self.assertIn('#g2', laporan)
            self.assertNotIn('Kopi Lama', laporan)

            rumus = sheet_nov.hitung_rumus()
            # Modal BNI 4.000.000 - QRIS 40.000 = 3.960.000 (tidak terpotong ganda meski nama merchant ada kata BNI!)
            self.assertEqual(rumus['BNI'], 3960000)
            # Modal Mandiri 500.000 + masuk 300.000 = 800.000
            self.assertEqual(rumus['Mandiri'], 800000)
            # Sisa Uang tunai tidak berubah oleh transaksi QRIS bank
            self.assertEqual(rumus['Sisa Uang'], 160000)

            # Poll ulang tidak mencatat ganda (idempotent via processed_ids)
            self.assertIsNone(gmail_monitor.periksa_email_bank(paksa=True))

            # /koreksi #g1 jajan memindahkan baris dari Alat ke Jajan & /undo tetap akurat setelah /koreksi
            res_kor = otak.proses_pesan('/koreksi #g1 jajan')
            self.assertIn('→ Jajan', res_kor)
            rumus_setelah = sheet_nov.hitung_rumus()
            self.assertEqual(rumus_setelah['D35'], 40000)
            self.assertEqual(rumus_setelah['I35'], 0)
            self.assertEqual(rumus_setelah['BNI'], 3960000)

            # Deduplikasi terhadap pencatatan manual /qris dalam +/-30 menit
            otak.proses_pesan('/qris 18rb kopi pagi')
            laporan_dup = gmail_monitor.catat_transaksi_email(
                {'bank': 'BNI', 'jenis': 'qris_debit', 'nominal': 18000, 'merchant': 'Kopi', 'kategori': 'Jajan'},
                waktu_email=kini + timedelta(minutes=5),
                msg_id='m_dup_manual',
            )
            self.assertIn('dilewati karena mirip catatan manual', laporan_dup)
            # Undo /qris 18rb kopi pagi + m2 pemasukan + m1 hasil koreksi -> semua kembali bersih
            self.assertIn('Dibatalkan', otak.proses_pesan('/undo'))
            self.assertIn('Dibatalkan', otak.proses_pesan('/undo'))
            self.assertIn('Dibatalkan', otak.proses_pesan('/undo'))
            rumus_undo = sheet_nov.hitung_rumus()
            self.assertEqual(rumus_undo['D35'], 0)
            self.assertEqual(rumus_undo['BNI'], 4000000)
            self.assertEqual(rumus_undo['Mandiri'], 500000)

            # /gmail status melaporkan info terbaru
            status_msg = otak.proses_pesan('/gmail status')
            self.assertIn('Gmail Bank Monitor aktif', status_msg)
            self.assertIn('#g1', status_msg)

        # 5. Transfer keluar & Tarik Tunai regex lokal + Gemini fallback
        tx_tf = gmail_monitor.parse_email_bank_lokal(
            'notifikasi@bni.co.id',
            'Bukti Transfer BI-FAST',
            'Transfer ke Budi Santoso\nNominal: Rp 150.000\nKeterangan: Bayar listrik kos',
        )
        self.assertEqual(tx_tf['jenis'], 'transfer_keluar')
        self.assertEqual(tx_tf['kategori'], 'Mingguan&Bulanan')

        tx_tarik = gmail_monitor.parse_email_bank_lokal(
            'livin@bankmandiri.co.id',
            'Informasi Penarikan Tunai ATM',
            'Tarik Tunai berhasil\nLokasi: ATM Mandiri\nNominal: Rp 200.000',
        )
        self.assertEqual(tx_tarik['jenis'], 'tarik_tunai')
        self.assertEqual(tx_tarik['bank'], 'Mandiri')


    def test_media_bridge_dan_perintah_lagu(self):
        import threading
        from fastapi import HTTPException
        import media_hub

        hub_uji = media_hub.MediaHub()
        with patch.object(config, 'MEDIA_BRIDGE_TOKEN', 'tok-media-123'), \
             patch.object(config, 'MEDIA_DEFAULT_PLAYER', 'youtube'), \
             patch.object(api_lokal, 'hub_media', hub_uji), \
             patch.object(otak, 'hub_media', hub_uji):
            # Token salah ditolak 401
            with self.assertRaises(HTTPException):
                api_lokal.media_status(x_media_token='salah')

            # Saat PC belum terhubung -> pesan offline jelas
            self.assertIn('offline', otak.proses_pesan('/pause').lower())
            self.assertIn('offline', otak.proses_pesan('/lagu status').lower())

            # Simulasikan Morgana Companion di Windows melakukan outbound long-poll + kirim hasil
            diterima = []

            def worker_pc():
                for _ in range(3):
                    res_poll = api_lokal.media_poll(wait=2.0, device='Laptop-Win11', x_media_token='tok-media-123')
                    cmd = res_poll.get('cmd')
                    if not cmd:
                        continue
                    diterima.append(cmd)
                    api_lokal.media_result(
                        api_lokal.MediaResultBody(
                            id=cmd['id'],
                            ok=True,
                            message=f"Executed {cmd['action']} {cmd.get('query', '')}".strip(),
                            now_playing='Persona 5 - Beneath the Mask',
                        ),
                        x_media_token='tok-media-123',
                    )

            t = threading.Thread(target=worker_pc, daemon=True)
            t.start()
            # Tunggu sampai PC tercatat online oleh long-poll
            for _ in range(40):
                if hub_uji.apakah_online():
                    break
                import time
                time.sleep(0.02)
            self.assertTrue(hub_uji.apakah_online())

            r_play = otak.proses_pesan('/play spotify: beneath the mask')
            self.assertIn('Beneath the Mask', r_play)
            r_pause = otak.proses_pesan('/pause')
            self.assertIn('Executed pause', r_pause)
            r_next = otak.proses_pesan('/next')
            self.assertIn('Executed next', r_next)
            t.join(timeout=3.0)

            self.assertEqual([c['action'] for c in diterima], ['play', 'pause', 'next'])
            self.assertEqual(diterima[0]['player'], 'spotify')
            self.assertEqual(diterima[0]['query'], 'beneath the mask')

    def test_bantuan_owner_vs_non_owner(self):
        # Owner melihat panduan lengkap Game Auto-Play + seluruh perintah klasik (tanpa AI/ask)
        help_owner = api_lokal.proses(api_lokal.PesanMasuk(teks='/bantuan', is_owner=True))['balasan']
        self.assertIn('/game', help_owner)
        self.assertIn('/stopgame', help_owner)
        self.assertIn('/saldo', help_owner)
        self.assertIn('/rekap', help_owner)
        self.assertIn('/cuaca', help_owner)
        self.assertIn('/play', help_owner)
        self.assertNotIn('/ask', help_owner)
        self.assertNotIn('/persona', help_owner)

        # Non-Owner hanya melihat info publik dan ditolak saat menjalankan perintah Owner
        help_tamu = api_lokal.proses(api_lokal.PesanMasuk(teks='/bantuan', is_owner=False))['balasan']
        self.assertIn('Non-AI', help_tamu)
        self.assertNotIn('/saldo', help_tamu)
        self.assertNotIn('/out', help_tamu)

        tolak_saldo = api_lokal.proses(api_lokal.PesanMasuk(teks='/saldo', is_owner=False))['balasan']
        self.assertIn('khusus untuk Owner', tolak_saldo)

        # Email bank yang formatnya tidak cocok regex lokal harus kembalikan None (tanpa AI)
        self.assertIsNone(
            gmail_monitor.parse_email_bank(
                'livin@bankmandiri.co.id',
                'Pemberitahuan Umum',
                'Terima kasih telah menggunakan layanan kami.',
            )
        )

    def test_arsip_puluhan_ribu_dan_analisis_game_roulette_blackjack(self):
        from fastapi import HTTPException
        from game_engine import arsip_db, game_agent, statistik_chat

        # 1. Uji akurasi primitif statistik pure Python (Chi-Square & Binomial Z-test)
        self.assertAlmostEqual(statistik_chat.chi2_p_value(3.841, 1), 0.05, places=2)
        self.assertAlmostEqual(statistik_chat.chi2_p_value(5.991, 2), 0.05, places=2)
        self.assertAlmostEqual(statistik_chat.chi2_p_value(50.998, 36), 0.05, places=2)
        z_fair, p_fair = statistik_chat.binomial_z_p_value(50, 100, 0.5)
        self.assertAlmostEqual(z_fair, 0.0, places=5)
        self.assertAlmostEqual(p_fair, 1.0, places=5)
        with self.assertRaises(ValueError):
            statistik_chat.kompilasi_regex_aman('(a+)+$')

        with tempfile.TemporaryDirectory() as tmp_dir:
            # 2. Retensi > 1.000 pesan & chunked pruning (> 800 ID terhapus aman terhadap batas 999 bind SQLite)
            db_besar = arsip_db.MemoriDB(os.path.join(tmp_dir, 'besar.db'))
            self.assertEqual(db_besar.batas_arsip_per_chat(), 50000)
            batch_2500 = [
                {
                    'msg_id': f'b_{i}',
                    'sender_jid': 'bot_teman@s.whatsapp.net',
                    'sender_name': 'BotCasino',
                    'text': f'Pesan arsip massal ke-{i}',
                    'ts': f'2026-12-01T10:{(i // 60) % 60:02d}:{i % 60:02d}+07:00',
                }
                for i in range(2500)
            ]
            res_2500 = db_besar.rekam_pesan_batch('grup_besar@g.us', batch_2500, chat_name='Grup Besar')
            self.assertEqual(res_2500['inserted'], 2500)
            self.assertEqual(res_2500['total_chat'], 2500)
            self.assertEqual(db_besar.total_pesan_tersimpan(), 2500)

            db_prune = arsip_db.MemoriDB(os.path.join(tmp_dir, 'prune.db'), max_history_per_chat=600)
            batch_1800 = [
                {
                    'msg_id': f'p_{i}',
                    'sender_jid': 'u1',
                    'sender_name': 'BotCasino',
                    'text': f'Putaran ke-{i}',
                    'ts': f'2026-12-01T11:{(i // 60) % 60:02d}:{i % 60:02d}+07:00',
                }
                for i in range(1800)
            ]
            res_p = db_prune.rekam_pesan_batch('grup_prune@g.us', batch_1800, chat_name='Grup Prune')
            self.assertEqual(res_p['total_chat'], 600)
            sisa = db_prune.ambil_pesan_arsip('grup_prune@g.us', batas=1000, urut='asc')
            self.assertEqual(len(sisa), 600)
            self.assertEqual(sisa[0]['msg_id'], 'p_1200')
            self.assertEqual(sisa[-1]['msg_id'], 'p_1799')

            # 3. Streaming impor file Export Chat WA (.txt) via POST /game/impor_txt (idempoten + 403 Non-Owner)
            baris_export = []
            angka_merah = [1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36]
            angka_hitam = [2, 4, 6, 8, 10, 11, 13, 15, 17, 20, 22, 24, 26, 28, 29, 31, 33, 35]
            menit = 0
            for i in range(85):
                num = angka_merah[i % len(angka_merah)]
                baris_export.append(f'12/12/26 14:{menit % 60:02d} - PlayerA: /roulette merah 500')
                baris_export.append(
                    f'12/12/26 14:{menit % 60:02d} - BotTeman: *🎡 ROULETTE*\n'
                    f'Hasil: *🔴 {num}* (Merah)\n'
                    f'Kamu menang +500 koin!'
                )
                menit += 1
            for i in range(30):
                num = angka_hitam[i % len(angka_hitam)]
                baris_export.append(
                    f'12/12/26 15:{i % 60:02d} - BotTeman: 🎡 Roulette Spin\n'
                    f'Bola berhenti di ⚫ {num} Hitam\n'
                    f'Kamu kalah!'
                )
            for i in range(5):
                baris_export.append(
                    f'12/12/26 16:0{i} - BotTeman: 🎡 Roulette\n'
                    f'Landed on 🟢 0 Green\n'
                    f'Kamu kalah!'
                )
            # 5 prompt tengah ronde BJ (wajib diabaikan) + 50 ronde selesai BJ
            for i in range(5):
                baris_export.append(
                    f'13/12/26 10:0{i} - BotTeman: 🃏 *BLACKJACK*\n'
                    f'Kartu kamu: 7♠ 5♥ (12)\n'
                    f'Kartu dealer: 9♦ ?\n'
                    f'Ketik hit atau stand!'
                )
            for i in range(3):
                baris_export.append(
                    f'13/12/26 11:0{i} - BotTeman: 🃏 *BLACKJACK*\n'
                    f'Player: @Budi\n'
                    f'Kartu Kamu: A♠ K♥ (21)\n'
                    f'Kartu Dealer: 10♦ 8♣ (18)\n'
                    f'Hasil: *BLACKJACK!* Kamu menang!'
                )
            for i in range(17):
                dbust = i < 5
                baris_export.append(
                    f'13/12/26 11:{10 + i:02d} - BotTeman: 🃏 *BLACKJACK*\n'
                    f'Player: @Budi\n'
                    f'Kartu Kamu: 10♠ 9♥ (19)\n'
                    f'Kartu Dealer: {"10♦ 6♣ 8♠ (24)" if dbust else "10♦ 7♣ (17)"}\n'
                    f'{"Dealer bust! Kamu menang!" if dbust else "Hasil: *Menang*"}'
                )
            for i in range(25):
                pbust = i < 6
                baris_export.append(
                    f'13/12/26 12:{i:02d} - BotTeman: 🃏 *BLACKJACK*\n'
                    f'Player: @Andi\n'
                    f'Kartu Kamu: {"10♠ 8♥ 6♦ (24)" if pbust else "10♠ 8♥ (18)"}\n'
                    f'Kartu Dealer: 10♦ 10♣ (20)\n'
                    f'{"Kamu bust! Kamu kalah!" if pbust else "Hasil: *Kalah*"}'
                )
            for i in range(5):
                baris_export.append(
                    f'13/12/26 13:0{i} - BotTeman: 🃏 *BLACKJACK*\n'
                    f'Player: @Andi\n'
                    f'Kartu Kamu: 10♠ 9♥ (19)\n'
                    f'Kartu Dealer: K♦ 9♣ (19)\n'
                    f'Hasil: *Seri* (Push)'
                )

            txt_konten = '\n'.join(baris_export) + '\n'
            txt_b64 = base64.b64encode(txt_konten.encode('utf-8')).decode('ascii')

            db_lokal = arsip_db.MemoriDB(os.path.join(tmp_dir, 'arsip_lokal.db'))
            mgr_lokal = game_agent.GameAutoManager(db_lokal)
            api_lokal.set_game_engine(db_lokal, mgr_lokal)

            # Non-Owner ditolak 403 saat impor .txt
            with self.assertRaises(HTTPException) as cm_imp:
                api_lokal.game_impor_txt(
                    api_lokal.GameImportTxtBody(
                        filename='Chat_Casino_Teman.txt',
                        data_base64=txt_b64,
                        nama_arsip='Grup Casino Teman',
                        is_owner=False,
                    )
                )
            self.assertEqual(cm_imp.exception.status_code, 403)

            res_imp1 = api_lokal.game_impor_txt(
                api_lokal.GameImportTxtBody(
                    filename='Chat_Casino_Teman.txt',
                    data_base64=txt_b64,
                    nama_arsip='Grup Casino Teman',
                    is_owner=True,
                )
            )
            self.assertTrue(res_imp1['ok'])
            self.assertEqual(res_imp1['inserted'], 260)
            self.assertEqual(res_imp1['skipped'], 0)

            # Re-impor file sama -> 100% idempoten
            res_imp2 = api_lokal.game_impor_txt(
                api_lokal.GameImportTxtBody(
                    filename='Chat_Casino_Teman.txt',
                    data_base64=txt_b64,
                    nama_arsip='Grup Casino Teman',
                    is_owner=True,
                )
            )
            self.assertTrue(res_imp2['ok'])
            self.assertEqual(res_imp2['inserted'], 0)
            self.assertEqual(res_imp2['skipped'], 260)

            # 4. Perintah lokal /game arsip, /game stats roulette, /game stats bj, /game cari, /game pola
            res_arsip = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id='dm', is_group=False, is_owner=True, teks='/game arsip')
            )
            self.assertTrue(res_arsip['ok'])
            self.assertIn('Grup Casino Teman', res_arsip['teks'])
            self.assertIn('260 pesan', res_arsip['teks'])

            res_roul = api_lokal.game_control(
                api_lokal.GameControlBody(
                    chat_id='dm',
                    is_group=False,
                    is_owner=True,
                    teks='/game stats roulette grup="Grup Casino Teman" bot="BotTeman"',
                )
            )
            self.assertTrue(res_roul['ok'])
            self.assertIn('Ronde valid: 120', res_roul['teks'])
            self.assertIn('Merah: 85', res_roul['teks'])
            self.assertIn('Hitam: 30', res_roul['teks'])
            self.assertIn('Hijau (0/00): 5', res_roul['teks'])
            self.assertIn('SIGNIFIKAN menyimpang', res_roul['teks'])
            self.assertIn('Angka Hot', res_roul['teks'])

            res_bj = api_lokal.game_control(
                api_lokal.GameControlBody(
                    chat_id='dm',
                    is_group=False,
                    is_owner=True,
                    teks='/game stats bj grup="Grup Casino Teman" bot="BotTeman"',
                )
            )
            self.assertTrue(res_bj['ok'])
            self.assertIn('Ronde selesai terdeteksi: 50', res_bj['teks'])
            self.assertIn('Menang total: 20', res_bj['teks'])
            self.assertIn('Natural Blackjack: 3', res_bj['teks'])
            self.assertIn('Kalah total: 25', res_bj['teks'])
            self.assertIn('Seri / Push: 5', res_bj['teks'])
            self.assertIn('Player Bust 6', res_bj['teks'])
            self.assertIn('Dealer Bust 5', res_bj['teks'])
            self.assertIn('Rata-rata skor Player (n=50): 19.34', res_bj['teks'])

            res_cari = api_lokal.game_control(
                api_lokal.GameControlBody(
                    chat_id='dm',
                    is_group=False,
                    is_owner=True,
                    teks='/game cari grup="Grup Casino Teman" kata="🔴" n=5',
                )
            )
            self.assertTrue(res_cari['ok'])
            self.assertIn('Total cocok: 85 pesan', res_cari['teks'])

            res_pola = api_lokal.game_control(
                api_lokal.GameControlBody(
                    chat_id='dm',
                    is_group=False,
                    is_owner=True,
                    teks='/game pola grup="Grup Casino Teman" bot="BotTeman" regex="(🔴|⚫|🟢)"',
                )
            )
            self.assertTrue(res_pola['ok'])
            self.assertIn('Total kecocokan: 120', res_pola['teks'])
            self.assertIn('🔴: 85', res_pola['teks'])
            self.assertIn('Chi-Square', res_pola['teks'])

            # 5. Isolasi privasi di grup: /game arsip & stats lintas grup ditolak; grup sendiri diizinkan!
            res_arsip_g = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id='grup_lain@g.us', is_group=True, is_owner=True, teks='/game arsip')
            )
            self.assertFalse(res_arsip_g['ok'])

            res_cross_g = api_lokal.game_control(
                api_lokal.GameControlBody(
                    chat_id='grup_lain@g.us',
                    is_group=True,
                    is_owner=True,
                    teks='/game stats roulette grup="Grup Casino Teman"',
                )
            )
            self.assertFalse(res_cross_g['ok'])

            # 6. Endpoint /game/record_batch, /game/record, & /health
            res_b = api_lokal.game_record_batch(
                api_lokal.GameRecordBatchBody(
                    chat_id='grup_sync@g.us',
                    chat_name='Grup Sync Game',
                    is_group=True,
                    messages=[
                        {'msg_id': 'hs1', 'sender_name': 'BotTeman', 'text': '🎡 Roulette Hasil: 🔴 7 Merah', 'ts': '2026-12-15T20:00:00+07:00'},
                        {'msg_id': 'hs2', 'sender_name': 'BotTeman', 'text': '🎡 Roulette Hasil: ⚫ 8 Hitam', 'ts': '2026-12-15T20:01:00+07:00'},
                    ],
                )
            )
            self.assertTrue(res_b['ok'])
            self.assertEqual(res_b['inserted'], 2)

            res_rec = api_lokal.game_record(
                api_lokal.GameRecordBody(
                    chat_id='grup_sync@g.us',
                    msg_id='hs3',
                    sender_name='BotTeman',
                    text='🎡 Roulette Hasil: 🔴 19 Merah',
                    chat_name='Grup Sync Game',
                    ts='2026-12-15T20:02:00+07:00',
                )
            )
            self.assertTrue(res_rec['ok'])

            hlt = api_lokal.health()
            self.assertEqual(hlt['max_history_per_chat'], 50000)
            self.assertGreaterEqual(hlt['total_archived_messages'], 263)

            res_same_g = api_lokal.game_control(
                api_lokal.GameControlBody(
                    chat_id='grup_sync@g.us',
                    is_group=True,
                    is_owner=True,
                    teks='/game stats roulette',
                )
            )
            self.assertTrue(res_same_g['ok'])
            self.assertIn('Ronde valid: 3', res_same_g['teks'])

    def test_decision_engine_lokal_dan_autoplay_roulette_blackjack(self):
        import random as _rnd
        from fastapi import HTTPException
        from game_engine import arsip_db, game_agent

        # 1. Verifikasi Blackjack Exact DP Basic Strategy (Hard, Soft, Double eligibility)
        self.assertEqual(game_agent.keputusan_blackjack(16, 10, is_soft=False, can_double=True)['aksi'], 'hit')
        self.assertEqual(game_agent.keputusan_blackjack(16, 6, is_soft=False, can_double=True)['aksi'], 'stand')
        self.assertEqual(game_agent.keputusan_blackjack(11, 6, is_soft=False, num_cards=2, can_double=True)['aksi'], 'double')
        self.assertEqual(game_agent.keputusan_blackjack(11, 6, is_soft=False, num_cards=3, can_double=True)['aksi'], 'hit')
        self.assertEqual(game_agent.keputusan_blackjack(17, 6, is_soft=True, num_cards=2, can_double=True)['aksi'], 'double')
        self.assertEqual(game_agent.keputusan_blackjack(18, 9, is_soft=True, num_cards=2, can_double=True)['aksi'], 'hit')
        self.assertEqual(game_agent.keputusan_blackjack(18, 2, is_soft=True, num_cards=2, can_double=True)['aksi'], 'stand')

        # Parser live hand Blackjack (abaikan baris Player: @username, baca suit & soft Ace akurat)
        hand_live = game_agent.parse_blackjack_hand_aktif(
            '🃏 *BLACKJACK*\nPlayer: @BotKita\nKartu Kamu: A♠ 6♥ (17)\nKartu Dealer: 6♦ ?\nKetik /hit, /stand, atau /double!'
        )
        self.assertIsNotNone(hand_live)
        self.assertEqual(hand_live['player_total'], 17)
        self.assertTrue(hand_live['is_soft'])
        self.assertEqual(hand_live['num_cards'], 2)
        self.assertEqual(hand_live['dealer_upcard'], 6)

        with tempfile.TemporaryDirectory() as tmp_dir:
            db = arsip_db.MemoriDB(os.path.join(tmp_dir, 'game_engine.db'))
            mgr = game_agent.GameAutoManager(db)
            api_lokal.set_game_engine(db, mgr)

            # 2. Kalibrasi empiris dealer Blackjack dari arsip (dealer bust 55% vs teori 28.2% -> Hard 12 vs 2 jadi Stand!)
            self.assertEqual(game_agent.keputusan_blackjack(12, 2, is_soft=False)['aksi'], 'hit')
            bj_hist = []
            for i in range(60):
                if i < 33:
                    txt = '🃏 BLACKJACK\nKartu Kamu: 10♠ 8♥ (18)\nKartu Dealer: 10♦ 6♣ 8♠ (24)\nDealer bust! Kamu menang!'
                else:
                    txt = '🃏 BLACKJACK\nKartu Kamu: 10♠ 7♥ (17)\nKartu Dealer: 10♦ 9♣ (19)\nKamu kalah!'
                bj_hist.append({'msg_id': f'bjh_{i}', 'sender_name': 'BotCasino', 'text': txt, 'ts': f'2026-12-15T10:{i % 60:02d}:00+07:00'})
            db.rekam_pesan_batch('grup_bj@g.us', bj_hist, chat_name='Grup BJ')
            dec_kalib = game_agent.keputusan_blackjack(12, 2, is_soft=False, db=db, chat_id='grup_bj@g.us', pengirim='BotCasino')
            self.assertEqual(dec_kalib['aksi'], 'stand')
            self.assertIn('dikalibrasi', dec_kalib['ringkasan'])

            # 3. Roulette Adaptive EV: RNG adil vs bias Markov vs bias Dozen d1 + Quarter-Kelly
            rng = _rnd.Random(42)
            fair_spins = []
            for i in range(120):
                n_spin = rng.randint(0, 36)
                em = '🟢' if n_spin == 0 else ('🔴' if n_spin in game_agent.ROULETTE_RED else '⚫')
                fair_spins.append({
                    'msg_id': f'rf_{i}',
                    'sender_name': 'BotCasino',
                    'text': f'🎡 Roulette Hasil: {em} {n_spin}',
                    'ts': '2026-12-15T11:00:00+07:00',
                })
            db.rekam_pesan_batch('grup_fair@g.us', fair_spins, chat_name='Grup Fair')
            dec_fair = game_agent.keputusan_roulette(db, 'grup_fair@g.us', saldo=10000, min_bet=100, max_bet=500)
            self.assertEqual(dec_fair['aksi'], 'bet')
            self.assertEqual(dec_fair['bet'], 100)
            self.assertEqual(dec_fair['mode'], 'konservatif_rng_adil')
            dec_skip = game_agent.keputusan_roulette(db, 'grup_fair@g.us', saldo=10000, min_bet=100, max_bet=500, hanya_saat_bias=True)
            self.assertEqual(dec_skip['aksi'], 'skip')

            # Bias transisi Markov murni pada warna (selang-seling Merah <-> Hitam)
            red_pool = [1, 12, 14, 19, 25, 36]
            blk_pool = [2, 11, 15, 20, 26, 35]
            markov_spins = [
                {
                    'msg_id': f'rm_{i}',
                    'sender_name': 'BotCasino',
                    'text': f'🎡 Roulette Hasil: 🔴 {red_pool[(i // 2) % len(red_pool)]}' if i % 2 == 0 else f'🎡 Roulette Hasil: ⚫ {blk_pool[(i // 2) % len(blk_pool)]}',
                    'ts': '2026-12-15T11:30:00+07:00',
                }
                for i in range(84)
            ]
            db.rekam_pesan_batch('grup_markov@g.us', markov_spins, chat_name='Grup Markov')
            dec_mkv = game_agent.keputusan_roulette(db, 'grup_markov@g.us', saldo=10000, min_bet=100, max_bet=500)
            self.assertTrue(dec_mkv['bias_terdeteksi'])
            self.assertEqual(dec_mkv['choice'], 'merah')
            self.assertGreater(dec_mkv['bet'], 100)
            self.assertIn('markov', dec_mkv['ringkasan'])

            # Bias kuat Dozen d1 (85 dari 120 spin keluar angka 1-12 -> EV sangat positif!)
            bias_d1 = [
                {'msg_id': f'rd_{i}', 'sender_name': 'BotCasino', 'text': f'🎡 Roulette Hasil: 🔴 {(i % 6) * 2 + 1}' if i < 85 else f'🎡 Roulette Hasil: ⚫ {20 + (i % 8) * 2}', 'ts': '2026-12-15T12:00:00+07:00'}
                for i in range(120)
            ]
            db.rekam_pesan_batch('grup_bias@g.us', bias_d1, chat_name='Grup Bias')
            dec_bias = game_agent.keputusan_roulette(db, 'grup_bias@g.us', saldo=10000, min_bet=100, max_bet=500)
            self.assertTrue(dec_bias['bias_terdeteksi'])
            self.assertEqual(dec_bias['choice'], 'd1')
            self.assertGreater(dec_bias['bet'], 100)
            self.assertLessEqual(dec_bias['bet'], 500)
            self.assertTrue(dec_bias['command'].startswith('/roulette '))
            self.assertTrue(dec_bias['command'].endswith(' d1'))

            # 4. End-to-End Auto-Play Blackjack (/bj -> proteksi multiplayer -> /double -> Dealer bust +200 -> Take-Profit stop!)
            t = 1000.0
            res_start = mgr.mulai_sesi(
                'grup_live_bj@g.us',
                game='blackjack',
                chat_name='Grup Live BJ',
                modal_awal=5000,
                min_bet=100,
                max_bet=500,
                stop_loss=500,
                take_profit=200,
                max_ronde=10,
                bot_sender='BotCasino',
                reply_to_bot=True,
                delay_min=4.0,
                delay_max=5.0,
                sekarang_mono=t,
            )
            self.assertTrue(res_start['ok'])
            self.assertTrue(res_start['game_session_active'])
            self.assertEqual(res_start['next_command'], '/bj 100')

            self.assertEqual(mgr.poll_aksi(sekarang_mono=t + 0.5)['actions'], [])
            pol1 = mgr.poll_aksi(sekarang_mono=t + 1.5)
            self.assertEqual(len(pol1['actions']), 1)
            self.assertEqual(pol1['actions'][0]['text'], '/bj 100')
            mgr.catat_command_terkirim('grup_live_bj@g.us', 'MSG_BOT_KITA_1')

            # Proteksi multiplayer: pesan bot teman yang me-reply pesan pemain lain WAJIB diabaikan!
            ev_orang_lain = mgr.proses_event_grup(
                chat_id='grup_live_bj@g.us',
                msg_id='ev_other',
                sender_name='BotCasino',
                text='🃏 BLACKJACK\nKartu Kamu: 10♠ 6♥ (16)\nKartu Dealer: 10♦ ?\nKetik /hit atau /stand!',
                quoted_stanza_id='MSG_ORANG_LAIN_999',
                sekarang_mono=t + 2.0,
            )
            self.assertFalse(ev_orang_lain['handled'])

            # Balasan bot teman untuk ronde kita (Hard 11 vs Dealer 6 -> wajib pilih /double!)
            ev_hand = mgr.proses_event_grup(
                chat_id='grup_live_bj@g.us',
                msg_id='ev_h1',
                sender_name='BotCasino',
                text='🃏 *BLACKJACK*\nKartu Kamu: 5♠ 6♥ (11)\nKartu Dealer: 6♦ ?\nKetik /hit, /stand, atau /double!',
                quoted_stanza_id='MSG_BOT_KITA_1',
                msg_key={'remoteJid': 'grup_live_bj@g.us', 'id': 'ev_h1'},
                sekarang_mono=t + 2.5,
            )
            self.assertTrue(ev_hand['handled'])
            self.assertEqual(ev_hand['decision'], '/double')

            pol2 = mgr.poll_aksi(sekarang_mono=t + 10.0)
            self.assertEqual(len(pol2['actions']), 1)
            self.assertEqual(pol2['actions'][0]['text'], '/double')
            self.assertEqual(pol2['actions'][0]['reply_msg_key']['id'], 'ev_h1')
            mgr.catat_command_terkirim('grup_live_bj@g.us', 'MSG_BOT_KITA_2')

            # Bot teman balas Dealer Bust -> profit +200 -> kena Take-Profit 200 -> Auto-Stop!
            ev_win = mgr.proses_event_grup(
                chat_id='grup_live_bj@g.us',
                msg_id='ev_w1',
                sender_name='BotCasino',
                text='🃏 *BLACKJACK*\nKartu Kamu: 5♠ 6♥ 9♦ (20)\nKartu Dealer: 6♦ 10♣ 8♠ (24)\nDealer bust! Kamu menang!',
                quoted_stanza_id='MSG_BOT_KITA_2',
                sekarang_mono=t + 12.0,
            )
            self.assertTrue(ev_win['handled'])
            self.assertFalse(ev_win['game_session_active'])
            self.assertIn('Take-Profit tercapai', ev_win['owner_dm'])
            self.assertIn('+200', ev_win['owner_dm'])

            # 5. Auto-Play Roulette + Stop-Loss + Timeout Fail-Safe
            mgr.mulai_sesi(
                'grup_live_rl@g.us',
                game='roulette',
                sumber_chat_id='grup_bias@g.us',
                modal_awal=4000,
                min_bet=100,
                max_bet=200,
                stop_loss=200,
                take_profit=1000,
                max_ronde=5,
                bot_sender='BotCasino',
                delay_min=4.0,
                delay_max=5.0,
                sekarang_mono=t + 20.0,
            )
            p_rl = mgr.poll_aksi(sekarang_mono=t + 22.0)
            self.assertEqual(len(p_rl['actions']), 1)
            self.assertEqual(p_rl['actions'][0]['text'], '/roulette 200 d1')
            ev_lose = mgr.proses_event_grup(
                chat_id='grup_live_rl@g.us',
                msg_id='rl_l1',
                sender_name='BotCasino',
                text='🎡 Roulette Hasil: 🔴 30 Merah\nKamu kalah!',
                sekarang_mono=t + 24.0,
            )
            self.assertTrue(ev_lose['handled'])
            self.assertFalse(ev_lose['game_session_active'])
            self.assertIn('Stop-Loss tercapai', ev_lose['owner_dm'])

            mgr.mulai_sesi(
                'grup_to@g.us',
                game='roulette',
                modal_awal=5000,
                min_bet=100,
                timeout_balasan=20.0,
                sekarang_mono=t + 30.0,
            )
            mgr.poll_aksi(sekarang_mono=t + 32.0)
            p_to = mgr.poll_aksi(sekarang_mono=t + 60.0)
            self.assertFalse(p_to['game_session_active'])
            self.assertEqual(len(p_to['owner_dms']), 1)
            self.assertIn('timeout fail-safe', p_to['owner_dms'][0])

            # 6. Endpoint Lokal /game/control (0 ms tanpa AI) & Isolasi Non-Owner HTTP 403
            with self.assertRaises(HTTPException) as cm_ng:
                api_lokal.game_control(
                    api_lokal.GameControlBody(chat_id='dm', is_group=False, is_owner=False, teks='/game status')
                )
            self.assertEqual(cm_ng.exception.status_code, 403)

            r_bj_adv = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id='dm', is_group=False, is_owner=True, teks='/game saran bj A 6 vs 6')
            )
            self.assertTrue(r_bj_adv['ok'])
            self.assertIn('/double', r_bj_adv['teks'])

            r_rl_adv = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id='dm', is_group=False, is_owner=True, teks='/game saran roulette "Grup Bias"')
            )
            self.assertTrue(r_rl_adv['ok'])
            self.assertIn('d1', r_rl_adv['teks'])

            r_st = api_lokal.game_control(
                api_lokal.GameControlBody(
                    chat_id='grup_bias@g.us', is_group=True, is_owner=True,
                    teks='/game start roulette modal=5000 min=100 max=300 ronde=5 dry=true',
                )
            )
            self.assertTrue(r_st['ok'])
            self.assertTrue(r_st['game_session_active'])

            r_stat = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id='dm', is_group=False, is_owner=True, teks='/game status')
            )
            self.assertTrue(r_stat['ok'])
            self.assertIn('dry_run', r_stat['teks'])

            r_kill = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id='dm', is_group=False, is_owner=True, teks='/stopgame')
            )
            self.assertTrue(r_kill['ok'])
            self.assertFalse(r_kill['game_session_active'])

    def test_ekstraksi_grup_command_ringkas_dan_hybrid_ai_parser(self):
        import json as _json
        from game_engine import ai_parser, arsip_db, ekstraktor_grup, game_agent

        # 1. Uji parser angka & saldo fleksibel (Rp, $, emoji, k/rb/jt)
        self.assertEqual(ekstraktor_grup.ekstrak_saldo_teks('💰 Saldo kamu: Rp 12.500,00'), 12500)
        self.assertEqual(ekstraktor_grup.ekstrak_saldo_teks('Sisa koin: 18.2k'), 18200)
        self.assertEqual(ekstraktor_grup.ekstrak_saldo_teks('🪙 9.400'), 9400)
        self.assertEqual(ekstraktor_grup.ekstrak_saldo_teks('Saldo: 0'), 0)
        self.assertEqual(ekstraktor_grup.ekstrak_delta_koin('Kamu menang +750 koin!\nSaldo: 15.000', outcome='menang'), 750)
        self.assertEqual(ekstraktor_grup.ekstrak_delta_koin('Kalah -300 koin', outcome='kalah'), -300)

        with tempfile.TemporaryDirectory() as tmp_dir:
            db = arsip_db.MemoriDB(os.path.join(tmp_dir, 'olduj.db'))
            mgr = game_agent.GameAutoManager(db)
            api_lokal.set_game_engine(db, mgr)

            cid = '120363414576574128@g.us'
            # Sinkron peserta grup agar @628111222333 otomatis teresolusi jadi "Budi"
            api_lokal.game_sync_participants(
                api_lokal.GameSyncParticipantsBody(
                    chat_id=cid,
                    participants=[
                        {'jid': '628111222333@s.whatsapp.net', 'phone': '628111222333', 'display_name': 'Budi'},
                        {'jid': '628222333444@s.whatsapp.net', 'phone': '628222333444', 'display_name': 'Andi'},
                    ],
                )
            )

            # Simulasi chat grup nyata: ada yang pakai @mention nomor, ada yang hanya korelasi perintah sebelumnya!
            chat_olduj = [
                {'msg_id': 'u1', 'sender_jid': '628222333444@s.whatsapp.net', 'sender_name': 'Andi', 'text': '/roulette 500 merah', 'ts': '2026-12-17T20:00:00+07:00'},
                {'msg_id': 'b1', 'sender_jid': 'bot_teman@s.whatsapp.net', 'sender_name': 'BotTeman', 'text': '🎡 ROULETTE\nHasil: 🔴 17 (Merah)\nKamu menang +500!\nSaldo: 14.500', 'ts': '2026-12-17T20:00:02+07:00'},
                {'msg_id': 'u2', 'sender_jid': '628111222333@s.whatsapp.net', 'sender_name': 'Budi', 'text': '/bj 1000', 'ts': '2026-12-17T20:01:00+07:00'},
                {'msg_id': 'b2', 'sender_jid': 'bot_teman@s.whatsapp.net', 'sender_name': 'BotTeman', 'text': '🃏 BLACKJACK\nPlayer: @628111222333\nKartu Kamu: A♠ K♥ (21)\nKartu Dealer: 10♦ 8♣ (18)\nHasil: *BLACKJACK!* Menang +1.500\nSaldo: 22.000', 'ts': '2026-12-17T20:01:05+07:00'},
                {'msg_id': 'u3', 'sender_jid': '628222333444@s.whatsapp.net', 'sender_name': 'Andi', 'text': '/bal', 'ts': '2026-12-17T20:02:00+07:00'},
                {'msg_id': 'b3', 'sender_jid': 'bot_teman@s.whatsapp.net', 'sender_name': 'BotTeman', 'text': '💰 Saldo kamu sekarang: 14.500 koin', 'ts': '2026-12-17T20:02:01+07:00'},
            ]
            api_lokal.game_record_batch(
                api_lokal.GameRecordBatchBody(chat_id=cid, chat_name='olduj', is_group=True, messages=chat_olduj)
            )
            # Rekam perintah BotKita sendiri lewat /game/sent + balasan saldo dari BotTeman
            api_lokal.game_sent(
                api_lokal.GameSentBody(
                    chat_id=cid,
                    wa_msg_id='bk_1',
                    text='/bal',
                    bot_jid='628999@s.whatsapp.net',
                    bot_phone='628999',
                    ts='2026-12-17T20:03:00+07:00',
                )
            )
            api_lokal.game_record(
                api_lokal.GameRecordBody(
                    chat_id=cid,
                    msg_id='b4',
                    sender_jid='bot_teman@s.whatsapp.net',
                    sender_name='BotTeman',
                    text='💰 Saldo kamu sekarang: 18.200 koin',
                    chat_name='olduj',
                    ts='2026-12-17T20:03:02+07:00',
                )
            )

            # 2. Uji /gm info, /gm saldo, /gm menang langsung di grup (tanpa grup=, bot=, modal=!)
            r_info = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm info', bot_phone='628999')
            )
            self.assertTrue(r_info['ok'])
            self.assertIn('BotTeman', r_info['teks'])
            self.assertIn('18,200', r_info['teks'])
            self.assertIn('Budi', r_info['teks'])
            self.assertIn('Andi', r_info['teks'])

            r_sal = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm saldo budi', bot_phone='628999')
            )
            self.assertTrue(r_sal['ok'])
            self.assertIn('Budi', r_sal['teks'])
            self.assertIn('22,000', r_sal['teks'])
            self.assertNotIn('Andi', r_sal['teks'])

            r_win = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm menang', bot_phone='628999')
            )
            self.assertTrue(r_win['ok'])
            self.assertIn('Budi', r_win['teks'])
            self.assertIn('+1,500', r_win['teks'])
            self.assertIn('Andi', r_win['teks'])
            self.assertIn('+500', r_win['teks'])

            # 3. Uji perintah super ringkas: `/gm rl` langsung LIVE dengan saldo auto 18,200 & bot auto BotTeman!
            r_go = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm rl', bot_phone='628999')
            )
            self.assertTrue(r_go['ok'])
            self.assertTrue(r_go['game_session_active'])
            self.assertIn('Mode: auto', r_go['teks'])
            self.assertIn('18,200', r_go['teks'])
            self.assertIn('botteman', r_go['teks'])
            self.assertTrue(r_go['next_command'].startswith('/roulette 180 '))
            mgr.hentikan_sesi(cid)

            # Shortcut `/gm bj A 6 vs 6` -> langsung saran /double (bukan mulai auto-play!)
            r_adv = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm bj A 6 vs 6')
            )
            self.assertTrue(r_adv['ok'])
            self.assertIn('/double', r_adv['teks'])
            self.assertFalse(mgr.ada_sesi_aktif())

            # Parser opsi ringkas tanpa '=': `/gm rl 100-500 30x -2rb +5rb bias dry`
            r_opt = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm rl 100-500 30x -2rb +5rb dry')
            )
            self.assertTrue(r_opt['ok'])
            self.assertIn('Mode: dry_run', r_opt['teks'])
            self.assertIn('0/30', r_opt['teks'])
            self.assertIn('Bet 100–500', r_opt['teks'])
            self.assertIn('SL -2,000 | TP +5,000', r_opt['teks'])
            mgr.hentikan_sesi(cid)

            # 4. Uji auto CHECKING_BALANCE saat saldo BotKita belum diketahui + cmd_saldo terdeteksi (`/bal`)
            cid_baru = 'grup_cek_saldo@g.us'
            db.rekam_pesan_batch(
                cid_baru,
                [
                    {'msg_id': 'c1', 'sender_name': 'Andi', 'text': '/bal', 'ts': '2026-12-17T20:10:00+07:00'},
                    {'msg_id': 'c2', 'sender_name': 'BotTeman', 'text': '💰 Saldo kamu: 5.000 koin', 'ts': '2026-12-17T20:10:02+07:00'},
                ],
                chat_name='Grup Cek Saldo',
            )
            t0 = 2000.0
            r_bal_start = mgr.mulai_sesi(cid_baru, game='bj', sekarang_mono=t0)
            self.assertEqual(r_bal_start['next_command'], '/bal')
            pol_bal = mgr.poll_aksi(sekarang_mono=t0 + 1.5)
            self.assertEqual(pol_bal['actions'][0]['text'], '/bal')
            mgr.catat_command_terkirim(cid_baru, 'MSG_BAL_1')
            # Bot teman balas saldo asli 25.000 -> otomatis rescale min_bet=250 & jadwalkan `/bj 250`!
            ev_bal = mgr.proses_event_grup(
                chat_id=cid_baru,
                msg_id='ev_bal_1',
                sender_name='BotTeman',
                text='💰 Saldo kamu sekarang: 25.000 koin',
                quoted_stanza_id='MSG_BAL_1',
                sekarang_mono=t0 + 2.5,
            )
            self.assertTrue(ev_bal['handled'])
            pol_bj = mgr.poll_aksi(sekarang_mono=t0 + 5.0)
            self.assertEqual(pol_bj['actions'][0]['text'], '/bj 250')
            mgr.hentikan_sesi(cid_baru)

            # 5. Uji Round-1 Auto-Rebase (mencegah Take-Profit palsu saat saldo asli 42.600 vs default 10.000!)
            cid_rb = 'grup_rebase@g.us'
            mgr.mulai_sesi(cid_rb, game='roulette', bot_sender='BotTeman', sekarang_mono=t0 + 10.0)
            pol_r1 = mgr.poll_aksi(sekarang_mono=t0 + 12.0)
            self.assertTrue(pol_r1['actions'][0]['text'].startswith('/roulette 100 '))
            # Angka 17 (Merah/Ganjil) menang +100, saldo asli 42.600 -> modal_awal direbase ke 42.500 (P/L = +100, sesi tetap jalan!)
            mgr._sesi[cid_rb]['current_choice'] = 'merah'
            ev_r1 = mgr.proses_event_grup(
                chat_id=cid_rb,
                msg_id='ev_rb_1',
                sender_name='BotTeman',
                text='🎡 ROULETTE\nHasil: 🔴 17 Merah\nKamu menang +100!\nSaldo: 42.600',
                sekarang_mono=t0 + 14.0,
            )
            self.assertTrue(ev_r1['handled'])
            self.assertTrue(ev_r1['game_session_active'])
            self.assertEqual(mgr._sesi[cid_rb]['modal_awal'], 42500)
            self.assertEqual(mgr._sesi[cid_rb]['saldo'], 42600)
            mgr.hentikan_sesi(cid_rb)

            # 6. Uji Hybrid AI Parser Multi-Provider Failover (Groq 429 -> Gemini OK), `/gm scan`, & Fallback Live BJ!
            class _RespMock:
                def __init__(self, status_code, payload):
                    self.status_code = status_code
                    self._payload = payload

                def json(self):
                    return self._payload

            ai_parser.reset_cooldown_ai()
            dipanggil = []

            def _fake_post_ai(url, **kwargs):
                dipanggil.append(url)
                if 'groq.com' in url:
                    return _RespMock(429, {'error': {'message': 'rate limit exceeded'}})
                body_str = _json.dumps(kwargs.get('json') or {})
                if 'Sampel pesan grup' in body_str:
                    return _RespMock(
                        200,
                        {
                            'candidates': [{
                                'content': {
                                    'parts': [{
                                        'text': _json.dumps({
                                            'bot_sender': 'BotUnik',
                                            'prefix': '.',
                                            'cmd_roulette': 'rolet',
                                            'cmd_bj': 'bj',
                                            'cmd_hit': 'hit',
                                            'cmd_stand': 'stand',
                                            'cmd_double': 'double',
                                            'cmd_saldo': 'koin',
                                            'reply_to_bot': True,
                                            'regex_roulette': r'Bola=>(\d+)',
                                            'regex_bj': '',
                                            'regex_saldo': '',
                                            'catatan': 'Bot memakai prefix titik dan format Bola=>angka',
                                        }),
                                    }],
                                },
                            }],
                        },
                    )
                # Fallback live event BJ untuk teks non-standar
                return _RespMock(
                    200,
                    {
                        'candidates': [{
                            'content': {
                                'parts': [{
                                    'text': _json.dumps({
                                        'event_type': 'bj_hand',
                                        'player': 'BotKita',
                                        'player_total': 16,
                                        'is_soft': True,
                                        'num_cards': 2,
                                        'dealer_upcard': 6,
                                    }),
                                }],
                            },
                        }],
                    },
                )

            cid_unik = 'grup_unik@g.us'
            db.rekam_pesan_batch(
                cid_unik,
                [
                    {'msg_id': 'uk1', 'sender_name': 'Player1', 'text': '.rolet 100 merah', 'ts': '2026-12-17T21:00:00+07:00'},
                    {'msg_id': 'uk2', 'sender_name': 'BotUnik', 'text': 'Putaran selesai: Bola=>17 | Hadiah +100', 'ts': '2026-12-17T21:00:02+07:00'},
                ],
                chat_name='Grup Unik',
            )
            with patch.object(config, 'GROQ_API_KEY', 'key-groq-test'), \
                 patch.object(config, 'GROQ_MODELS', 'openai/gpt-oss-20b'), \
                 patch.object(config, 'GEMINI_API_KEY', 'key-gem-test'), \
                 patch.object(config, 'GEMINI_MODELS', 'gemini-3.1-flash-lite'), \
                 patch.object(config, 'OPENROUTER_API_KEY', ''), \
                 patch.object(ai_parser.requests, 'post', side_effect=_fake_post_ai):
                # 6a. /gm scan -> Groq kena 429 -> failover ke Gemini -> profil + regex_roulette tersimpan di SQLite!
                r_scan = api_lokal.game_control(
                    api_lokal.GameControlBody(chat_id=cid_unik, is_group=True, is_owner=True, teks='/gm scan')
                )
                self.assertTrue(r_scan['ok'])
                self.assertIn('BotUnik', r_scan['teks'])
                self.assertIn('gemini:gemini-3.1-flash-lite', r_scan['teks'])
                pref_saved = db.baca_pref_game(cid_unik)
                self.assertEqual(pref_saved['prefix'], '.')
                self.assertEqual(pref_saved['cmd_saldo'], 'koin')
                self.assertEqual(pref_saved['regex_roulette'], r'Bola=>(\d+)')

                # /gm stats otomatis memakai regex_roulette hasil kalibrasi tanpa AI lagi!
                r_st_u = api_lokal.game_control(
                    api_lokal.GameControlBody(chat_id=cid_unik, is_group=True, is_owner=True, teks='/gm stats rl')
                )
                self.assertTrue(r_st_u['ok'])
                self.assertIn('Ronde valid: 1', r_st_u['teks'])

                # 6b. Live Auto-Play BJ fallback AI: Groq sudah cooldown (di-bypass!), langsung ke Gemini -> DP pilih `.double`!
                mgr.mulai_sesi(cid_unik, game='bj', modal_awal=5000, min_bet=100, sekarang_mono=t0 + 20.0)
                mgr.poll_aksi(sekarang_mono=t0 + 22.0)  # rilis `.bj 100`
                jml_groq_sebelum = sum(1 for u in dipanggil if 'groq.com' in u)
                ev_aneh = mgr.proses_event_grup(
                    chat_id=cid_unik,
                    msg_id='ev_aneh_1',
                    sender_name='BotUnik',
                    text='Meja 21 -> Tanganmu berisi As dan 5 (total 16), Bandar buka kartu 6, mau nambah atau stop?',
                    sekarang_mono=t0 + 23.0,
                )
                self.assertTrue(ev_aneh['handled'])
                self.assertEqual(ev_aneh['decision'], '.double')
                # Pastikan circuit breaker mem-bypass Groq yg sedang cooldown!
                jml_groq_sesudah = sum(1 for u in dipanggil if 'groq.com' in u)
                self.assertEqual(jml_groq_sebelum, jml_groq_sesudah)
                mgr.hentikan_sesi(cid_unik)

            # 7. Tanpa API key sama sekali -> offline 100% aman tanpa crash
            with patch.object(config, 'GROQ_API_KEY', ''), \
                 patch.object(config, 'GEMINI_API_KEY', ''), \
                 patch.object(config, 'OPENROUTER_API_KEY', ''), \
                 patch.object(config, 'AI_CUSTOM_BASE_URL', ''):
                self.assertFalse(ai_parser.ai_parser_tersedia())
                self.assertIsNone(ai_parser.parse_event_game_ai('tes'))

    def test_frenzy_anti_hijau_anti_profit_hantu_dan_togel(self):
        """Uji perbaikan bug Hijau/0, profit hantu non-pemain, Roulette Frenzy (/spin instan), dan algoritma Togel."""
        import api_lokal
        from game_engine import arsip_db, ekstraktor_grup, game_agent, statistik_chat, togel_engine

        # 1. Pesan lobby 20 detik, 0 pemenang, & leaderboard TIDAK BOLEH diparse sebagai hasil spin Roulette!
        lobby_txt = '🟢 Taruhan berhasil dipasang!\nMenunggu pemain lain 20 detik atau ketik /spin untuk memutar roda.'
        self.assertTrue(statistik_chat.deteksi_lobby_roulette(lobby_txt))
        self.assertIsNone(statistik_chat._ekstrak_ronde_roulette(lobby_txt))
        self.assertIsNone(statistik_chat._ekstrak_ronde_roulette('🎡 Putaran dimulai dalam 20 detik!'))
        self.assertIsNone(statistik_chat._ekstrak_ronde_roulette('🎡 Roulette selesai! Hasil: 0 orang menang.'))
        self.assertIsNone(statistik_chat._ekstrak_ronde_roulette('🏆 TOP SALDO / LEADERBOARD\n1. @TemanNol - 50.000 koin'))

        # Anti nomor HP & anti bullet dash pada ekstrak_delta_koin
        self.assertIsNone(ekstraktor_grup.ekstrak_delta_koin('Hubungi +628123456789 untuk info'))
        self.assertIsNone(ekstraktor_grup.ekstrak_delta_koin('1. @TemanNol - 50.000 koin'))
        self.assertIsNone(ekstraktor_grup.ekstrak_delta_koin('Jackpot pool hadiah hingga 50.000 koin!'))

        with tempfile.TemporaryDirectory() as tmp_dir:
            db = arsip_db.MemoriDB(os.path.join(tmp_dir, 'frenzy_togel.db'))
            mgr = game_agent.GameAutoManager(db)
            api_lokal.set_game_engine(db, mgr)

            # 2. Anti-Hijau/0 pada keputusan_roulette: bahkan dengan 12x angka 0 dari 220 spin, JANGAN pilih 0/Hijau!
            cid_h0 = 'grup_no_hijau@g.us'
            spins_h0 = []
            for i in range(220):
                if i % 18 == 0:
                    num, em = 0, '🟢'
                elif i % 2 == 0:
                    num, em = 7, '🔴'
                else:
                    num, em = 8, '⚫'
                spins_h0.append({
                    'msg_id': f'h0_{i}',
                    'sender_name': 'BotGame',
                    'text': f'🎡 Roulette Hasil: {em} {num}',
                    'ts': '2026-12-18T10:00:00+07:00',
                })
            db.rekam_pesan_batch(cid_h0, spins_h0, chat_name='Grup Anti Hijau')
            dec_h0 = game_agent.keputusan_roulette(db, cid_h0, saldo=10000, min_bet=100, max_bet=500)
            self.assertIn(dec_h0['choice'], ('merah', 'hitam', 'ganjil', 'genap', 'd1', 'd2', 'd3'))
            self.assertNotIn(dec_h0['choice'], ('0', '00', 'hijau'))

            # 3. Anti profit hantu: TemanNol (saldo 0, tidak pernah taruhan) cek /saldo + /daily + masuk leaderboard
            cid_mp = 'grup_mp@g.us'
            api_lokal.game_sync_participants(
                api_lokal.GameSyncParticipantsBody(
                    chat_id=cid_mp,
                    participants=[
                        {'jid': '628111@s.whatsapp.net', 'phone': '628111', 'display_name': 'Andi'},
                        {'jid': '628222@s.whatsapp.net', 'phone': '628222', 'display_name': 'Budi'},
                        {'jid': '628333@s.whatsapp.net', 'phone': '628333', 'display_name': 'TemanNol'},
                    ],
                )
            )
            db.rekam_pesan_batch(
                cid_mp,
                [
                    {'msg_id': 'm1', 'sender_jid': '628333@s.whatsapp.net', 'sender_name': 'TemanNol', 'text': '/saldo', 'ts': '2026-12-18T11:00:00+07:00'},
                    {'msg_id': 'm2', 'sender_jid': 'bot@s.whatsapp.net', 'sender_name': 'BotTeman', 'text': '💰 Saldo kamu sekarang: 0 koin', 'ts': '2026-12-18T11:00:01+07:00'},
                    {'msg_id': 'm3', 'sender_jid': '628333@s.whatsapp.net', 'sender_name': 'TemanNol', 'text': '/daily', 'ts': '2026-12-18T11:00:05+07:00'},
                    {'msg_id': 'm4', 'sender_jid': 'bot@s.whatsapp.net', 'sender_name': 'BotTeman', 'text': '🎁 Bonus daily +50.000 koin berhasil diklaim!', 'ts': '2026-12-18T11:00:06+07:00'},
                    {'msg_id': 'm5', 'sender_jid': 'bot@s.whatsapp.net', 'sender_name': 'BotTeman', 'text': '🏆 TOP SALDO / LEADERBOARD\n1. @628333 - 50.000 koin\n2. @628111 - 15.000 koin', 'ts': '2026-12-18T11:00:10+07:00'},
                    {'msg_id': 'm6', 'sender_jid': '628111@s.whatsapp.net', 'sender_name': 'Andi', 'text': '/roulette 500 merah', 'ts': '2026-12-18T11:00:15+07:00'},
                    {'msg_id': 'm7', 'sender_jid': 'bot@s.whatsapp.net', 'sender_name': 'BotTeman', 'text': lobby_txt, 'ts': '2026-12-18T11:00:16+07:00'},
                    {'msg_id': 'm8', 'sender_jid': '628222@s.whatsapp.net', 'sender_name': 'Budi', 'text': '/roulette 200 hitam', 'ts': '2026-12-18T11:00:18+07:00'},
                    {'msg_id': 'm9', 'sender_jid': '628111@s.whatsapp.net', 'sender_name': 'Andi', 'text': '/spin', 'ts': '2026-12-18T11:00:20+07:00'},
                    {
                        'msg_id': 'm10',
                        'sender_jid': 'bot@s.whatsapp.net',
                        'sender_name': 'BotTeman',
                        'text': '🎡 ROULETTE SPIN\nHasil: 🔴 19 (Merah)\n• @628111 menang +500 (Saldo: 15.500)\n• @628222 kalah -200 (Saldo: 9.800)',
                        'ts': '2026-12-18T11:00:22+07:00',
                    },
                ],
                chat_name='Grup Multiplayer',
            )
            intel_mp = ekstraktor_grup.ekstrak_intel_grup(db, cid_mp, izinkan_ai_fallback=False)
            self.assertEqual(intel_mp['bot_terdeteksi'], 'BotTeman')
            self.assertEqual(intel_mp['total_ronde_roulette'], 1)
            lb_map = {p['nama']: p for p in intel_mp['leaderboard']}
            self.assertNotIn('TemanNol', lb_map)
            self.assertEqual(lb_map['Andi']['menang'], 1)
            self.assertEqual(lb_map['Andi']['net_koin'], 500)
            self.assertEqual(lb_map['Budi']['kalah'], 1)
            self.assertEqual(lb_map['Budi']['net_koin'], -200)
            self.assertEqual(intel_mp['saldo_per_pemain']['TemanNol']['saldo'], 0)

            # 4. Roulette Frenzy Mode: langsung kirim /spin begitu bot teman membalas konfirmasi bet!
            t0 = 7000.0
            r_fz = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid_mp, is_group=True, is_owner=True, teks='/gm frenzy 200 10x modal 5000', bot_phone='628999')
            )
            self.assertTrue(r_fz['ok'])
            self.assertIn('⚡FRENZY', r_fz['teks'])
            mgr._sesi[cid_mp]['pending_action']['execute_after'] = t0 + 1.0
            p_bet = mgr.poll_aksi(sekarang_mono=t0 + 1.1)
            self.assertEqual(len(p_bet['actions']), 1)
            self.assertTrue(p_bet['actions'][0]['text'].startswith('/roulette 200 '))
            pilihan_kita = mgr._sesi[cid_mp]['current_choice']
            self.assertEqual(mgr._sesi[cid_mp]['state'], 'WAITING_BET_CONFIRM')

            # Bot teman membalas konfirmasi taruhan -> Frenzy LANGSUNG antrekan `/spin`!
            ev_cf = mgr.proses_event_grup(
                chat_id=cid_mp,
                msg_id='cf_1',
                sender_name='BotTeman',
                text=lobby_txt,
                bot_phone='628999',
                sekarang_mono=t0 + 2.0,
            )
            self.assertTrue(ev_cf['handled'])
            self.assertEqual(ev_cf['decision'], '/spin')
            self.assertGreater(ev_cf.get('trigger_poll_ms', 0), 0)
            self.assertEqual(mgr._sesi[cid_mp]['state'], 'QUEUED_SPIN')

            p_sp = mgr.poll_aksi(sekarang_mono=t0 + 3.0)
            self.assertEqual(p_sp['actions'][0]['text'], '/spin')
            self.assertEqual(mgr._sesi[cid_mp]['state'], 'WAITING_SPIN_RESULT')

            # Bot teman kirim hasil spin multiplayer yang HANYA me-mention pemenang lain (bukan BotKita)
            angka_lawan = '0' if pilihan_kita != '0' else '7'
            ev_res = mgr.proses_event_grup(
                chat_id=cid_mp,
                msg_id='sp_res_1',
                sender_name='BotTeman',
                text=f'🎡 ROULETTE SPIN\nHasil: 🟢 {angka_lawan}\nPemenang: @628111 menang +500',
                mentioned_jids=['628111@s.whatsapp.net'],
                bot_phone='628999',
                sekarang_mono=t0 + 4.0,
            )
            self.assertTrue(ev_res['handled'])
            # BotKita harus memproses broadcast & mengurangi saldo sendiri (-200), BUKAN menyalin +500 milik Andi!
            self.assertEqual(mgr._sesi[cid_mp]['ronde_selesai'], 1)
            self.assertEqual(mgr._sesi[cid_mp]['saldo'], 4800)
            # Jeda ke ronde 2 cepat (mode Frenzy <= 2.6 dtk)
            self.assertLessEqual(mgr._sesi[cid_mp]['pending_action']['execute_after'] - (t0 + 4.0), 2.6)
            mgr.hentikan_sesi(cid_mp)

            # 4b. Normal 20s Lobby Mode: menunggu lobby & membatalkan /spin cadangan jika hasil datang lebih dulu
            mgr.mulai_sesi(cid_mp, game='roulette', modal_awal=5000, min_bet=200, frenzy=False, sekarang_mono=t0 + 20.0)
            mgr.poll_aksi(sekarang_mono=t0 + 22.0)
            ev_lb = mgr.proses_event_grup(
                chat_id=cid_mp,
                msg_id='lb_norm_1',
                sender_name='BotTeman',
                text=lobby_txt,
                bot_phone='628999',
                sekarang_mono=t0 + 23.0,
            )
            self.assertTrue(ev_lb['handled'])
            self.assertEqual(mgr._sesi[cid_mp]['state'], 'WAITING_SPIN_RESULT')
            self.assertIsNotNone(mgr._sesi[cid_mp]['pending_action'])
            self.assertEqual(mgr._sesi[cid_mp]['pending_action']['text'], '/spin')
            self.assertGreaterEqual(mgr._sesi[cid_mp]['pending_action']['execute_after'] - (t0 + 23.0), 20.0)
            # Hasil datang di detik ke-12 sebelum /spin cadangan terpicu -> cadangan dibatalkan & ronde selesai!
            ev_early = mgr.proses_event_grup(
                chat_id=cid_mp,
                msg_id='sp_early_1',
                sender_name='BotTeman',
                text='🎡 ROULETTE\nHasil: 🔴 19 (Merah)',
                bot_phone='628999',
                sekarang_mono=t0 + 35.0,
            )
            self.assertTrue(ev_early['handled'])
            self.assertEqual(mgr._sesi[cid_mp]['ronde_selesai'], 1)
            mgr.hentikan_sesi(cid_mp)

            # 5. Togel / Tebak Angka: parser leading-zero, stats, saran, bias digit, & Auto-Play!
            self.assertEqual(togel_engine._ekstrak_ronde_togel('🎯 TOGEL 2D\nAngka Keluar: 07')['angka_str'], '07')
            self.assertEqual(togel_engine._ekstrak_ronde_togel('🎱 KELUARAN 4D\nHasil: 0429')['angka_str'], '0429')
            self.assertIsNone(togel_engine._ekstrak_ronde_togel('🎡 Roulette Hasil: 🔴 17 Merah'))

            cid_tg = 'grup_togel@g.us'
            pesan_tg = [
                {'msg_id': 'tcmd_0', 'sender_name': 'Andi', 'text': '/togel 100 47', 'ts': '2026-12-18T12:00:00+07:00'},
            ]
            for i in range(60):
                # Bias kuat pada angka 47 (Kepala=4, Ekor=7)
                angka_s = '47' if i < 24 else f'{(i * 7) % 100:02d}'
                pesan_tg.append({
                    'msg_id': f'tg_{i}',
                    'sender_name': 'BotTogel',
                    'text': f'🎯 TOGEL 2D\nAngka Keluar: {angka_s}\nKamu kalah!',
                    'ts': f'2026-12-18T12:{i % 60:02d}:05+07:00',
                })
            db.rekam_pesan_batch(cid_tg, pesan_tg, chat_name='Grup Togel')

            r_st_tg = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid_tg, is_group=True, is_owner=True, teks='/gm stats togel')
            )
            self.assertTrue(r_st_tg['ok'])
            self.assertIn('2D', r_st_tg['teks'])
            self.assertIn('Kepala', r_st_tg['teks'])
            self.assertIn('47', r_st_tg['teks'])

            r_sr_tg = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid_tg, is_group=True, is_owner=True, teks='/gm saran togel')
            )
            self.assertTrue(r_sr_tg['ok'])
            self.assertEqual(r_sr_tg['decision']['angka'], '47')
            self.assertIn('/togel ', r_sr_tg['decision']['command'])

            # Uji mode range kustom 1-10
            r_sr_10 = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid_tg, is_group=True, is_owner=True, teks='/gm saran togel 1-10')
            )
            self.assertTrue(r_sr_10['ok'])
            self.assertEqual(r_sr_10['decision']['togel_mode'], '1-10')
            self.assertTrue(1 <= int(r_sr_10['decision']['angka']) <= 10)

            # Uji Auto-Play Togel LIVE end-to-end
            r_ap_tg = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid_tg, is_group=True, is_owner=True, teks='/gm togel 100 5x modal 10000')
            )
            self.assertTrue(r_ap_tg['ok'])
            mgr._sesi[cid_tg]['pending_action']['execute_after'] = t0 + 100.0
            p_tg = mgr.poll_aksi(sekarang_mono=t0 + 101.0)
            self.assertEqual(p_tg['actions'][0]['text'], '/togel 200 47')
            self.assertEqual(mgr._sesi[cid_tg]['state'], 'WAITING_TOGEL_RESULT')

            ev_tg = mgr.proses_event_grup(
                chat_id=cid_tg,
                msg_id='tg_win_1',
                sender_name='BotTogel',
                text='🎯 TOGEL 2D\nAngka Keluar: 47\nSelamat kamu menang +7.000!\nSaldo: 17.000',
                sekarang_mono=t0 + 103.0,
            )
            self.assertTrue(ev_tg['handled'])
            self.assertEqual(mgr._sesi[cid_tg]['menang'], 1)
            self.assertEqual(mgr._sesi[cid_tg]['saldo'], 17000)
            mgr.hentikan_sesi(cid_tg)

            # 6. Top Rekor Saldo (ATH) + plain-name multiplayer + anti phone/XP win false positive
            self.assertIsNone(statistik_chat._deteksi_menang_kalah_umum('Hubungi +628123456789'))
            self.assertIsNone(statistik_chat._deteksi_menang_kalah_umum('Kamu mendapat +50 XP!'))
            self.assertFalse(statistik_chat._deteksi_menang_kalah_umum('Tidak ada yang menang!'))

            cid_ath = 'grup_ath@g.us'
            db.rekam_pesan_batch(
                cid_ath,
                [
                    {'msg_id': 'a1', 'sender_jid': '111@s.whatsapp.net', 'sender_name': 'Andi', 'text': '/roulette 1000 merah', 'ts': '2026-12-18T13:00:00+07:00'},
                    {'msg_id': 'a2', 'sender_jid': '222@s.whatsapp.net', 'sender_name': 'Budi', 'text': '/roulette 500 hitam', 'ts': '2026-12-18T13:00:02+07:00'},
                    # Format multiplayer nama polos (tanpa @mention): Andi puncak 40.000, Budi 12.000
                    {
                        'msg_id': 'a3',
                        'sender_jid': 'bot@s.whatsapp.net',
                        'sender_name': 'Sunday',
                        'text': '🎡 ROULETTE\nHasil: 🔴 7 (Merah)\n• Andi: menang +1.000 (Saldo: 40.000)\n• Budi: kalah -500 (Saldo: 12.000)',
                        'ts': '2026-12-18T13:00:10+07:00',
                    },
                    # Kemudian Andi rungkad turun ke 2.500, sedangkan Budi naik ke 18.000
                    {'msg_id': 'a4', 'sender_jid': '111@s.whatsapp.net', 'sender_name': 'Andi', 'text': '/saldo', 'ts': '2026-12-18T14:00:00+07:00'},
                    {'msg_id': 'a5', 'sender_jid': 'bot@s.whatsapp.net', 'sender_name': 'Sunday', 'text': '💰 Saldo kamu sekarang: 2.500 koin', 'ts': '2026-12-18T14:00:01+07:00'},
                    {'msg_id': 'a6', 'sender_jid': '222@s.whatsapp.net', 'sender_name': 'Budi', 'text': '/saldo', 'ts': '2026-12-18T14:05:00+07:00'},
                    {'msg_id': 'a7', 'sender_jid': 'bot@s.whatsapp.net', 'sender_name': 'Sunday', 'text': '💰 Saldo kamu sekarang: 18.000 koin', 'ts': '2026-12-18T14:05:01+07:00'},
                ],
                chat_name='Grup ATH',
            )
            r_ath = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid_ath, is_group=True, is_owner=True, teks='/gm rekor')
            )
            self.assertTrue(r_ath['ok'])
            self.assertIn('Top Rekor Saldo Tertinggi (ATH)', r_ath['teks'])
            # Andi tetap #1 ATH (40,000) meski saldo terkininya turun ke 2,500; Budi #2 (18,000, ATH aktif)
            self.assertIn('🥇 *Andi* — *40,000*', r_ath['teks'])
            self.assertIn('Kini: 2,500', r_ath['teks'])
            self.assertIn('🥈 *Budi* — *18,000*', r_ath['teks'])
            self.assertIn('ATH aktif', r_ath['teks'])

            r_sal_ath = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid_ath, is_group=True, is_owner=True, teks='/gm saldo andi')
            )
            self.assertTrue(r_sal_ath['ok'])
            self.assertIn('2,500', r_sal_ath['teks'])
            self.assertIn('Rekor: *40,000*', r_sal_ath['teks'])

            r_info_ath = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid_ath, is_group=True, is_owner=True, teks='/gm info')
            )
            self.assertTrue(r_info_ath['ok'])
            self.assertIn('Top Rekor Saldo (ATH)', r_info_ath['teks'])
            self.assertIn('40,000', r_info_ath['teks'])

    def test_sunday_mysteries_templates_top_only_togel_frenzy_dan_game_tambahan(self):
        """Uji akurasi 100% template asli bot Sunday (MYSTERIES): /top-only saldo & ATH, Roulette, BJ, Togel 4D Colok + /undi Frenzy, Slot, Mines, Plinko."""
        import api_lokal
        from game_engine import arsip_db, ekstraktor_grup, game_agent, statistik_chat, togel_engine

        with tempfile.TemporaryDirectory() as tmpdir:
            db = arsip_db.MemoriDB(os.path.join(tmpdir, 'memori_sunday.db'))
            mgr = game_agent.GameAutoManager(db)
            api_lokal.set_game_engine(db, mgr)

            cid = '120363414576574128@g.us'
            top_1 = (
                '🏆 *Paling tajir di grup ini*\n\n'
                '🥇 upal 🎩: *51.973*\n'
                '🥈 Ataya 🃏: *18.863*\n'
                '🥉 mai 🕵️: *14.000*\n'
                '4. yasmin: *11.000*\n'
                '5. Puffy: *10.728*\n'
                '6. Miawr 🌸: *7.361*\n'
                '7. K 🔥: *6.868*\n'
                '8. Farhan: *4.215*\n'
                '9. hanafi: *3.218*\n'
                '10. dimz 🤑: *1.637*'
            )
            top_2 = (
                '🏆 *Paling tajir di grup ini*\n\n'
                '🥇 Ataya 🃏: *18.863*\n'
                '🥈 mai 🕵️: *14.000*\n'
                '🥉 yasmin: *11.000*\n'
                '4. Puffy: *10.728*\n'
                '5. Miawr 🌸: *7.361*\n'
                '6. K 📘: *6.878*\n'
                '7. Farhan: *4.215*\n'
                '8. Sandy 🤑: *4.000*\n'
                '9. hanafi: *3.218*\n'
                '10. dimz 🤑: *1.637*'
            )
            top_3 = (
                '🏆 *Paling tajir di grup ini*\n\n'
                '🥇 Ataya 🃏: *21.726*\n'
                '🥈 mai 🕵️: *14.000*\n'
                '🥉 yasmin: *11.000*\n'
                '4. Puffy: *10.728*\n'
                '5. Miawr 🌸: *7.361*\n'
                '6. K 📘: *6.518*\n'
                '7. Farhan: *4.215*\n'
                '8. Sandy 🤑: *3.926*\n'
                '9. hanafi: *3.218*\n'
                '10. dimz 🤑: *1.637*'
            )
            rl_lobby = (
                '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n'
                '🎰 *Roulette dibuka!*\n'
                '@Ataya pasang *5.700* di *hitam*\n\n'
                'Yang mau ikut: /roulette <taruhan> <pilihan>\n'
                'Diputar dalam 20 detik, atau /spin buat langsung.'
            )
            rl_loss = (
                '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n'
                '🔴 *30 MERAH*\n\n'
                '@Ataya: hitam ❌\n'
                '   -5.700  •  Saldo: *0*\n\n'
                '_Ada rahasia yang memang nggak boleh kamu tahu._'
            )
            bj_active = (
                '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n'
                '@Ataya: Q♣ 3♥ (13)\n'
                'Dealer: 8♦ (8) + 1 tertutup\n\n'
                '/hit • /stand'
            )
            bj_bust = (
                '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n'
                '💥 *Bust!* Lewat dari 21.\n'
                '@Ataya: Q♣ 3♥ J♥ (23)\n'
                'Dealer: 8♦ K♦ (18)\n\n'
                '-500 kredit  •  Saldo: *0*\n\n'
                '_Ada rahasia yang memang nggak boleh kamu tahu._'
            )
            tg_lobby = (
                '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n'
                '🎱 *Togel dibuka!*\n'
                '@Ataya pasang *1* (colok) 50, *2* (colok) 50, *3* (colok) 50\n\n'
                'Yang mau ikut: /togel <angka> <taruhan>\n'
                'Diundi dalam 60 detik, atau /undi buat langsung.'
            )
            tg_res = (
                '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n'
                '🎱 *Keluar: 4 2 2 5*\n\n'
                '@Ataya: 1 ❌, 2 ✅ x2,8, 3 ❌, 4 ✅ x2,8, 5 ✅ x2,8, 6 ❌, 7 ❌, 8 ❌, 9 ❌\n'
                '   -30  •  Saldo: *470*\n\n'
                '_Ada rahasia yang memang nggak boleh kamu tahu._'
            )
            slot_win = (
                '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n'
                '🍒 | 🍒 | 🍒\n'
                '@Ataya: Slot x3 ✅\n'
                '   +1.500  •  Saldo: *1.970*\n\n'
                '_Ada rahasia yang memang nggak boleh kamu tahu._'
            )
            mines_loss = (
                '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n'
                '💣 *Kena bom!* Mines meledak.\n'
                '@Ataya: Mines ❌\n'
                '   -300  •  Saldo: *1.670*\n\n'
                '_Ada rahasia yang memang nggak boleh kamu tahu._'
            )
            plinko_win = (
                '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n'
                '⚪ *Plinko* mendarat di 2.5x!\n'
                '@Ataya: Plinko ✅\n'
                '   +250  •  Saldo: *1.920*\n\n'
                '_Ada rahasia yang memang nggak boleh kamu tahu._'
            )

            # 1. Verifikasi parser unit satu per satu pada template verbatim Sunday
            self.assertTrue(statistik_chat.deteksi_lobby_roulette(rl_lobby))
            self.assertIsNone(statistik_chat._ekstrak_ronde_roulette(rl_lobby))
            self.assertTrue(statistik_chat.deteksi_lobby_togel(tg_lobby))
            self.assertIsNone(togel_engine._ekstrak_ronde_togel(tg_lobby))

            rec_rl = statistik_chat._ekstrak_ronde_roulette(rl_loss)
            self.assertIsNotNone(rec_rl)
            self.assertEqual(rec_rl['angka'], '30')
            self.assertEqual(rec_rl['warna'], 'Merah')
            self.assertEqual(rec_rl['menang'], False)

            # BJ active hand: bukan hasil akhir, terbaca sempurna & /double tetap diizinkan pada 2 kartu awal Sunday!
            self.assertIsNone(statistik_chat._ekstrak_ronde_blackjack(bj_active))
            hand_s = game_agent.parse_blackjack_hand_aktif(bj_active)
            self.assertIsNotNone(hand_s)
            self.assertEqual(hand_s['player_total'], 13)
            self.assertEqual(hand_s['dealer_upcard'], 8)
            self.assertTrue(hand_s['can_double_prompt'])

            # BJ Bust: terbaca kalah, skor 23 vs 18, delta -500
            rec_bj = statistik_chat._ekstrak_ronde_blackjack(bj_bust)
            self.assertIsNotNone(rec_bj)
            self.assertEqual(rec_bj['hasil'], 'kalah')
            self.assertEqual(rec_bj['skor_player'], 23)
            self.assertEqual(rec_bj['skor_dealer'], 18)
            self.assertEqual(ekstraktor_grup.ekstrak_delta_koin(bj_bust, outcome='kalah'), -500)

            # Togel 4D ber-spasi: "4 2 2 5" -> "4225"
            rec_tg = togel_engine._ekstrak_ronde_togel(tg_res)
            self.assertIsNotNone(rec_tg)
            self.assertEqual(rec_tg['angka_str'], '4225')

            # Slot, Mines, Plinko tidak boleh pernah salah masuk Blackjack meski header mengandung emoji 🃏!
            for tx_extra in (slot_win, mines_loss, plinko_win):
                self.assertIsNone(statistik_chat._ekstrak_ronde_blackjack(tx_extra))

            # 2. Masukkan seluruh kronologi ke SQLite dan uji ekstrak_intel_grup
            db.rekam_pesan_batch(
                cid,
                [
                    {'msg_id': 's1', 'sender_jid': 'ataya@s.whatsapp.net', 'sender_name': 'Ataya', 'text': '/top', 'ts': '2026-12-18T19:58:00+07:00'},
                    {'msg_id': 's2', 'sender_jid': 'sun@s.whatsapp.net', 'sender_name': 'Sunday', 'text': top_1, 'ts': '2026-12-18T19:58:01+07:00'},
                    {'msg_id': 's3', 'sender_jid': 'ataya@s.whatsapp.net', 'sender_name': 'Ataya', 'text': '/top', 'ts': '2026-12-18T20:02:00+07:00'},
                    {'msg_id': 's4', 'sender_jid': 'sun@s.whatsapp.net', 'sender_name': 'Sunday', 'text': top_2, 'ts': '2026-12-18T20:02:01+07:00'},
                    {'msg_id': 's5', 'sender_jid': 'ataya@s.whatsapp.net', 'sender_name': 'Ataya', 'text': '/top', 'ts': '2026-12-18T20:09:00+07:00'},
                    {'msg_id': 's6', 'sender_jid': 'sun@s.whatsapp.net', 'sender_name': 'Sunday', 'text': top_3, 'ts': '2026-12-18T20:09:01+07:00'},
                    {'msg_id': 's7', 'sender_jid': 'ataya@s.whatsapp.net', 'sender_name': 'Ataya', 'text': '/roulette all hitam', 'ts': '2026-12-18T20:10:00+07:00'},
                    {'msg_id': 's8', 'sender_jid': 'sun@s.whatsapp.net', 'sender_name': 'Sunday', 'text': rl_lobby, 'ts': '2026-12-18T20:10:01+07:00'},
                    {'msg_id': 's9', 'sender_jid': 'ataya@s.whatsapp.net', 'sender_name': 'Ataya', 'text': '/spin', 'ts': '2026-12-18T20:10:03+07:00'},
                    {'msg_id': 's10', 'sender_jid': 'sun@s.whatsapp.net', 'sender_name': 'Sunday', 'text': rl_loss, 'ts': '2026-12-18T20:10:05+07:00'},
                    {'msg_id': 's11', 'sender_jid': 'ataya@s.whatsapp.net', 'sender_name': 'Ataya', 'text': '/bj 500', 'ts': '2026-12-18T20:11:00+07:00'},
                    {'msg_id': 's12', 'sender_jid': 'sun@s.whatsapp.net', 'sender_name': 'Sunday', 'text': bj_active, 'ts': '2026-12-18T20:11:01+07:00'},
                    {'msg_id': 's13', 'sender_jid': 'ataya@s.whatsapp.net', 'sender_name': 'Ataya', 'text': '/hit', 'ts': '2026-12-18T20:11:03+07:00'},
                    {'msg_id': 's14', 'sender_jid': 'sun@s.whatsapp.net', 'sender_name': 'Sunday', 'text': bj_bust, 'ts': '2026-12-18T20:11:04+07:00'},
                    {'msg_id': 's15', 'sender_jid': 'ataya@s.whatsapp.net', 'sender_name': 'Ataya', 'text': '/togel 1 2 3 4 5 6 7 8 9 50', 'ts': '2026-12-18T20:12:00+07:00'},
                    {'msg_id': 's16', 'sender_jid': 'sun@s.whatsapp.net', 'sender_name': 'Sunday', 'text': tg_lobby, 'ts': '2026-12-18T20:12:01+07:00'},
                    {'msg_id': 's17', 'sender_jid': 'ataya@s.whatsapp.net', 'sender_name': 'Ataya', 'text': '/undi', 'ts': '2026-12-18T20:12:03+07:00'},
                    {'msg_id': 's18', 'sender_jid': 'sun@s.whatsapp.net', 'sender_name': 'Sunday', 'text': tg_res, 'ts': '2026-12-18T20:12:05+07:00'},
                    {'msg_id': 's19', 'sender_jid': 'ataya@s.whatsapp.net', 'sender_name': 'Ataya', 'text': '/slot 500', 'ts': '2026-12-18T20:13:00+07:00'},
                    {'msg_id': 's20', 'sender_jid': 'sun@s.whatsapp.net', 'sender_name': 'Sunday', 'text': slot_win, 'ts': '2026-12-18T20:13:02+07:00'},
                    {'msg_id': 's21', 'sender_jid': 'ataya@s.whatsapp.net', 'sender_name': 'Ataya', 'text': '/mines 300', 'ts': '2026-12-18T20:14:00+07:00'},
                    {'msg_id': 's22', 'sender_jid': 'sun@s.whatsapp.net', 'sender_name': 'Sunday', 'text': mines_loss, 'ts': '2026-12-18T20:14:02+07:00'},
                    {'msg_id': 's23', 'sender_jid': 'ataya@s.whatsapp.net', 'sender_name': 'Ataya', 'text': '/plinko 100', 'ts': '2026-12-18T20:15:00+07:00'},
                    {'msg_id': 's24', 'sender_jid': 'sun@s.whatsapp.net', 'sender_name': 'Sunday', 'text': plinko_win, 'ts': '2026-12-18T20:15:02+07:00'},
                ],
                chat_name='olduj',
            )

            intel = ekstraktor_grup.ekstrak_intel_grup(db, cid, izinkan_ai_fallback=False)
            self.assertEqual(intel['bot_terdeteksi'], 'Sunday')
            self.assertEqual(intel['sumber_saldo_mode'], 'top')
            self.assertEqual(intel['total_ronde_roulette'], 1)
            self.assertEqual(intel['total_ronde_bj'], 1)
            self.assertEqual(intel['total_ronde_togel'], 1)
            self.assertEqual(intel['total_ronde_slot'], 1)
            self.assertEqual(intel['total_ronde_mines'], 1)
            self.assertEqual(intel['total_ronde_plinko'], 1)

            # Saldo & ATH HANYA dari `/top`: Ataya tetap 21.726 (tidak tertimpa 0/470/1.920 dari ronde!)
            self.assertEqual(intel['saldo_per_pemain']['Ataya']['saldo'], 21726)
            self.assertEqual(intel['rekor_saldo_per_pemain']['upal']['saldo'], 51973)
            # K 🔥 (6.868) dan K 📘 (6.878 -> 6.518) menyatu jadi 1 entitas 'K'
            self.assertEqual(intel['rekor_saldo_per_pemain']['K']['saldo'], 6878)
            self.assertEqual(intel['saldo_per_pemain']['K']['saldo'], 6518)
            self.assertEqual(intel['top_rekor_saldo'][0]['nama'], 'upal')
            self.assertEqual(intel['top_rekor_saldo'][0]['rekor_saldo'], 51973)
            self.assertEqual(intel['top_rekor_saldo'][1]['nama'], 'Ataya')
            self.assertEqual(intel['top_rekor_saldo'][1]['rekor_saldo'], 21726)

            # Akurasi Win/Loss & Net Koin Ataya:
            # RL(-5700, L), BJ(-500, L), Togel(-30, L), Slot(+1500, W), Mines(-300, L), Plinko(+250, W)
            # Total: W=2, L=4, Net = -5700 - 500 - 30 + 1500 - 300 + 250 = -4780
            lb_map = {p['nama']: p for p in intel['leaderboard']}
            self.assertEqual(lb_map['Ataya']['menang'], 2)
            self.assertEqual(lb_map['Ataya']['kalah'], 4)
            self.assertEqual(lb_map['Ataya']['net_koin'], -4780)
            self.assertAlmostEqual(lb_map['Ataya']['wr'], 33.33, places=1)
            # Miawr tidak pernah main di kronologi ini -> TIDAK BOLEH muncul di leaderboard menang/kalah!
            self.assertNotIn('Miawr', lb_map)

            # 3. Togel Colok Bebas auto-detect + Togel Frenzy (`/gm togel frenzy` -> otomatis kirim `/undi`)
            dec_tg = togel_engine.keputusan_togel(db, cid, saldo=5000, min_bet=50, max_bet=200)
            self.assertEqual(dec_tg['togel_mode'], 'colok')
            self.assertEqual(dec_tg['cmd_undi'], 'undi')
            self.assertRegex(dec_tg['command'], r'^/togel [0-9] 50$')

            t0 = 9000.0
            r_tf = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm togel frenzy 50 5x modal 1000', bot_phone='628999')
            )
            self.assertTrue(r_tf['ok'])
            self.assertIn('⚡FRENZY', r_tf['teks'])
            self.assertIn('/undi', r_tf['teks'])
            mgr._sesi[cid]['pending_action']['execute_after'] = t0 + 1.0
            p_tg = mgr.poll_aksi(sekarang_mono=t0 + 1.1)
            self.assertEqual(len(p_tg['actions']), 1)
            self.assertRegex(p_tg['actions'][0]['text'], r'^/togel [0-9] 50$')
            self.assertEqual(mgr._sesi[cid]['state'], 'WAITING_TOGEL_CONFIRM')
            digit_kita = mgr._sesi[cid]['current_choice']

            # Sunday membalas "Togel dibuka!" -> Togel Frenzy LANGSUNG antrekan `/undi`!
            ev_tl = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='tl_1',
                sender_name='Sunday',
                text=tg_lobby,
                bot_phone='628999',
                sekarang_mono=t0 + 2.0,
            )
            self.assertTrue(ev_tl['handled'])
            self.assertEqual(ev_tl['decision'], '/undi')
            self.assertEqual(mgr._sesi[cid]['state'], 'QUEUED_UNDI')

            p_u = mgr.poll_aksi(sekarang_mono=t0 + 3.0)
            self.assertEqual(p_u['actions'][0]['text'], '/undi')
            self.assertEqual(mgr._sesi[cid]['state'], 'WAITING_UNDI_RESULT')

            # Sunday membalas hasil 4D yang memuat digit_kita -> menang Colok Bebas!
            tg_win_msg = (
                '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n'
                f'🎱 *Keluar: {digit_kita} 9 8 7*\n\n'
                f'@628999: {digit_kita} ✅ x2,8\n'
                '   +90  •  Saldo: *1.090*\n\n'
                '_Ada rahasia yang memang nggak boleh kamu tahu._'
            )
            ev_tw = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='tr_1',
                sender_name='Sunday',
                text=tg_win_msg,
                bot_phone='628999',
                sekarang_mono=t0 + 4.0,
            )
            self.assertTrue(ev_tw['handled'])
            self.assertEqual(mgr._sesi[cid]['menang'], 1)
            self.assertEqual(mgr._sesi[cid]['saldo'], 1090)
            mgr.hentikan_sesi(cid)

            # 4. Uji Top WR Tertinggi: Ataya (6 ronde, WR 33.3%) vs Puffy (1 ronde menang, WR 100%)
            # Karena Ataya punya >= 5 ronde, default `/gm wr` memakai syarat min 5 ronde agar Puffy (1/1) tidak menang mudah!
            db.rekam_pesan_batch(
                cid,
                [
                    {
                        'msg_id': 'wr_puffy_1',
                        'sender_jid': 'sun@s.whatsapp.net',
                        'sender_name': 'Sunday',
                        'text': '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n🔴 *14 MERAH*\n\n@Puffy: merah ✅\n   +200  •  Saldo: *10.928*',
                        'ts': '2026-12-18T20:20:00+07:00',
                    },
                ],
                chat_name='olduj',
            )
            r_wr = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm wr')
            )
            self.assertTrue(r_wr['ok'])
            self.assertIn('Top Winrate (WR) Tertinggi', r_wr['teks'])
            self.assertIn('Syarat min 5 ronde', r_wr['teks'])
            self.assertIn('🥇 *Ataya* — *33.3%*', r_wr['teks'])
            self.assertNotIn('Puffy', r_wr['teks'])

            # Dengan `/gm wr min=1`, Puffy (100.0%) tampil di #1
            r_wr_all = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm wr min=1')
            )
            self.assertTrue(r_wr_all['ok'])
            self.assertIn('🥇 *Puffy* — *100.0%*', r_wr_all['teks'])

            # Pastikan `/gm info` & `/gm menang` juga menampilkan bagian WR Tertinggi & Rekor Streak
            r_info_s = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm info')
            )
            self.assertIn('WR Tertinggi', r_info_s['teks'])
            self.assertIn('Rekor & Streak Saat Ini', r_info_s['teks'])
            self.assertIn('Rekor Lose Streak: *Ataya* (*3x*)', r_info_s['teks'])

            r_menang_s = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm menang')
            )
            self.assertIn('WR Tertinggi', r_menang_s['teks'])
            self.assertIn('Rekor Streak', r_menang_s['teks'])

            # 5. Uji `/gm streak` & `/gm streak <nama>` (Rekor Win Streak, Rekor Lose Streak, & Streak Saat Ini)
            db.rekam_pesan_batch(
                cid,
                [
                    {
                        'msg_id': 'wr_puffy_2',
                        'sender_jid': 'sun@s.whatsapp.net',
                        'sender_name': 'Sunday',
                        'text': '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n🔴 *7 MERAH*\n\n@Puffy: merah ✅\n   +200  •  Saldo: *11.128*',
                        'ts': '2026-12-18T20:21:00+07:00',
                    },
                ],
                chat_name='olduj',
            )
            r_st = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm streak')
            )
            self.assertTrue(r_st['ok'])
            self.assertIn('Streak Saat Ini (Aktif)', r_st['teks'])
            self.assertIn('Win Streak 2x', r_st['teks'])
            self.assertIn('Rekor Win Streak Terpanjang', r_st['teks'])
            self.assertIn('🥇 *Puffy* — *2x*', r_st['teks'])
            self.assertIn('Rekor Lose Streak Terpanjang', r_st['teks'])
            self.assertIn('🥇 *Ataya* — *3x*', r_st['teks'])

            r_st_a = api_lokal.game_control(
                api_lokal.GameControlBody(chat_id=cid, is_group=True, is_owner=True, teks='/gm streak ataya')
            )
            self.assertTrue(r_st_a['ok'])
            self.assertIn('Saat ini: *🔥 W:1x*', r_st_a['teks'])
            self.assertIn('Rekor Win: *🔥1x*', r_st_a['teks'])
            self.assertIn('Rekor Lose: *💀3x*', r_st_a['teks'])

            # 6. Anti pemain palsu "Pemain" & dukungan nama 1 huruf `@K:`
            db.rekam_pesan_batch(
                cid,
                [
                    {
                        'msg_id': 'no_player_rl',
                        'sender_jid': 'sun@s.whatsapp.net',
                        'sender_name': 'Sunday',
                        'text': '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n⚫ *15 HITAM*\n\nKamu kalah -100 kredit',
                        'ts': '2026-12-18T21:30:00+07:00',
                    },
                    {
                        'msg_id': 'k_one_char_rl',
                        'sender_jid': 'sun@s.whatsapp.net',
                        'sender_name': 'Sunday',
                        'text': '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n🔴 *18 MERAH*\n\n@K: merah ✅\n   +300  •  Saldo: *6.818*',
                        'ts': '2026-12-18T21:31:00+07:00',
                    },
                ],
                chat_name='olduj',
            )
            intel_clean = ekstraktor_grup.ekstrak_intel_grup(db, cid, izinkan_ai_fallback=False)
            lb_names = {p['nama'] for p in intel_clean['leaderboard']}
            self.assertNotIn('Pemain', lb_names)
            self.assertIn('K', lb_names)

    def test_blackjack_double_fix_bust_scale_adaptif_dan_kunci_untung(self):
        from game_engine import arsip_db, game_agent

        with tempfile.TemporaryDirectory() as tmp_dir:
            db = arsip_db.MemoriDB(os.path.join(tmp_dir, 'bj_upgrade.db'))
            mgr = game_agent.GameAutoManager(db)
            cid = '120363999000111222@g.us'

            # 1. Proteksi bug bust_scale: arsip RNG murni Sunday dengan banyak Player Bust tidak boleh
            #    merusak Basic Strategy (Hard 15 vs Dealer 6 WAJIB tetap STAND, bukan HIT!)
            arsip_rng = []
            # 25 ronde player bust (dealer tidak bermain, skor 18) + 5 natural BJ + 50 showdown (14 dealer bust = 28.0%)
            for i in range(25):
                arsip_rng.append({
                    'msg_id': f'pb_{i}',
                    'sender_name': 'Sunday',
                    'text': '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n💥 *Bust!* Lewat dari 21.\n@Ataya: Q♣ 3♥ J♥ (23)\nDealer: 8♦ K♦ (18)\n-500 kredit',
                    'ts': f'2026-12-20T10:{i % 60:02d}:00+07:00',
                })
            for i in range(5):
                arsip_rng.append({
                    'msg_id': f'nbj_{i}',
                    'sender_name': 'Sunday',
                    'text': '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n🎉 *BLACKJACK!*\n@Ataya: A♠ K♥ (21)\nDealer: 9♦ 8♣ (17)\n+750 kredit',
                    'ts': f'2026-12-20T11:{i % 60:02d}:00+07:00',
                })
            for i in range(50):
                if i < 14:
                    txt = '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n🎉 *Menang!* Dealer bust.\n@Ataya: 10♠ 8♥ (18)\nDealer: 6♦ K♣ 8♠ (24)\n+500 kredit'
                else:
                    txt = '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n😢 *Kalah!*\n@Ataya: 10♠ 7♥ (17)\nDealer: 10♦ 9♣ (19)\n-500 kredit'
                arsip_rng.append({
                    'msg_id': f'sd_{i}',
                    'sender_name': 'Sunday',
                    'text': txt,
                    'ts': f'2026-12-20T12:{i % 60:02d}:00+07:00',
                })
            db.rekam_pesan_batch(cid, arsip_rng, chat_name='Grup Sunday RNG')

            profil = game_agent.ekstrak_profil_blackjack_arsip(db, cid, pengirim='Sunday')
            self.assertEqual(profil['n_dealer_played'], 50)
            self.assertAlmostEqual(profil['bust_scale'], 1.0, places=3)
            dec_15v6 = game_agent.keputusan_blackjack(15, 6, is_soft=False, db=db, chat_id=cid, pengirim='Sunday')
            self.assertEqual(dec_15v6['aksi'], 'stand')
            dec_13v6 = game_agent.keputusan_blackjack(13, 6, is_soft=False, db=db, chat_id=cid, pengirim='Sunday')
            self.assertEqual(dec_13v6['aksi'], 'stand')

            # 2. Parser nama ber-badge `@Ataya 🃏:` + can_double_prompt True (Sunday) vs larangan eksplisit
            hand_badge = game_agent.parse_blackjack_hand_aktif(
                '✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n@Ataya 🃏: 5♣ 6♥ (11)\nDealer: 6♦ ?\n/hit • /stand'
            )
            self.assertIsNotNone(hand_badge)
            self.assertEqual(hand_badge['player_total'], 11)
            self.assertEqual(hand_badge['dealer_upcard'], 6)
            self.assertTrue(hand_badge['can_double_prompt'])

            hand_nodbl = game_agent.parse_blackjack_hand_aktif(
                '🃏 BLACKJACK\nKamu: 5♣ 6♥ (11)\nDealer: 6♦ ?\nTidak bisa double di mode ini.'
            )
            self.assertIsNotNone(hand_nodbl)
            self.assertFalse(hand_nodbl['can_double_prompt'])

            # 3. Uji hitung_bet_adaptif: naik 2x->4x->8x saat menang, reset di ke-4 & saat kalah, cadangan /double, pas TP, & flat
            b0, _ = game_agent.hitung_bet_blackjack(10000, 200, 2000, modal_awal=10000, win_streak=0, take_profit=5000, stop_loss=2500)
            b1, _ = game_agent.hitung_bet_blackjack(10200, 200, 2000, modal_awal=10000, win_streak=1, take_profit=5000, stop_loss=2500)
            b2, _ = game_agent.hitung_bet_blackjack(10600, 200, 2000, modal_awal=10000, win_streak=2, take_profit=5000, stop_loss=2500)
            b3, _ = game_agent.hitung_bet_blackjack(11400, 200, 2000, modal_awal=10000, win_streak=3, take_profit=5000, stop_loss=2500)
            b4, _ = game_agent.hitung_bet_blackjack(13000, 200, 2000, modal_awal=10000, win_streak=4, take_profit=5000, stop_loss=2500)
            b_loss, _ = game_agent.hitung_bet_blackjack(9600, 200, 2000, modal_awal=10000, win_streak=0, lose_streak=2, take_profit=5000, stop_loss=2500)
            b_near_tp, _ = game_agent.hitung_bet_blackjack(14700, 200, 2000, modal_awal=10000, win_streak=2, take_profit=5000, stop_loss=2500)
            b_dbl_res, _ = game_agent.hitung_bet_blackjack(1000, 200, 2000, modal_awal=1000, win_streak=3, take_profit=5000, stop_loss=1000)
            b_flat, _ = game_agent.hitung_bet_blackjack(12000, 200, 2000, modal_awal=10000, win_streak=3, mode_bet='flat')
            self.assertEqual(b0, 200)
            self.assertEqual(b1, 400)
            self.assertEqual(b2, 800)
            self.assertGreaterEqual(b3, 1600)
            self.assertLessEqual(b3, 2000)
            self.assertLess(b4, b3)           # Siklus 4x menang reset ke base (kunci untung)
            self.assertEqual(b_loss, 200)     # Kalah langsung balik min_bet (bukan Martingale)
            self.assertEqual(b_near_tp, 300)  # Sisa ke TP = 300 -> tidak overbet!
            self.assertLessEqual(b_dbl_res, 500)  # Sisakan minimal 50% saldo untuk /double
            self.assertEqual(b_flat, 200)

            # 4. End-to-End Auto-Play BJ: /double aktif -> fallback saat /double ditolak -> bet naik saat menang -> Kunci Untung otomatis!
            t = 5000.0
            mgr.mulai_sesi(
                cid,
                game='bj',
                modal_awal=10000,
                min_bet=200,
                max_bet=2000,
                stop_loss=2500,
                take_profit=4000,
                max_ronde=20,
                bot_sender='Sunday',
                sekarang_mono=t,
            )
            # Ronde 1: mulai di /bj 200
            p1 = mgr.poll_aksi(sekarang_mono=t + 10.0)
            self.assertEqual(p1['actions'][0]['text'], '/bj 200')
            # Sunday kasih 11 vs 6 tanpa menulis `/double` -> bot WAJIB kirim `/double`!
            ev_h1 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='h1',
                sender_name='Sunday',
                text='✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n@Ataya: 5♣ 6♥ (11)\nDealer: 6♦ ?\n/hit • /stand',
                sekarang_mono=t + 11.0,
            )
            self.assertEqual(ev_h1['decision'], '/double')
            p_dbl = mgr.poll_aksi(sekarang_mono=t + 20.0)
            self.assertEqual(p_dbl['actions'][0]['text'], '/double')
            # Simulasikan bot menolak `/double` -> bot otomatis fallback ke `/hit`!
            ev_rej = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='rej1',
                sender_name='Sunday',
                text='⚠️ Tidak bisa double di ronde ini.',
                sekarang_mono=t + 21.0,
            )
            self.assertTrue(ev_rej['handled'])
            self.assertEqual(ev_rej['decision'], '/hit')
            mgr.poll_aksi(sekarang_mono=t + 23.0)
            # Ronde 1 menang besar -> saldo 13.000 (profit +3.000 >= 65% dari TP 4.000 -> Kunci Untung aktif di batas +1.500!)
            ev_w1 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='w1',
                sender_name='Sunday',
                text='✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n🎉 *Menang!*\n@Ataya: 5♣ 6♥ K♠ (21)\nDealer: 6♦ 10♣ 9♠ (25)\n+3.000 kredit • Saldo: *13.000*',
                sekarang_mono=t + 25.0,
            )
            self.assertTrue(ev_w1['game_session_active'])
            # Ronde 2: karena menang 1x + surplus profit -> bet otomatis NAIK di atas min_bet 200!
            p2 = mgr.poll_aksi(sekarang_mono=t + 40.0)
            cmd_r2 = p2['actions'][0]['text']
            self.assertTrue(cmd_r2.startswith('/bj '))
            bet_r2 = int(cmd_r2.split()[1])
            self.assertGreater(bet_r2, 200)
            self.assertLessEqual(bet_r2, 1000)  # Sisa ke TP = 1.000 -> anti-overbet!
            # Ronde 2 kalah turun ke saldo 11.400 (profit +1.400 <= batas aman +1.500) -> Kunci Untung otomatis STOP sambil UNTUNG!
            ev_l2 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='l2',
                sender_name='Sunday',
                text='✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n💥 *Bust!* Lewat dari 21.\n@Ataya: Q♣ 4♥ K♥ (24)\nDealer: 9♦ 10♦ (19)\n-1.600 kredit • Saldo: *11.400*',
                sekarang_mono=t + 42.0,
            )
            self.assertFalse(ev_l2['game_session_active'])
            self.assertIn('Kunci Untung otomatis', ev_l2['owner_dm'])

            # 5. Roulette adaptif: menang 1x otomatis menaikkan bet di dalam [min_bet, max_bet]
            cid_rl = '120363999000111333@g.us'
            mgr.mulai_sesi(
                cid_rl,
                game='rl',
                modal_awal=10000,
                min_bet=200,
                max_bet=1600,
                stop_loss=2500,
                take_profit=5000,
                frenzy=False,
                bot_sender='Sunday',
                sekarang_mono=t + 100.0,
            )
            pr1 = mgr.poll_aksi(sekarang_mono=t + 115.0)
            self.assertTrue(pr1['actions'][0]['text'].startswith('/roulette 200 '))
            mgr._sesi[cid_rl]['current_choice'] = 'merah'
            mgr.proses_event_grup(
                chat_id=cid_rl,
                msg_id='rlw1',
                sender_name='Sunday',
                text='✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n🔴 *18 MERAH*\n\n@Ataya: merah ✅\n   +200  •  Saldo: *10.200*',
                sekarang_mono=t + 117.0,
            )
            pr2 = mgr.poll_aksi(sekarang_mono=t + 135.0)
            self.assertTrue(pr2['actions'][0]['text'].startswith('/roulette 400 '))
            mgr.hentikan_sesi(cid_rl)

    def test_blackjack_advanced_52deck_peek_goal_aware_dan_joker_skin(self):
        from game_engine import arsip_db, game_agent, statistik_chat

        # 1. Verifikasi Sunday JOKER skin (emoji suit 10❤️ Q♦️, 🤝 Seri, 💸 Kalah)
        joker_seri = (
            '★ 🃏 *J O K E R* 🎩 ★\n\n'
            '🤝 *Seri*, taruhan balik.\n'
            '@Akira: 10❤️ Q♦️ (20)\n'
            'Dealer: A♦️ 5♦️ 4♦️ (20)\n\n'
            '+0 kredit • Saldo: *6.556*'
        )
        joker_kalah = (
            '★ 🃏 *J O K E R* 🎩 ★\n\n'
            '💸 *Kalah.*\n'
            '@Akira: 3♠️ 10❤️ (13)\n'
            'Dealer: 6♦️ A♦️ (17)\n\n'
            '-320 kredit • Saldo: *6.026*'
        )
        joker_aktif = (
            '★ 🃏 *J O K E R* 🎩 ★\n\n'
            '@Akira: 5❤️ 6♦️ 5♣️ (16)\n'
            'Dealer: 10♠️ ?\n'
            '/hit • /stand'
        )
        rec_s = statistik_chat._ekstrak_ronde_blackjack(joker_seri)
        self.assertIsNotNone(rec_s)
        self.assertEqual(rec_s['hasil'], 'seri')
        self.assertEqual(rec_s['skor_player'], 20)
        self.assertEqual(rec_s['skor_dealer'], 20)

        rec_k = statistik_chat._ekstrak_ronde_blackjack(joker_kalah)
        self.assertIsNotNone(rec_k)
        self.assertEqual(rec_k['hasil'], 'kalah')
        self.assertEqual(rec_k['skor_player'], 13)
        self.assertEqual(rec_k['skor_dealer'], 17)

        hand_j = game_agent.parse_blackjack_hand_aktif(joker_aktif)
        self.assertIsNotNone(hand_j)
        self.assertEqual(hand_j['player_total'], 16)
        self.assertEqual(hand_j['num_cards'], 3)
        self.assertEqual(hand_j['dealer_upcard'], 10)
        self.assertEqual(hand_j['raw_player_cards'], [5, 6, 5])

        # 2. 52-Card Composition-Dependent Exact DP (S17 + Dealer-Peek)
        # 5+6+5 (16 3-card) & 3+4+5+4 (16 4-card) vs 10 -> STAND, sedangkan 10+6 vs 10 -> HIT!
        self.assertEqual(
            game_agent.keputusan_blackjack(16, 10, num_cards=3, can_double=False, player_cards=[5, 6, 5])['aksi'],
            'stand',
        )
        self.assertEqual(
            game_agent.keputusan_blackjack(16, 10, num_cards=4, can_double=False, player_cards=[3, 4, 5, 4])['aksi'],
            'stand',
        )
        self.assertEqual(
            game_agent.keputusan_blackjack(16, 10, num_cards=2, can_double=False, player_cards=[10, 6])['aksi'],
            'hit',
        )
        # 10+2 vs 4 -> HIT, sedangkan 7+5 vs 4 -> STAND!
        self.assertEqual(
            game_agent.keputusan_blackjack(12, 4, num_cards=2, can_double=True, player_cards=[10, 2])['aksi'],
            'hit',
        )
        self.assertEqual(
            game_agent.keputusan_blackjack(12, 4, num_cards=2, can_double=True, player_cards=[7, 5])['aksi'],
            'stand',
        )
        # 4+5 (9) vs 2 -> DOUBLE di 52-dek S17!
        self.assertEqual(
            game_agent.keputusan_blackjack(9, 2, num_cards=2, can_double=True, player_cards=[4, 5])['aksi'],
            'double',
        )

        # 3. Dealer-Peek Conditioning: 11 vs 10 & 11 vs A -> DOUBLE!
        self.assertEqual(
            game_agent.keputusan_blackjack(11, 10, num_cards=2, can_double=True, player_cards=[5, 6], dealer_peek=True)['aksi'],
            'double',
        )
        self.assertEqual(
            game_agent.keputusan_blackjack(11, 11, num_cards=2, can_double=True, player_cards=[5, 6], dealer_peek=True)['aksi'],
            'double',
        )

        # 4. Goal-Aware /double Control (dekat TP & dekat SL)
        # Dekat TP (sisa_tp=400, bet=400): 11 vs 10 pilih HIT karena 1 menang biasa sudah tembus TP!
        self.assertEqual(
            game_agent.keputusan_blackjack(
                11, 10, num_cards=2, can_double=True, player_cards=[5, 6], sisa_tp=400, current_bet=400
            )['aksi'],
            'hit',
        )
        # Dekat TP (sisa_tp=600, bet=400): 11 vs 6 tetap DOUBLE (monster edge), tapi 9 vs 2 pilih HIT (terlalu tipis)!
        self.assertEqual(
            game_agent.keputusan_blackjack(
                11, 6, num_cards=2, can_double=True, player_cards=[5, 6], sisa_tp=600, current_bet=400
            )['aksi'],
            'double',
        )
        self.assertEqual(
            game_agent.keputusan_blackjack(
                9, 2, num_cards=2, can_double=True, player_cards=[4, 5], sisa_tp=600, current_bet=400
            )['aksi'],
            'hit',
        )
        # Dekat SL (sisa_sl=400, bet=400): 9 vs 2 skip double tipis, tapi 11 vs 6 tetap DOUBLE!
        self.assertEqual(
            game_agent.keputusan_blackjack(
                9, 2, num_cards=2, can_double=True, player_cards=[4, 5], sisa_sl=400, current_bet=400
            )['aksi'],
            'hit',
        )
        self.assertEqual(
            game_agent.keputusan_blackjack(
                11, 6, num_cards=2, can_double=True, player_cards=[5, 6], sisa_sl=400, current_bet=400
            )['aksi'],
            'double',
        )

        # 5. End-to-End Live Auto-Play + `/gm bj 5 6 5 vs 10` manual command
        with tempfile.TemporaryDirectory() as tmp_dir:
            db = arsip_db.MemoriDB(os.path.join(tmp_dir, 'bj_adv.db'))
            mgr = game_agent.GameAutoManager(db)
            cid = '120363888000111222@g.us'

            # Manual `/gm bj 5 6 5 vs 10` -> pakai 52-Dek Eksak -> /stand
            res_m = game_agent.jalankan_perintah_game_lokal(mgr, db, '/gm bj 5 6 5 vs 10', chat_id=cid, is_group=True)
            self.assertTrue(res_m['ok'])
            self.assertEqual(res_m['decision']['aksi'], 'stand')
            self.assertIn('52-Dek Eksak', res_m['teks'])

            # Live Auto-Play: tangan 5❤️ 6♦️ 5♣️ (16) vs 10♠️ -> bot memilih `/stand`!
            t = 6000.0
            mgr.mulai_sesi(
                cid,
                game='bj',
                modal_awal=10000,
                min_bet=400,
                max_bet=2000,
                stop_loss=2000,
                take_profit=4000,
                bot_sender='Sunday',
                sekarang_mono=t,
            )
            mgr.poll_aksi(sekarang_mono=t + 10.0)
            ev1 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='adv_h1',
                sender_name='Sunday',
                text=joker_aktif,
                sekarang_mono=t + 11.0,
            )
            self.assertEqual(ev1['decision'], '/stand')

            # Simulasikan posisi tinggal 400 lagi ke TP (+3.600 dari +4.000), bet 400, dapat 5❤️ 6♦️ (11) vs 10♠️ -> Goal-Aware tahan jadi `/hit`!
            mgr._sesi[cid]['saldo'] = 13600
            mgr._sesi[cid]['hand_steps'] = 0
            mgr._sesi[cid]['state'] = 'WAITING_BJ_DEAL'
            ev2 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='adv_h2',
                sender_name='Sunday',
                text='★ 🃏 *J O K E R* 🎩 ★\n\n@Akira: 5❤️ 6♦️ (11)\nDealer: 10♠️ ?\n/hit • /stand',
                sekarang_mono=t + 20.0,
            )
            self.assertEqual(ev2['decision'], '/hit')
            mgr.hentikan_sesi(cid)

    def test_mines_autoplay_3_kotak_cashout_stiker_dan_bet_adaptif(self):
        from game_engine import arsip_db, ekstraktor_grup, game_agent

        # 1. Verifikasi rumus pengali Sunday Mines 5x5 (3 bom) cocok persis 100%
        expected_sunday = {1: 1.09, 2: 1.24, 3: 1.43, 4: 1.66, 5: 1.93, 7: 2.70, 8: 3.24, 10: 4.85}
        for k_step, mult_exp in expected_sunday.items():
            self.assertAlmostEqual(game_agent.estimasi_mult_mines(bom=3, buka=k_step), mult_exp, places=2)

        # 2. Verifikasi hitung_bet_mines: compounding khusus Mines `1.43^step` (5 siklus -> maks rugi 1 siklus ~-1x base!)
        bm0, _ = game_agent.hitung_bet_mines(10000, 200, 2000, modal_awal=10000, win_streak=0, take_profit=5000, stop_loss=2500)
        bm1, _ = game_agent.hitung_bet_mines(10086, 200, 2000, modal_awal=10000, win_streak=1, take_profit=5000, stop_loss=2500)
        bm2, _ = game_agent.hitung_bet_mines(10206, 200, 2000, modal_awal=10000, win_streak=2, take_profit=5000, stop_loss=2500)
        bm3, _ = game_agent.hitung_bet_mines(10378, 200, 2000, modal_awal=10000, win_streak=3, take_profit=5000, stop_loss=2500)
        bm4, _ = game_agent.hitung_bet_mines(10627, 200, 2000, modal_awal=10000, win_streak=4, take_profit=5000, stop_loss=2500)
        bm5, _ = game_agent.hitung_bet_mines(10983, 200, 2000, modal_awal=10000, win_streak=5, take_profit=5000, stop_loss=2500)
        bm_loss, _ = game_agent.hitung_bet_mines(9600, 200, 2000, modal_awal=10000, win_streak=0, lose_streak=1, take_profit=5000, stop_loss=2500)
        bm_near_tp, _ = game_agent.hitung_bet_mines(14570, 200, 2000, modal_awal=10000, win_streak=4, take_profit=5000, stop_loss=2500)
        # Hard Stop-Loss cap: meski sedang untung (+1.500), 1 ronde TIDAK BOLEH melebihi batas SL (2.000)!
        bm_sl_cap, _ = game_agent.hitung_bet_mines(11500, 1000, 5000, modal_awal=10000, win_streak=4, take_profit=10000, stop_loss=2000)
        bm_past_sl, _ = game_agent.hitung_bet_mines(8000, 200, 2000, modal_awal=10000, win_streak=0, take_profit=5000, stop_loss=2000)
        self.assertEqual(bm0, 200)
        self.assertEqual(bm1, 280)
        self.assertEqual(bm2, 400)
        self.assertEqual(bm3, 580)
        self.assertGreaterEqual(bm4, 830)
        self.assertLessEqual(bm4, 850)
        # Pastikan jika kalah di langkah ke-4 pun total rugi bersih siklus tetap sekitar -1x base (~-213, bukan -1.000!)
        self.assertLessEqual(bm4 - 627, 230)
        self.assertLess(bm5, bm4)  # Siklus ke-5 kunci untung -> balik base!
        self.assertEqual(bm_loss, 200)
        # Sisa TP = 430, profit_mult = 0.43 -> butuh_bet = 1000 (tidak overbet!)
        self.assertEqual(bm_near_tp, 1000)
        # Bet tidak boleh melewati SL=2000 walau max_bet=5000 dan sedang profit +1500!
        self.assertLessEqual(bm_sl_cap, 2000)
        self.assertEqual(bm_past_sl, 0)

        # Verifikasi ekstrak_saldo_teks tidak ketukar Tabungan / Total kredit
        self.assertEqual(
            ekstraktor_grup.ekstrak_saldo_teks('💰 Saldo: *10.000*\n🏦 Tabungan: *50.000*\nTotal kredit: *60.000*'),
            10000,
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            db = arsip_db.MemoriDB(os.path.join(tmp_dir, 'mines_auto.db'))
            mgr = game_agent.GameAutoManager(db)
            cid = '120363777000111222@g.us'

            # 3. Verifikasi max_bet eksplisit di atas modal_awal tetap dipertahankan & signed `sl=-2rb tp=+5rb` ter-parse!
            r_big = game_agent.jalankan_perintah_game_lokal(
                mgr, db, '/gm mines 10rb 2rb-50rb tp=+90rb sl=-10rb 50x nokunci dry', chat_id=cid, is_group=True
            )
            self.assertTrue(r_big['ok'])
            self.assertEqual(mgr._sesi[cid]['max_bet'], 50000)
            self.assertEqual(mgr._sesi[cid]['stop_loss'], 10000)
            self.assertEqual(mgr._sesi[cid]['take_profit'], 90000)
            mgr.hentikan_sesi(cid)

            # Explicit SL -2rb tidak boleh diam-diam dinaikkan ke 3rb walau user menulis min_bet 3rb!
            r_sl_clamp = game_agent.jalankan_perintah_game_lokal(
                mgr, db, '/gm mines 10rb 3rb-5rb -2rb dry', chat_id=cid, is_group=True
            )
            self.assertTrue(r_sl_clamp['ok'])
            self.assertEqual(mgr._sesi[cid]['stop_loss'], 2000)
            self.assertEqual(mgr._sesi[cid]['min_bet'], 2000)
            self.assertEqual(r_sl_clamp['next_command'], '/mines 2000')
            mgr.hentikan_sesi(cid)

            # 4. Verifikasi opsi kustom `4kotak 5bom`
            r_cust = game_agent.jalankan_perintah_game_lokal(
                mgr, db, '/gm mines 10rb 200-1000 4kotak 5bom dry', chat_id=cid, is_group=True
            )
            self.assertTrue(r_cust['ok'])
            self.assertEqual(mgr._sesi[cid]['mines_target_buka'], 4)
            self.assertEqual(mgr._sesi[cid]['mines_bom'], 5)
            self.assertEqual(r_cust['next_command'], '/mines 200 5')
            mgr.hentikan_sesi(cid)

            # 5. End-to-End Mines Batch: /mines -> `/buka n1 n2 n3` sekaligus -> /cashout -> naik 1.43x (/mines 280) -> BOOM batal & reset!
            t = 7000.0
            res_start = game_agent.jalankan_perintah_game_lokal(
                mgr, db, '/gm mines 10rb 200-2000 +5rb -2rb 20x @Sunday', chat_id=cid, is_group=True
            )
            self.assertTrue(res_start['ok'])
            self.assertEqual(mgr._sesi[cid]['mines_bom'], 3)
            self.assertEqual(mgr._sesi[cid]['mines_target_buka'], 3)
            mgr._sesi[cid]['pending_action']['execute_after'] = t + 2.0

            # Ronde 1: kirim `/mines 200`
            p_m1 = mgr.poll_aksi(sekarang_mono=t + 3.0)
            self.assertEqual(p_m1['actions'][0]['text'], '/mines 200')

            # Sunday kirim stiker papan dulu, lalu 0.3s kemudian teks prompt `/buka` -> kirim SATU command `/buka n1 n2 n3`!
            mgr.proses_event_grup(chat_id=cid, msg_id='st0', sender_name='Sunday', text='[STICKER]', sekarang_mono=t + 4.0)
            ev_s0 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='tx0',
                sender_name='Sunday',
                text='★ 🃏 *J O K E R* 🎩 ★\n\n💣 Mines 3 bom siap!\nKetik /buka <1-25>',
                sekarang_mono=t + 4.3,
            )
            self.assertTrue(ev_s0['handled'])
            p_b1 = mgr.poll_aksi(sekarang_mono=t + 12.0)
            cmd_b1 = p_b1['actions'][0]['text']
            parts_b1 = cmd_b1.split()
            self.assertEqual(parts_b1[0], '/buka')
            self.assertEqual(len(parts_b1), 4)
            tiles_1 = [int(x) for x in parts_b1[1:]]
            self.assertEqual(len(set(tiles_1)), 3)
            self.assertTrue(all(1 <= x <= 25 for x in tiles_1))

            # Simulasikan error kotak sudah dibuka -> langsung ganti batch 3 kotak unik BARU sekaligus!
            ev_dup = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='tx_dup',
                sender_name='Sunday',
                text='⚠️ Kotak tersebut sudah dibuka! Pilih nomor lain.',
                sekarang_mono=t + 13.0,
            )
            self.assertTrue(ev_dup['handled'])
            p_b1b = mgr.poll_aksi(sekarang_mono=t + 15.0)
            parts_b1b = p_b1b['actions'][0]['text'].split()
            self.assertEqual(parts_b1b[0], '/buka')
            self.assertEqual(len(parts_b1b), 4)
            tiles_1b = [int(x) for x in parts_b1b[1:]]
            self.assertEqual(len(set(tiles_1b)), 3)
            self.assertTrue(set(tiles_1b).isdisjoint(set(tiles_1)))

            # Batch 3 kotak aman (via STIKER SAJA tanpa teks) -> setelah jeda otomatis kirim `/cashout`!
            ev_safe_st = mgr.proses_event_grup(chat_id=cid, msg_id='st_safe', sender_name='Sunday', text='[STICKER]', sekarang_mono=t + 16.0)
            self.assertEqual(ev_safe_st['decision'], '/cashout')
            p_co = mgr.poll_aksi(sekarang_mono=t + 19.5)
            self.assertEqual(p_co['actions'][0]['text'], '/cashout')

            # Sunday balas Cashout sukses -> Menang (+86), win_streak=1, Ronde 2 naik 1.43x ke `/mines 280` (bukan 400!)
            ev_win = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='tx_co',
                sender_name='Sunday',
                text='★ 🃏 *J O K E R* 🎩 ★\n\n✅ *Cashout berhasil!* x1.43\n+86 kredit • Saldo: *10.086*',
                sekarang_mono=t + 20.5,
            )
            self.assertTrue(ev_win['handled'])
            self.assertEqual(mgr._sesi[cid]['menang'], 1)
            self.assertEqual(mgr._sesi[cid]['win_streak'], 1)
            self.assertEqual(mgr._sesi[cid]['saldo'], 10086)

            # Ronde 2: kirim `/mines 280` (compounding 1.43x!)
            p_m2 = mgr.poll_aksi(sekarang_mono=t + 35.0)
            self.assertEqual(p_m2['actions'][0]['text'], '/mines 280')
            mgr.proses_event_grup(
                chat_id=cid,
                msg_id='r2_start',
                sender_name='Sunday',
                text='💣 Mines 3 bom siap! Ketik /buka <1-25>',
                sekarang_mono=t + 36.0,
            )
            p_b2 = mgr.poll_aksi(sekarang_mono=t + 43.0)
            self.assertEqual(len(p_b2['actions'][0]['text'].split()), 4)
            # Simulasikan BOOM: stiker datang dulu (mengantre /cashout), lalu 0.4s kemudian teks `💣 Kena bom!` -> BATALKAN /cashout!
            mgr.proses_event_grup(chat_id=cid, msg_id='r2_st_boom', sender_name='Sunday', text='[STICKER]', sekarang_mono=t + 44.0)
            ev_boom = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='r2_tx_boom',
                sender_name='Sunday',
                text='✧ 🃏 *M Y S T E R I E S* 🃏 ✧\n\n💣 *Kena bom!* Mines meledak.\n@Ataya: Mines ❌\n   -280  •  Saldo: *9.806*',
                sekarang_mono=t + 44.4,
            )
            self.assertTrue(ev_boom['handled'])
            self.assertEqual(mgr._sesi[cid]['kalah'], 1)
            self.assertEqual(mgr._sesi[cid]['win_streak'], 0)
            self.assertEqual(mgr._sesi[cid]['saldo'], 9806)
            # Ronde 3 langsung kembali ke bet aman `/mines 200` (bukan `/cashout` bekas stiker!)
            p_m3 = mgr.poll_aksi(sekarang_mono=t + 60.0)
            self.assertEqual(p_m3['actions'][0]['text'], '/mines 200')
            mgr.hentikan_sesi(cid)

            # 6. Uji Stop-Loss Tahan Basi `/top` & Salah Ketik Modal (`pnl_ronde` + auto-rebase)!
            # Kasus A: Arsip `/top` lama mencatat saldo BotKita 5.000, padahal saldo real saat main 15.000 -> kalah 2.000 WAJIB STOP!
            cid_sl = '120363888999000111@g.us'
            db.rekam_pesan_batch(
                cid_sl,
                [
                    {'msg_id': 'top_old_1', 'sender_name': 'BotKita', 'text': '/top', 'ts': '2026-12-20T10:00:00+07:00'},
                    {
                        'msg_id': 'top_old_2',
                        'sender_name': 'Sunday',
                        'text': '🏆 *Paling tajir di grup ini*\n\n🥇 BotKita: *5.000*',
                        'ts': '2026-12-20T10:00:02+07:00',
                    },
                ],
                chat_name='Grup SL Test',
            )
            t2 = 8000.0
            r_sl_a = game_agent.jalankan_perintah_game_lokal(
                mgr, db, '/gm mines 2rb-5rb +5rb -2rb @Sunday', chat_id=cid_sl, is_group=True
            )
            self.assertTrue(r_sl_a['ok'])
            self.assertFalse(mgr._sesi[cid_sl]['saldo_tersinkron'])  # Arsip /top tidak dianggap sinkron permanen!
            mgr._sesi[cid_sl]['pending_action']['execute_after'] = t2 + 1.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t2 + 2.0)['actions'][0]['text'], '/mines 2000')
            mgr.proses_event_grup(chat_id=cid_sl, msg_id='sla_1', sender_name='Sunday', text='💣 Mines siap! Ketik /buka', sekarang_mono=t2 + 3.0)
            mgr.poll_aksi(sekarang_mono=t2 + 10.0)
            # Kalah 2.000 dari saldo asli 15.000 -> sisa 13.000 (lebih tinggi dari /top basi 5.000!), WAJIB auto-rebase ke 15.000 & STOP SL!
            ev_sl_a = mgr.proses_event_grup(
                chat_id=cid_sl,
                msg_id='sla_boom',
                sender_name='Sunday',
                text='💥 *BOOM!* Kena bom!\n-2.000 kredit • Saldo: *13.000*',
                sekarang_mono=t2 + 11.0,
            )
            self.assertFalse(ev_sl_a['game_session_active'])
            self.assertIn('Stop-Loss tercapai', ev_sl_a['owner_dm'])
            self.assertEqual(mgr._sesi[cid_sl]['modal_awal'], 15000)

            # Kasus B: User mengetik modal 10rb (padahal real 13rb) dengan SL -2rb -> kalah 2.000 (Saldo 11.000) tetap STOP via pnl_ronde!
            t3 = 9000.0
            r_sl_b = game_agent.jalankan_perintah_game_lokal(
                mgr, db, '/gm mines 10rb 2rb-5rb +5rb -2rb @Sunday', chat_id=cid_sl, is_group=True
            )
            self.assertTrue(r_sl_b['ok'])
            mgr._sesi[cid_sl]['pending_action']['execute_after'] = t3 + 1.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t3 + 2.0)['actions'][0]['text'], '/mines 2000')
            mgr.proses_event_grup(chat_id=cid_sl, msg_id='slb_1', sender_name='Sunday', text='💣 Mines siap! Ketik /buka', sekarang_mono=t3 + 3.0)
            mgr.poll_aksi(sekarang_mono=t3 + 10.0)
            ev_sl_b = mgr.proses_event_grup(
                chat_id=cid_sl,
                msg_id='slb_boom',
                sender_name='Sunday',
                text='💣 *Duarr!* Kena ranjau!\n-2.000 kredit • Saldo: *11.000*',
                sekarang_mono=t3 + 11.0,
            )
            self.assertFalse(ev_sl_b['game_session_active'])
            self.assertIn('Stop-Loss tercapai', ev_sl_b['owner_dm'])
            self.assertEqual(mgr._sesi[cid_sl]['pnl_ronde'], -2000)

    def test_timeout_lag_panjang_dan_auto_resend_30_detik(self):
        from game_engine import arsip_db, game_agent

        with tempfile.TemporaryDirectory() as tmp_dir:
            db = arsip_db.MemoriDB(os.path.join(tmp_dir, 'lag_resend.db'))
            mgr = game_agent.GameAutoManager(db)
            cid = '120363999111222333@g.us'

            # 1. Default timeout_balasan = 150 detik (tahan lag 2 menit) & auto-resend tiap 30 detik!
            t0 = 10000.0
            r_start = game_agent.jalankan_perintah_game_lokal(
                mgr, db, '/gm mines 10rb 200-2000 +5rb -2rb @Sunday', chat_id=cid, is_group=True
            )
            self.assertTrue(r_start['ok'])
            self.assertEqual(mgr._sesi[cid]['timeout_balasan'], 150.0)
            self.assertEqual(mgr._sesi[cid]['resend_interval'], 30.0)
            mgr._sesi[cid]['pending_action']['execute_after'] = t0 + 1.0

            # t+1: kirim perdana `/mines 200`
            p0 = mgr.poll_aksi(sekarang_mono=t0 + 1.0)
            self.assertEqual(p0['actions'][0]['text'], '/mines 200')
            mgr.catat_command_terkirim(cid, 'MSG_M0')

            # t+29: belum 30 detik -> tidak kirim ulang dan sesi tetap aktif
            p29 = mgr.poll_aksi(sekarang_mono=t0 + 30.0)
            self.assertEqual(p29['actions'], [])
            self.assertTrue(p29['game_session_active'])

            # t+31 (30 detik berlalu sejak t+1): otomatis kirim ulang `/mines 200` (#1)
            p30 = mgr.poll_aksi(sekarang_mono=t0 + 31.0)
            self.assertEqual(len(p30['actions']), 1)
            self.assertEqual(p30['actions'][0]['text'], '/mines 200')
            self.assertEqual(mgr._sesi[cid]['resend_count'], 1)
            self.assertTrue(p30['game_session_active'])

            # t+61 (60 detik berlalu): masih tahan lag (bukan timeout 35d!), kirim ulang #2
            p60 = mgr.poll_aksi(sekarang_mono=t0 + 61.0)
            self.assertEqual(p60['actions'][0]['text'], '/mines 200')
            self.assertEqual(mgr._sesi[cid]['resend_count'], 2)

            # t+65: Sunday akhirnya membalas -> langsung lanjut kirim `/buka n1 n2 n3` & reset resend_count!
            ev_ok = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sunday_late_1',
                sender_name='Sunday',
                text='💣 Mines 3 bom siap! Ketik /buka <1-25>',
                sekarang_mono=t0 + 65.0,
            )
            self.assertTrue(ev_ok['handled'])
            p_buka = mgr.poll_aksi(sekarang_mono=t0 + 72.0)
            cmd_buka = p_buka['actions'][0]['text']
            self.assertTrue(cmd_buka.startswith('/buka '))
            self.assertEqual(mgr._sesi[cid]['resend_count'], 0)

            # Jika lag lagi pada `/buka n1 n2 n3` selama 30 detik -> kirim ulang `/buka n1 n2 n3` (BUKAN `/mines 200`!)
            p_buka_retry = mgr.poll_aksi(sekarang_mono=t0 + 102.0)
            self.assertEqual(p_buka_retry['actions'][0]['text'], cmd_buka)
            self.assertEqual(mgr._sesi[cid]['resend_count'], 1)

            # 120 detik setelah `/buka` (t0+192): masih aktif & resend #4 (tahan lag 2 menit!)
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 132.0)['actions'][0]['text'], cmd_buka)
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 162.0)['actions'][0]['text'], cmd_buka)
            p_120 = mgr.poll_aksi(sekarang_mono=t0 + 192.0)
            self.assertEqual(p_120['actions'][0]['text'], cmd_buka)
            self.assertTrue(p_120['game_session_active'])

            # Melewati 150 detik (t0+223 > t0+72+150): baru berhenti dengan timeout fail-safe!
            p_to = mgr.poll_aksi(sekarang_mono=t0 + 223.0)
            self.assertFalse(p_to['game_session_active'])
            self.assertIn('timeout fail-safe', p_to['owner_dms'][0])
            self.assertIn('150 detik', p_to['owner_dms'][0])

            # 2. Proteksi lobby Roulette normal: setelah taruhan diterima, JANGAN resend `/roulette` saat menunggu spin!
            cid_rl = '120363999111222444@g.us'
            t1 = 20000.0
            mgr.mulai_sesi(cid_rl, game='roulette', modal_awal=10000, min_bet=200, bot_sender='Sunday', sekarang_mono=t1)
            p_rl = mgr.poll_aksi(sekarang_mono=t1 + 2.0)
            self.assertTrue(p_rl['actions'][0]['text'].startswith('/roulette 200 '))
            mgr.proses_event_grup(
                chat_id=cid_rl,
                msg_id='rl_lob',
                sender_name='Sunday',
                text='🎡 Taruhan diterima! Menunggu pemain lain 20 detik sebelum spin...',
                sekarang_mono=t1 + 3.0,
            )
            # Lewat 35 detik setelah konfirmasi lobby -> kirim `/spin` cadangan (BUKAN double-bet `/roulette`!)
            p_lob_spin = mgr.poll_aksi(sekarang_mono=t1 + 25.0)
            self.assertEqual(p_lob_spin['actions'][0]['text'], '/spin')
            # Jika setelah `/spin` bot teman lag 30 detik -> kirim ulang `/spin` (tetap bukan `/roulette`!)
            p_lob_retry = mgr.poll_aksi(sekarang_mono=t1 + 56.0)
            self.assertEqual(p_lob_retry['actions'][0]['text'], '/spin')
            self.assertTrue(p_lob_retry['game_session_active'])
            mgr.hentikan_sesi(cid_rl)

    def test_blackjack_split_das_dan_tiga_strategi_paroli_bold_pct(self):
        from game_engine import arsip_db
        from game_engine.game_agent import (
            GameAutoManager,
            hitung_bet_blackjack,
            hitung_bet_mines,
            jalankan_perintah_game_lokal,
            keputusan_blackjack,
            parse_blackjack_hand_aktif,
        )
        from game_engine.statistik_chat import _ekstrak_ronde_blackjack

        # 1. Verifikasi EV 52-dek Eksak untuk /split + DAS (Basic Strategy Single-Deck S17 DAS)
        self.assertEqual(
            keputusan_blackjack(12, 10, is_soft=True, num_cards=2, can_double=True, can_split=True, can_das=True, player_cards=[11, 11])['aksi'],
            'split',
        )
        self.assertEqual(
            keputusan_blackjack(16, 10, is_soft=False, num_cards=2, can_double=True, can_split=True, can_das=True, player_cards=[8, 8])['aksi'],
            'split',
        )
        # K+J (10-10 = 20) TIDAK boleh di-split (wajib stand!)
        self.assertEqual(
            keputusan_blackjack(20, 9, is_soft=False, num_cards=2, can_double=True, can_split=True, can_das=True, player_cards=[10, 10])['aksi'],
            'stand',
        )
        # 5-5 vs 6 wajib /double (bukan /split!)
        self.assertEqual(
            keputusan_blackjack(10, 6, is_soft=False, num_cards=2, can_double=True, can_split=True, can_das=True, player_cards=[5, 5])['aksi'],
            'double',
        )
        # 9-9 vs 7 wajib stand, 9-9 vs 6 wajib split
        self.assertEqual(
            keputusan_blackjack(18, 7, is_soft=False, num_cards=2, can_double=True, can_split=True, can_das=True, player_cards=[9, 9])['aksi'],
            'stand',
        )
        self.assertEqual(
            keputusan_blackjack(18, 6, is_soft=False, num_cards=2, can_double=True, can_split=True, can_das=True, player_cards=[9, 9])['aksi'],
            'split',
        )

        # 2. Verifikasi parser template ASLI Sunday ORACLE untuk /split (4 tahap)
        msg_kj = (
            '[ 👾 *O R A C L E* 👾 ] >_\n\n'
            '@Ataya: K♠️ J❤️ (20)\n'
            'Dealer: 9♠️ (9) + 1 tertutup\n\n'
            '/hit • /stand • /double • /split'
        )
        h_kj = parse_blackjack_hand_aktif(msg_kj)
        self.assertIsNotNone(h_kj)
        self.assertTrue(h_kj['can_split_prompt'])
        self.assertEqual(h_kj['raw_player_cards'], [10, 10])
        self.assertIsNone(_ekstrak_ronde_blackjack(msg_kj))

        msg_t1 = (
            '[ 👾 *O R A C L E* 👾 ] >_\n\n'
            '@Ataya, giliran *tangan 1*\n'
            '👉 Tangan 1: 8♠️ 3♣️ (11)\n'
            'Tangan 2: 8❤️ 10♦️ (18)\n'
            'Dealer: 6♠️ (6) + 1 tertutup\n\n'
            '/hit • /stand • /double'
        )
        h_t1 = parse_blackjack_hand_aktif(msg_t1)
        self.assertIsNotNone(h_t1)
        self.assertTrue(h_t1['in_split'])
        self.assertEqual(h_t1['split_hand_idx'], 1)
        self.assertEqual(h_t1['player_total'], 11)
        self.assertEqual(h_t1['raw_player_cards'], [8, 3])
        self.assertEqual(h_t1['extra_removed_cards'], [8, 10])
        self.assertIsNone(_ekstrak_ronde_blackjack(msg_t1))

        msg_t2 = (
            '[ 👾 *O R A C L E* 👾 ] >_\n\n'
            '@Ataya, giliran *tangan 2*\n'
            'Tangan 1: 8♠️ 3♣️ 10♣️ (21) ✅ menang\n'
            '👉 Tangan 2: 8❤️ 10♦️ (18)\n'
            'Dealer: 6♠️ (6) + 1 tertutup\n\n'
            '/hit • /stand • /double'
        )
        h_t2 = parse_blackjack_hand_aktif(msg_t2)
        self.assertIsNotNone(h_t2)
        self.assertTrue(h_t2['in_split'])
        self.assertEqual(h_t2['split_hand_idx'], 2)
        self.assertEqual(h_t2['player_total'], 18)
        self.assertEqual(h_t2['extra_removed_cards'], [8, 3, 10])
        self.assertIsNone(_ekstrak_ronde_blackjack(msg_t2))

        msg_impas = (
            '[ 👾 *O R A C L E* 👾 ] >_\n\n'
            '🤝 *Impas.*\n'
            '@Ataya\n'
            'Tangan 1: K♠️ 5♣️ 7♣️ (22) 💥 bust\n'
            'Tangan 2: J❤️ 10♦️ (20) ✅ menang\n'
            'Dealer: 9♠️ 6♣️ 8♠️ (23)\n\n'
            '+0 kredit  •  Saldo: *3.920*'
        )
        self.assertIsNone(parse_blackjack_hand_aktif(msg_impas))
        rec_imp = _ekstrak_ronde_blackjack(msg_impas)
        self.assertIsNotNone(rec_imp)
        self.assertEqual(rec_imp['hasil'], 'seri')
        self.assertEqual(rec_imp['pemain'], 'Ataya')

        # 3. Verifikasi alur LIVE auto-play BJ `/split` -> DAS `/double` Tangan 1 -> `/stand` Tangan 2 -> `Impas` + fallback tolak split
        with tempfile.TemporaryDirectory() as tmp:
            db = arsip_db.MemoriDB(os.path.join(tmp, 'test_split_strat.db'))
            mgr = GameAutoManager(db)
            cid = '120363999888777666@g.us'
            t0 = 30000.0
            mgr.mulai_sesi(
                cid,
                game='blackjack',
                modal_awal=10000,
                min_bet=500,
                max_bet=2000,
                stop_loss=5000,
                take_profit=5000,
                bot_sender='Sunday',
                sekarang_mono=t0,
            )
            p0 = mgr.poll_aksi(sekarang_mono=t0 + 2.0)
            self.assertEqual(p0['actions'][0]['text'], '/bj 500')

            # Deal pair 8-8 vs 6 -> kirim /split
            ev1 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sp1',
                sender_name='Sunday',
                text=(
                    '[ 👾 *O R A C L E* 👾 ] >_\n\n'
                    '@Ataya: 8♠️ 8❤️ (16)\n'
                    'Dealer: 6♠️ (6) + 1 tertutup\n\n'
                    '/hit • /stand • /double • /split'
                ),
                sekarang_mono=t0 + 3.0,
            )
            self.assertEqual(ev1['decision'], '/split')
            self.assertTrue(mgr._sesi[cid]['bj_in_split'])
            p_sp = mgr.poll_aksi(sekarang_mono=t0 + 12.0)
            self.assertEqual(p_sp['actions'][0]['text'], '/split')

            # Giliran Tangan 1: 8♠ 3♣ (11) vs 6♠ -> DAS wajib kirim /double!
            ev2 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sp2',
                sender_name='Sunday',
                text=msg_t1,
                sekarang_mono=t0 + 13.0,
            )
            self.assertEqual(ev2['decision'], '/double')
            self.assertEqual(mgr._sesi[cid]['bj_split_idx'], 1)
            self.assertEqual(mgr._sesi[cid]['bj_split_doubles'], 1)
            p_t1 = mgr.poll_aksi(sekarang_mono=t0 + 22.0)
            self.assertEqual(p_t1['actions'][0]['text'], '/double')

            # Giliran Tangan 2: 8♥ 10♦ (18) vs 6♠ -> wajib /stand!
            ev3 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sp3',
                sender_name='Sunday',
                text=msg_t2,
                sekarang_mono=t0 + 23.0,
            )
            self.assertEqual(ev3['decision'], '/stand')
            self.assertEqual(mgr._sesi[cid]['bj_split_idx'], 2)
            p_t2 = mgr.poll_aksi(sekarang_mono=t0 + 32.0)
            self.assertEqual(p_t2['actions'][0]['text'], '/stand')

            # Hasil akhir split Impas -> reset state split & lanjut ronde berikutnya
            ev4 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sp4',
                sender_name='Sunday',
                text=msg_impas.replace('*3.920*', '*10.000*'),
                sekarang_mono=t0 + 33.0,
            )
            self.assertTrue(ev4['handled'])
            self.assertEqual(mgr._sesi[cid]['seri'], 1)
            self.assertEqual(mgr._sesi[cid]['ronde_selesai'], 1)
            self.assertFalse(mgr._sesi[cid]['bj_in_split'])
            self.assertEqual(mgr._sesi[cid]['bj_split_doubles'], 0)

            # Ronde 2: Uji fallback bila /split ditolak oleh bot teman -> langsung fallback tanpa nyangkut
            p_r2 = mgr.poll_aksi(sekarang_mono=t0 + 45.0)
            self.assertEqual(p_r2['actions'][0]['text'], '/bj 500')
            ev_r2 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sp_r2',
                sender_name='Sunday',
                text='@Ataya: 8♠️ 8❤️ (16)\nDealer: 10♠️ (10) + 1 tertutup\n/hit • /stand • /double • /split',
                sekarang_mono=t0 + 46.0,
            )
            self.assertEqual(ev_r2['decision'], '/split')
            mgr.poll_aksi(sekarang_mono=t0 + 55.0)
            ev_tolak = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sp_tolak',
                sender_name='Sunday',
                text='⚠️ Tidak bisa split pada ronde ini!',
                sekarang_mono=t0 + 56.0,
            )
            self.assertTrue(ev_tolak['handled'])
            self.assertIn(ev_tolak['decision'], ('/hit', '/stand'))
            self.assertFalse(mgr._sesi[cid]['bj_in_split'])
            mgr.hentikan_sesi(cid)

            # 4. Uji 3 Strategi Bet: `paroli` (default), `bold` (Bold Play), `pct` (Percentage), + `flat`
            # 4a. Bold Play BJ (modal 10k, TP +10k, SL -4k)
            b1, _ = hitung_bet_blackjack(10000, 200, 10000, modal_awal=10000, take_profit=10000, stop_loss=4000, mode_bet='bold')
            self.assertEqual(b1, 4000)
            b2, _ = hitung_bet_blackjack(14000, 200, 14000, modal_awal=10000, take_profit=10000, stop_loss=4000, mode_bet='bold')
            self.assertEqual(b2, 6000)  # Pas butuh TP (+6k untuk tembus 20k)
            b3, _ = hitung_bet_blackjack(8000, 200, 8000, modal_awal=10000, take_profit=10000, stop_loss=4000, mode_bet='bold')
            self.assertEqual(b3, 2000)  # Batas sisa SL (-2k lagi kena -4k)
            b4, _ = hitung_bet_blackjack(6000, 200, 6000, modal_awal=10000, take_profit=10000, stop_loss=4000, mode_bet='bold')
            self.assertEqual(b4, 0)     # Lantai SL tercapai -> 0

            # 4b. Bold Play Mines 3 bom 3 buka (x1.43, modal 20k, TP +7k, SL -4k)
            m1, _ = hitung_bet_mines(20000, 500, 20000, bom=3, target_buka=3, modal_awal=20000, take_profit=7000, stop_loss=4000, mode_bet='bold')
            self.assertEqual(m1, 4000)
            m2, _ = hitung_bet_mines(21720, 500, 21720, bom=3, target_buka=3, modal_awal=20000, take_profit=7000, stop_loss=4000, mode_bet='bold')
            self.assertEqual(m2, 5720)  # Press profit + SL (kelipatan 10 rapi)
            m3, _ = hitung_bet_mines(24171, 500, 24171, bom=3, target_buka=3, modal_awal=20000, take_profit=7000, stop_loss=4000, mode_bet='bold')
            self.assertEqual(m3, 6580)  # Pas target TP: ceil(2829 / 0.43) = 6580

            # 4c. Percentage (`pct`) 10% saldo berjalan (naik saat profit, turun saat loss)
            p_a, _ = hitung_bet_mines(20000, 200, 10000, bom=3, target_buka=3, modal_awal=20000, take_profit=15000, stop_loss=8000, mode_bet='pct', bet_pct=10.0)
            self.assertEqual(p_a, 2000)
            p_b, _ = hitung_bet_mines(30000, 200, 10000, bom=3, target_buka=3, modal_awal=20000, take_profit=15000, stop_loss=8000, mode_bet='pct', bet_pct=10.0)
            self.assertEqual(p_b, 3000)
            p_c, _ = hitung_bet_mines(15000, 200, 10000, bom=3, target_buka=3, modal_awal=20000, take_profit=15000, stop_loss=8000, mode_bet='pct', bet_pct=10.0)
            self.assertEqual(p_c, 1500)

            # 4d. Uji CLI `/gm` end-to-end: `/gm bj 10rb +10rb -4rb bold` + SL guard pada /double & dynamic _max_bet_ronde
            res_bold = jalankan_perintah_game_lokal(
                mgr,
                db,
                '/gm bj 10rb +10rb -4rb bold @Sunday',
                chat_id=cid,
                is_group=True,
            )
            self.assertTrue(res_bold['ok'])
            self.assertIn('(bold)', res_bold['teks'])
            self.assertEqual(mgr._sesi[cid]['bet_mode'], 'bold')
            self.assertEqual(mgr._sesi[cid]['current_bet'], 4000)

            # Saat ronde 1 bertaruh 4.000 (= penuh sisa SL 4.000), mendapat 11 vs 6 -> Bold Play SL guard blok /double -> kirim /hit!
            mgr._sesi[cid]['pending_action']['execute_after'] = t0 + 99.0
            mgr.poll_aksi(sekarang_mono=t0 + 100.0)
            ev_dbl_guard = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='bg_11',
                sender_name='Sunday',
                text='@Ataya: 6♠️ 5❤️ (11)\nDealer: 6♣️ (6) + 1 tertutup\n/hit • /stand • /double',
                sekarang_mono=t0 + 101.0,
            )
            self.assertEqual(ev_dbl_guard['decision'], '/hit')
            mgr._sesi[cid]['pending_action']['execute_after'] = t0 + 102.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 103.0)['actions'][0]['text'], '/hit')
            # Menang ronde 1 (+4.000 -> saldo 14.000): ronde 2 otomatis skala max_bet & pasang pas TP 6.000!
            mgr.proses_event_grup(
                chat_id=cid,
                msg_id='bg_win',
                sender_name='Sunday',
                text='🎉 *Menang!*\n@Ataya: 6♠️ 5❤️ 10♦️ (21)\nDealer: 6♣️ 10♠️ 9♦️ (25)\n+4.000 kredit • Saldo: *14.000*',
                sekarang_mono=t0 + 105.0,
            )
            self.assertEqual(mgr._sesi[cid]['current_bet'], 6000)
            mgr.hentikan_sesi(cid)

            # 4e. Uji `/gm mines 20rb +7rb -4rb pct10`, `/gm set pct 8%`, dan saran manual `/gm bj 8 8 vs 10`
            res_pct = jalankan_perintah_game_lokal(
                mgr,
                db,
                '/gm mines 20rb +7rb -4rb pct10 @Sunday',
                chat_id=cid,
                is_group=True,
            )
            self.assertTrue(res_pct['ok'])
            self.assertIn('(pct 10%)', res_pct['teks'])
            self.assertEqual(mgr._sesi[cid]['bet_mode'], 'pct')
            self.assertEqual(mgr._sesi[cid]['bet_pct'], 10.0)
            self.assertEqual(mgr._sesi[cid]['current_bet'], 2000)
            mgr.hentikan_sesi(cid)

            res_set = jalankan_perintah_game_lokal(
                mgr,
                db,
                '/gm set pct 8%',
                chat_id=cid,
                is_group=True,
            )
            self.assertTrue(res_set['ok'])
            pref_saved = db.baca_pref_game(cid)
            self.assertEqual(pref_saved.get('bet_mode'), 'pct')
            self.assertEqual(pref_saved.get('bet_pct'), 8.0)

            res_saran_sp = jalankan_perintah_game_lokal(mgr, db, '/gm bj 8 8 vs 10', chat_id=cid, is_group=True)
            self.assertTrue(res_saran_sp['ok'])
            self.assertIn('/split', res_saran_sp['teks'])
            res_saran_kj = jalankan_perintah_game_lokal(mgr, db, '/gm bj K J vs 9', chat_id=cid, is_group=True)
            self.assertTrue(res_saran_kj['ok'])
            self.assertIn('/stand', res_saran_kj['teks'])

    def test_autoplay_dm_sunday_pn_lid_dan_simpan_target(self):
        from game_engine import arsip_db
        from game_engine.game_agent import GameAutoManager, jalankan_perintah_game_lokal

        with tempfile.TemporaryDirectory() as tmp:
            db = arsip_db.MemoriDB(os.path.join(tmp, 'test_dm.db'))
            mgr = GameAutoManager(db)
            owner_dm = '628111000222@s.whatsapp.net'
            grp_cid = '120363777666555444@g.us'
            t0 = 40000.0

            # 1. `/gm bj dm` tanpa nomor tersimpan -> pesan panduan jelas
            r_no_dm = jalankan_perintah_game_lokal(mgr, db, '/gm bj dm', chat_id=owner_dm, is_group=False)
            self.assertFalse(r_no_dm['ok'])
            self.assertIn('/gm dm', r_no_dm['teks'])

            # 2. Simpan nomor Sunday via `/gm dm 0812-3456-7890` -> normalisasi ke 6281234567890@s.whatsapp.net
            r_save = jalankan_perintah_game_lokal(mgr, db, '/gm dm 0812-3456-7890', chat_id=owner_dm, is_group=False)
            self.assertTrue(r_save['ok'])
            self.assertIn('6281234567890@s.whatsapp.net', r_save['teks'])
            r_info_dm = jalankan_perintah_game_lokal(mgr, db, '/gm dm', chat_id=owner_dm, is_group=False)
            self.assertIn('6281234567890@s.whatsapp.net', r_info_dm['teks'])

            # 3. Mulai BJ di DM Sunday -> cek /saldo dulu -> Sunday balas via @lid + remote_jid_alt tanpa @mention!
            r_bj = jalankan_perintah_game_lokal(mgr, db, '/gm bj dm +10rb -4rb bold', chat_id=owner_dm, is_group=False)
            self.assertTrue(r_bj['ok'])
            self.assertIn('Tujuan DM:', r_bj['teks'])
            self.assertIn('6281234567890@s.whatsapp.net', r_bj['active_groups'])

            dm_jid = '6281234567890@s.whatsapp.net'
            mgr._sesi[dm_jid]['pending_action']['execute_after'] = t0 + 1.0
            p_bal = mgr.poll_aksi(sekarang_mono=t0 + 2.0)
            self.assertEqual(p_bal['actions'][0]['chat_id'], dm_jid)
            self.assertEqual(p_bal['actions'][0]['text'], '/saldo')

            ev_bal = mgr.proses_event_grup(
                chat_id='99887766@lid',
                remote_jid_alt=dm_jid,
                msg_id='dm_bal_1',
                sender_jid='99887766@lid',
                sender_name='Sunday ORACLE',
                text='[ 👾 *O R A C L E* 👾 ] >_\n\n💰 Saldo: *10.000*',
                sekarang_mono=t0 + 3.0,
            )
            self.assertTrue(ev_bal['handled'])
            self.assertEqual(mgr._sesi[dm_jid]['alt_chat_id'], '99887766@lid')
            self.assertEqual(mgr._sesi[dm_jid]['saldo'], 10000)
            self.assertEqual(mgr._sesi[dm_jid]['current_bet'], 4000)

            mgr._sesi[dm_jid]['pending_action']['execute_after'] = t0 + 4.0
            p_bet = mgr.poll_aksi(sekarang_mono=t0 + 5.0)
            self.assertEqual(p_bet['actions'][0]['chat_id'], dm_jid)
            self.assertEqual(p_bet['actions'][0]['text'], '/bj 4000')

            # Balasan deal BJ dari @lid tanpa @mention & tanpa remote_jid_alt (karena alt_chat_id sudah terpelajari!)
            ev_deal = mgr.proses_event_grup(
                chat_id='99887766@lid',
                msg_id='dm_bj_1',
                sender_jid='99887766@lid',
                sender_name='Sunday ORACLE',
                text='K♠️ Q❤️ (20)\nKamu: K♠️ Q❤️ (20)\nDealer: 6♣️ (6) + 1 tertutup\n/hit • /stand • /double',
                mentioned_jids=['11112222@lid'],  # Uji DM tidak terblokir oleh guard mention grup
                sekarang_mono=t0 + 6.0,
            )
            self.assertTrue(ev_deal['handled'])
            self.assertEqual(ev_deal['decision'], '/stand')
            mgr._sesi[dm_jid]['pending_action']['execute_after'] = t0 + 7.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 8.0)['actions'][0]['text'], '/stand')

            # Menang ronde 1 -> saldo naik 14.000 & ronde 2 langsung bet 6.000 pas target TP!
            ev_win = mgr.proses_event_grup(
                chat_id='99887766@lid',
                msg_id='dm_bj_win',
                sender_jid='99887766@lid',
                sender_name='Sunday ORACLE',
                text='🎉 *Menang!*\nKamu: K♠️ Q❤️ (20)\nDealer: 6♣️ 10♠️ 9♦️ (25)\n+4.000 kredit • Saldo: *14.000*',
                sekarang_mono=t0 + 9.0,
            )
            self.assertTrue(ev_win['handled'])
            self.assertEqual(mgr._sesi[dm_jid]['menang'], 1)
            self.assertEqual(mgr._sesi[dm_jid]['current_bet'], 6000)

            # 4. `/gm stop dm` dari dalam grup HANYA menghentikan sesi DM (sesi grup tetap berjalan!)
            mgr.mulai_sesi(grp_cid, game='blackjack', modal_awal=10000, min_bet=500, bot_sender='Sunday', sekarang_mono=t0 + 10.0)
            r_stat_dm = jalankan_perintah_game_lokal(mgr, db, '/gm status dm', chat_id=grp_cid, is_group=True)
            self.assertIn('Tujuan DM:', r_stat_dm['teks'])
            r_stop_dm = jalankan_perintah_game_lokal(mgr, db, '/gm stop dm', chat_id=grp_cid, is_group=True)
            self.assertEqual(r_stop_dm['stopped'], 1)
            self.assertEqual(mgr.grup_aktif(), [grp_cid])
            mgr.hentikan_sesi(grp_cid)

            # 5. Pastikan modal 8 digit (10000000) setelah `dm` TIDAK salah dianggap nomor HP!
            r_modal8 = jalankan_perintah_game_lokal(mgr, db, '/gm bj dm 10000000', chat_id=owner_dm, is_group=False)
            self.assertTrue(r_modal8['ok'])
            self.assertEqual(mgr._sesi[dm_jid]['modal_awal'], 10000000)
            mgr.hentikan_sesi(dm_jid)

            # 6. Inline nomor baru di `/gm mines dm 081299998888 +7rb -4rb pct10` langsung menyimpan & memakai target baru
            r_mines_dm = jalankan_perintah_game_lokal(
                mgr, db, '/gm mines dm 081299998888 20rb +7rb -4rb pct10', chat_id=owner_dm, is_group=False
            )
            self.assertTrue(r_mines_dm['ok'])
            self.assertIn('6281299998888@s.whatsapp.net', r_mines_dm['active_groups'])
            self.assertEqual(mgr._sesi['6281299998888@s.whatsapp.net']['current_bet'], 2000)
            mgr.hentikan_sesi('6281299998888@s.whatsapp.net')

            # 7. Peringatan khusus jika user menjalankan roulette di DM
            r_rl_dm = jalankan_perintah_game_lokal(mgr, db, '/gm rl dm 10rb', chat_id=owner_dm, is_group=False)
            self.assertTrue(r_rl_dm['ok'])
            self.assertIn('Catatan DM', r_rl_dm['teks'])
            mgr.hentikan_sesi('6281299998888@s.whatsapp.net')

            # 8. Reset lewat `/gm set dm reset`
            r_rst = jalankan_perintah_game_lokal(mgr, db, '/gm set dm reset', chat_id=owner_dm, is_group=False)
            self.assertTrue(r_rst['ok'])
            r_no_dm2 = jalankan_perintah_game_lokal(mgr, db, '/gm bj dm', chat_id=owner_dm, is_group=False)
            self.assertFalse(r_no_dm2['ok'])

    def test_dragon_tower_dt_naik_acak_dan_cashout(self):
        from game_engine import arsip_db
        from game_engine.game_agent import (
            GameAutoManager,
            estimasi_mult_tower,
            jalankan_perintah_game_lokal,
            parse_event_tower,
        )

        # 1. Verifikasi tabel pengali persis sesuai pesan help Sunday
        self.assertEqual(estimasi_mult_tower('easy', 1), 1.28)
        self.assertEqual(estimasi_mult_tower('easy', 9), 12.78)
        self.assertEqual(estimasi_mult_tower('medium', 1), 1.44)
        self.assertEqual(estimasi_mult_tower('medium', 9), 36.9)
        self.assertEqual(estimasi_mult_tower('hard', 1), 1.92)
        self.assertEqual(estimasi_mult_tower('hard', 9), 491.52)
        self.assertEqual(estimasi_mult_tower('expert', 1), 2.88)
        self.assertEqual(estimasi_mult_tower('expert', 9), 18895.68)
        self.assertEqual(estimasi_mult_tower('master', 1), 3.84)
        self.assertEqual(estimasi_mult_tower('master', 9), 251658.24)

        # 2. Verifikasi parser event Dragon Tower
        self.assertEqual(parse_event_tower('[STICKER]', state='WAITING_TOWER_START')['tipe'], 'stiker')
        self.assertEqual(parse_event_tower('Kotak harus 1 sampai 4!', state='IN_TOWER_ROUND')['tipe'], 'invalid')
        self.assertEqual(
            parse_event_tower('🐉 Dragon Tower dibuka! Lantai 1/9\nKetik /naik <kotak>', state='WAITING_TOWER_START')['tipe'],
            'aktif',
        )
        ev_loss = parse_event_tower('💀 *Tengkorak!* Taruhan hangus.\n-1.000 kredit • Saldo: *9.000*', state='IN_TOWER_ROUND')
        self.assertEqual(ev_loss['tipe'], 'kalah')
        self.assertEqual(ev_loss['saldo'], 9000)
        ev_win = parse_event_tower('🎉 *Cashout berhasil!* x1.92\n+920 kredit • Saldo: *10.920*', state='WAITING_TOWER_CASHOUT')
        self.assertEqual(ev_win['tipe'], 'menang')
        self.assertEqual(ev_win['saldo'], 10920)

        with tempfile.TemporaryDirectory() as tmp:
            db = arsip_db.MemoriDB(os.path.join(tmp, 'test_dt.db'))
            mgr = GameAutoManager(db)
            cid = '120363555444333222@g.us'
            owner_dm = '628111000222@s.whatsapp.net'
            t0 = 50000.0

            # 3. `/gm dt 3 20rb 500 +10rb -5rb @Sunday` -> easy (4 kotak), naik 3 lantai acak -> /cashout
            r_ez = jalankan_perintah_game_lokal(mgr, db, '/gm dt 3 20rb 500 +10rb -5rb @Sunday', chat_id=cid, is_group=True)
            self.assertTrue(r_ez['ok'])
            self.assertIn('DRAGON TOWER (easy • naik 3 lantai acak', r_ez['teks'])
            self.assertEqual(mgr._sesi[cid]['tower_level'], 'easy')
            self.assertEqual(mgr._sesi[cid]['tower_target_naik'], 3)

            mgr._sesi[cid]['pending_action']['execute_after'] = t0 + 1.0
            p0 = mgr.poll_aksi(sekarang_mono=t0 + 2.0)
            self.assertEqual(p0['actions'][0]['text'], '/tower 500')

            # Board siap (teks) -> langsung kirim `/naik n1 n2 n3` dengan tiap angka 1..4
            ev_start = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt1',
                sender_name='Sunday',
                text='🐉 *Dragon Tower* (easy)\nLantai 1/9 • Pilih /naik <1-4> atau /cashout',
                sekarang_mono=t0 + 3.0,
            )
            cmd_naik = ev_start['decision']
            self.assertTrue(cmd_naik.startswith('/naik '))
            nums = [int(x) for x in cmd_naik.split()[1:]]
            self.assertEqual(len(nums), 3)
            self.assertTrue(all(1 <= n <= 4 for n in nums))

            mgr._sesi[cid]['pending_action']['execute_after'] = t0 + 4.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 5.0)['actions'][0]['text'], cmd_naik)

            # Stiker papan datang duluan -> antre `/cashout`, teks menyusul mengkonfirmasi tanpa double-step
            ev_stk = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_stk',
                sender_name='Sunday',
                text='[STICKER]',
                sekarang_mono=t0 + 6.0,
            )
            self.assertEqual(ev_stk['decision'], '/cashout')
            ev_txt = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_txt',
                sender_name='Sunday',
                text='🥚 Telur aman! Lantai 3/9 (x2.27)\nKetik /naik atau /cashout',
                sekarang_mono=t0 + 6.5,
            )
            self.assertEqual(ev_txt['decision'], '/cashout')
            mgr._sesi[cid]['pending_action']['execute_after'] = t0 + 7.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 8.0)['actions'][0]['text'], '/cashout')

            # Cashout berhasil -> menang ronde 1 & saldo update
            ev_co = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_co',
                sender_name='Sunday',
                text='✅ *Cashout berhasil!* x2.27\n+635 kredit • Saldo: *20.635*',
                sekarang_mono=t0 + 9.0,
            )
            self.assertTrue(ev_co['handled'])
            self.assertEqual(mgr._sesi[cid]['menang'], 1)
            self.assertEqual(mgr._sesi[cid]['saldo'], 20635)
            mgr.hentikan_sesi(cid)

            # 4. `/gm dt hard 2 20rb +10rb -2rb bold @Sunday` -> `/tower 2000 hard`, naik 2 lantai (1..2), uji kena tengkorak batalkan antrean stiker
            r_hd = jalankan_perintah_game_lokal(mgr, db, '/gm dt hard 2 20rb +10rb -2rb bold @Sunday', chat_id=cid, is_group=True)
            self.assertTrue(r_hd['ok'])
            self.assertIn('hard • naik 2 lantai acak', r_hd['teks'])
            mgr._sesi[cid]['pending_action']['execute_after'] = t0 + 20.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 21.0)['actions'][0]['text'], '/tower 2000 hard')

            ev_hs = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_h1',
                sender_name='Sunday',
                text='🐉 Dragon Tower (hard) • /naik 1 atau 2',
                sekarang_mono=t0 + 22.0,
            )
            nums_h = [int(x) for x in ev_hs['decision'].split()[1:]]
            self.assertEqual(len(nums_h), 2)
            self.assertTrue(all(1 <= n <= 2 for n in nums_h))
            mgr._sesi[cid]['pending_action']['execute_after'] = t0 + 23.0
            mgr.poll_aksi(sekarang_mono=t0 + 24.0)

            # Stiker lalu tengkorak -> langsung kalah & Stop-Loss tercapai (-2.000)
            mgr.proses_event_grup(chat_id=cid, msg_id='dt_hstk', sender_name='Sunday', text='[STICKER]', sekarang_mono=t0 + 25.0)
            ev_hl = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_hlost',
                sender_name='Sunday',
                text='💀 *Tengkorak!* Kamu kalah.\n-2.000 kredit • Saldo: *18.000*',
                sekarang_mono=t0 + 25.5,
            )
            self.assertFalse(ev_hl['game_session_active'])
            self.assertIn('Stop-Loss tercapai', ev_hl['owner_dm'])

            # 5. `/gm dt expert 4naik 10rb pct10 @Sunday` -> `/tower 1000 expert`, 4 angka dalam 1..3 + fallback kotak invalid
            r_ex = jalankan_perintah_game_lokal(mgr, db, '/gm dt expert 4naik 10rb pct10 @Sunday', chat_id=cid, is_group=True)
            self.assertTrue(r_ex['ok'])
            mgr._sesi[cid]['pending_action']['execute_after'] = t0 + 40.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 41.0)['actions'][0]['text'], '/tower 1000 expert')
            mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_e1',
                sender_name='Sunday',
                text='🐉 Dragon Tower (expert) • /naik <1-3>',
                sekarang_mono=t0 + 42.0,
            )
            mgr._sesi[cid]['pending_action']['execute_after'] = t0 + 42.1
            mgr.poll_aksi(sekarang_mono=t0 + 42.2)
            ev_inv = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_einv',
                sender_name='Sunday',
                text='⚠️ Pilihan tidak valid! Kotak harus 1 sampai 3.',
                sekarang_mono=t0 + 42.5,
            )
            self.assertTrue(ev_inv['handled'])
            nums_e = [int(x) for x in ev_inv['decision'].split()[1:]]
            self.assertEqual(len(nums_e), 4)
            self.assertTrue(all(1 <= n <= 3 for n in nums_e))
            mgr.hentikan_sesi(cid)

            # 6. Mode DM & `/gm set` untuk Dragon Tower
            r_dm_dt = jalankan_perintah_game_lokal(
                mgr, db, '/gm dt dm 081299990000 master 1 10rb +5rb -2rb', chat_id=owner_dm, is_group=False
            )
            self.assertTrue(r_dm_dt['ok'])
            self.assertIn('Tujuan DM:', r_dm_dt['teks'])
            self.assertIn('master • naik 1 lantai acak', r_dm_dt['teks'])
            mgr.hentikan_sesi('6281299990000@s.whatsapp.net')

            r_set_dt = jalankan_perintah_game_lokal(mgr, db, '/gm set medium 5lantai', chat_id=cid, is_group=True)
            self.assertTrue(r_set_dt['ok'])
            pref_dt = db.baca_pref_game(cid)
            self.assertEqual(pref_dt.get('tower_level'), 'medium')
            self.assertEqual(pref_dt.get('tower_target_naik'), 5)

    def test_perbaikan_baj_dt_cashout_dan_bounty_hunter(self):
        """Uji anti-/baj self-healing, perbaikan loop /cashout Dragon Tower & Mines, dan fitur /gm bounty."""
        from unittest import mock
        from game_engine import ai_parser, arsip_db
        from game_engine.ekstraktor_grup import deteksi_prefix_game
        from game_engine.game_agent import (
            GameAutoManager,
            jalankan_perintah_game_lokal,
            parse_daftar_bounty,
            parse_event_mines,
            parse_event_tower,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            db = arsip_db.MemoriDB(os.path.join(tmpdir, 'bounty_fix.db'))
            mgr = GameAutoManager(db)
            cid = '120363998877665544@g.us'
            owner_dm = '628111000222@s.whatsapp.net'
            sunday_dm = '6282100001111@s.whatsapp.net'

            # 1. Anti-/baj: racuni DB lama dengan `cmd_saldo: 'baj'`, `cmd_bj: 'baj'`, + `/bal` tak dibalas di arsip
            db.rekam_pesan_batch(
                cid,
                [
                    {'msg_id': 'u_bal_dead', 'sender_name': 'User', 'text': '/bal', 'ts': '2026-12-24T10:00:00+07:00'},
                    {'msg_id': 'u_me_dead', 'sender_name': 'User', 'text': '/me', 'ts': '2026-12-24T10:00:01+07:00'},
                    {'msg_id': 'u_bj_ok', 'sender_name': 'User', 'text': '/bj 100', 'ts': '2026-12-24T10:00:05+07:00'},
                    {'msg_id': 'u_sal_ok', 'sender_name': 'User', 'text': '/saldo', 'ts': '2026-12-24T10:00:10+07:00'},
                    {'msg_id': 's_sal_ok', 'sender_name': 'Sunday', 'text': '💰 Saldo kamu: *10.000* kredit', 'ts': '2026-12-24T10:00:11+07:00'},
                ],
                chat_name='Grup Sunday',
            )
            pref_det = deteksi_prefix_game(db.ambil_pesan_arsip(cid, batas=50, urut='asc'))
            self.assertEqual(pref_det['cmd_saldo'], 'saldo')
            self.assertEqual(pref_det['cmd_bj'], 'bj')

            db.simpan_pref_game(
                cid,
                {'bot_sender': 'Sunday', 'cmd_saldo': 'baj', 'cmd_bj': 'baj', 'cmd_tower': 'twr_typo', 'prefix': '??'},
            )
            t0 = 9000.0
            r_heal = mgr.mulai_sesi(cid, game='bj', sekarang_mono=t0)
            self.assertEqual(r_heal['next_command'], '/saldo')
            self.assertEqual(mgr._sesi[cid]['cmd_bj'], 'bj')
            self.assertEqual(mgr._sesi[cid]['cmd_saldo'], 'saldo')
            self.assertEqual(mgr._sesi[cid]['cmd_tower'], 'tower')
            self.assertEqual(mgr._sesi[cid]['prefix_cmd'], '/')
            mgr.hentikan_sesi(cid)

            # AI parser juga wajib menolak halusinasi `/baj`
            with mock.patch.object(ai_parser, 'ai_parser_tersedia', return_value=True), mock.patch.object(
                ai_parser,
                'panggil_ai_json',
                return_value={
                    'provider': 'mock',
                    'model': 'test',
                    'data': {
                        'bot_sender': 'Sunday',
                        'prefix': '/',
                        'cmd_roulette': 'rol_typo',
                        'cmd_bj': 'baj',
                        'cmd_saldo': 'baj',
                        'cmd_spin': 'spin',
                        'cmd_hit': 'hit',
                        'cmd_stand': 'stand',
                        'cmd_double': 'double',
                    },
                },
            ):
                kal_ai = ai_parser.kalibrasi_profil_grup_ai([{'sender_name': 'Sunday', 'text': '/bj 100', 'ts': '2026-12-24'}])
                self.assertEqual(kal_ai['cmd_bj'], 'bj')
                self.assertEqual(kal_ai['cmd_saldo'], '')
                self.assertEqual(kal_ai['cmd_roulette'], 'roulette')

            # 2. Parser error khusus Dragon Tower & Mines (TIDAK boleh salah jadi `menang` atau `aktif`!)
            self.assertEqual(
                parse_event_tower('Kamu belum naik 1 lantai pun! Tidak bisa cashout.', state='WAITING_TOWER_CASHOUT')['tipe'],
                'belum_naik',
            )
            self.assertEqual(
                parse_event_tower('Naik minimal 1 lantai dulu baru bisa cashout.', state='IN_TOWER_ROUND')['tipe'],
                'belum_naik',
            )
            self.assertEqual(
                parse_event_tower('Nggak ada game Dragon Tower yang aktif.', state='WAITING_TOWER_CASHOUT')['tipe'],
                'tidak_aktif',
            )
            self.assertEqual(
                parse_event_tower('Kamu masih ada permainan Dragon Tower aktif! Selesaikan dulu.', state='WAITING_TOWER_START')['tipe'],
                'masih_aktif',
            )
            self.assertEqual(
                parse_event_mines('Belum buka 1 kotak pun! Nggak bisa cashout.', state='WAITING_MINES_CASHOUT')['tipe'],
                'belum_buka',
            )
            self.assertEqual(
                parse_event_mines('Tidak ada permainan Mines yang aktif.', state='WAITING_MINES_CASHOUT')['tipe'],
                'tidak_aktif',
            )

            # 3. State machine Dragon Tower `master 9`: anti-stiker start telat, anti-lantai 0, partial floor, belum_naik, tidak_aktif, masih_aktif
            r_dt9 = mgr.mulai_sesi(
                cid,
                game='tower',
                modal_awal=20000,
                min_bet=10,
                max_bet=10,
                stop_loss=5000,
                take_profit=50000,
                bet_mode='flat',
                tower_level='master',
                tower_target_naik=9,
                bot_sender='Sunday',
                sekarang_mono=t0 + 10.0,
            )
            self.assertTrue(r_dt9['ok'])
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 12.0)['actions'][0]['text'], '/tower 10 master')

            # Sunday balas "masih ada game aktif" -> langsung kirim `/naik` 9 angka (bukan stop/loop!)
            ev_ma = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_ma',
                sender_name='Sunday',
                text='⚠️ Kamu masih ada game Dragon Tower yang aktif! Selesaikan dulu.',
                sekarang_mono=t0 + 13.0,
            )
            self.assertTrue(ev_ma['decision'].startswith('/naik '))
            self.assertEqual(len(ev_ma['decision'].split()), 10)
            p_n1 = mgr.poll_aksi(sekarang_mono=t0 + 15.0)
            self.assertTrue(p_n1['actions'][0]['text'].startswith('/naik '))

            # Stiker start susulan masuk 0.4s setelah `/naik` -> DIABAIKAN (jangan kirim `/cashout`!)
            ev_late_stk = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_late_stk',
                sender_name='Sunday',
                text='[STICKER]',
                sekarang_mono=t0 + 15.4,
            )
            self.assertTrue(ev_late_stk['handled'])
            self.assertIsNone(mgr._sesi[cid]['pending_action'])

            # Teks papan Lantai 0/9 x1 susulan -> DIABAIKAN (jangan kirim `/cashout`!)
            ev_f0 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_f0',
                sender_name='Sunday',
                text='🐉 Dragon Tower (master) • Lantai 0/9 • x1',
                sekarang_mono=t0 + 15.6,
            )
            self.assertTrue(ev_f0['handled'])
            self.assertIsNone(mgr._sesi[cid]['pending_action'])

            # Lantai parsial 3/9 -> kirim `/naik` sisa 6 lantai (BUKAN `/cashout`!)
            ev_f3 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_f3',
                sender_name='Sunday',
                text='🥚 Aman! Lantai 3/9 (x61.44)\nKetik /naik atau /cashout',
                sekarang_mono=t0 + 17.0,
            )
            self.assertTrue(ev_f3['decision'].startswith('/naik '))
            self.assertEqual(len(ev_f3['decision'].split()), 7)  # /naik + 6 sisa lantai

            # Simulasikan state WAITING_TOWER_CASHOUT menerima "belum naik 1 lantai" -> reset & kirim `/naik` (bukan menang!)
            mgr._sesi[cid]['state'] = 'WAITING_TOWER_CASHOUT'
            mgr._sesi[cid]['pending_action'] = None
            ev_bn = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_bn',
                sender_name='Sunday',
                text='⚠️ Kamu belum naik 1 lantai pun! Tidak bisa cashout.',
                sekarang_mono=t0 + 20.0,
            )
            self.assertTrue(ev_bn['decision'].startswith('/naik '))
            self.assertEqual(len(ev_bn['decision'].split()), 10)
            self.assertEqual(mgr._sesi[cid]['menang'], 0)

            # Simulasikan state WAITING_TOWER_CASHOUT menerima "tidak ada permainan aktif" -> tutup sebagai KALAH & mulai `/tower 10 master` baru!
            mgr._sesi[cid]['state'] = 'WAITING_TOWER_CASHOUT'
            mgr._sesi[cid]['pending_action'] = None
            ev_na = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='dt_na',
                sender_name='Sunday',
                text='⚠️ Nggak ada game Dragon Tower yang aktif.',
                sekarang_mono=t0 + 25.0,
            )
            self.assertTrue(ev_na['handled'])
            self.assertEqual(mgr._sesi[cid]['kalah'], 1)
            self.assertEqual(mgr._sesi[cid]['pending_action']['text'], '/tower 10 master')
            mgr.hentikan_sesi(cid)

            # 4. Bounty Parser & `/gm bounty` Live Reader + Continuous Auto-Hunter (teks persis screenshot Sunday!)
            teks_bounty_sunday = (
                '🎯 *BOUNTY YANG LAGI JALAN*\n\n'
                '*#13* *Dragon Tower*: lolos minimal 9 lantai lalu cashout, tanpa kena tengkorak, level *master*\n'
                'Bet minimal *10*  •  Hadiah *999.999*\n\n'
                '*#23* *Dragon Tower*: lolos minimal 9 lantai lalu cashout, tanpa kena tengkorak, level *hard* atau lebih susah\n'
                'Bet minimal *1.000*  •  Hadiah *199.999*\n\n'
                '*#31* *Mines*: buka minimal 1 kotak lalu cashout, tanpa kena bom, di papan minimal 24 bom\n'
                'Bet minimal *10*  •  Hadiah *33.000*\n\n'
                '_Orang pertama yang berhasil dapat hadiahnya._'
            )
            parsed_b = parse_daftar_bounty(teks_bounty_sunday)
            self.assertEqual(len(parsed_b), 3)
            self.assertEqual((parsed_b[0]['id'], parsed_b[0]['game'], parsed_b[0]['tower_level'], parsed_b[0]['tower_target_naik'], parsed_b[0]['min_bet'], parsed_b[0]['hadiah']), (13, 'tower', 'master', 9, 10, 999999))
            self.assertEqual((parsed_b[1]['id'], parsed_b[1]['game'], parsed_b[1]['tower_level'], parsed_b[1]['tower_target_naik'], parsed_b[1]['min_bet'], parsed_b[1]['hadiah']), (23, 'tower', 'hard', 9, 1000, 199999))
            self.assertEqual((parsed_b[2]['id'], parsed_b[2]['game'], parsed_b[2]['mines_bom'], parsed_b[2]['mines_target_buka'], parsed_b[2]['min_bet'], parsed_b[2]['hadiah']), (31, 'mines', 24, 1, 10, 33000))
            self.assertEqual(parsed_b[2]['estimasi_ronde'], 25)
            self.assertEqual(parsed_b[1]['estimasi_ronde'], 512)

            # 4a. `/gm bounty dm 082100001111` -> antre `/bounty` -> Sunday balas -> cache + kirim daftar ke DM Owner!
            r_cek_b = jalankan_perintah_game_lokal(
                mgr, db, '/gm bounty dm 082100001111', chat_id=owner_dm, is_group=False
            )
            self.assertTrue(r_cek_b['ok'])
            self.assertEqual(r_cek_b['next_command'], '/bounty')
            mgr._sesi[sunday_dm]['pending_action']['execute_after'] = t0 + 100.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 101.0)['actions'][0]['text'], '/bounty')
            ev_b_res = mgr.proses_event_grup(
                chat_id=sunday_dm,
                msg_id='sun_bty_1',
                sender_jid=sunday_dm,
                sender_name='Sunday',
                text=teks_bounty_sunday,
                sekarang_mono=t0 + 102.0,
            )
            self.assertTrue(ev_b_res['handled'])
            self.assertIn('#31 Mines', ev_b_res['owner_dm'])
            self.assertIn('/gm bounty 31 dm', ev_b_res['owner_dm'])
            self.assertFalse(ev_b_res['game_session_active'])

            # 4b. `/gm bounty cache dm` tampilkan daftar instan dari cache
            r_cache = jalankan_perintah_game_lokal(mgr, db, '/gm bounty cache dm', chat_id=owner_dm, is_group=False)
            self.assertTrue(r_cache['ok'])
            self.assertIn('#13 Dragon Tower', r_cache['teks'])

            # 4c. `/gm bounty 31 dm` -> buru Mines 24 bom buka 1 kotak bet 10 terus-menerus sampai menang!
            r_hunt31 = jalankan_perintah_game_lokal(mgr, db, '/gm bounty 31 dm', chat_id=owner_dm, is_group=False)
            self.assertTrue(r_hunt31['ok'])
            self.assertIn('Auto-Hunt Bounty #31 Dimulai', r_hunt31['teks'])
            self.assertEqual(mgr._sesi[sunday_dm]['mines_bom'], 24)
            self.assertEqual(mgr._sesi[sunday_dm]['mines_target_buka'], 1)
            self.assertEqual(mgr._sesi[sunday_dm]['min_bet'], 10)
            self.assertEqual(mgr._sesi[sunday_dm]['max_ronde'], 1_000_000)
            # Cek saldo awal `/saldo` -> Sunday balas 5.000 -> lanjut `/mines 10 24`
            mgr._sesi[sunday_dm]['pending_action']['execute_after'] = t0 + 110.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 111.0)['actions'][0]['text'], '/saldo')
            mgr.proses_event_grup(
                chat_id=sunday_dm,
                msg_id='sun_sal_31',
                sender_jid=sunday_dm,
                text='💰 Saldo kamu: *5.000* kredit',
                sekarang_mono=t0 + 112.0,
            )
            self.assertEqual(mgr._sesi[sunday_dm]['pending_action']['text'], '/mines 10 24')
            mgr._sesi[sunday_dm]['pending_action']['execute_after'] = t0 + 113.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 114.0)['actions'][0]['text'], '/mines 10 24')
            # Ronde 1 kena bom -> tetap lanjut ronde 2!
            mgr.proses_event_grup(chat_id=sunday_dm, msg_id='m31_s1', sender_jid=sunday_dm, text='[STICKER]', sekarang_mono=t0 + 115.0)
            mgr._sesi[sunday_dm]['pending_action']['execute_after'] = t0 + 116.0
            act_b1 = mgr.poll_aksi(sekarang_mono=t0 + 117.0)['actions'][0]['text']
            self.assertTrue(act_b1.startswith('/buka '))
            self.assertEqual(len(act_b1.split()), 2)
            ev_m_boom = mgr.proses_event_grup(
                chat_id=sunday_dm,
                msg_id='m31_boom',
                sender_jid=sunday_dm,
                text='💥 *BOOM!* Kena bom!\n-10 kredit • Saldo: *4.990*',
                sekarang_mono=t0 + 118.0,
            )
            self.assertTrue(ev_m_boom['game_session_active'])
            self.assertEqual(mgr._sesi[sunday_dm]['kalah'], 1)
            self.assertEqual(mgr._sesi[sunday_dm]['pending_action']['text'], '/mines 10 24')
            # Ronde 2 aman -> cashout -> BOUNTY #31 SELESAI & OTOMATIS BERHENTI!
            mgr._sesi[sunday_dm]['pending_action']['execute_after'] = t0 + 120.0
            mgr.poll_aksi(sekarang_mono=t0 + 121.0)
            mgr.proses_event_grup(chat_id=sunday_dm, msg_id='m31_s2', sender_jid=sunday_dm, text='[STICKER]', sekarang_mono=t0 + 122.0)
            mgr._sesi[sunday_dm]['pending_action']['execute_after'] = t0 + 123.0
            mgr.poll_aksi(sekarang_mono=t0 + 124.0)
            mgr.proses_event_grup(chat_id=sunday_dm, msg_id='m31_safe', sender_jid=sunday_dm, text='💎 Aman! x24.00\nKetik /buka atau /cashout', sekarang_mono=t0 + 125.0)
            mgr._sesi[sunday_dm]['pending_action']['execute_after'] = t0 + 126.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 127.0)['actions'][0]['text'], '/cashout')
            ev_m_win = mgr.proses_event_grup(
                chat_id=sunday_dm,
                msg_id='m31_win',
                sender_jid=sunday_dm,
                text='✅ *Cashout berhasil!* x24.00\n+230 kredit • Saldo: *38.220*\n🎯 Bounty #31 selesai! Hadiah +33.000',
                sekarang_mono=t0 + 128.0,
            )
            self.assertFalse(ev_m_win['game_session_active'])
            self.assertIn('BOUNTY #31', ev_m_win['owner_dm'])
            self.assertIn('BERHASIL DISELESAIKAN', ev_m_win['owner_dm'])

            # 4d. `/gm bounty 23 dm` saat saldo asli 500 (< min_bet 1.000) -> wajib berhenti (JANGAN turunkan bet!)
            r_hunt23 = jalankan_perintah_game_lokal(mgr, db, '/gm bounty 23 dm', chat_id=owner_dm, is_group=False)
            self.assertTrue(r_hunt23['ok'])
            mgr._sesi[sunday_dm]['pending_action']['execute_after'] = t0 + 140.0
            mgr.poll_aksi(sekarang_mono=t0 + 141.0)
            ev_low = mgr.proses_event_grup(
                chat_id=sunday_dm,
                msg_id='sun_sal_low',
                sender_jid=sunday_dm,
                text='💰 Saldo kamu: *500* kredit',
                sekarang_mono=t0 + 142.0,
            )
            self.assertFalse(ev_low['game_session_active'])
            self.assertIn('di bawah min_bet (1,000)', ev_low['owner_dm'])

            # 4e. `/gm bounty 13 dm fresh` -> otomatis kirim `/bounty`, parse #13, lalu langsung mulai DT master 9!
            r_fresh13 = jalankan_perintah_game_lokal(mgr, db, '/gm bounty 13 dm fresh', chat_id=owner_dm, is_group=False)
            self.assertTrue(r_fresh13['ok'])
            self.assertEqual(r_fresh13['next_command'], '/bounty')
            mgr._sesi[sunday_dm]['pending_action']['execute_after'] = t0 + 150.0
            self.assertEqual(mgr.poll_aksi(sekarang_mono=t0 + 151.0)['actions'][0]['text'], '/bounty')
            ev_auto13 = mgr.proses_event_grup(
                chat_id=sunday_dm,
                msg_id='sun_bty_2',
                sender_jid=sunday_dm,
                text=teks_bounty_sunday,
                sekarang_mono=t0 + 152.0,
            )
            self.assertTrue(ev_auto13['game_session_active'])
            self.assertIn('Auto-Hunt Bounty #13 Dimulai', ev_auto13['owner_dm'])
            self.assertEqual(mgr._sesi[sunday_dm]['tower_level'], 'master')
            self.assertEqual(mgr._sesi[sunday_dm]['tower_target_naik'], 9)
            self.assertEqual(mgr._sesi[sunday_dm]['min_bet'], 10)
            mgr.hentikan_sesi(sunday_dm)

    def test_tag_id_grup_ketat_cashout_x1_dan_monitor_bounty_grup(self):
        """Uji filter tag ID grup ketat (anti-baca game Mei/orang lain), format Sunday Lantai 1: pilih kotak, Cashout x1, & monitor aktif BOUNTY #ID SELESAI."""
        import api_lokal
        from game_engine import arsip_db
        from game_engine.game_agent import (
            GameAutoManager,
            parse_event_tower,
            parse_pengumuman_bounty_selesai,
        )

        # 1. Uji parser format asli Sunday (Screenshot 1 & Screenshot 3)
        teks_dt_start_akira = (
            '★ 🃏 *J O K E R* 🎩 ★\n\n'
            '@Akira\n'
            '🐉 *Dragon Tower* Master, 1 telur dari 4 kotak tiap lantai • taruhan *10*\n'
            'Lantai 1: pilih kotak 1-4, x3.84\n\n'
            '/naik <kotak> • /naik acak • /cashout'
        )
        ev_p_start = parse_event_tower(teks_dt_start_akira, state='IN_TOWER_ROUND')
        self.assertEqual(ev_p_start['tipe'], 'aktif')
        self.assertEqual(ev_p_start['floor'], 0)

        ev_p_l4 = parse_event_tower(
            '@Akira\n🐉 *Dragon Tower* Master\nLantai 4: pilih kotak 1-4, x245.76\n/naik <kotak> • /cashout',
            state='IN_TOWER_ROUND',
        )
        self.assertEqual(ev_p_l4['tipe'], 'aktif')
        self.assertEqual(ev_p_l4['floor'], 3)

        ev_p_x1 = parse_event_tower(
            '💰 *Cashout x1*, 0 lantai aman.\n@Akira: +0 kredit • Saldo: *57.453*',
            state='WAITING_TOWER_CASHOUT',
        )
        self.assertEqual(ev_p_x1['tipe'], 'batal_x1')

        teks_bounty_upal_30 = (
            '🌿 📗 *A L H A I T H A M* 📗 🌿\n\n'
            '💰 *Cashout x8*, 1 kotak aman.\n'
            '@upal (CS UGM): +70 kredit  •  Saldo: *36.990*\n'
            '🎯 *BOUNTY #30 SELESAI!* Yang pertama berhasil, hadiahnya *+25.000*. Bountynya hangus.\n\n'
            '_The result was obvious. The rest was procedure._'
        )
        pb30 = parse_pengumuman_bounty_selesai(teks_bounty_upal_30)
        self.assertIsNotNone(pb30)
        self.assertEqual(pb30['bounty_ids'], [30])
        self.assertEqual(pb30['hadiah'], 25000)
        self.assertIn('upal', pb30['pemenang'].lower())

        with tempfile.TemporaryDirectory() as tmpdir:
            db = arsip_db.MemoriDB(os.path.join(tmpdir, 'tag_bounty.db'))
            mgr = GameAutoManager(db)
            cid = '120363414576574128@g.us'
            sunday_dm = '6282100001111@s.whatsapp.net'
            bot_phone = '628999000111'
            bot_lid = '111222333'
            mei_lid = '555666777@lid'
            upal_lid = '888999000@lid'
            bounty_34 = {
                'id': 34,
                'game_raw': 'Dragon Tower',
                'game': 'tower',
                'tower_level': 'master',
                'tower_target_naik': 3,
                'min_bet': 10,
                'hadiah': 77000,
                'supported': True,
            }
            t0 = 12000.0

            # 2. Mulai Auto-Hunt Bounty #34 di grup (master, 3 lantai, bet 10)
            r_start = mgr.mulai_bounty(
                cid,
                bounty_34,
                chat_name='olduj',
                opsi={'modal': 57453, 'bot': 'Sunday'},
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                sekarang_mono=t0,
            )
            self.assertTrue(r_start['ok'])
            p_t1 = mgr.poll_aksi(sekarang_mono=t0 + 2.0)
            self.assertEqual(p_t1['actions'][0]['text'], '/tower 10 master')
            mgr.catat_command_terkirim(cid, 'MSG_TOWER_AKIRA_1')

            # 2a. Pesan & stiker milik pemain lain (@Mei) serta pesan/stiker tanpa tag di grup WAJIB DITOLAK!
            ev_mei_txt = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sun_mei_1',
                sender_name='Sunday',
                text=teks_dt_start_akira.replace('@Akira', '@Mei (CS UGM)'),
                mentioned_jids=[mei_lid],
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                sekarang_mono=t0 + 2.5,
            )
            self.assertFalse(ev_mei_txt['handled'])

            ev_mei_stk = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sun_mei_stk',
                sender_name='Sunday',
                text='[STICKER]',
                quoted_stanza_id='MSG_TOWER_MEI_99',
                quoted_participant=mei_lid,
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                sekarang_mono=t0 + 2.6,
            )
            self.assertFalse(ev_mei_stk['handled'])

            ev_untagged_stk = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sun_rand_stk',
                sender_name='Sunday',
                text='[STICKER]',
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                sekarang_mono=t0 + 2.7,
            )
            self.assertFalse(ev_untagged_stk['handled'])

            # 2b. Pesan yang me-mention ID bot kita (@Akira) -> DITERIMA & langsung antre `/naik` 3 angka!
            ev_akira_start = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sun_akira_1',
                sender_name='Sunday',
                text=teks_dt_start_akira,
                mentioned_jids=[f'{bot_lid}@lid'],
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                sekarang_mono=t0 + 3.0,
            )
            self.assertTrue(ev_akira_start['handled'])
            self.assertTrue(ev_akira_start['decision'].startswith('/naik '))
            self.assertEqual(len(ev_akira_start['decision'].split()), 4)

            # Kirim `/naik` & catat ID pesannya
            mgr._sesi[cid]['pending_action']['execute_after'] = t0 + 4.0
            p_n1 = mgr.poll_aksi(sekarang_mono=t0 + 4.5)
            self.assertTrue(p_n1['actions'][0]['text'].startswith('/naik '))
            mgr.catat_command_terkirim(cid, 'MSG_NAIK_AKIRA_1')

            # 2c. Stiker susulan dari `/tower` (me-quote MSG_TOWER_AKIRA_1, BUKAN MSG_NAIK_AKIRA_1!) -> DIABAIKAN (jangan /cashout!)
            ev_stale_stk = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sun_akira_stk_old',
                sender_name='Sunday',
                text='[STICKER]',
                quoted_stanza_id='MSG_TOWER_AKIRA_1',
                quoted_participant=f'{bot_lid}@lid',
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                sekarang_mono=t0 + 6.0,
            )
            self.assertTrue(ev_stale_stk['handled'])
            self.assertIsNone(mgr._sesi[cid]['pending_action'])

            # Teks start susulan `Lantai 1: pilih kotak` -> floor=0 -> DIABAIKAN (jangan /cashout!)
            ev_stale_txt = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sun_akira_start_late',
                sender_name='Sunday',
                text=teks_dt_start_akira,
                mentioned_jids=[f'{bot_lid}@lid'],
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                sekarang_mono=t0 + 6.2,
            )
            self.assertTrue(ev_stale_txt['handled'])
            self.assertIsNone(mgr._sesi[cid]['pending_action'])

            # 2d. Cashout x1 (0 lantai aman, +0) -> BUKAN menang & BUKAN bounty selesai! Langsung ulang ronde!
            mgr._sesi[cid]['state'] = 'WAITING_TOWER_CASHOUT'
            ev_x1 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sun_x1',
                sender_name='Sunday',
                text='💰 *Cashout x1*, 0 lantai aman.\n@Akira: +0 kredit • Saldo: *57.453*',
                mentioned_jids=[f'{bot_lid}@lid'],
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                sekarang_mono=t0 + 10.0,
            )
            self.assertTrue(ev_x1['handled'])
            self.assertTrue(ev_x1['game_session_active'])
            self.assertEqual(mgr._sesi[cid]['menang'], 0)
            self.assertEqual(mgr._sesi[cid]['pending_action']['text'], '/tower 10 master')

            # 2e. Cashout biasa TANPA tulisan `BOUNTY #34 SELESAI` -> TIDAK boleh menganggap bounty selesai!
            mgr._sesi[cid]['state'] = 'WAITING_TOWER_CASHOUT'
            mgr._sesi[cid]['pending_action'] = None
            ev_plain_co = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sun_plain_co',
                sender_name='Sunday',
                text='💰 *Cashout x61.44*, 3 lantai aman.\n@Akira: +604 kredit • Saldo: *58.057*',
                mentioned_jids=[f'{bot_lid}@lid'],
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                sekarang_mono=t0 + 15.0,
            )
            self.assertTrue(ev_plain_co['handled'])
            self.assertTrue(ev_plain_co['game_session_active'])
            self.assertEqual(mgr._sesi[cid]['menang'], 1)
            self.assertEqual(mgr._sesi[cid]['pending_action']['text'], '/tower 10 master')

            # 3. Monitor aktif tulisan BOUNTY SELESAI di grup:
            # 3a. @upal menyelesaikan BOUNTY #30 (bukan #34) -> DIABAIKAN, sesi #34 tetap jalan!
            ev_b30 = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sun_b30',
                sender_name='Sunday',
                text=teks_bounty_upal_30,
                mentioned_jids=[upal_lid],
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                sekarang_mono=t0 + 16.0,
            )
            self.assertTrue(ev_b30['game_session_active'])

            # 3b. @upal menyelesaikan BOUNTY #34 di grup (walau sesi kita lagi QUEUED_BET!) -> LANGSUNG BERHENTI!
            teks_bounty_upal_34 = teks_bounty_upal_30.replace('#30', '#34').replace('+25.000', '+77.000')
            ev_b34_other = mgr.proses_event_grup(
                chat_id=cid,
                msg_id='sun_b34_other',
                sender_name='Sunday',
                text=teks_bounty_upal_34,
                mentioned_jids=[upal_lid],
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                sekarang_mono=t0 + 17.0,
            )
            self.assertTrue(ev_b34_other['handled'])
            self.assertFalse(ev_b34_other['game_session_active'])
            self.assertIn('sudah diselesaikan pemain lain', ev_b34_other['owner_dm'])
            self.assertIn('BOUNTY #34', ev_b34_other['owner_dm'])

            # 4. Monitor lintas-chat via `/game/record`: saat Auto-Hunt #34 berjalan di DM Sunday, grup `olduj` mengumumkan BOUNTY #34 SELESAI!
            old_db, old_mgr = api_lokal._game_db, api_lokal._game_mgr
            try:
                api_lokal.set_game_engine(db, mgr)
                r_dm_34 = mgr.mulai_bounty(
                    sunday_dm,
                    bounty_34,
                    chat_name='DM Sunday',
                    opsi={'modal': 50000},
                    bot_phone=bot_phone,
                    bot_lid=bot_lid,
                    sekarang_mono=t0 + 30.0,
                )
                self.assertTrue(r_dm_34['ok'])
                self.assertTrue(mgr.ada_bounty_aktif())
                res_rec = api_lokal.game_record(
                    api_lokal.GameRecordBody(
                        chat_id=cid,
                        msg_id='grp_b34_done',
                        sender_jid='sunday@s.whatsapp.net',
                        sender_name='Sunday',
                        text=teks_bounty_upal_34,
                        chat_name='olduj',
                        mentioned_jids=[upal_lid],
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                    )
                )
                self.assertFalse(mgr.ada_bounty_aktif())
                self.assertIn('owner_dm', res_rec)
                self.assertIn('BOUNTY #34', res_rec['owner_dm'])
                self.assertIn('sudah diselesaikan di grup', res_rec['owner_dm'])
            finally:
                api_lokal.set_game_engine(old_db, old_mgr)


if __name__ == '__main__':
    unittest.main(verbosity=2)
