"""Structured AI Tools terpusat per domain untuk Asisten AI bot-wa.

Menggantikan pendekatan raw CLI string agar model tidak pernah salah urutan
argumen (misal '/cuaca besok' atau '/out kopi 15rb'), sekaligus memisahkan
hak akses secara ketat berdasarkan peran & konteks chat:
- Owner di DM pribadi: semua tool (privat + aman + project + publik).
- Owner di Grup: hanya tool aman (cuaca, musik_pc) + publik (tanpa data privat).
- Non-Owner (DM & Grup): hanya tool publik (web_search, fetch_url, create_outbox_file dgn approval).
"""
from datetime import datetime, timedelta, timezone
import re

_WIB = timezone(timedelta(hours=7))
_HARI_KE_INDEX = {
    'senin': 0, 'selasa': 1, 'rabu': 2, 'kamis': 3, 'jumat': 4, 'sabtu': 5, 'minggu': 6,
}

NAMA_TOOL_PRIVAT_OWNER = frozenset({
    'keuangan_catat',
    'keuangan_laporan',
    'keuangan_pengaturan',
    'gmail_bank',
    'jadwal_tugas',
    'catatan',
    'auto_game',
    'konfirmasi_aksi_tertunda',
    'list_project_files',
    'search_project_files',
    'read_project_file',
})

NAMA_TOOL_AMAN_OWNER = frozenset({
    'cuaca',
    'musik_pc',
})

NAMA_TOOL_ANALITIK_CHAT = frozenset({
    'arsip_chat',
    'analisis_game',
})

NAMA_TOOL_AUTO_GAME = frozenset({
    'auto_game',
})

NAMA_TOOL_TERSTRUKTUR_BOT = frozenset({
    'keuangan_catat',
    'keuangan_laporan',
    'keuangan_pengaturan',
    'gmail_bank',
    'jadwal_tugas',
    'catatan',
    'cuaca',
    'musik_pc',
})

# Daftar command slash internal yang aman dijalankan dari grup (tidak membocorkan data finansial/pribadi)
PERINTAH_AMAN_GRUP = frozenset({
    '/cuaca', '/weather',
    '/play', '/pause', '/stop', '/next', '/skip', '/prev', '/lagu', '/musik', '/music',
})

_PETA_KATEGORI = {
    'jajan': 'jajan', 'makan': 'jajan', 'makanan': 'jajan', 'minum': 'jajan', 'minuman': 'jajan', 'snack': 'jajan',
    'alat': 'alat', 'peralatan': 'alat', 'perlengkapan': 'alat',
    'bulanan': 'bulanan', 'mingguan': 'bulanan', 'rutin': 'bulanan', 'transport': 'bulanan', 'kos': 'bulanan', 'kebutuhan': 'bulanan',
    'hiburan': 'hiburan', 'game': 'hiburan', 'nonton': 'hiburan', 'hobi': 'hiburan',
}

_PETA_DOMPET = {
    'bni': 'bni', 'bank bni': 'bni',
    'mandiri': 'mandiri', 'bank mandiri': 'mandiri',
    'tunai': 'tunai', 'cash': 'tunai', 'dompet': 'tunai', 'uang tunai': 'tunai',
}

_PETA_METODE_BAYAR = {
    'tunai': 'tunai', 'cash': 'tunai', 'dompet': 'tunai',
    'qris': 'qris_bni', 'qris_bni': 'qris_bni', 'qris bni': 'qris_bni', 'bni': 'qris_bni',
    'qris_mandiri': 'qris_mandiri', 'qris mandiri': 'qris_mandiri', 'mandiri': 'qris_mandiri',
}

_KATA_WAKTU_CUACA_RE = re.compile(
    r'\b(?:hari\s*ini|hariini|besok|lusa|sekarang|saat\s+ini|nanti|pagi|siang|sore|malam|'
    r'minggu\s+ini|pekan\s+ini|cuaca|prakiraan|hujan|lokasi\s+(?:saya|ku|bawaan|default)|'
    r'default|disini|di\s+sini|sini|ya|dong|nih)\b',
    re.IGNORECASE,
)

_ISO_DATE_RE = re.compile(r'^(\d{4})-(\d{1,2})-(\d{1,2})$')
_DMY_DATE_RE = re.compile(r'^(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?$')
_JAM_RE = re.compile(r'^(\d{1,2})[:.](\d{2})$')
_DURASI_RE = re.compile(r'^(?:\d+[jhmd])+$', re.IGNORECASE)


def _bersih_baris(teks, maks=200):
    s = re.sub(r'[\r\n\t]+', ' ', str(teks or '')).strip()
    s = re.sub(r'\s+', ' ', s)
    return s[:maks].strip()


def _format_rupiah(n):
    return 'Rp' + f'{int(n):,}'.replace(',', '.')


def _normalisasi_nominal(nilai):
    if nilai is None or nilai == '':
        raise ValueError('Nominal wajib diisi.')
    if isinstance(nilai, bool):
        raise ValueError('Nominal tidak valid.')
    if isinstance(nilai, (int, float)):
        angka = int(round(float(nilai)))
    else:
        s = str(nilai).strip().lower().replace('rp', '').replace(' ', '')
        if not s:
            raise ValueError('Nominal wajib diisi.')
        faktor = 1
        if s.endswith(('jt', 'juta')):
            faktor = 1_000_000
            s = re.sub(r'(?:jt|juta)$', '', s)
        elif s.endswith(('rb', 'ribu', 'k')):
            faktor = 1_000
            s = re.sub(r'(?:rb|ribu|k)$', '', s)
        if faktor > 1:
            s = s.replace(',', '.')
            angka = int(round(float(s) * faktor))
        else:
            s = s.replace('.', '').replace(',', '')
            angka = int(s)
    if angka <= 0:
        raise ValueError('Nominal harus lebih dari 0.')
    return angka


def _normalisasi_kategori(kat):
    k = _bersih_baris(kat, 40).lower()
    if not k:
        return ''
    return _PETA_KATEGORI.get(k, '')


def _normalisasi_dompet(val):
    v = _bersih_baris(val, 40).lower()
    return _PETA_DOMPET.get(v, '')


