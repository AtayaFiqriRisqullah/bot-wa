"""Mesin Analisis Statistik & Decision Engine Lokal untuk Togel / Tebak Angka (Pure Python stdlib, 0 ms).

Mendukung otomatis berbagai varian bot WhatsApp:
- Tebak Angka 1D (0–9) atau rentang kustom (mis. 1–10, 1–20, 1–50, 1–100)
- Togel 2D (00–99), 3D (000–999), dan 4D (0000–9999)

Komponen algoritma:
1. Parser hasil Togel/Tebak Angka toleran format WA (mempertahankan leading zero seperti `07`, `042`, `4829`)
   dan menolak pesan lobby/konfirmasi taruhan/leaderboard/Roulette/Blackjack.
2. Analisis per posisi digit (As/Kop/Kepala/Ekor) dengan Dirichlet-Multinomial smoothing + uji Chi-Square (df=9).
3. Transisi Markov orde-1 per posisi digit & bilangan penuh + EWMA recency untuk deteksi bias PRNG lemah.
4. Analisis struktural: Ganjil/Genap, Besar/Kecil, Jumlah Digit (Sum), Kembar (Twin), dan gap (Overdue).
5. Scoring kandidat & Quarter-Kelly sizing dengan koreksi Bonferroni agar tidak tertipu false-positive pada RNG adil.
"""
from collections import Counter, defaultdict
import math
import re

from game_engine.statistik_chat import (
    _bersihkan_format_wa,
    _deteksi_menang_kalah_umum,
    _format_baris_markov,
    _verdict_uji,
    binomial_z_p_value,
    chi2_p_value,
    deteksi_lobby_togel,
    hitung_streak,
    hitung_transisi_markov,
)

_POLA_COMMAND_USER = re.compile(r'^[/.!#][a-zA-Z0-9_]+(?:\s|$)')
_POLA_CMD_TOGEL_USER = re.compile(
    r'^\s*([/.!#])(togel|tg|tebak(?:angka)?|guess(?:num(?:ber)?)?|lotre|lottery|angka)\b(.*)$',
    re.IGNORECASE,
)
_POLA_CMD_UNDI_USER = re.compile(r'^\s*([/.!#])(undi|draw|ocok|kocok)\b', re.IGNORECASE)

_POLA_KONTEKS_TOGEL = re.compile(
    r'(?:\b(?:togel|tebak\s*angka|tebakan|keluaran|lotre|lottery|number\s*guess|guess\s*number|'
    r'2d|3d|4d|colok(?:\s*bebas)?|angka\s*(?:keluar|jitu|togel|menang|benar|rahasia|undian))\b|'
    r'\bkeluar\s*:\s*\d(?:\s+\d){1,3}\b|🎯|🎱|🔢)',
    re.IGNORECASE,
)
_POLA_BUKAN_TOGEL = re.compile(
    r'(?:\b(?:roulette|rolet|blackjack|dealer|bandar|kartu|merah|hitam|hijau|red|black|green|slot|mines|plinko)\b|🔴|⚫|🟢|♠|♥|♦|♣|🎡|💣|🍒)',
    re.IGNORECASE,
)
_POLA_LOBBY_TOGEL = re.compile(
    r'(?:taruhan\s*(?:berhasil|diterima|terpasang|dipasang)|tebakan\s*(?:kamu|anda)?\s*(?:berhasil|diterima|tercatat)|'
    r'bet\s*(?:accepted|placed)|menunggu\s*(?:pemain|undian|result|\d+\s*detik)|'
    r'togel\s+dibuka|diundi\s+dalam\s+\d+|/undi\s+buat\s+langsung|yang\s+mau\s+ikut\s*:\s*[/.!#]?togel|'
    r'leaderboard|paling\s+tajir|top\s+(?:saldo|koin|pemain|player)|daftar\s+perintah|cara\s+(?:main|bermain))',
    re.IGNORECASE,
)
# Format angka keluar dipisah spasi, mis. "🎱 *Keluar: 4 2 2 5*" (bot Sunday / MYSTERIES)
_POLA_HASIL_TOGEL_SPASI = re.compile(
    r'(?:keluar(?:an)?|hasil|result|angka\s*(?:keluar|togel|undian)|nomor\s*(?:keluar|undian))\s*[:=\-#>]?\s*'
    r'(?:[🎯🎱🔢*_\[\(]{0,4})\b(\d(?:\s+\d){1,3})\b',
    re.IGNORECASE,
)
_POLA_PENANDA_HASIL_TOGEL = re.compile(
    r'(?:(?:hasil|result|keluaran|keluar|angka\s*(?:keluar|togel|jitu|benar|rahasia|menang|undian)|'
    r'winning\s*num(?:ber)?|nomor\s*(?:keluar|undian|menang)|jawaban(?:\s*benar)?|number)\s*[:=\-#>]?\s*'
    r'(?:[🎯🎱🔢*_\[\(]{0,4})\b(\d{1,4})\b(?!\s*(?:detik|dtk|menit|mnt|jam|hari|s\b|sec|orang|pemain|player|koin|coin|chips?|rb|ribu|k\b|jt|juta|%|x\b|d\b)))',
    re.IGNORECASE,
)
_POLA_HASIL_RINGKAS_TOGEL = re.compile(
    r'(?:(?:togel|tebak\s*angka|lotre|undian)\s*(?:2d|3d|4d)?\s*[:=\-#>]\s*(?:[🎯🎱🔢*_\[\(]{0,4})\b(\d{1,4})\b'
    r'(?!\s*(?:detik|dtk|menit|mnt|jam|hari|s\b|sec|orang|pemain|player|koin|coin|chips?|rb|ribu|k\b|jt|juta|%|x\b|d\b)))',
    re.IGNORECASE,
)
_POLA_ANGKA_TEBAKAN_BARIS = re.compile(
    r'(?:^|\n)\s*(?:🎯|🎱|🔢)\s*(?:angka\s*)?[:=\-]?\s*\b(\d{1,4})\b(?!\s*(?:koin|coin|rb|k\b|jt|%|x\b|detik|orang))',
    re.IGNORECASE,
)

