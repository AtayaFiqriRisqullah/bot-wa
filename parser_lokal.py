"""Parser lokal Bahasa Indonesia (100% regex/aturan lokal, tanpa AI/API key).

Digunakan oleh:
- `otak.py` untuk menerjemahkan kalimat santai di DM Owner (mis. "beli kopi 15rb qris",
  "cek saldo", "ingetin 30 menit lagi angkat jemuran") menjadi perintah slash standar.
- `gmail_monitor.py` untuk deteksi kategori transaksi bank secara lokal.
"""
import re

KATEGORI_VALID = ('Jajan', 'Alat', 'Mingguan&Bulanan', 'Hiburan')
KATEGORI_KE_ALIAS = {
    'Jajan': 'jajan',
    'Alat': 'alat',
    'Mingguan&Bulanan': 'bulanan',
    'Hiburan': 'hiburan',
}

_SATUAN_ID = {
    'nol': 0, 'satu': 1, 'se': 1, 'dua': 2, 'tiga': 3, 'empat': 4,
    'lima': 5, 'enam': 6, 'tujuh': 7, 'delapan': 8, 'sembilan': 9,
    'sepuluh': 10, 'sebelas': 11,
}

_KATA_PENGELUARAN = (
    'beli', 'bayar', 'jajan', 'makan', 'minum', 'isi', 'pesan', 'pesen',
    'ongkir', 'parkir', 'habis', 'keluar', 'ngopi', 'nonton', 'cukur',
    'laundry', 'londri', 'bensin', 'belanja', 'order', 'grab', 'gojek',
    'gofood', 'shopeefood', 'grabfood',
)

_PETA_KATEGORI_KATA = {
    'Alat': (
        'alat', 'buku', 'kabel', 'charger', 'obat', 'masker', 'handuk',
        'hanger', 'sarung tangan', 'baju', 'celana', 'sepatu', 'headset',
        'mouse', 'keyboard', 'gunting', 'pulpen', 'pensil', 'botol',
    ),
    'Mingguan&Bulanan': (
        'mingguan', 'bulanan', 'galon', 'laundry', 'londri', 'listrik',
        'token', 'pulsa', 'kuota', 'wifi', 'kos', 'kost', 'sabun', 'shampo',
        'sampo', 'odol', 'cukur', 'bensin', 'pertalite', 'pertamax', 'beras',
        'telur', 'gas', 'deterjen', 'tisu', 'biaya kartu', 'admin',
    ),
    'Hiburan': (
        'hiburan', 'bioskop', 'nonton', 'billiard', 'biliard', 'arcade',
        'game', 'karaoke', 'konser', 'bowling', 'netflix', 'spotify',
        'steam', 'ps', 'rental',
    ),
}

_KATA_BUANG_NAMA = {
    'tadi', 'barusan', 'baru', 'saja', 'aja', 'aku', 'saya', 'gw', 'gue',
    'udah', 'sudah', 'abis', 'habis', 'keluar', 'uang', 'duit', 'beli',
    'bayar', 'belanja', 'pakai', 'pake', 'via', 'lewat', 'dengan', 'sama',
    'buat', 'untuk', 'ke', 'di', 'sebesar', 'senilai', 'total', 'totalnya',
    'harganya', 'harga', 'seharga', 'rp', 'rupiah', 'qris', 'bni', 'mandiri',
    'tunai', 'cash', 'kemarin', 'hariini', 'jajan', 'alat', 'mingguan',
    'bulanan', 'hiburan', 'dong', 'nih', 'ya', 'yah', 'sih', 'terus',
}


def _hitung_frasa_bilangan(kata_list):
    """['dua', 'puluh', 'lima'] -> 25; ['seratus', 'lima', 'puluh'] -> 150."""
    total = 0
    sementara = 0
    ada = False
    i = 0
    while i < len(kata_list):
        w = kata_list[i]
        if w == 'seratus':
            sementara += 100
            ada = True
        elif w == 'setengah':
            sementara += 0.5
            ada = True
        elif w in _SATUAN_ID:
            angka = _SATUAN_ID[w]
            if i + 1 < len(kata_list) and kata_list[i + 1] == 'belas':
                sementara += 10 + angka
                i += 1
            elif i + 1 < len(kata_list) and kata_list[i + 1] == 'puluh':
                sementara += angka * 10
                i += 1
            elif i + 1 < len(kata_list) and kata_list[i + 1] == 'ratus':
                sementara += angka * 100
                i += 1
            else:
                sementara += angka
            ada = True
        elif w in ('koma',):
            if i + 1 < len(kata_list) and kata_list[i + 1] in _SATUAN_ID:
                sementara += _SATUAN_ID[kata_list[i + 1]] / 10.0
                i += 1
                ada = True
            else:
                return None
        else:
            return None
        i += 1
    total += sementara
    return total if ada else None