def _normalisasi_tanggal(tgl, tanpa_tahun=False):
    """Ubah tanggal natural/ISO ('hari ini', '2026-12-16', '16/12') ke token valid otak.py.

    Jika `tanpa_tahun=True` (untuk transaksi keuangan yang mengikuti `otak.POLA_TANGGAL`),
    tanggal selalu dinormalisasi ke 'kemarin' atau 'DD/MM' tanpa tahun.
    """
    s = _bersih_baris(tgl, 30).lower()
    if not s:
        return ''
    if s in ('hari ini', 'hariini', 'today'):
        return 'hariini'
    if s in ('kemarin', 'yesterday'):
        return 'kemarin'
    if not tanpa_tahun:
        if s in ('besok', 'tomorrow'):
            return 'besok'
        if s == 'lusa':
            return 'lusa'
        if s in _HARI_KE_INDEX:
            return s
    m_iso = _ISO_DATE_RE.match(s)
    if m_iso:
        thn, bln, hr = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        return f'{hr:02d}/{bln:02d}' if tanpa_tahun else f'{hr:02d}/{bln:02d}/{thn:04d}'
    m_dmy = _DMY_DATE_RE.match(s)
    if m_dmy:
        hr, bln, thn = int(m_dmy.group(1)), int(m_dmy.group(2)), m_dmy.group(3)
        if tanpa_tahun or not thn:
            return f'{hr:02d}/{bln:02d}'
        thn_int = int(thn)
        if thn_int < 100:
            thn_int += 2000
        return f'{hr:02d}/{bln:02d}/{thn_int:04d}'
    return ''


def _normalisasi_jam(jam_str):
    s = _bersih_baris(jam_str, 16)
    if not s:
        return ''
    m = _JAM_RE.match(s)
    if not m:
        return ''
    h, mnt = int(m.group(1)), int(m.group(2))
    if 0 <= h <= 23 and 0 <= mnt <= 59:
        return f'{h:02d}:{mnt:02d}'
    return ''


