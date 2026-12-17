"""Akses read-only yang aman ke file project bot-wa dan katalog fitur sesuai peran.

Keamanan berlapis:
- Hanya file sumber/dokumentasi ber-ekstensi whitelist yang boleh dibaca.
- Hard-blacklist terhadap file rahasia (.env, kunci-google.json, token*, auth_info*, *.db, dll.).
- Anti path-traversal & anti symlink-escape via os.path.realpath + os.path.commonpath.
- Semua output dilewatkan ke sanitasi_output_rahasia sebelum masuk ke konteks LLM.
"""
import os
import re

from ask_worker.keamanan import sanitasi_output_rahasia

_EKSTENSI_AMAN = {
    '.py', '.js', '.mjs', '.cjs', '.md', '.txt', '.sh', '.yml', '.yaml',
    '.service', '.example', '.toml', '.ini', '.cfg',
}
_NAMA_FILE_AMAN_KHUSUS = {
    'package.json',
    'requirements.txt',
    'requirements-worker.txt',
    'caddyfile',
    'dockerfile',
    'makefile',
    '.env.example',
}
_DIR_TERLARANG = {
    '.git', '.github', 'node_modules', 'auth_info', 'auth_info_baileys',
    '__pycache__', '.venv', 'venv', 'env', 'inbox', 'outbox', 'data',
    'logs', 'dist', 'build', '.pytest_cache', '.mypy_cache',
}
_POLA_FILE_TERLARANG_RE = re.compile(
    r'(?:^\.env(?!\.example$)|secret|credential|kunci|token|auth_info|session|'
    r'pengaturan\.json|riwayat.*\.json|cache.*\.json|status\.json|'
    r'\.(?:pem|key|p12|pfx|crt|cer|db|sqlite|sqlite3|bak|log|zip|tar|gz|png|jpg|jpeg|pdf|mp3|ogg)$)',
    re.IGNORECASE,
)

MAKS_FILE_DAFTAR = 120
MAKS_KARAKTER_BACA = 10000
MAKS_BARIS_BACA = 200
MAKS_HASIL_CARI = 25


def tentukan_project_root(project_root=None):
    """Tentukan direktori root project bot-wa secara aman."""
    kandidat = (
        project_root
        or os.environ.get('ASK_PROJECT_ROOT')
        or os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    )
    return os.path.realpath(os.path.abspath(kandidat))


def _dalam_root(root_real, target_real):
    try:
        return os.path.commonpath([root_real, target_real]) == root_real
    except ValueError:
        return False


def _apakah_file_aman(rel_path):
    """Periksa apakah path relatif lolos whitelist ekstensi dan tidak menyentuh blacklist rahasia."""
    norm = rel_path.replace('\\', '/').strip('/')
    if not norm or norm.startswith('/') or '..' in norm.split('/'):
        return False
    bagian = [p for p in norm.split('/') if p]
    if not bagian:
        return False
    for seg in bagian[:-1]:
        if seg.lower() in _DIR_TERLARANG or seg.startswith('.') and seg != '.agents':
            return False
    nama = bagian[-1]
    nama_low = nama.lower()
    if _POLA_FILE_TERLARANG_RE.search(nama_low):
        return False
    if nama_low in _NAMA_FILE_AMAN_KHUSUS:
        return True
    _, ext = os.path.splitext(nama_low)
    return ext in _EKSTENSI_AMAN


def daftar_file_project(project_root=None, subdir=''):
    """Kembalikan daftar path relatif file project yang aman dibaca (read-only)."""
    root_real = tentukan_project_root(project_root)
    if not os.path.isdir(root_real):
        return []

    basis = root_real
    sub_bersih = (subdir or '').strip().replace('\\', '/').strip('/')
    if sub_bersih:
        kandidat_sub = os.path.realpath(os.path.join(root_real, sub_bersih))
        if not _dalam_root(root_real, kandidat_sub) or not os.path.isdir(kandidat_sub):
            raise ValueError('Subdirektori tidak valid atau berada di luar folder project.')
        basis = kandidat_sub

    hasil = []
    for dirpath, dirnames, filenames in os.walk(basis, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if d.lower() not in _DIR_TERLARANG and (not d.startswith('.') or d == '.agents')
        )
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            real = os.path.realpath(full)
            if not _dalam_root(root_real, real) or not os.path.isfile(real):
                continue
            rel = os.path.relpath(real, root_real).replace('\\', '/')
            if _apakah_file_aman(rel):
                hasil.append(rel)
                if len(hasil) >= MAKS_FILE_DAFTAR:
                    return hasil
    return hasil