def _ubah_kata_angka_id(teks):
    """Ubah frasa angka terucap Bahasa Indonesia menjadi angka bulat."""
    hasil = re.sub(r'\bsetengah\s+juta\b', '500000', teks, flags=re.IGNORECASE)
    hasil = re.sub(r'\bsejuta\b', '1000000', hasil, flags=re.IGNORECASE)
    hasil = re.sub(r'\bseratus\s+(ribu|rebu)\b', '100000', hasil, flags=re.IGNORECASE)
    hasil = re.sub(r'\bseribu\b', '1000', hasil, flags=re.IGNORECASE)

    kata_bil = (
        r'(?:seratus|sebelas|sepuluh|satu|dua|tiga|empat|lima|enam|tujuh|delapan|sembilan|'
        r'belas|puluh|ratus|setengah|koma)'
    )
    pola = re.compile(rf'\b((?:{kata_bil}\s+)+)(ribu|rebu|juta)\b', re.IGNORECASE)

    def ganti(m):
        bagian = m.group(1).lower().split()
        satuan = m.group(2).lower()
        pengali = 1_000_000 if satuan == 'juta' else 1_000
        nilai = _hitung_frasa_bilangan(bagian)
        if nilai is None or nilai <= 0:
            return m.group(0)
        return str(int(round(nilai * pengali)))

    hasil = pola.sub(ganti, hasil)
    hasil = re.sub(
        r'\b(\d+(?:[.,]\d+)?)\s*(ribu|rebu)\b',
        lambda m: str(int(round(float(m.group(1).replace(',', '.')) * 1000))),
        hasil, flags=re.IGNORECASE,
    )
    hasil = re.sub(
        r'\b(\d+(?:[.,]\d+)?)\s*juta\b',
        lambda m: str(int(round(float(m.group(1).replace(',', '.')) * 1_000_000))),
        hasil, flags=re.IGNORECASE,
    )
    return hasil


def _ekstrak_nominal_token(teks):
    """Cari token nominal pertama di `teks`, kembalikan (nilai_int, span_mulai, span_akhir) atau None."""
    pola = re.compile(
        r'(?:rp\.?\s*)?(\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d+)?)\s*(jt|rb|k)?\b',
        re.IGNORECASE,
    )
    for m in pola.finditer(teks):
        awal, akhir = m.span()
        if awal > 0 and teks[awal - 1] in '/:':
            continue
        if akhir < len(teks) and teks[akhir] in '/:':
            continue
        angka_str = m.group(1)
        sufiks = (m.group(2) or '').lower()
        try:
            if sufiks in ('rb', 'k'):
                nilai = int(round(float(angka_str.replace('.', '').replace(',', '.')) * 1_000))
            elif sufiks == 'jt':
                nilai = int(round(float(angka_str.replace('.', '').replace(',', '.')) * 1_000_000))
            else:
                if ',' in angka_str:
                    continue
                bersih = angka_str.replace('.', '')
                nilai = int(bersih)
                if nilai < 500:
                    continue
        except ValueError:
            continue
        if nilai > 0:
            return nilai, awal, akhir
    return None


def _ubah_jam_id(jam, menit, waktu_hari):
    waktu_hari = (waktu_hari or '').lower()
    if waktu_hari in ('sore', 'malam', 'mlm', 'petang') and 1 <= jam <= 11:
        jam += 12
    elif waktu_hari == 'siang' and 1 <= jam <= 5:
        jam += 12
    elif waktu_hari == 'pagi' and jam == 12:
        jam = 0
    if 0 <= jam <= 23 and 0 <= menit <= 59:
        return f'{jam:02d}:{menit:02d}'
    return None


def _deteksi_kategori(teks_lower):
    for kat, daftar_kata in _PETA_KATEGORI_KATA.items():
        for kata in daftar_kata:
            if re.search(rf'\b{re.escape(kata)}\b', teks_lower):
                return KATEGORI_KE_ALIAS[kat]
    return None


def _bersihkan_nama_barang(teks):
    kata = re.findall(r"[a-zA-Z0-9&'+/-]+", teks)
    hasil = []
    for w in kata:
        wl = w.lower()
        if wl in _KATA_BUANG_NAMA:
            continue
        if re.fullmatch(r'\d{1,2}/\d{1,2}', wl):
            continue
        hasil.append(w)
    return ' '.join(hasil).strip()