def bersihkan_lokasi_cuaca(lokasi):
    """Buang kata waktu relatif ('besok', 'hari ini', dll.) agar tidak dianggap nama kota."""
    raw = _bersih_baris(lokasi, 80)
    if not raw:
        return ''
    # Koordinat langsung (-7.79, 110.37) dipertahankan utuh
    if re.fullmatch(r'-?\d{1,2}(?:\.\d+)?\s*,\s*-?\d{1,3}(?:\.\d+)?', raw):
        return raw
    s = _KATA_WAKTU_CUACA_RE.sub(' ', raw)
    s = re.sub(r'\s+', ' ', s).strip(' ,.-')
    s = re.sub(r'^(?:di|untuk)\s+', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\s+(?:di|untuk)$', '', s, flags=re.IGNORECASE)
    s = s.strip(' ,.-')
    if len(re.sub(r'[\s,.-]+', '', s)) < 2:
        return ''
    return s


def _pisahkan_tanggal_jam(waktu_str, tanggal_arg='', jam_arg=''):
    """Ekstrak pasangan (tanggal_token, jam_token) dari input fleksibel."""
    tgl = _normalisasi_tanggal(tanggal_arg)
    jam = _normalisasi_jam(jam_arg)
    gab = _bersih_baris(waktu_str, 60)
    if gab:
        # Cek frasa "hari ini" di awal
        gab_norm = re.sub(r'\bhari\s+ini\b', 'hariini', gab, flags=re.IGNORECASE)
        for tok in gab_norm.split():
            if not jam:
                j_kand = _normalisasi_jam(tok)
                if j_kand:
                    jam = j_kand
                    continue
            if not tgl:
                t_kand = _normalisasi_tanggal(tok)
                if t_kand:
                    tgl = t_kand
                    continue
    return tgl, jam


def deklarasi_tools_domain(is_owner=False, is_group=False, ada_konfirmasi_tertunda=False):
    """Kembalikan daftar deklarasi Gemini function_declarations sesuai peran & konteks chat."""
    if not is_owner:
        return []

    dekl_aman = [
        {
            'name': 'cuaca',
            'description': (
                'Cek prakiraan cuaca lengkap (saat ini, per 3 jam, dan 4 hari ke depan termasuk besok) '
                'atau lihat/ubah lokasi cuaca bawaan. PENTING: Untuk pertanyaan cuaca hari ini/besok/lusa '
                'tanpa menyebut nama kota baru, kosongkan parameter `lokasi` agar memakai lokasi bawaan Owner.'
            ),
            'parameters': {
                'type': 'object',
                'properties': {
                    'aksi': {
                        'type': 'string',
                        'enum': ['cek', 'lokasi', 'set_lokasi'],
                        'description': 'cek=prakiraan cuaca, lokasi=lihat lokasi bawaan, set_lokasi=ubah lokasi bawaan.',
                    },
                    'lokasi': {
                        'type': 'string',
                        'description': 'Nama kota/kelurahan/koordinat nyata (mis. "Bandung", "Pandowoharjo, Sleman"). KOSONGKAN jika menanyakan cuaca hari ini/besok di lokasi bawaan.',
                    },
                },
            },
        },
        {
            'name': 'musik_pc',
            'description': 'Kontrol pemutar musik di Windows PC Owner (Morgana Media Bridge): putar lagu/Spotify/YouTube, jeda, hentikan, next, prev, atau cek status lagu.',
            'parameters': {
                'type': 'object',
                'properties': {
                    'aksi': {
                        'type': 'string',
                        'enum': ['play', 'pause', 'stop', 'next', 'prev', 'status'],
                        'description': 'Aksi pemutar musik di PC.',
                    },
                    'query': {
                        'type': 'string',
                        'description': 'Opsional judul lagu atau URL Spotify/YouTube (khusus aksi play).',
                    },
                    'player': {
                        'type': 'string',
                        'enum': ['auto', 'spotify', 'youtube'],
                        'description': 'Opsional target player saat play.',
                    },
                },
                'required': ['aksi'],
            },
        },
    ]

    props_arsip = {
        'aksi': {
            'type': 'string',
            'enum': ['statistik', 'cari', 'hitung_pola'] if is_group else ['daftar_chat', 'statistik', 'cari', 'hitung_pola', 'impor_inbox'],
            'description': (
                'statistik=ringkas aktivitas & top pengirim; cari=tampilkan sampel pesan mentah (bagus untuk inspeksi format bot teman); '
                'hitung_pola=hitung frekuensi eksak/streak/transisi Markov/Chi-Square untuk kata kunci atau extract_regex.'
                + ('' if is_group else ' daftar_chat=lihat seluruh grup/arsip tersimpan; impor_inbox=impor massal file Export Chat WhatsApp (.txt) dari inbox.')
            ),
        },
        'pengirim': {
            'type': 'string',
            'description': 'Filter opsional nama atau JID pengirim (mis. nama bot game teman).',
        },
        'kata_kunci': {
            'type': 'string',
            'description': 'Filter kata kunci/emoji opsional (mis. "roulette", "blackjack", "🔴").',
        },
        'extract_regex': {
            'type': 'string',
            'description': 'Opsional regex dengan capture group 1 untuk mengekstrak hasil unik di aksi hitung_pola/cari (mis. "Hasil:\\s*(Merah|Hitam|Hijau)").',
        },
        'dari_tanggal': {
            'type': 'string',
            'description': 'Filter awal tanggal ISO opsional (YYYY-MM-DD).',
        },
        'sampai_tanggal': {
            'type': 'string',
            'description': 'Filter akhir tanggal ISO opsional (YYYY-MM-DD).',
        },
        'batas_sampel': {
            'type': 'integer',
            'description': 'Jumlah sampel pesan yang ditampilkan pada aksi cari (default 15, maks 30).',
        },
    }
    if not is_group:
        props_arsip['chat_target'] = {
            'type': 'string',
            'description': 'Nama grup/arsip atau chat_id tujuan (lihat lewat aksi daftar_chat). Kosongkan untuk chat saat ini.',
        }
        props_arsip['filename'] = {
            'type': 'string',
            'description': 'Khusus aksi impor_inbox: nama file .txt Export Chat WhatsApp yang baru dikirim di inbox.',
        }
        props_arsip['nama_arsip'] = {
            'type': 'string',
            'description': 'Khusus aksi impor_inbox: nama label ramah untuk arsip grup yang diimpor (mis. "Grup Casino Teman").',
        }

    props_game = {
        'game': {
            'type': 'string',
            'enum': ['roulette', 'blackjack', 'umum'],
            'description': 'Jenis permainan yang dianalisis: roulette, blackjack, atau umum (dadu/coinflip/gacha/slot/kustom).',
        },
        'pengirim': {
            'type': 'string',
            'description': 'Filter opsional nama bot game teman agar pesan obrolan biasa tidak ikut terhitung.',
        },
        'dari_tanggal': {
            'type': 'string',
            'description': 'Filter awal tanggal ISO opsional (YYYY-MM-DD).',
        },
        'sampai_tanggal': {
            'type': 'string',
            'description': 'Filter akhir tanggal ISO opsional (YYYY-MM-DD).',
        },
        'batas_ronde': {
            'type': 'integer',
            'description': 'Maksimal pesan terbaru yang dipindai (default 50000).',
        },
        'custom_regex': {
            'type': 'string',
            'description': 'Opsional regex kustom (capture group 1) jika format bot teman unik dan parser bawaan tidak mendeteksinya.',
        },
    }
    if not is_group:
        props_game['chat_target'] = {
            'type': 'string',
            'description': 'Nama grup/arsip atau chat_id yang dianalisis (bisa dicek via arsip_chat aksi="daftar_chat").',
        }

    dekl_analitik = [
        {
            'name': 'arsip_chat',
            'description': (
                'Akses & olah arsip puluhan ribu pesan WhatsApp di SQLite secara deterministik & eksak (tanpa menebak): '
                'lihat statistik chat, cari sampel pesan mentah bot teman, hitung pola/frekuensi/streak/Markov/Chi-Square.'
                + (' (Terkunci khusus pada grup ini saja.)' if is_group else ' Di DM pribadi Owner juga bisa melihat daftar semua arsip grup & mengimpor file Export Chat WhatsApp (.txt) hingga 25 MB.')
            ),
            'parameters': {
                'type': 'object',
                'properties': props_arsip,
                'required': ['aksi'],
            },
        },
        {
            'name': 'analisis_game',
            'description': (
                'Hitung statistik eksak & uji keadilan RNG (Chi-Square, Binomial Z-test, streak, hot/cold, transisi Markov, winrate per pemain) '
                'dari ribuan hingga puluhan ribu pesan permainan bot WhatsApp (Roulette, Blackjack, Dadu, Coinflip, Slot, Gacha). '
                'WAJIB panggil tool ini untuk pertanyaan statistik/peluang/fairness game agar angka 100% akurat.'
            ),
            'parameters': {
                'type': 'object',
                'properties': props_game,
                'required': ['game'],
            },
        },
    ]

    if is_group:
        return dekl_aman + dekl_analitik

    dekl_privat = [
        {
            'name': 'keuangan_catat',
            'description': (
                'Catat transaksi keuangan Owner ke Google Sheets (pengeluaran tunai/QRIS BNI/QRIS Mandiri, '
                'pemasukan tunai/bank, topup bank, transfer antar dompet, tarik tunai, atau undo transaksi terakhir). '
                'Aksi berisiko (undo, transfer, tarik) otomatis masuk tahap konfirmasi singkat sebelum dieksekusi.'
            ),
            'parameters': {
                'type': 'object',
                'properties': {
                    'aksi': {
                        'type': 'string',
                        'enum': ['pengeluaran', 'pemasukan', 'transfer', 'tarik', 'topup', 'undo'],
                        'description': 'Jenis transaksi yang dicatat.',
                    },
                    'nominal': {
                        'type': 'integer',
                        'description': 'Nominal dalam Rupiah bulat (mis. 15000 untuk 15rb). Wajib kecuali untuk aksi undo.',
                    },
                    'metode': {
                        'type': 'string',
                        'enum': ['tunai', 'qris_bni', 'qris_mandiri', 'bni', 'mandiri'],
                        'description': 'Metode/dompet pembayaran (default: tunai). Gunakan qris_bni/qris_mandiri untuk pengeluaran QRIS, bni/mandiri untuk pemasukan/topup bank.',
                    },
                    'kategori': {
                        'type': 'string',
                        'enum': ['jajan', 'alat', 'bulanan', 'hiburan'],
                        'description': 'Kategori pengeluaran (opsional; default jajan bila tidak disebut).',
                    },
                    'keterangan': {
                        'type': 'string',
                        'description': 'Nama barang/keperluan/sumber dana (mis. "kopi susu", "uang saku", "gaji").',
                    },
                    'tanggal': {
                        'type': 'string',
                        'description': 'Opsional tanggal transaksi bila bukan hari ini (mis. "kemarin", "14/12", atau "2026-12-14").',
                    },
                    'dompet_asal': {
                        'type': 'string',
                        'enum': ['bni', 'mandiri', 'tunai'],
                        'description': 'Dompet sumber dana (untuk aksi transfer atau tarik tunai).',
                    },
                    'dompet_tujuan': {
                        'type': 'string',
                        'enum': ['bni', 'mandiri', 'tunai'],
                        'description': 'Dompet tujuan dana (untuk aksi transfer atau topup).',
                    },
                },
                'required': ['aksi'],
            },
        },
        {
            'name': 'keuangan_laporan',
            'description': (
                'Ambil laporan keuangan/harian Owner secara read-only: saldo dompet & bank, rekap bulan ini, '
                'pengeluaran hari ini, riwayat transaksi terakhir, grafik pengeluaran (gambar PNG), '
                'pencarian transaksi, atau ringkasan pagi/malam.'
            ),
            'parameters': {
                'type': 'object',
                'properties': {
                    'jenis': {
                        'type': 'string',
                        'enum': ['saldo', 'rekap', 'hariini', 'riwayat', 'grafik', 'cari_transaksi', 'pagi', 'malam'],
                        'description': 'Jenis laporan yang diminta.',
                    },
                    'kata_kunci': {
                        'type': 'string',
                        'description': 'Kata kunci pencarian (khusus jenis cari_transaksi).',
                    },
                    'periode': {
                        'type': 'string',
                        'description': 'Periode opsional: "mingguan" atau nama bulan (mis. "november") untuk grafik/cari_transaksi.',
                    },
                    'jumlah': {
                        'type': 'integer',
                        'description': 'Jumlah baris riwayat (opsional, khusus jenis riwayat).',
                    },
                },
                'required': ['jenis'],
            },
        },
        {
            'name': 'keuangan_pengaturan',
            'description': (
                'Kelola tagihan rutin bulanan, batas anggaran per kategori, atau pintasan pengeluaran Owner. '
                'Aksi hapus otomatis meminta konfirmasi singkat Owner.'
            ),
            'parameters': {
                'type': 'object',
                'properties': {
                    'bagian': {
                        'type': 'string',
                        'enum': ['tagihan', 'batas', 'pintasan'],
                        'description': 'Bagian pengaturan keuangan.',
                    },
                    'aksi': {
                        'type': 'string',
                        'enum': ['lihat', 'tambah', 'bayar', 'hapus'],
                        'description': 'Aksi yang dijalankan (bayar khusus untuk tagihan).',
                    },
                    'nama': {
                        'type': 'string',
                        'description': 'Nama/nomor tagihan, nama pintasan, atau kategori batas.',
                    },
                    'nominal': {
                        'type': 'integer',
                        'description': 'Nominal Rupiah (untuk tambah batas/pintasan/tagihan atau nominal beda saat bayar tagihan).',
                    },
                    'tanggal_tagihan': {
                        'type': 'integer',
                        'description': 'Tanggal jatuh tempo tiap bulan 1-31 (khusus tagihan tambah).',
                    },
                    'kategori': {
                        'type': 'string',
                        'enum': ['jajan', 'alat', 'bulanan', 'hiburan'],
                        'description': 'Kategori (untuk batas, pintasan, atau tagihan tambah).',
                    },
                    'metode': {
                        'type': 'string',
                        'enum': ['tunai', 'qris_bni', 'qris_mandiri'],
                        'description': 'Metode bayar tagihan rutin (default tunai).',
                    },
                    'auto': {
                        'type': 'boolean',
                        'description': 'True jika tagihan rutin dicatat otomatis saat jatuh tempo.',
                    },
                },
                'required': ['bagian', 'aksi'],
            },
        },
        {
            'name': 'gmail_bank',
            'description': 'Cek status pemantau email bank Gmail (BNI/Mandiri), tarik email bank terbaru sekarang, atau koreksi kategori transaksi Gmail (#gN).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'aksi': {
                        'type': 'string',
                        'enum': ['status', 'cek', 'koreksi'],
                        'description': 'status=ringkasan sync Gmail, cek=tarik email terbaru sekarang, koreksi=ubah kategori transaksi #gN.',
                    },
                    'id_transaksi': {
                        'type': 'string',
                        'description': 'Opsional ID transaksi Gmail mis. "#g3" (kosong = transaksi Gmail terakhir).',
                    },
                    'kategori': {
                        'type': 'string',
                        'enum': ['jajan', 'alat', 'bulanan', 'hiburan'],
                        'description': 'Kategori baru (wajib untuk aksi koreksi).',
                    },
                },
                'required': ['aksi'],
            },
        },
        {
            'name': 'jadwal_tugas',
            'description': (
                'Kelola jadwal & tugas Owner secara terpisah tanpa tumpang tindih: '
                '1) "deadline" = tugas/target ber-tenggat (otomatis sinkron ke Google Calendar + pengingat bertahap); '
                '2) "ingatkan" = pengingat cepat satu kali ("30m", "2j", "21:00", "besok 09:00"); '
                '3) "morgana" = daftar tugas yang disinkron dari aplikasi Morgana PC (khusus lihat/sinkron/selesai, tidak bisa tambah); '
                '4) "todo" = hanya bila Owner secara eksplisit meminta masuk ke Google Tasks.'
            ),
            'parameters': {
                'type': 'object',
                'properties': {
                    'bagian': {
                        'type': 'string',
                        'enum': ['deadline', 'ingatkan', 'morgana', 'todo'],
                        'description': 'Pilih satu jenis sesuai kebutuhan (default untuk tugas baru dari WA: "deadline", untuk alarm cepat: "ingatkan").',
                    },
                    'aksi': {
                        'type': 'string',
                        'enum': ['lihat', 'tambah', 'selesai', 'hapus', 'sinkron'],
                        'description': 'Aksi yang dijalankan.',
                    },
                    'judul': {
                        'type': 'string',
                        'description': 'Judul deadline/todo, isi pesan pengingat, atau nomor/kata kunci saat selesai/hapus.',
                    },
                    'waktu': {
                        'type': 'string',
                        'description': (
                            'Waktu atau durasi: untuk ingatkan bisa durasi ("30m", "2j"), jam ("21:00"), atau tanggal+jam ("besok 09:00"); '
                            'untuk deadline/todo gunakan tanggal & jam (mis. "besok 20:00", "jumat 23:59", "17/12 15:00").'
                        ),
                    },
                    'tanggal': {
                        'type': 'string',
                        'description': 'Opsional tanggal terpisah (mis. "hariini", "besok", "lusa", "jumat", "17/12", atau "2026-12-17").',
                    },
                    'jam': {
                        'type': 'string',
                        'description': 'Opsional jam format HH:MM (mis. "20:00", default "23:59" untuk deadline jika tidak disebut).',
                    },
                },
                'required': ['bagian', 'aksi'],
            },
        },
        {
            'name': 'catatan',
            'description': 'Simpan catatan/ide ke Google Docs, lihat catatan terakhir, atau cari catatan berdasarkan kata kunci.',
            'parameters': {
                'type': 'object',
                'properties': {
                    'aksi': {
                        'type': 'string',
                        'enum': ['tambah', 'lihat', 'cari'],
                        'description': 'Aksi catatan.',
                    },
                    'isi': {
                        'type': 'string',
                        'description': 'Teks catatan yang disimpan (untuk tambah) atau kata kunci (untuk cari).',
                    },
                    'jumlah': {
                        'type': 'integer',
                        'description': 'Jumlah catatan yang ditampilkan (opsional untuk lihat).',
                    },
                },
                'required': ['aksi'],
            },
        },
        {
            'name': 'auto_game',
            'description': (
                'Decision Engine Lokal & Kontrol Auto-Play Mandiri untuk Roulette (/roulette <bet> <choice>) '
                'dan Blackjack (/bj <bet>, /hit, /stand, /double) berbasis seluruh data arsip SQLite (100% lokal). '
                'Khusus DM pribadi Owner: bisa minta rekomendasi keputusan eksak (saran_roulette / saran_blackjack), '
                'menjalankan Auto-Play mandiri di grup target dengan guardrails Stop-Loss/Take-Profit/Max-Ronde (mulai_auto), '
                'melihat status/P&L (status), atau menghentikan sesi seketika (stop).'
            ),
            'parameters': {
                'type': 'object',
                'properties': {
                    'aksi': {
                        'type': 'string',
                        'enum': ['saran_roulette', 'saran_blackjack', 'mulai_auto', 'status', 'stop'],
                        'description': 'Aksi decision engine / kontrol auto-play.',
                    },
                    'game': {
                        'type': 'string',
                        'enum': ['roulette', 'blackjack'],
                        'description': 'Jenis permainan (wajib untuk aksi mulai_auto).',
                    },
                    'chat_target': {
                        'type': 'string',
                        'description': 'Nama grup atau chat_id tujuan live (@g.us) / sumber arsip (bisa dicek via arsip_chat aksi="daftar_chat").',
                    },
                    'sumber_data': {
                        'type': 'string',
                        'description': 'Opsional nama/chat_id arsip lain (mis. hasil impor .txt) sebagai sumber statistik saat main di grup live.',
                    },
                    'kartu_pemain': {
                        'type': 'string',
                        'description': 'Khusus saran_blackjack: kartu atau total pemain, mis. "A 6", "10 6", "soft 17", atau "16".',
                    },
                    'kartu_dealer': {
                        'type': 'string',
                        'description': 'Khusus saran_blackjack: 1 kartu terbuka dealer, mis. "6", "10", "K", atau "A".',
                    },
                    'bisa_double': {
                        'type': 'boolean',
                        'description': 'Khusus saran_blackjack: apakah boleh /double (default true pada 2 kartu awal).',
                    },
                    'modal_awal': {
                        'type': 'integer',
                        'description': 'Saldo/modal awal sesi (default 10000).',
                    },
                    'min_bet': {
                        'type': 'integer',
                        'description': 'Taruhan minimum per ronde (default 100).',
                    },
                    'max_bet': {
                        'type': 'integer',
                        'description': 'Taruhan maksimum per ronde (default 5x min_bet).',
                    },
                    'stop_loss': {
                        'type': 'integer',
                        'description': 'Batas rugi bersih maksimal sebelum otomatis berhenti.',
                    },
                    'take_profit': {
                        'type': 'integer',
                        'description': 'Target untung bersih sebelum otomatis berhenti.',
                    },
                    'max_ronde': {
                        'type': 'integer',
                        'description': 'Jumlah ronde maksimal dalam 1 sesi (default 20).',
                    },
                    'bot_sender': {
                        'type': 'string',
                        'description': 'Nama atau nomor bot game teman di grup (untuk memfilter balasan & mencegah salah baca giliran orang lain).',
                    },
                    'hanya_saat_bias': {
                        'type': 'boolean',
                        'description': 'Jika true, di Roulette bot hanya memasang taruhan saat arsip membuktikan bias statistik (EV > 0 & p < 0.05).',
                    },
                    'reply_to_bot': {
                        'type': 'boolean',
                        'description': 'Jika true, /hit /stand /double dikirim dengan me-reply pesan kartu bot teman.',
                    },
                    'mode': {
                        'type': 'string',
                        'enum': ['auto', 'dry_run'],
                        'description': 'auto=kirim command sungguhan ke grup; dry_run=simulasi tanpa mengirim ke bot teman.',
                    },
                    'delay_min': {
                        'type': 'number',
                        'description': 'Jeda acak minimum antar-aksi dalam detik (default 4).',
                    },
                    'delay_max': {
                        'type': 'number',
                        'description': 'Jeda acak maksimum antar-aksi dalam detik (default 9).',
                    },
                    'prefix_cmd': {
                        'type': 'string',
                        'description': 'Prefix command bot teman jika bukan "/" (mis. "." atau "!").',
                    },
                },
                'required': ['aksi'],
            },
        },
    ]

    if ada_konfirmasi_tertunda:
        dekl_privat.append({
            'name': 'konfirmasi_aksi_tertunda',
            'description': (
                'Jalankan atau batalkan aksi berisiko yang sedang menunggu konfirmasi Owner '
                '(seperti undo, transfer, tarik tunai, atau hapus). Panggil tool ini HANYA jika Owner '
                'secara jelas menyetujui atau membatalkan aksi tertunda tersebut.'
            ),
            'parameters': {
                'type': 'object',
                'properties': {
                    'setuju': {
                        'type': 'boolean',
                        'description': 'true jika Owner menyetujui eksekusi, false jika Owner membatalkan.',
                    },
                },
                'required': ['setuju'],
            },
        })

    return dekl_aman + dekl_analitik + dekl_privat