def baca_file_project(project_root, rel_path, baris_mulai=1, jumlah_baris=150, rahasia_ekstra=None):
    """Baca rentang baris dari file project yang aman secara read-only."""
    root_real = tentukan_project_root(project_root)
    rel_bersih = (rel_path or '').strip().replace('\\', '/').lstrip('/')
    if not rel_bersih or not _apakah_file_aman(rel_bersih):
        raise ValueError('File tidak diizinkan atau termasuk file sensitif/terlarang.')

    target_real = os.path.realpath(os.path.join(root_real, rel_bersih))
    if not _dalam_root(root_real, target_real):
        raise ValueError('Path berada di luar direktori project.')
    if not os.path.isfile(target_real):
        raise ValueError(f'File tidak ditemukan: {rel_bersih}')

    mulai = max(1, int(baris_mulai or 1))
    banyak = max(1, min(MAKS_BARIS_BACA, int(jumlah_baris or 150)))

    with open(target_real, encoding='utf-8', errors='replace') as f:
        semua_baris = f.readlines()

    total = len(semua_baris)
    potong = semua_baris[mulai - 1: mulai - 1 + banyak]
    isi_bern = ''.join(f'{idx}: {baris}' for idx, baris in enumerate(potong, start=mulai))
    if len(isi_bern) > MAKS_KARAKTER_BACA:
        isi_bern = isi_bern[:MAKS_KARAKTER_BACA] + '\n...[terpotong karena batas panjang]'

    isi_aman = sanitasi_output_rahasia(isi_bern, rahasia_ekstra=rahasia_ekstra)
    akhir = min(total, mulai + len(potong) - 1)
    header = f'File: {rel_bersih} (baris {mulai}-{akhir} dari {total})\n'
    return header + isi_aman


def cari_teks_project(project_root, query, maks_hasil=MAKS_HASIL_CARI, rahasia_ekstra=None):
    """Cari kata kunci (case-insensitive) di seluruh file aman project."""
    q = (query or '').strip()
    if len(q) < 2:
        raise ValueError('Kata kunci pencarian minimal 2 karakter.')
    q_low = q.lower()
    batas = max(1, min(MAKS_HASIL_CARI, int(maks_hasil or MAKS_HASIL_CARI)))
    root_real = tentukan_project_root(project_root)
    temuan = []

    for rel in daftar_file_project(root_real):
        target = os.path.realpath(os.path.join(root_real, rel))
        try:
            with open(target, encoding='utf-8', errors='replace') as f:
                for no_baris, baris in enumerate(f, start=1):
                    if q_low in baris.lower():
                        cuplikan = baris.strip()[:180]
                        temuan.append(f'{rel}:{no_baris}: {cuplikan}')
                        if len(temuan) >= batas:
                            return sanitasi_output_rahasia('\n'.join(temuan), rahasia_ekstra=rahasia_ekstra)
        except OSError:
            continue

    if not temuan:
        return f'Tidak ditemukan kecocokan untuk "{q}" pada file project.'
    return sanitasi_output_rahasia('\n'.join(temuan), rahasia_ekstra=rahasia_ekstra)