# Label posisi digit ala Togel Indonesia
_NAMA_POSISI = {
    1: ('Satuan',),
    2: ('Kepala', 'Ekor'),
    3: ('Kop', 'Kepala', 'Ekor'),
    4: ('As', 'Kop', 'Kepala', 'Ekor'),
}


def _ekstrak_ronde_togel(teks, custom_re=None):
    """Parse satu pesan hasil Togel / Tebak Angka menjadi dict atau None."""
    s_raw = str(teks or '').strip()
    if not s_raw:
        return None
    s = _bersihkan_format_wa(s_raw).strip()

    if custom_re is not None:
        mc = custom_re.search(s_raw) or custom_re.search(s)
        if not mc:
            return None
        val = re.sub(r'\s+', '', _bersihkan_format_wa(mc.group(1) if mc.lastindex and mc.lastindex >= 1 else mc.group(0)).strip())
        if not re.fullmatch(r'\d{1,4}', val):
            return None
        return {
            'angka_str': val,
            'angka_int': int(val),
            'panjang_digit': len(val),
            'menang': _deteksi_menang_kalah_umum(s),
        }

    if _POLA_COMMAND_USER.match(s) and '\n' not in s and len(s) < 90:
        return None
    if deteksi_lobby_togel(s):
        return None
    if not _POLA_KONTEKS_TOGEL.search(s):
        return None
    if _POLA_BUKAN_TOGEL.search(s) and not re.search(r'\b(?:togel|tebak\s*angka|lotre|lottery|colok)\b', s, re.IGNORECASE):
        return None

    m_sp = _POLA_HASIL_TOGEL_SPASI.search(s)
    m1 = None if m_sp else _POLA_PENANDA_HASIL_TOGEL.search(s)
    m2 = None if (m_sp or m1) else _POLA_HASIL_RINGKAS_TOGEL.search(s)
    m3 = None if (m_sp or m1 or m2) else _POLA_ANGKA_TEBAKAN_BARIS.search(s)

    # Jika pesan adalah lobby/konfirmasi taruhan tanpa penanda hasil eksplisit -> abaikan
    if _POLA_LOBBY_TOGEL.search(s) and not (m_sp or m1):
        return None

    m = m_sp or m1 or m2 or m3
    if not m:
        return None
    val = re.sub(r'\s+', '', m.group(1).strip())
    if not re.fullmatch(r'\d{1,4}', val):
        return None

    return {
        'angka_str': val,
        'angka_int': int(val),
        'panjang_digit': len(val),
        'menang': _deteksi_menang_kalah_umum(s),
    }


def _parse_spesifikasi_mode_togel(mode_str):
    """Parse spesifikasi mode Togel eksplisit ('colok', '1d', '2d', '3d', '4d', '1-10', '0-99', '1-100')."""
    raw = str(mode_str or '').strip().lower()
    if not raw:
        return None
    if raw in ('colok', 'colok_bebas', 'colokbebas', 'cb'):
        return {'mode': 'colok', 'min_val': 0, 'max_val': 9, 'lebar_digit': 1, 'pad_zero': False, 'payout': 1.8, 'is_colok': True}
    if raw in ('1d', 'satuan', '0-9'):
        return {'mode': '1d', 'min_val': 0, 'max_val': 9, 'lebar_digit': 1, 'pad_zero': False, 'payout': 8.0, 'is_colok': False}
    if raw in ('2d', '00-99'):
        return {'mode': '2d', 'min_val': 0, 'max_val': 99, 'lebar_digit': 2, 'pad_zero': True, 'payout': 70.0, 'is_colok': False}
    if raw in ('3d', '000-999'):
        return {'mode': '3d', 'min_val': 0, 'max_val': 999, 'lebar_digit': 3, 'pad_zero': True, 'payout': 400.0, 'is_colok': False}
    if raw in ('4d', '0000-9999'):
        return {'mode': '4d', 'min_val': 0, 'max_val': 9999, 'lebar_digit': 4, 'pad_zero': True, 'payout': 3000.0, 'is_colok': False}
    m_rng = re.fullmatch(r'(\d{1,4})\s*-\s*(\d{1,4})', raw)
    if m_rng:
        lo = int(m_rng.group(1))
        hi = int(m_rng.group(2))
        if 0 <= lo < hi <= 9999:
            span = hi - lo + 1
            pad = len(m_rng.group(1)) >= 2 and m_rng.group(1).startswith('0')
            lebar = len(str(hi))
            payout = max(2.0, round(span * 0.85, 1))
            return {'mode': f'{lo}-{hi}', 'min_val': lo, 'max_val': hi, 'lebar_digit': lebar, 'pad_zero': pad, 'payout': payout, 'is_colok': False}
    return None