def parse_bahasa_natural_lokal(teks, pintasan=None):
    """Terjemahkan kalimat santai Bahasa Indonesia menjadi perintah slash bot (atau None jika tidak cocok)."""
    asli = teks.strip()
    if not asli or asli.startswith('/'):
        return None
    norm = _ubah_kata_angka_id(asli)
    low = norm.lower().strip()

    # 1. Perintah baca cepat
    if re.search(r'\b(cek|lihat|berapa|info|tampilkan)?\s*(saldo|sisa uang|sisa duit|total saldo)\b', low):
        if not _ekstrak_nominal_token(norm):
            return '/saldo'
    if re.search(r'\b(grafik|chart)\b', low) or (
        re.search(r'\bdiagram\b', low)
        and (len(low.split()) <= 3 or re.search(r'\b(pengeluaran|keuangan|jajan|bulanan|mingguan)\b', low))
    ):
        if re.search(r'\b(minggu|mingguan|7\s*hari|pekan)\b', low):
            return '/grafik mingguan'
        return '/grafik'
    if re.search(r'\b(pengeluaran|habis|keluar|jajan).*(hari ini|hariini)\b|\b(hari ini|hariini).*(habis|keluar|pengeluaran)\b', low):
        if not _ekstrak_nominal_token(norm):
            return '/hariini'
    if re.search(r'\b(rekap|laporan|ringkasan)\b.*\b(bulan|bulanan|pengeluaran)\b', low):
        return '/rekap'
    if re.search(r'\b(daftar|lihat|cek|apa aja)\b.*\b(deadline|tenggat)\b', low):
        return '/deadline'
    if re.search(r'\b(daftar|lihat|cek)\b.*\b(tagihan|rutin)\b', low):
        return '/tagihan'
    if re.search(r'\b(daftar|lihat|cek)\b.*\b(pengingat|reminder)\b', low):
        return '/ingatkan'
    if re.search(r'\b(lihat|cek)\s+riwayat\b', low):
        return '/riwayat'

    # 2. Pengingat cepat & deadline dari kalimat natural
    cocok_ingat = re.match(
        r'^(?:tolong\s+)?(?:ingetin|ingatkan|remind(?:\s+me)?)(?:\s+(?:aku|saya|gue|gw))?\s+(.+)$',
        norm, flags=re.IGNORECASE,
    )
    if cocok_ingat:
        isi = cocok_ingat.group(1).strip()
        m_rel = re.search(
            r'\b(?:(\d+)\s*(?:jam|j)\s*(?:(\d+)\s*(?:menit|mnt|m))?|(\d+)\s*(?:menit|mnt|m))\s*(?:lagi|dari sekarang)?\b',
            isi, flags=re.IGNORECASE,
        )
        if m_rel and not re.search(r'\bjam\s+\d', isi, flags=re.IGNORECASE):
            if m_rel.group(1) and m_rel.group(2):
                kode = f'{int(m_rel.group(1))}j{int(m_rel.group(2))}m'
            elif m_rel.group(1):
                kode = f'{int(m_rel.group(1))}j'
            else:
                kode = f'{int(m_rel.group(3))}m'
            pesan = (isi[:m_rel.start()] + ' ' + isi[m_rel.end():]).strip(' ,.-')
            pesan = re.sub(r'^(untuk|buat|kalau|kalo)\s+', '', pesan, flags=re.IGNORECASE).strip()
            pesan = re.sub(r'\s+(untuk|buat|dalam)$', '', pesan, flags=re.IGNORECASE).strip()
            if pesan:
                return f'/ingatkan {kode} {pesan}'

        m_hari = re.search(
            r'\b(hari\s*ini|hariini|besok|lusa|senin|selasa|rabu|kamis|jumat|jum\'at|sabtu|minggu|ahad|\d{1,2}/\d{1,2})\b',
            isi, flags=re.IGNORECASE,
        )
        m_jam = re.search(
            r'\b(?:jam|pukul)\s*(\d{1,2})(?:[:.](\d{2}))?\s*(pagi|siang|sore|malam|mlm|petang)?\b',
            isi, flags=re.IGNORECASE,
        )
        if not m_jam:
            m_jam = re.search(
                r'\b(\d{1,2})[:.](\d{2})\s*(pagi|siang|sore|malam|mlm|petang)?\b',
                isi, flags=re.IGNORECASE,
            )
        if m_jam:
            jam_int = int(m_jam.group(1))
            menit_int = int(m_jam.group(2) or 0)
            jam_str = _ubah_jam_id(jam_int, menit_int, m_jam.group(3))
            if jam_str:
                potongan = sorted(
                    [m.span() for m in (m_hari, m_jam) if m is not None],
                    reverse=True,
                )
                sisa_teks = isi
                for a, b in potongan:
                    sisa_teks = sisa_teks[:a] + ' ' + sisa_teks[b:]
                sisa_teks = re.sub(r'\s+', ' ', sisa_teks).strip(' ,.-')
                sisa_teks = re.sub(r'^(untuk|buat|hari|pada|di|jam)\s+', '', sisa_teks, flags=re.IGNORECASE).strip()
                sisa_teks = re.sub(r'\s+(hari|pada|di|jam|pukul)$', '', sisa_teks, flags=re.IGNORECASE).strip()
                if sisa_teks:
                    hari_token = m_hari.group(1).lower().replace(' ', '') if m_hari else None
                    if hari_token and re.search(r'\b(deadline|tugas|kumpul|submit|presentasi|ujian|kuis|laporan)\b', low):
                        return f'/deadline {sisa_teks} {hari_token} {jam_str}'
                    if hari_token:
                        return f'/ingatkan {hari_token} {jam_str} {sisa_teks}'
                    return f'/ingatkan {jam_str} {sisa_teks}'

    # 3. Transfer / Tarik / Setor / Pemasukan / Pengeluaran
    nom = _ekstrak_nominal_token(norm)
    if nom:
        nilai, n_awal, n_akhir = nom

        if re.search(r'\b(transfer|tf|pindahin|pindah|kirim)\b', low):
            m_arah = re.search(
                r'\b(?:dari\s+)?(bni|mandiri|tunai|cash|dompet)\s+(?:ke|->|→)\s+(bni|mandiri|tunai|cash|dompet)\b',
                low,
            )
            if m_arah:
                return f'/transfer {m_arah.group(1)} {m_arah.group(2)} {nilai}'

        if re.search(r'\bsetor\b', low):
            m_bank = re.search(r'\b(bni|mandiri)\b', low)
            if m_bank:
                return f'/transfer tunai {m_bank.group(1)} {nilai}'

        if re.search(r'\b(tarik|narik|ambil\s+(?:uang|duit|tunai|cash)|atm)\b', low):
            m_bank = re.search(r'\b(bni|mandiri)\b', low)
            bank = m_bank.group(1) if m_bank else 'bni'
            return f'/tarik {bank} {nilai}'

        if re.search(r'\b(dapat|dapet|terima|diterima|masuk|gaji|uang\s+saku|cashback|refund|beasiswa|bonus|pemasukan)\b', low):
            m_bank = re.search(r'\b(bni|mandiri)\b', low)
            tgl_str = 'kemarin ' if re.search(r'\bkemarin\b', low) else ''
            tanpa_nom = norm[:n_awal] + ' ' + norm[n_akhir:]
            ket = _bersihkan_nama_barang(re.sub(
                r'\b(dapat|dapet|terima|diterima|masuk|pemasukan|dari|ke|rekening|bank)\b',
                ' ', tanpa_nom, flags=re.IGNORECASE,
            ))
            if m_bank:
                bank = m_bank.group(1)
                return f'/in {tgl_str}{bank} {nilai}' + (f' {ket}' if ket else '')
            return f'/in {tgl_str}{nilai} ' + (ket or 'Pemasukan')

        ada_petunjuk = (
            any(re.search(rf'\b{re.escape(k)}\b', low) for k in _KATA_PENGELUARAN)
            or bool(re.search(r'\bqris\b', low))
            or bool(pintasan and any(re.search(rf'\b{re.escape(p)}\b', low) for p in pintasan))
        )
        if ada_petunjuk:
            lewat_qris = bool(re.search(r'\bqris\b', low))
            bank_qris = 'mandiri' if (lewat_qris and re.search(r'\bmandiri\b', low)) else ''
            m_tgl = re.search(r'\b(\d{1,2}/\d{1,2})\b', low)
            if re.search(r'\bkemarin\b', low):
                tgl_token = 'kemarin'
            elif m_tgl:
                tgl_token = m_tgl.group(1)
            else:
                tgl_token = ''

            tanpa_nom = norm[:n_awal] + ' ' + norm[n_akhir:]
            nama_barang = _bersihkan_nama_barang(tanpa_nom)
            if not nama_barang:
                for kata_spesifik in ('parkir', 'ngopi', 'bensin', 'laundry', 'londri', 'cukur', 'nonton', 'ongkir', 'makan', 'minum'):
                    if re.search(rf'\b{kata_spesifik}\b', low):
                        nama_barang = kata_spesifik
                        break
            if nama_barang:
                kat_alias = _deteksi_kategori(low)
                bagian_cmd = ['/qris' if lewat_qris else '/out']
                if bank_qris:
                    bagian_cmd.append(bank_qris)
                if tgl_token:
                    bagian_cmd.append(tgl_token)
                bagian_cmd.append(str(nilai))
                if kat_alias:
                    bagian_cmd.append(kat_alias)
                bagian_cmd.append(nama_barang)
                return ' '.join(bagian_cmd)

    return None