def ringkasan_fitur_bot(is_owner=False, is_group=False):
    """Katalog kemampuan & tool bot-wa yang disesuaikan dengan peran dan konteks chat (DM vs Grup)."""
    if not is_owner:
        return (
            '=== KEMAMPUAN & PERINTAH YANG TERSEDIA UNTUK PENGGUNA INI (NON-OWNER) ===\n'
            '- Cara memanggil Asisten AI:\n'
            '  - Di grup: tag @Bot, balas (reply) pesan bot sebelumnya, atau ketik `/ask <pertanyaan>`.\n'
            '  - Di DM pribadi: langsung kirim pesan teks, foto, voice note, atau dokumen (tanpa perlu `/ask`).\n'
            '- Kemampuan yang bisa dipakai:\n'
            '  - Tanya jawab umum, diskusi, pemrograman, analisis teks/gambar/audio/dokumen.\n'
            '  - Pencarian informasi terbaru di web (`web_search`) dan membaca isi tautan (`fetch_url`).\n'
            '  - Membuat file (PDF, DOCX, XLSX, PNG/JPG, CSV, TXT, JSON, MD) — khusus non-owner memerlukan persetujuan Owner terlebih dahulu.\n'
            '- Perintah publik yang tersedia: `/bantuan` (alias `/help`, `/menu`), `/ask <pertanyaan>`.\n'
            '- Batasan: Fitur keuangan, email bank, jadwal/tugas pribadi, kontrol musik PC, kontrol admin bot, mode `!deep`, dan akses kode project HANYA untuk Owner. Jangan sebutkan detail internal atau perintah privat Owner kepada non-owner.'
        )

    if is_group:
        return (
            '=== FUNGSI YANG TERSEDIA UNTUK OWNER DI GRUP CHAT ===\n'
            '- Kamu sedang berada di *GRUP CHAT* bersama orang lain. Demi privasi, fungsi privat Owner (keuangan, saldo, Gmail bank, catatan, jadwal/tugas pribadi, arsip chat lain, dan file kode project) DINONAKTIFKAN di grup.\n'
            '- Tool yang boleh kamu jalankan di grup untuk Owner:\n'
            '  - `cuaca`: cek prakiraan cuaca (kosongkan `lokasi` untuk lokasi bawaan) atau ubah lokasi bawaan.\n'
            '  - `musik_pc`: kontrol lagu di PC Owner (`play`, `pause`, `stop`, `next`, `prev`, `status`).\n'
            '  - `arsip_chat` & `analisis_game`: analisis statistik arsip puluhan ribu pesan *khusus grup ini saja* (aktivitas, sampel format bot teman, pola regex/Markov, serta analisis eksak Roulette, Blackjack, dadu, coinflip, slot, gacha + uji keadilan RNG).\n'
            '  - `web_search`, `fetch_url`, `create_outbox_file`.\n'
            '- Jika Owner meminta cek saldo, catat transaksi, Gmail bank, catatan, tugas pribadi, arsip grup lain, atau baca kode project di dalam grup, ingatkan dengan santai agar memintanya di DM pribadi supaya data pribadinya tidak bocor ke grup.'
        )

    return (
        '=== FUNGSI TERSTRUKTUR BOT-WA UNTUK OWNER (DM PRIBADI) ===\n'
        'Kamu adalah pusat kendali tunggal bot-wa untuk Owner. Snapshot lokal (deadline, pengingat, tugas Morgana, tagihan belum dibayar, 3 catatan terakhir, batas anggaran, dan lokasi cuaca) otomatis tersedia di blok `KONTEKS_LOKAL_OWNER` agar kamu bisa menjawab konteks harian tanpa memanggil banyak tool berulang. Panggil tool HANYA saat Owner meminta aksi atau butuh data live terbaru:\n'
        '1. Keuangan (`keuangan_catat`, `keuangan_laporan`, `keuangan_pengaturan`, `gmail_bank`):\n'
        '   - `keuangan_catat`: catat pengeluaran tunai/QRIS BNI/QRIS Mandiri, pemasukan, topup, transfer, tarik tunai, undo.\n'
        '   - `keuangan_laporan`: data live dari Google Sheets (saldo, rekap, hari ini, riwayat, grafik PNG, cari transaksi, rangkuman pagi/malam).\n'
        '   - `keuangan_pengaturan`: tagihan rutin, batas anggaran, pintasan. `gmail_bank`: status/cek Gmail & koreksi kategori `#gN`.\n'
        '   - PENTING: Aksi berisiko (`undo`, `transfer`, `tarik`, `hapus`) otomatis masuk tahap konfirmasi singkat (tidak langsung dieksekusi). Sampaikan ringkasan ke Owner dan tunggu balasan setuju/batal sebelum memanggil `konfirmasi_aksi_tertunda`.\n'
        '2. Jadwal, Tugas & Catatan (`jadwal_tugas`, `catatan`):\n'
        '   - `deadline` (+ Google Calendar & pengingat bertahap) untuk tugas baru dari WA; `ingatkan` untuk pengingat cepat satu waktu; `morgana` hanya lihat/sinkron/selesai tugas dari Morgana PC; `todo` hanya bila eksplisit diminta masuk Google Tasks; `catatan` untuk Google Docs.\n'
        '3. Cuaca & Musik PC (`cuaca`, `musik_pc`):\n'
        '   - `cuaca`: untuk cuaca hari ini/besok/lusa di lokasi bawaan, KOSONGKAN `lokasi` (jangan isi `"besok"`). Hanya isi `lokasi` jika Owner menyebut kota/wilayah tertentu.\n'
        '   - `musik_pc`: putar lagu (`play`), `pause`, `stop`, `next`, `prev`, `status`.\n'
        '4. Arsip Puluhan Ribu Chat, Statistik & Decision Engine Game (`arsip_chat`, `analisis_game`, `auto_game`):\n'
        '   - `arsip_chat`: lihat daftar semua arsip grup (`daftar_chat`), impor massal file Export Chat WhatsApp `.txt` hingga 25 MB (`impor_inbox`), statistik aktivitas (`statistik`), intip sampel format teks bot teman (`cari`), atau hitung pola eksak + transisi Markov + Chi-Square dengan `extract_regex` (`hitung_pola`).\n'
        '   - `analisis_game`: hitung statistik eksak Roulette (warna, ganjil/genap, rendah/tinggi, dozen, hot/cold, streak, Markov, Chi-Square), Blackjack (win/lose/push, natural BJ, bust, skor dealer/player, per-pemain, Binomial Z-test), dan game umum (dadu/coinflip/gacha/slot/kustom).\n'
        '   - `auto_game`: Decision Engine 100% lokal (Adaptive EV + Bayesian + Markov + Quarter-Kelly Roulette; Exact DP Basic Strategy + kalibrasi dealer Blackjack) untuk rekomendasi langkah (`saran_roulette`, `saran_blackjack`) maupun Auto-Play mandiri di grup target (`mulai_auto`, `status`, `stop`) dengan guardrails Stop-Loss, Take-Profit, Max Ronde, dan jeda acak anti-spam.\n'
        '   - Jika parser bawaan menemukan 0 ronde karena format bot teman unik, panggil `arsip_chat(aksi="cari")` untuk melihat teks mentah bot tersebut lalu pakai `custom_regex` atau `arsip_chat(aksi="hitung_pola", extract_regex=...)`.\n'
        '5. Web, File & Kode Project (`web_search`, `fetch_url`, `create_outbox_file`, `list_project_files`, `search_project_files`, `read_project_file`).\n'
        '6. Media Masuk (Foto, Voice Note & File Export di DM Owner):\n'
        '   - Jika Owner mengirim foto struk belanja/bukti transaksi (tanpa caption tanya non-keuangan), baca item, nominal total, dan metode bayarnya lalu catat lewat `keuangan_catat` (jika nominal/metode tidak jelas, tanyakan singkat). Jika bukan struk (screenshot/meme/soal), bahas sesuai isi gambar.\n'
        '   - Jika Owner mengirim voice note (audio), dengarkan langsung isinya dan jalankan tool yang diminta (atau jawab obrolannya secara natural).\n'
        '   - Jika Owner mengirim file `.txt` Export Chat WhatsApp untuk analisis, langsung impor ke SQLite via `arsip_chat(aksi="impor_inbox")` lalu jalankan analisis yang diminta.\n'
        '7. Kontrol Admin & Shortcut Lokal Sistem (ditangani langsung 0 ms di chat, bukan lewat tool): `/bantuan`, `/game [saran|start|status|stop]`, `/stopgame`, `/ask on|off [all]`, `/clear [n]`, `/persona [set|reset]`, `/setuju`, `/tolak`, dan `! <pertanyaan>` untuk mode mendalam (Gemini 4 Hydrogen/Neon).'
    )