def kompilasi_tool_bot(nama_tool, args):
    """Kompilasi argumen JSON tool terstruktur menjadi (perintah_internal, berisiko, ringkasan_aksi)."""
    a = args or {}

    if nama_tool == 'cuaca':
        aksi = _bersih_baris(a.get('aksi') or 'cek', 20).lower()
        lokasi_raw = _bersih_baris(a.get('lokasi') or '', 80)
        if aksi == 'lokasi':
            return '/cuaca lokasi', False, 'Lihat lokasi cuaca bawaan'
        if aksi == 'set_lokasi':
            lokasi_bersih = bersihkan_lokasi_cuaca(lokasi_raw)
            if not lokasi_bersih:
                raise ValueError('Sebutkan nama kota/kelurahan yang valid untuk mengubah lokasi cuaca bawaan.')
            return f'/cuaca set {lokasi_bersih}', False, f'Ubah lokasi cuaca bawaan ke {lokasi_bersih}'
        lokasi_bersih = bersihkan_lokasi_cuaca(lokasi_raw)
        if lokasi_bersih:
            return f'/cuaca {lokasi_bersih}', False, f'Cek cuaca {lokasi_bersih}'
        return '/cuaca', False, 'Cek cuaca lokasi bawaan'

    if nama_tool == 'musik_pc':
        aksi = _bersih_baris(a.get('aksi') or 'status', 20).lower()
        if aksi == 'play':
            q = _bersih_baris(a.get('query') or '', 180)
            player = _bersih_baris(a.get('player') or 'auto', 20).lower()
            if q:
                if player == 'spotify' and not q.lower().startswith(('spotify:', 'https://open.spotify.com')):
                    q = f'spotify:{q}'
                elif player == 'youtube' and not q.lower().startswith(('yt:', 'youtube:', 'https://')):
                    q = f'yt:{q}'
                return f'/play {q}', False, f'Putar musik: {q}'
            return '/play', False, 'Lanjutkan musik di PC'
        peta_musik = {
            'pause': ('/pause', 'Jeda musik di PC'),
            'stop': ('/stop', 'Hentikan musik di PC'),
            'next': ('/next', 'Lagu berikutnya di PC'),
            'prev': ('/prev', 'Lagu sebelumnya di PC'),
            'status': ('/lagu', 'Cek status musik di PC'),
        }
        if aksi not in peta_musik:
            raise ValueError(f'Aksi musik tidak dikenal: {aksi}')
        cmd, ring = peta_musik[aksi]
        return cmd, False, ring

    if nama_tool == 'keuangan_catat':
        aksi = _bersih_baris(a.get('aksi') or '', 20).lower()
        if aksi == 'undo':
            return '/undo', True, 'Batalkan (undo) transaksi terakhir di spreadsheet'

        nominal = _normalisasi_nominal(a.get('nominal'))
        tgl = _normalisasi_tanggal(a.get('tanggal') or '', tanpa_tahun=True)
        ket = _bersih_baris(a.get('keterangan') or '', 140)
        kat = _normalisasi_kategori(a.get('kategori') or '')
        metode_raw = _bersih_baris(a.get('metode') or '', 30).lower()

        if aksi == 'pengeluaran':
            if not ket:
                raise ValueError('Keterangan/nama barang pengeluaran wajib diisi.')
            metode = _PETA_METODE_BAYAR.get(metode_raw, 'tunai')
            bagian = []
            if metode == 'qris_mandiri':
                prefix = '/qris'
                bagian.append('mandiri')
            elif metode == 'qris_bni':
                prefix = '/qris'
            else:
                prefix = '/out'
            if tgl and tgl != 'hariini':
                bagian.append(tgl)
            bagian.append(str(nominal))
            # Selalu sertakan kategori eksplisit agar kata pertama keterangan (mis. "makan siang")
            # tidak ikut terserap sebagai alias kategori oleh parser otak.baca_pengeluaran_biasa.
            bagian.append(kat or 'jajan')
            bagian.append(ket)
            return f'{prefix} ' + ' '.join(bagian), False, f'Catat pengeluaran {ket} {_format_rupiah(nominal)}'

        if aksi == 'pemasukan':
            bank = _normalisasi_dompet(metode_raw)
            if bank not in ('bni', 'mandiri'):
                bank = _normalisasi_dompet(a.get('dompet_tujuan') or '')
            bagian = []
            if tgl and tgl != 'hariini':
                bagian.append(tgl)
            if bank in ('bni', 'mandiri'):
                bagian.extend([bank, str(nominal)])
                if ket:
                    bagian.append(ket)
                return '/in ' + ' '.join(bagian), False, f'Catat pemasukan {bank.upper()} {_format_rupiah(nominal)}'
            if not ket:
                raise ValueError('Sumber/keterangan pemasukan tunai wajib diisi.')
            bagian.extend([str(nominal), ket])
            return '/in ' + ' '.join(bagian), False, f'Catat pemasukan tunai {_format_rupiah(nominal)} ({ket})'

        if aksi == 'topup':
            bank = _normalisasi_dompet(a.get('dompet_tujuan') or metode_raw)
            if bank not in ('bni', 'mandiri'):
                raise ValueError('Untuk topup bank, tentukan bank tujuan: bni atau mandiri.')
            bagian = [bank, str(nominal)]
            if ket:
                bagian.append(ket)
            return '/topup ' + ' '.join(bagian), False, f'Top up {bank.upper()} {_format_rupiah(nominal)}'

        if aksi == 'transfer':
            asal = _normalisasi_dompet(a.get('dompet_asal') or '')
            tujuan = _normalisasi_dompet(a.get('dompet_tujuan') or '')
            if not asal or not tujuan:
                raise ValueError('Transfer wajib menyertakan dompet_asal dan dompet_tujuan (bni, mandiri, atau tunai).')
            if asal == tujuan:
                raise ValueError(f'Dompet asal dan tujuan tidak boleh sama ({asal}).')
            bagian = []
            if tgl and tgl != 'hariini':
                bagian.append(tgl)
            bagian.extend([asal, tujuan, str(nominal)])
            if ket:
                bagian.append(ket)
            ring = f'Transfer {_format_rupiah(nominal)} dari {asal.upper()} ke {tujuan.upper()}'
            if ket:
                ring += f' ({ket})'
            return '/transfer ' + ' '.join(bagian), True, ring

        if aksi == 'tarik':
            bank = _normalisasi_dompet(a.get('dompet_asal') or metode_raw) or 'bni'
            if bank not in ('bni', 'mandiri'):
                raise ValueError('Tarik tunai hanya dari bni atau mandiri.')
            ring = f'Tarik tunai {_format_rupiah(nominal)} dari {bank.upper()} ke Tunai'
            return f'/tarik {bank} {nominal}', True, ring

        raise ValueError(f'Aksi keuangan_catat tidak dikenal: {aksi}')

    if nama_tool == 'keuangan_laporan':
        jenis = _bersih_baris(a.get('jenis') or 'saldo', 30).lower()
        if jenis in ('saldo', 'rekap', 'hariini', 'pagi', 'malam'):
            return f'/{jenis}', False, f'Laporan {jenis}'
        if jenis == 'riwayat':
            jml = a.get('jumlah')
            if jml is not None and str(jml).strip():
                n = max(1, min(30, int(jml)))
                return f'/riwayat {n}', False, f'Riwayat {n} transaksi terakhir'
            return '/riwayat', False, 'Riwayat transaksi terakhir'
        if jenis == 'grafik':
            per = _bersih_baris(a.get('periode') or '', 30)
            return (f'/grafik {per}' if per else '/grafik'), False, 'Grafik pengeluaran'
        if jenis == 'cari_transaksi':
            kata = _bersih_baris(a.get('kata_kunci') or '', 80)
            if not kata:
                raise ValueError('kata_kunci wajib diisi untuk mencari transaksi.')
            per = _bersih_baris(a.get('periode') or '', 30)
            return (f'/cari_transaksi {kata} {per}' if per else f'/cari_transaksi {kata}'), False, f'Cari transaksi "{kata}"'
        raise ValueError(f'Jenis laporan keuangan tidak dikenal: {jenis}')

    if nama_tool == 'keuangan_pengaturan':
        bagian = _bersih_baris(a.get('bagian') or '', 20).lower()
        aksi = _bersih_baris(a.get('aksi') or 'lihat', 20).lower()
        nama = _bersih_baris(a.get('nama') or '', 100)
        kat = _normalisasi_kategori(a.get('kategori') or '')

        if bagian == 'tagihan':
            if aksi == 'lihat':
                return '/tagihan', False, 'Lihat daftar tagihan rutin'
            if aksi == 'hapus':
                if not nama:
                    raise ValueError('Sebutkan nama atau nomor tagihan yang ingin dihapus.')
                return f'/tagihan hapus {nama}', True, f'Hapus tagihan rutin "{nama}"'
            if aksi == 'bayar':
                if not nama:
                    raise ValueError('Sebutkan nama atau nomor tagihan yang ingin dibayar.')
                if a.get('nominal') is not None and str(a.get('nominal')).strip():
                    nom = _normalisasi_nominal(a.get('nominal'))
                    return f'/tagihan bayar {nama} {nom}', False, f'Bayar tagihan "{nama}" {_format_rupiah(nom)}'
                return f'/tagihan bayar {nama}', False, f'Bayar tagihan "{nama}"'
            if aksi == 'tambah':
                if not nama:
                    raise ValueError('Nama tagihan rutin wajib diisi.')
                tgl_t = int(a.get('tanggal_tagihan') or 0)
                if not 1 <= tgl_t <= 31:
                    raise ValueError('tanggal_tagihan wajib angka 1 sampai 31.')
                nom = _normalisasi_nominal(a.get('nominal'))
                met_raw = _bersih_baris(a.get('metode') or 'tunai', 20).lower()
                met = _PETA_METODE_BAYAR.get(met_raw, 'tunai')
                toks = ['/tagihan', 'tambah', str(tgl_t), str(nom)]
                if kat:
                    toks.append(kat)
                if met in ('qris_bni', 'qris_mandiri', 'tunai'):
                    toks.append(met)
                if bool(a.get('auto')):
                    toks.append('auto')
                toks.append(nama)
                return ' '.join(toks), False, f'Tambah tagihan rutin {nama} {_format_rupiah(nom)} tgl {tgl_t}'
            raise ValueError(f'Aksi tagihan tidak dikenal: {aksi}')

        if bagian == 'batas':
            if aksi == 'lihat':
                return '/batas', False, 'Lihat batas anggaran bulanan'
            kat_target = kat or _normalisasi_kategori(nama)
            if aksi == 'hapus':
                if not kat_target:
                    raise ValueError('Tentukan kategori batas yang akan dihapus (jajan/alat/bulanan/hiburan).')
                return f'/batas hapus {kat_target}', True, f'Hapus batas bulanan kategori {kat_target}'
            if aksi == 'tambah':
                if not kat_target:
                    raise ValueError('Tentukan kategori batas (jajan/alat/bulanan/hiburan).')
                nom = _normalisasi_nominal(a.get('nominal'))
                return f'/batas {kat_target} {nom}', False, f'Atur batas {kat_target} {_format_rupiah(nom)}'
            raise ValueError(f'Aksi batas tidak dikenal: {aksi}')

        if bagian == 'pintasan':
            if aksi == 'lihat':
                return '/pintasan', False, 'Lihat daftar pintasan'
            if aksi == 'hapus':
                if not nama:
                    raise ValueError('Sebutkan nama pintasan yang akan dihapus.')
                kunci = nama.split()[0].lower()
                return f'/pintasan hapus {kunci}', True, f'Hapus pintasan "{kunci}"'
            if aksi == 'tambah':
                if not nama:
                    raise ValueError('Sebutkan nama pintasan.')
                nom = _normalisasi_nominal(a.get('nominal'))
                kunci = nama.split()[0].lower()
                toks = ['/pintasan', kunci, str(nom)]
                if kat:
                    toks.append(kat)
                toks.append(nama)
                return ' '.join(toks), False, f'Atur pintasan "{kunci}" {_format_rupiah(nom)}'
            raise ValueError(f'Aksi pintasan tidak dikenal: {aksi}')

        raise ValueError(f'Bagian keuangan_pengaturan tidak dikenal: {bagian}')

    if nama_tool == 'gmail_bank':
        aksi = _bersih_baris(a.get('aksi') or 'status', 20).lower()
        if aksi == 'status':
            return '/gmail status', False, 'Status pemantau Gmail bank'
        if aksi == 'cek':
            return '/gmail cek', False, 'Tarik email bank Gmail terbaru'
        if aksi == 'koreksi':
            kat = _normalisasi_kategori(a.get('kategori') or '')
            if not kat:
                raise ValueError('Kategori koreksi wajib diisi (jajan/alat/bulanan/hiburan).')
            id_tx = _bersih_baris(a.get('id_transaksi') or '', 20)
            if id_tx:
                return f'/koreksi {id_tx} {kat}', False, f'Koreksi kategori transaksi {id_tx} ke {kat}'
            return f'/koreksi {kat}', False, f'Koreksi kategori transaksi Gmail terakhir ke {kat}'
        raise ValueError(f'Aksi gmail_bank tidak dikenal: {aksi}')

    if nama_tool == 'jadwal_tugas':
        bagian = _bersih_baris(a.get('bagian') or '', 20).lower()
        aksi = _bersih_baris(a.get('aksi') or 'lihat', 20).lower()
        judul = _bersih_baris(a.get('judul') or '', 160)
        waktu_raw = _bersih_baris(a.get('waktu') or '', 60)

        if bagian == 'morgana':
            if aksi == 'lihat':
                return '/morgana', False, 'Lihat daftar tugas Morgana'
            if aksi == 'sinkron':
                return '/morgana sync', False, 'Sinkron tugas Morgana dari Sheets'
            if aksi in ('selesai', 'hapus'):
                if not judul:
                    raise ValueError('Sebutkan nomor atau judul tugas Morgana yang selesai.')
                return f'/morgana selesai {judul}', (aksi == 'hapus'), f'Tandai tugas Morgana selesai: {judul}'
            if aksi == 'tambah':
                raise ValueError(
                    'Tab Morgana hanya membaca tugas dari aplikasi Morgana PC (tidak bisa menambah tugas baru ke Morgana PC). '
                    'Gunakan bagian="deadline" atau bagian="ingatkan" untuk mencatat tugas/pengingat baru dari WhatsApp.'
                )
            raise ValueError(f'Aksi morgana tidak dikenal: {aksi}')

        if bagian == 'deadline':
            if aksi == 'lihat':
                return '/deadline', False, 'Lihat daftar deadline'
            if aksi == 'sinkron':
                return '/deadline sinkron', False, 'Sinkron deadline ke Google Calendar'
            if aksi in ('selesai', 'hapus'):
                if not judul:
                    raise ValueError('Sebutkan nomor atau judul deadline.')
                return f'/deadline selesai {judul}', (aksi == 'hapus'), f'Hapus/selesaikan deadline "{judul}"'
            if aksi == 'tambah':
                if not judul:
                    raise ValueError('Judul deadline wajib diisi.')
                if judul.split()[0].lower() in ('selesai', 'hapus', 'batal', 'sinkron', 'sync'):
                    judul = f'Tugas {judul}'
                tgl, jam = _pisahkan_tanggal_jam(waktu_raw, a.get('tanggal') or '', a.get('jam') or '')
                if not tgl:
                    raise ValueError('Tanggal deadline wajib jelas (mis. "hariini", "besok", "jumat", atau "17/12").')
                jam_pakai = jam or '23:59'
                return f'/deadline {judul} {tgl} {jam_pakai}', False, f'Tambah deadline "{judul}" ({tgl} {jam_pakai})'
            raise ValueError(f'Aksi deadline tidak dikenal: {aksi}')

        if bagian == 'ingatkan':
            if aksi == 'lihat':
                return '/ingatkan', False, 'Lihat pengingat cepat aktif'
            if aksi in ('hapus', 'selesai'):
                if not judul:
                    raise ValueError('Sebutkan nomor atau kata kunci pengingat yang ingin dihapus.')
                return f'/ingatkan hapus {judul}', True, f'Hapus pengingat "{judul}"'
            if aksi == 'tambah':
                if not judul:
                    raise ValueError('Isi pesan pengingat wajib diisi.')
                w_tok = re.sub(r'\bhari\s+ini\b', 'hariini', waktu_raw, flags=re.IGNORECASE).strip()
                if w_tok and _DURASI_RE.match(w_tok):
                    return f'/ingatkan {w_tok} {judul}', False, f'Pengingat {w_tok}: {judul}'
                tgl, jam = _pisahkan_tanggal_jam(w_tok, a.get('tanggal') or '', a.get('jam') or '')
                if tgl and jam:
                    return f'/ingatkan {tgl} {jam} {judul}', False, f'Pengingat {tgl} {jam}: {judul}'
                if jam:
                    return f'/ingatkan {jam} {judul}', False, f'Pengingat {jam}: {judul}'
                raise ValueError('Waktu pengingat tidak terbaca. Gunakan durasi ("30m", "2j"), jam ("21:00"), atau tanggal+jam ("besok 09:00").')
            raise ValueError(f'Aksi ingatkan tidak dikenal: {aksi}')

        if bagian == 'todo':
            if aksi != 'tambah':
                raise ValueError('Bagian todo hanya mendukung aksi="tambah" (untuk melihat deadline gunakan bagian="deadline").')
            if not judul:
                raise ValueError('Judul todo wajib diisi.')
            tgl, jam = _pisahkan_tanggal_jam(waktu_raw, a.get('tanggal') or '', a.get('jam') or '')
            if not tgl or not jam:
                raise ValueError('Todo wajib menyertakan tanggal dan jam (mis. "besok 15:00").')
            # otak.baca_tanggal hanya menerima hariini/besok/lusa/DD/MM (bukan nama hari)
            if tgl in _HARI_KE_INDEX:
                hari_ini = datetime.now(_WIB).date()
                selisih = (_HARI_KE_INDEX[tgl] - hari_ini.weekday()) % 7
                tgl = (hari_ini + timedelta(days=selisih)).strftime('%d/%m')
            elif re.fullmatch(r'\d{1,2}/\d{1,2}/\d{2,4}', tgl):
                tgl = '/'.join(tgl.split('/')[:2])
            return f'/todo {tgl} {jam} {judul}', False, f'Tambah todo "{judul}" ({tgl} {jam})'

        raise ValueError(f'Bagian jadwal_tugas tidak dikenal: {bagian}')

    if nama_tool == 'catatan':
        aksi = _bersih_baris(a.get('aksi') or 'lihat', 20).lower()
        isi = str(a.get('isi') or '').strip()
        if aksi == 'tambah':
            if not isi:
                raise ValueError('Isi catatan wajib diisi.')
            isi_bersih = _bersih_baris(isi, 260)
            return f'/catat {isi_bersih}', False, 'Simpan catatan ke Google Docs'
        if aksi == 'lihat':
            jml = a.get('jumlah')
            if jml is not None and str(jml).strip():
                n = max(1, min(30, int(jml)))
                return f'/catatan {n}', False, f'Lihat {n} catatan terakhir'
            return '/catatan', False, 'Lihat catatan terakhir'
        if aksi == 'cari':
            kata = _bersih_baris(isi, 100)
            if not kata:
                raise ValueError('Kata kunci pencarian catatan wajib diisi.')
            return f'/cari {kata}', False, f'Cari catatan "{kata}"'
        raise ValueError(f'Aksi catatan tidak dikenal: {aksi}')

    raise ValueError(f'Tool terstruktur tidak dikenal: {nama_tool}')