def deteksi_format_togel(pesan, custom_re=None, mode_override=''):
    """Deteksi otomatis format Togel / Tebak Angka dari arsip pesan grup (range, digit, colok, command, undi, arg_order)."""
    cmd_cnt = Counter()
    undi_cnt = Counter()
    pref_cnt = Counter()
    arg_order_cnt = Counter()  # 'bet_first' vs 'num_first'
    digit_len_cnt = Counter()
    colok_sinyal = 0
    ada_leading_zero = False
    ada_nol = False
    maks_angka = 0
    min_angka = None
    ronde = []

    for m in pesan or ():
        tx = str(m.get('text') or '').strip()
        if not tx:
            continue
        mu = _POLA_CMD_UNDI_USER.match(tx)
        if mu and '\n' not in tx and len(tx) < 40:
            pref_cnt[mu.group(1)] += 1
            undi_cnt[mu.group(2).lower()] += 1
            continue

        mc = _POLA_CMD_TOGEL_USER.match(tx)
        if mc and '\n' not in tx and len(tx) < 120:
            pref_cnt[mc.group(1)] += 1
            cmd_cnt[mc.group(2).lower()] += 1
            rest_toks = [t for t in (mc.group(3) or '').strip().split() if t]
            # Deteksi urutan argumen: /togel 500 47 vs /togel 47 500 vs /togel 1 2 3 ... 50 (colok multi-digit)
            angka_toks = [t for t in rest_toks if re.fullmatch(r'\d+(?:rb|k)?', t, re.IGNORECASE)]
            if len(angka_toks) >= 3 and all(len(t) == 1 and t.isdigit() for t in angka_toks[:-1]):
                arg_order_cnt['num_first'] += 2
                colok_sinyal += 2
            elif len(angka_toks) >= 2:
                t0, t1 = angka_toks[0].lower(), angka_toks[1].lower()
                if t0.isdigit() and len(t0) == 1 and (t1.endswith(('rb', 'k')) or (t1.isdigit() and int(t1) >= 10)):
                    arg_order_cnt['num_first'] += 1
                    colok_sinyal += 1
                elif t0.endswith(('rb', 'k')) or (t0.isdigit() and t1.isdigit() and int(t0) >= 50 and len(t1) <= 4 and (int(t0) % 50 == 0 or (t1.startswith('0') and len(t1) >= 2))):
                    arg_order_cnt['bet_first'] += 1
                elif t1.endswith(('rb', 'k')) or (t0.isdigit() and t1.isdigit() and int(t1) >= 50 and int(t1) % 50 == 0 and int(t0) <= 99):
                    arg_order_cnt['num_first'] += 1
            continue

        # Deteksi hint dari pesan lobby/hasil bot Sunday (mis. "/togel <angka> <taruhan>", "(colok)", "x2,8", "/undi")
        tx_bersih = _bersihkan_format_wa(tx)
        if re.search(r'[/.!#]togel\s*<\s*(?:angka|nomor|number)\s*>\s*<\s*(?:taruhan|bet|jumlah)\s*>', tx_bersih, re.IGNORECASE):
            arg_order_cnt['num_first'] += 3
        elif re.search(r'[/.!#]togel\s*<\s*(?:taruhan|bet|jumlah)\s*>\s*<\s*(?:angka|nomor|number)\s*>', tx_bersih, re.IGNORECASE):
            arg_order_cnt['bet_first'] += 3
        m_u_hint = re.search(r'([/.!#])(undi|draw)\b', tx_bersih, re.IGNORECASE)
        if m_u_hint and re.search(r'(?:togel|diundi|langsung)', tx_bersih, re.IGNORECASE):
            pref_cnt[m_u_hint.group(1)] += 1
            undi_cnt[m_u_hint.group(2).lower()] += 2
        if re.search(r'(?:\(\s*colok\s*\)|colok\s*bebas|✅\s*x2[.,]8)', tx_bersih, re.IGNORECASE):
            colok_sinyal += 2

        rec = _ekstrak_ronde_togel(tx, custom_re=custom_re)
        if rec:
            rec['ts'] = m.get('ts') or ''
            rec['msg_id'] = m.get('msg_id') or f'id_{m.get("id")}'
            ronde.append(rec)
            s_a = rec['angka_str']
            v_a = rec['angka_int']
            digit_len_cnt[len(s_a)] += 1
            if len(s_a) >= 2 and s_a.startswith('0'):
                ada_leading_zero = True
            if v_a == 0:
                ada_nol = True
            if v_a > maks_angka:
                maks_angka = v_a
            if min_angka is None or v_a < min_angka:
                min_angka = v_a

    spec = _parse_spesifikasi_mode_togel(mode_override)
    if spec is None:
        if ronde:
            dom_len = digit_len_cnt.most_common(1)[0][0]
            if (dom_len == 4 or maks_angka >= 1000) and colok_sinyal > 0:
                spec = {'mode': 'colok', 'min_val': 0, 'max_val': 9, 'lebar_digit': 1, 'pad_zero': False, 'payout': 1.8, 'is_colok': True}
            elif dom_len == 4 or maks_angka >= 1000:
                spec = {'mode': '4d', 'min_val': 0, 'max_val': 9999, 'lebar_digit': 4, 'pad_zero': True, 'payout': 3000.0, 'is_colok': False}
            elif dom_len == 3 or maks_angka >= 101:
                spec = {'mode': '3d', 'min_val': 0, 'max_val': 999, 'lebar_digit': 3, 'pad_zero': True, 'payout': 400.0, 'is_colok': False}
            elif dom_len == 2 and (ada_leading_zero or ada_nol or maks_angka > 20):
                if maks_angka <= 99 and (ada_leading_zero or ada_nol):
                    spec = {'mode': '2d', 'min_val': 0, 'max_val': 99, 'lebar_digit': 2, 'pad_zero': True, 'payout': 70.0, 'is_colok': False}
                elif maks_angka <= 100 and min_angka is not None and min_angka >= 1:
                    hi_est = 100 if maks_angka > 50 else (50 if maks_angka > 20 else 20)
                    spec = {'mode': f'1-{hi_est}', 'min_val': 1, 'max_val': hi_est, 'lebar_digit': len(str(hi_est)), 'pad_zero': False, 'payout': round(hi_est * 0.85, 1), 'is_colok': False}
                else:
                    spec = {'mode': '2d', 'min_val': 0, 'max_val': 99, 'lebar_digit': 2, 'pad_zero': True, 'payout': 70.0, 'is_colok': False}
            elif maks_angka <= 9 and (ada_nol or (min_angka is not None and min_angka == 0)):
                spec = {'mode': '1d', 'min_val': 0, 'max_val': 9, 'lebar_digit': 1, 'pad_zero': False, 'payout': 8.0, 'is_colok': False}
            elif maks_angka <= 10:
                spec = {'mode': '1-10', 'min_val': 1, 'max_val': 10, 'lebar_digit': 2, 'pad_zero': False, 'payout': 8.5, 'is_colok': False}
            elif maks_angka <= 20:
                spec = {'mode': '1-20', 'min_val': 1, 'max_val': 20, 'lebar_digit': 2, 'pad_zero': False, 'payout': 17.0, 'is_colok': False}
            else:
                spec = {'mode': '2d', 'min_val': 0, 'max_val': 99, 'lebar_digit': 2, 'pad_zero': True, 'payout': 70.0, 'is_colok': False}
        elif colok_sinyal > 0:
            spec = {'mode': 'colok', 'min_val': 0, 'max_val': 9, 'lebar_digit': 1, 'pad_zero': False, 'payout': 1.8, 'is_colok': True}
        else:
            # Default paling umum di bot WA Indonesia: Togel 2D (00-99)
            spec = {'mode': '2d', 'min_val': 0, 'max_val': 99, 'lebar_digit': 2, 'pad_zero': True, 'payout': 70.0, 'is_colok': False}

    spec['prefix'] = pref_cnt.most_common(1)[0][0] if pref_cnt else '/'
    spec['cmd_togel'] = cmd_cnt.most_common(1)[0][0] if cmd_cnt else 'togel'
    spec['cmd_undi'] = undi_cnt.most_common(1)[0][0] if undi_cnt else 'undi'
    spec['arg_order'] = arg_order_cnt.most_common(1)[0][0] if arg_order_cnt else 'bet_first'
    spec['ronde'] = ronde
    return spec


def _format_angka_mode(nilai_int, spec):
    if spec.get('pad_zero'):
        return str(int(nilai_int)).zfill(int(spec['lebar_digit']))
    return str(int(nilai_int))


def _ekstrak_digit_pos(angka_int, lebar):
    s = str(int(angka_int)).zfill(lebar)[-lebar:]
    return [int(ch) for ch in s]


def analisis_togel(pesan, label_chat, custom_re=None, mode_override=''):
    """Laporan statistik komprehensif Togel / Tebak Angka (digit posisi, Markov, Ganjil/Genap, Besar/Kecil, Chi-Square)."""
    spec = deteksi_format_togel(pesan, custom_re=custom_re, mode_override=mode_override)
    ronde = spec['ronde']
    if not ronde:
        top_peng = Counter((m.get('sender_name') or 'Anggota').strip() for m in (pesan or ())).most_common(6)
        daftar_p = ', '.join(f'{k} ({v:,})' for k, v in top_peng) if top_peng else '(tidak ada)'
        return (
            f'Tidak ditemukan ronde *togel / tebak angka* yang cocok dari {len(pesan or ()):,} pesan pada {label_chat}.\n'
            f'- Top pengirim di chat ini: {daftar_p}\n'
            f'- Tips: jalankan `/gm scan` untuk kalibrasi format bot togel otomatis, atau `/gm saran togel 2d` / `/gm saran togel 1-10`.'
        )

    n = len(ronde)
    if spec.get('is_colok'):
        draws_4d = [str(r['angka_str']).zfill(4)[-4:] for r in ronde]
        p_teori_c = 1.0 - (0.9 ** 4)
        hit_cnt = {d: sum(1 for s4 in draws_4d if str(d) in s4) for d in range(10)}
        terakhir_d = {}
        for idx_d, s4 in enumerate(draws_4d):
            for ch in set(s4):
                if ch.isdigit():
                    terakhir_d[int(ch)] = idx_d
        hot_d = sorted(hit_cnt.items(), key=lambda kv: (-kv[1], kv[0]))
        overdue_d = sorted(
            ((d, (n - 1 - terakhir_d[d]) if d in terakhir_d else n) for d in range(10)),
            key=lambda kv: (-kv[1], kv[0]),
        )
        t_awal = str(ronde[0].get('ts') or '')[:16]
        t_akhir = str(ronde[-1].get('ts') or '')[:16]
        baris = [
            f'🎯 *Analisis Statistik Togel Colok Bebas (4D) — {label_chat}*',
            f'• Pesan dipindai: {len(pesan):,} | Ronde 4D valid: {n:,} | Payout: *x2.8* (teori kena 34.4%)',
            f'• Rentang: {t_awal} s.d. {t_akhir} | Perintah: `{spec["prefix"]}{spec["cmd_togel"]}` · `{spec["prefix"]}{spec["cmd_undi"]}`',
            '',
            '*Frekuensi Muncul Digit (0–9) di 4D:*',
            '• Hot: ' + ', '.join(f'`{d}` ({c}x / {c / n * 100:.1f}%)' for d, c in hot_d[:5]),
            '• Cold: ' + ', '.join(f'`{d}` ({c}x / {c / n * 100:.1f}%)' for d, c in reversed(hot_d[-5:])),
            '• Lama tidak keluar (Overdue): ' + ', '.join(f'`{d}` (gap {g})' for d, g in overdue_d[:5]),
            '',
            '*4D Terakhir:* ' + ', '.join(f'`{" ".join(s4)}`' for s4 in draws_4d[-5:]),
            '',
            f'_Rekomendasi digit siap pasang: ketik `/gm saran togel colok` (atau `/gm togel frenzy`)_',
        ]
        return '\n'.join(baris)

    min_v = spec['min_val']
    max_v = spec['max_val']
    span = max_v - min_v + 1
    lebar = spec['lebar_digit']
    mid = (min_v + max_v) / 2.0

    urutan_str = [_format_angka_mode(r['angka_int'], spec) for r in ronde if min_v <= r['angka_int'] <= max_v]
    urutan_int = [r['angka_int'] for r in ronde if min_v <= r['angka_int'] <= max_v]
    if not urutan_int:
        urutan_str = [r['angka_str'] for r in ronde]
        urutan_int = [r['angka_int'] for r in ronde]
    n_valid = len(urutan_int)

    dist = Counter(urutan_str)
    ganjil = sum(1 for x in urutan_int if x % 2 == 1)
    genap = n_valid - ganjil
    _, p_gg = binomial_z_p_value(ganjil, n_valid, 0.5)

    besar = sum(1 for x in urutan_int if x > mid)
    kecil = n_valid - besar
    p_besar_t = sum(1 for x in range(min_v, max_v + 1) if x > mid) / float(span)
    _, p_bk = binomial_z_p_value(besar, n_valid, p_besar_t)

    t_awal = str(ronde[0].get('ts') or '')[:16]
    t_akhir = str(ronde[-1].get('ts') or '')[:16]

    baris = [
        f'🎯 *Analisis Statistik Togel / Tebak Angka — {label_chat}*',
        f'• Pesan dipindai: {len(pesan):,} | Ronde valid: {n_valid:,} | Mode terdeteksi: *{spec["mode"].upper()}* ({min_v}–{max_v})',
        f'• Rentang: {t_awal} s.d. {t_akhir} | Perintah: `{spec["prefix"]}{spec["cmd_togel"]}`',
        '',
        '*Distribusi Struktural:*',
        f'• Ganjil: {ganjil:,} ({ganjil / n_valid * 100:.1f}%) vs Genap: {genap:,} ({genap / n_valid * 100:.1f}%) [p={p_gg:.4f}]',
        f'• Besar (>{int(mid)}): {besar:,} ({besar / n_valid * 100:.1f}%) vs Kecil (<={int(mid)}): {kecil:,} ({kecil / n_valid * 100:.1f}%) [p={p_bk:.4f}]',
    ]

    # Statistik Kembar (Twin) untuk 2D..4D
    if lebar >= 2 and spec.get('pad_zero'):
        kembar = sum(1 for s_a in urutan_str if len(set(s_a)) == 1)
        ekor_kembar = sum(1 for s_a in urutan_str if len(s_a) >= 2 and s_a[-1] == s_a[-2])
        baris.append(f'• Kembar 2D belakang (mis. 11/22): {ekor_kembar:,} ({ekor_kembar / n_valid * 100:.1f}% | teori 10.0%)'
                     + (f' · Semua digit kembar: {kembar:,}' if lebar > 2 else ''))

    # Hot & Overdue (Gap sejak terakhir muncul)
    hot = dist.most_common(6)
    baris.append('')
    baris.append('*Angka Hot (Tersering):* ' + ', '.join(f'`{k}` ({v}x)' for k, v in hot))
    if span <= 100:
        terakhir_idx = {}
        for idx, s_a in enumerate(urutan_str):
            terakhir_idx[s_a] = idx
        semua_k = [_format_angka_mode(v, spec) for v in range(min_v, max_v + 1)]
        overdue = sorted(
            ((k, (n_valid - 1 - terakhir_idx[k]) if k in terakhir_idx else n_valid) for k in semua_k),
            key=lambda kv: (-kv[1], kv[0]),
        )[:5]
        baris.append('*Angka Lama Tidak Keluar (Overdue):* ' + ', '.join(f'`{k}` (gap {g})' for k, g in overdue))
        if n_valid >= max(20, span // 2):
            exp_s = n_valid / float(span)
            chi2_all = sum(((dist.get(k, 0) - exp_s) ** 2) / exp_s for k in semua_k)
            p_all = chi2_p_value(chi2_all, span - 1)
            baris.append(f'• Uji Keseragaman ({span} slot): chi2={chi2_all:.2f}, p={p_all:.4f} -> {_verdict_uji(p_all, n_valid, min_n=max(30, span))}')

    # Analisis Per Posisi Digit (As / Kop / Kepala / Ekor) untuk domain 0..9, 00..99, 000..999, 0000..9999
    if spec.get('pad_zero') or (min_v == 0 and max_v == 9):
        nama_pos = _NAMA_POSISI.get(lebar, tuple(f'Digit-{i+1}' for i in range(lebar)))
        baris.append('')
        baris.append('*Analisis Per Posisi Digit (0–9):*')
        for pos_i in range(lebar):
            ur_d = [_ekstrak_digit_pos(v, lebar)[pos_i] for v in urutan_int]
            cnt_d = Counter(ur_d)
            exp_d = n_valid / 10.0
            chi2_d = sum(((cnt_d.get(d, 0) - exp_d) ** 2) / exp_d for d in range(10))
            p_d = chi2_p_value(chi2_d, 9)
            top3 = ', '.join(f'{d}({cnt_d[d]}x)' for d, _ in cnt_d.most_common(3))
            bot2 = ', '.join(f'{d}({cnt_d.get(d, 0)}x)' for d, _ in sorted(((x, cnt_d.get(x, 0)) for x in range(10)), key=lambda kv: (kv[1], kv[0]))[:2])
            status_b = '⚠️ BIAS!' if (n_valid >= 40 and p_d < 0.05) else 'wajar'
            baris.append(f'• {nama_pos[pos_i]}: Hot [{top3}] · Cold [{bot2}] (p={p_d:.3f} {status_b})')

    # Pola Markov (Ekor / Satuan & Besar-Kecil)
    ur_bk = ['Besar' if x > mid else 'Kecil' for x in urutan_int]
    mk_bk = hitung_transisi_markov(ur_bk, maks_state=2)
    st_bk = hitung_streak(ur_bk)
    baris.append('')
    baris.append(f'*Pola Beruntun & Markov:* Streak terakhir {st_bk["terkini"][0]} ({st_bk["terkini"][1]}x)')
    baris.extend(_format_baris_markov(mk_bk, maks_tampil=2))

    # Cek ulang langsung (lag-1 repeat) untuk deteksi PRNG macet
    if n_valid >= 10:
        ulang_persis = sum(1 for a, b in zip(urutan_int, urutan_int[1:]) if a == b)
        p_ulang_t = 1.0 / float(span)
        _, p_rep = binomial_z_p_value(ulang_persis, n_valid - 1, p_ulang_t)
        baris.append(
            f'• Ulang angka persis berturut-turut: {ulang_persis}x/{n_valid - 1} '
            f'({ulang_persis / (n_valid - 1) * 100:.1f}% vs teori {p_ulang_t * 100:.2f}%, p={p_rep:.4f})'
        )

    baris.append('')
    baris.append(f'_Rekomendasi angka siap pasang: ketik `/gm saran togel {spec["mode"]}`_')
    return '\n'.join(baris)


def keputusan_togel(
    db,
    chat_id,
    *,
    saldo=10000,
    min_bet=100,
    max_bet=500,
    pengirim='',
    hanya_saat_bias=False,
    ronde_tambahan=None,
    sumber_chat_id='',
    mode_override='',
    prefix_cmd='',
    cmd_togel='',
    arg_order='',
    payout_override=None,
    custom_re=None,
    batas_scan=50000,
):
    """Hitung rekomendasi angka Togel / Tebak Angka terbaik (Dirichlet + Digit Markov + EWMA + Bonferroni + Kelly)."""
    pesan_arsip = []
    cid_data = sumber_chat_id or chat_id
    if db and cid_data:
        pesan_arsip = db.ambil_pesan_arsip(cid_data, pengirim=pengirim, batas=batas_scan, urut='asc')
        if not pesan_arsip and pengirim:
            # Jika filter pengirim kosong, ambil semua pesan untuk mendeteksi command player juga
            pesan_arsip = db.ambil_pesan_arsip(cid_data, batas=batas_scan, urut='asc')

    spec = deteksi_format_togel(pesan_arsip, custom_re=custom_re, mode_override=mode_override)
    ronde = list(spec['ronde'])
    dilihat_id = {r.get('msg_id') for r in ronde if r.get('msg_id')}
    for rec in (ronde_tambahan or ()):
        if isinstance(rec, dict) and rec.get('angka_int') is not None:
            mid = rec.get('msg_id')
            if mid and mid in dilihat_id:
                continue
            if mid:
                dilihat_id.add(mid)
            ronde.append(rec)

    min_v = spec['min_val']
    max_v = spec['max_val']
    span = max_v - min_v + 1
    lebar = spec['lebar_digit']
    payout = float(payout_override) if payout_override else float(spec['payout'])
    pref_eff = str(prefix_cmd or '').strip() or spec['prefix'] or '/'
    cmd_eff = str(cmd_togel or '').strip() or spec['cmd_togel'] or 'togel'
    order_eff = str(arg_order or '').strip() or spec['arg_order'] or 'bet_first'

    hasil_kandidat = []
    urutan_int = []

    if spec.get('is_colok'):
        # Mode Colok Bebas (1 digit 0–9 muncul minimal 1x dalam 4D draw, payout x2.8 = profit +1.8)
        draws_4d = [str(r['angka_str']).zfill(4)[-4:] for r in ronde if r.get('angka_str') is not None]
        n = len(draws_4d)
        p_teori = 1.0 - (0.9 ** 4)  # 0.3439
        alpha_bonf = 0.05 / 10.0
        for d in range(10):
            ds = str(d)
            seq_hit = [1 if ds in s4 else 0 for s4 in draws_4d]
            hits = sum(seq_hit)
            p_marg = (hits + 20.0 * p_teori) / (n + 20.0)
            ewma_hit = 0.0
            ewma_tot = 0.0
            tail = seq_hit[-80:]
            for idx_r, hv in enumerate(tail):
                w = 0.96 ** (len(tail) - 1 - idx_r)
                ewma_tot += w
                if hv:
                    ewma_hit += w
            p_rec = (ewma_hit / ewma_tot) if ewma_tot > 0 else p_teori
            p_final = 0.85 * p_marg + 0.15 * p_rec
            if n >= 15:
                last_h = seq_hit[-1]
                n_mk = 0
                hit_mk = 0
                for a, b in zip(seq_hit, seq_hit[1:]):
                    if a == last_h:
                        n_mk += 1
                        if b:
                            hit_mk += 1
                if n_mk >= 12:
                    p_mk = (hit_mk + 15.0 * p_marg) / (n_mk + 15.0)
                    p_final = 0.70 * p_marg + 0.20 * p_mk + 0.10 * p_rec
            ev = (payout + 1.0) * p_final - 1.0
            p_val = 1.0
            if n >= 20 and hits > n * p_teori:
                _, p_val = binomial_z_p_value(hits, n, p_teori)
            bias_valid = bool(n >= 35 and hits > n * p_teori and ev > 0.02 and p_val < alpha_bonf)
            hasil_kandidat.append({
                'angka_int': d,
                'angka_str': ds,
                'hits': hits,
                'p_final': p_final,
                'p_teori': p_teori,
                'ev': ev,
                'p_value': p_val,
                'bias_valid': bias_valid,
            })
    else:
        urutan_int = [int(r['angka_int']) for r in ronde if min_v <= int(r['angka_int']) <= max_v]
        n = len(urutan_int)
        p_teori = 1.0 / float(span)

        # 1. Model Per Posisi Digit (Dirichlet + Markov Orde-1 + EWMA) untuk 1D/2D/3D/4D
        pakai_digit_model = bool(spec.get('pad_zero') or (min_v == 0 and max_v == 9))
        prob_digit_pos = []  # list of dict {0..9: prob}
        digit_bias_info = []
        if pakai_digit_model:
            prior_d = 20.0  # Dirichlet prior total mass (2.0 per digit 0..9)
            last_digits = _ekstrak_digit_pos(urutan_int[-1], lebar) if n > 0 else None
            for pos_i in range(lebar):
                seq_d = [_ekstrak_digit_pos(v, lebar)[pos_i] for v in urutan_int]
                cnt_d = Counter(seq_d)
                # EWMA recency (decay 0.96 -> fokus ~25 ronde terakhir)
                ewma_w = defaultdict(float)
                tot_ewma = 0.0
                for idx_r, d_val in enumerate(seq_d[-80:]):
                    w = 0.96 ** (len(seq_d[-80:]) - 1 - idx_r)
                    ewma_w[d_val] += w
                    tot_ewma += w
                # Transisi Markov setelah digit terakhir di posisi ini
                cnt_after = Counter()
                n_after = 0
                if last_digits is not None and n >= 2:
                    prev_d = last_digits[pos_i]
                    for a, b in zip(seq_d, seq_d[1:]):
                        if a == prev_d:
                            n_after += 1
                            cnt_after[b] += 1

                p_map = {}
                exp_d = n / 10.0 if n > 0 else 0.0
                chi2_d = sum(((cnt_d.get(d, 0) - exp_d) ** 2) / exp_d for d in range(10)) if n > 0 else 0.0
                p_chi_d = chi2_p_value(chi2_d, 9) if n >= 30 else 1.0
                for d in range(10):
                    p_marg = (cnt_d.get(d, 0) + prior_d * 0.1) / (n + prior_d)
                    p_rec = ((ewma_w[d] / tot_ewma) if tot_ewma > 0 else 0.1)
                    if n_after >= 12:
                        p_mk = (cnt_after.get(d, 0) + 15.0 * p_marg) / (n_after + 15.0)
                        p_comb = 0.65 * p_marg + 0.25 * p_mk + 0.10 * p_rec
                    else:
                        p_comb = 0.85 * p_marg + 0.15 * p_rec
                    p_map[d] = p_comb
                # Normalisasi agar jumlah probabilitas = 1.0
                s_pm = sum(p_map.values()) or 1.0
                for d in range(10):
                    p_map[d] /= s_pm
                prob_digit_pos.append(p_map)
                if n >= 40 and p_chi_d < 0.05:
                    top_d = max(p_map.items(), key=lambda kv: kv[1])
                    digit_bias_info.append((pos_i, top_d[0], top_d[1], p_chi_d))

        # 2. Evaluasi Kandidat Angka Penuh
        cnt_whole = Counter(urutan_int)
        ewma_whole = defaultdict(float)
        tot_ewma_w = 0.0
        for idx_r, v in enumerate(urutan_int[-100:]):
            w = 0.97 ** (len(urutan_int[-100:]) - 1 - idx_r)
            ewma_whole[v] += w
            tot_ewma_w += w

        last_val = urutan_int[-1] if n > 0 else None
        cnt_after_w = Counter()
        n_after_w = 0
        if last_val is not None and n >= 2:
            for a, b in zip(urutan_int, urutan_int[1:]):
                if a == last_val:
                    n_after_w += 1
                    cnt_after_w[b] += 1

        # Kumpulan kandidat yang dievaluasi
        if span <= 100:
            kandidat_vals = list(range(min_v, max_v + 1))
        else:
            # Beam search untuk 3D/4D: gabungan top-5 digit per posisi + top-20 angka yang pernah keluar
            beam = [(0, 1.0)]
            for pos_i in range(lebar):
                top_d = sorted(prob_digit_pos[pos_i].items(), key=lambda kv: -kv[1])[:5]
                next_beam = []
                for acc, prob in beam:
                    for d, pd in top_d:
                        next_beam.append((acc * 10 + d, prob * pd))
                next_beam.sort(key=lambda kv: -kv[1])
                beam = next_beam[:40]
            kandidat_set = {v for v, _ in beam if min_v <= v <= max_v}
            for v, _ in cnt_whole.most_common(20):
                kandidat_set.add(v)
            kandidat_vals = sorted(kandidat_set)

        # Prior Bayesian menyesuaikan besarnya domain (mencegah overfitting)
        prior_whole = max(30.0, float(span) * 3.0)
        alpha_bonf = 0.05 / float(max(1, min(span, 100)))
        min_n_bias = max(40, min(500, span * 3))

        for v in kandidat_vals:
            hits = cnt_whole.get(v, 0)
            p_whole = (hits + prior_whole * p_teori) / (n + prior_whole)
            if pakai_digit_model:
                digs = _ekstrak_digit_pos(v, lebar)
                p_factor = 1.0
                for pos_i, d in enumerate(digs):
                    p_factor *= prob_digit_pos[pos_i][d]
                # Gabungkan model faktorisasi digit (sangat kuat pada 2D/3D/4D) & frekuensi angka penuh
                w_dig = 0.65 if lebar >= 2 else 0.50
                p_final = w_dig * p_factor + (1.0 - w_dig) * p_whole
            else:
                p_rec_w = (ewma_whole[v] / tot_ewma_w) if tot_ewma_w > 0 else p_teori
                p_final = 0.85 * p_whole + 0.15 * p_rec_w

            if n_after_w >= 12 and span <= 20:
                p_mk_w = (cnt_after_w.get(v, 0) + 20.0 * p_final) / (n_after_w + 20.0)
                p_final = 0.75 * p_final + 0.25 * p_mk_w

            ev = (payout + 1.0) * p_final - 1.0 if payout > 0 else (p_final * span - 1.0)
            # Uji signifikansi ketat (Bonferroni + arah positif p_emp > p_teori)
            p_val = 1.0
            if n >= 20 and hits > n * p_teori:
                _, p_val = binomial_z_p_value(hits, n, p_teori)

            # Bias sah jika: (a) angka penuh lolos Bonferroni, ATAU (b) faktorisasi digit menunjukkan bias kuat (p<0.01) & EV>0.03
            bias_angka = bool(n >= min_n_bias and hits >= 4 and ev > 0.03 and p_val < alpha_bonf)
            bias_digit = bool(digit_bias_info and n >= 50 and ev > 0.05 and min(x[3] for x in digit_bias_info) < 0.01)
            hasil_kandidat.append({
                'angka_int': v,
                'angka_str': _format_angka_mode(v, spec),
                'hits': hits,
                'p_final': p_final,
                'p_teori': p_teori,
                'ev': ev,
                'p_value': p_val,
                'bias_valid': bias_angka or bias_digit,
            })

    # Urutkan kandidat terbaik berdasarkan skor posterior & EV (tie-break deterministik agar stabil)
    if n == 0:
        # Tanpa riwayat sama sekali: pilih kandidat acak terukur yang tidak bias ke 0000
        # Gunakan angka tengah representatif untuk saran stabil
        tengah = (min_v + max_v) // 2
        hasil_kandidat.sort(key=lambda x: abs(x['angka_int'] - tengah))
    else:
        hasil_kandidat.sort(key=lambda x: (-x['p_final'], -x['hits'], x['angka_int']))

    top5 = hasil_kandidat[:5]
    terpilih = top5[0]
    kandidat_bias = [k for k in top5 if k['bias_valid']]

    s_int = max(0, int(saldo))
    mn_bet = max(1, int(min_bet))
    mx_bet = max(mn_bet, int(max_bet))

    def _rakit_cmd(bet_val, num_str):
        if bet_val <= 0:
            return ''
        if order_eff == 'num_first':
            return f'{pref_eff}{cmd_eff} {num_str} {bet_val}'
        return f'{pref_eff}{cmd_eff} {bet_val} {num_str}'

    if kandidat_bias:
        terpilih = max(kandidat_bias, key=lambda k: k['ev'])
        # Quarter-Kelly konservatif (maks 2% saldo untuk game volatilitas tinggi seperti Togel!)
        f_kelly = min(0.02, 0.25 * (terpilih['ev'] / max(1.0, payout)))
        bet_dipilih = max(mn_bet, min(mx_bet, s_int, int(round(s_int * f_kelly)))) if s_int >= mn_bet else 0
        mode_k = 'bias_togel_ev_positif'
        alasan = (
            f'Bias signifikan terdeteksi pada angka `{terpilih["angka_str"]}` '
            f'(skor posterior {terpilih["p_final"] * 100:.2f}% vs teori {p_teori * 100:.2f}%, '
            f'estimasi EV {terpilih["ev"] * 100:+.1f}%) -> bet terukur {bet_dipilih:,}.'
        )
    else:
        if hanya_saat_bias:
            return {
                'aksi': 'skip',
                'angka': terpilih['angka_str'],
                'bet': 0,
                'command': '',
                'mode': 'skip_no_bias',
                'togel_mode': spec['mode'],
                'cmd_undi': spec.get('cmd_undi', 'undi'),
                'n_ronde': n,
                'ev': terpilih['ev'],
                'bias_terdeteksi': False,
                'top_kandidat': top5,
                'ringkasan': (
                    f'🎯 Decision Lokal Togel {spec["mode"].upper()} (n={n:,}): SKIP (mode hanya_saat_bias aktif).\n'
                    f'• Belum ditemukan bias signifikan pada distribusi angka/digit (kandidat teratas `{terpilih["angka_str"]}`).'
                ),
            }
        bet_dipilih = min(mn_bet, s_int) if s_int >= mn_bet else 0
        mode_k = 'konservatif_rng_adil'
        alasan = (
            f'RNG terukur adil/sampel masih netral (n={n:,} ronde, mode {spec["mode"].upper()}). '
            f'Main konservatif flat min_bet {bet_dipilih:,} di kandidat posterior tertinggi `{terpilih["angka_str"]}` '
            f'({terpilih["p_final"] * 100:.2f}% vs teori {p_teori * 100:.2f}%).'
        )

    cmd_siap = _rakit_cmd(bet_dipilih, terpilih['angka_str'])
    top_str = ', '.join(
        f'`{k["angka_str"]}` ({k["p_final"] * 100:.2f}%' + (f', {k["hits"]}x' if k['hits'] else '') + ')'
        for k in top5
    )

    # Ringkasan kecenderungan Besar/Kecil & Ganjil/Genap (untuk mode non-colok)
    catatan_struktur = ''
    if n >= 10 and urutan_int:
        mid = (min_v + max_v) / 2.0
        p_g = sum(1 for x in urutan_int if x % 2 == 1) / n * 100.0
        p_b = sum(1 for x in urutan_int if x > mid) / n * 100.0
        lean_gg = f'Ganjil ({p_g:.0f}%)' if p_g >= 50 else f'Genap ({100 - p_g:.0f}%)'
        lean_bk = f'Besar ({p_b:.0f}%)' if p_b >= 50 else f'Kecil ({100 - p_b:.0f}%)'
        catatan_struktur = f'\n• Kecenderungan historis: {lean_gg} · {lean_bk}'

    ringkasan = (
        f'🎯 *Decision Lokal Togel / Tebak Angka ({spec["mode"].upper()}, n={n:,} ronde)*\n'
        f'• Rekomendasi utama: `{cmd_siap or "(saldo tidak cukup)"}`\n'
        f'• Top 5 kandidat: {top_str}\n'
        f'• Alasan: {alasan}'
        f'{catatan_struktur}'
    )
    return {
        'aksi': 'bet' if bet_dipilih > 0 else 'skip',
        'angka': terpilih['angka_str'],
        'bet': bet_dipilih,
        'command': cmd_siap,
        'mode': mode_k,
        'togel_mode': spec['mode'],
        'cmd_undi': spec.get('cmd_undi', 'undi'),
        'payout': payout,
        'n_ronde': n,
        'ev': terpilih['ev'],
        'p_value': terpilih['p_value'],
        'bias_terdeteksi': bool(kandidat_bias),
        'top_kandidat': top5,
        'ringkasan': ringkasan,
    }
