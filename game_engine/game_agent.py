"""Decision Engine Lokal & State Machine Auto-Play Mandiri untuk Roulette & Blackjack.

100% berjalan lokal (Pure Python stdlib + SQLite memori.db, 0 ketergantungan cloud LLM saat main):
1. Roulette Adaptive EV Engine:
   - Bayesian shrinkage (Dirichlet/Beta prior di probabilitas roda standar) + transisi Markov orde-1.
   - Evaluasi EV seluruh opsi: merah, hitam, ganjil, genap, d1, d2, d3, dan angka 0-36.
   - Quarter-Kelly bet sizing saat bias statistik signifikan (p < 0.05 & EV > 0);
     flat min_bet variansi rendah saat RNG adil (atau auto-skip jika hanya_saat_bias=True).
2. Blackjack Exact DP EV & Basic Strategy Engine:
   - Solver Dynamic Programming lokal (< 2 ms) menghitung EV eksak Stand, Hit, dan Double
     untuk seluruh Hard/Soft hand melawan kartu terbuka dealer (2..A).
   - Kalibrasi otomatis terhadap data empiris dealer bot teman dari memori.db jika
     tingkat bust dealer menyimpang signifikan (p < 0.05, n >= 40).
3. GameAutoManager (State Machine + Guardrails + Proteksi Multiplayer):
   - Menangani siklus perintah /roulette <bet> <choice>, /bj <bet>, /hit, /stand, /double.
   - Guardrails wajib: Stop-Loss, Take-Profit, Max Ronde, Delay acak 4-9 detik (anti-spam WA),
     timeout balasan, deteksi saldo habis / cooldown, dan kill-switch instan (/game stop).
"""
from collections import Counter
from functools import lru_cache
import math
import random
import re
import threading
import time

from game_engine.ai_parser import (
    ai_parser_tersedia,
    info_provider_ai,
    parse_event_game_ai,
)
from game_engine.ekstraktor_grup import (
    ekstrak_delta_koin,
    ekstrak_intel_grup,
    ekstrak_saldo_teks,
    format_info_grup,
    format_pemenang_grup,
    format_saldo_grup,
    kalibrasi_grup,
    parse_nominal_koin,
)
from game_engine.statistik_chat import (
    ROULETTE_BLACK,
    ROULETTE_RED,
    _bersihkan_format_wa,
    _ekstrak_ronde_blackjack,
    _ekstrak_ronde_roulette,
    analisis_game_arsip,
    binomial_z_p_value,
    cari_sampel_arsip,
    chi2_p_value,
    format_daftar_chat,
    hitung_pola_arsip,
    kompilasi_regex_aman,
    ringkas_statistik_arsip,
)

# ---------------------------------------------------------------------------
# Konstanta Pilihan Roulette & Kartu Blackjack
# ---------------------------------------------------------------------------
PILIHAN_ROULETTE_SAH = frozenset({
    'merah', 'hitam', 'ganjil', 'genap', 'd1', 'd2', 'd3',
    *(str(i) for i in range(37)),
})

_ALIAS_PILIHAN_DEFAULT = {
    'merah': 'merah',
    'hitam': 'hitam',
    'ganjil': 'ganjil',
    'genap': 'genap',
    'd1': 'd1',
    'd2': 'd2',
    'd3': 'd3',
}

# Distribusi nilai kartu infinite-deck (2..9 = 1/13, 10/J/Q/K = 4/13, A(11) = 1/13)
_PELUANG_KARTU_BJ = (
    (2, 1.0 / 13.0),
    (3, 1.0 / 13.0),
    (4, 1.0 / 13.0),
    (5, 1.0 / 13.0),
    (6, 1.0 / 13.0),
    (7, 1.0 / 13.0),
    (8, 1.0 / 13.0),
    (9, 1.0 / 13.0),
    (10, 4.0 / 13.0),
    (11, 1.0 / 13.0),
)

_POLA_KARTU_SUIT = re.compile(
    r'(?:(10|[2-9]|[AJQK])\s*[♠♥♦♣♤♡♢♧]|[♠♥♦♣♤♡♢♧]\s*(10|[2-9]|[AJQK]))',
    re.IGNORECASE,
)
_POLA_KARTU_POLOS = re.compile(r'\b(10|[2-9]|[AJQK])\b', re.IGNORECASE)
_POLA_BARIS_PLAYER = re.compile(
    r'\b(?:player|pemain|kamu|anda|you|hand\s*(?:kamu|anda|player)|kartu\s*(?:kamu|anda|player))\b',
    re.IGNORECASE,
)
_POLA_BARIS_DEALER = re.compile(
    r'\b(?:dealer|bandar|bot|hand\s*(?:dealer|bandar)|kartu\s*(?:dealer|bandar))\b',
    re.IGNORECASE,
)
_POLA_TOTAL_DALAM_KURUNG = re.compile(
    r'(?:\(\s*([1-2]?\d)\s*\)|(?:total|skor|score|poin|nilai)\s*[:=]?\s*([1-2]?\d)\b|=\s*([1-2]?\d)\b)',
    re.IGNORECASE,
)
_POLA_SALDO_BOT = re.compile(
    r'\b(?:saldo|balance|koin|coin|uang|money|chips?|credit)\s*(?:kamu|anda|sekarang|saat\s+ini|tersisa|sisa)?\s*[:=]?\s*(?:rp\.?\s*|🪙\s*|💰\s*|\$\s*)?([0-9][0-9.,]{0,14})',
    re.IGNORECASE,
)
_POLA_SALDO_KURANG = re.compile(
    r'(?:saldo|koin|coin|uang|balance|chip|chips)\s*(?:kamu\s+|anda\s+)?(?:tidak\s+cukup|kurang|habis|kosong|minim)'
    r'|\b(?:insufficient\s+(?:funds?|balance|coins?)|not\s+enough\s+(?:money|coins?|balance)|bangkrut)\b',
    re.IGNORECASE,
)
_POLA_COOLDOWN_BOT = re.compile(
    r'(?:\bcooldown\b|\btunggu\s+(\d+)\s*(?:detik|dtk|s|sec|menit|mnt)\b|\bwait\s+(\d+)\s*(?:s|sec|seconds?|m|min)\b|'
    r'\bterlalu\s+cepat\b|\bsabar\b[^\n]{0,20}\b(?:detik|cooldown)\b)',
    re.IGNORECASE,
)
_POLA_PROMPT_AKSI_BJ = re.compile(
    r'(?:\b(?:hit|stand|double)\b|/\s*(?:hit|stand|double)\b|giliran\s+(?:kamu|anda|player)|your\s+turn|pilih\s+aksi)',
    re.IGNORECASE,
)
_POLA_COMMAND_SINGKAT = re.compile(r'^[/.!#][a-zA-Z0-9_]+(?:\s|$)')


# ---------------------------------------------------------------------------
# 1. Blackjack Exact Local DP EV Solver (Pure Python stdlib, < 2 ms)
# ---------------------------------------------------------------------------
def _tambah_kartu_bj(total, is_soft, nilai_kartu):
    """Tambahkan kartu (2..11) ke state (total, is_soft) dan kembalikan state baru."""
    t = total + nilai_kartu
    s = is_soft
    if nilai_kartu == 11:
        if t <= 21:
            return t, True
        t -= 10
    if t > 21 and s:
        t -= 10
        s = False
    return t, s


@lru_cache(maxsize=128)
def _distribusi_dealer_teori(upcard, hit_soft_17=False):
    """Distribusi probabilitas eksak skor akhir dealer (17..21, bust) dari kartu terbuka 2..11."""
    @lru_cache(maxsize=512)
    def _rec(total, is_soft):
        if total > 21:
            return (0.0, 0.0, 0.0, 0.0, 0.0, 1.0)  # (17, 18, 19, 20, 21, bust)
        if total > 17 or (total == 17 and (not is_soft or not hit_soft_17)):
            idx = total - 17
            res = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            res[idx] = 1.0
            return tuple(res)
        acc = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        for c, prob in _PELUANG_KARTU_BJ:
            nt, ns = _tambah_kartu_bj(total, is_soft, c)
            sub = _rec(nt, ns)
            for i in range(6):
                acc[i] += prob * sub[i]
        return tuple(acc)

    return _rec(int(upcard), int(upcard) == 11)


def _kalibrasi_distribusi_dealer(dist_teori, bust_scale=1.0):
    """Sesuaikan probabilitas dealer berdasarkan data empiris arsip bila bust rate bot menyimpang signifikan."""
    if abs(bust_scale - 1.0) < 1e-4:
        return dist_teori
    p_bust = max(0.02, min(0.85, dist_teori[5] * bust_scale))
    sisa_non_bust = sum(dist_teori[:5])
    if sisa_non_bust <= 1e-9:
        return (0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    faktor = (1.0 - p_bust) / sisa_non_bust
    return (
        dist_teori[0] * faktor,
        dist_teori[1] * faktor,
        dist_teori[2] * faktor,
        dist_teori[3] * faktor,
        dist_teori[4] * faktor,
        p_bust,
    )


def _ev_stand_dari_dist(total, dist_dealer):
    """EV eksak keputusan Stand untuk total pemain (2..21) terhadap distribusi skor akhir dealer."""
    if total > 21:
        return -1.0
    p_menang = dist_dealer[5]  # dealer bust
    p_kalah = 0.0
    for idx, d_score in enumerate((17, 18, 19, 20, 21)):
        p = dist_dealer[idx]
        if total > d_score:
            p_menang += p
        elif total < d_score:
            p_kalah += p
    return p_menang - p_kalah


def _peluang_stand_dari_dist(total, dist_dealer):
    """Kembalikan (p_win, p_push, p_lose) untuk keputusan Stand."""
    if total > 21:
        return 0.0, 0.0, 1.0
    pw = dist_dealer[5]
    pp = 0.0
    pl = 0.0
    for idx, d_score in enumerate((17, 18, 19, 20, 21)):
        p = dist_dealer[idx]
        if total > d_score:
            pw += p
        elif total == d_score:
            pp += p
        else:
            pl += p
    return pw, pp, pl


def _hitung_ev_blackjack(player_total, is_soft, dealer_upcard, *, can_double=True, hit_soft_17=False, bust_scale=1.0):
    """Hitung EV eksak untuk Stand, Hit, dan Double menggunakan DP lokal."""
    up = max(2, min(11, int(dealer_upcard)))
    dist_d = _kalibrasi_distribusi_dealer(_distribusi_dealer_teori(up, hit_soft_17=hit_soft_17), bust_scale=bust_scale)

    memo = {}

    def _ev_stand(t):
        return _ev_stand_dari_dist(t, dist_d)

    def _ev_hit(t, soft):
        kunci = (t, bool(soft))
        if kunci in memo:
            return memo[kunci]
        ev = 0.0
        for c, prob in _PELUANG_KARTU_BJ:
            nt, ns = _tambah_kartu_bj(t, soft, c)
            if nt > 21:
                ev += prob * (-1.0)
            else:
                ev += prob * max(_ev_stand(nt), _ev_hit(nt, ns))
        memo[kunci] = ev
        return ev

    ev_s = _ev_stand(player_total)
    ev_h = _ev_hit(player_total, is_soft) if player_total < 21 else -1.0
    ev_d = None
    if can_double and player_total < 21:
        ev_double_raw = 0.0
        for c, prob in _PELUANG_KARTU_BJ:
            nt, _ = _tambah_kartu_bj(player_total, is_soft, c)
            ev_double_raw += prob * (_ev_stand(nt) if nt <= 21 else -1.0)
        ev_d = 2.0 * ev_double_raw

    p_bust_hit = sum(
        prob for c, prob in _PELUANG_KARTU_BJ
        if _tambah_kartu_bj(player_total, is_soft, c)[0] > 21
    )
    pw_s, pp_s, pl_s = _peluang_stand_dari_dist(player_total, dist_d)

    kandidat = [('stand', ev_s), ('hit', ev_h)]
    if ev_d is not None:
        kandidat.append(('double', ev_d))
    aksi_terbaik, ev_terbaik = max(kandidat, key=lambda kv: kv[1])
    return {
        'aksi': aksi_terbaik,
        'ev_terbaik': ev_terbaik,
        'ev_stand': ev_s,
        'ev_hit': ev_h,
        'ev_double': ev_d,
        'p_bust_hit': p_bust_hit,
        'p_dealer_bust': dist_d[5],
        'stand_probs': {'win': pw_s, 'push': pp_s, 'lose': pl_s},
    }


def _nilai_token_kartu(tok):
    t = str(tok or '').strip().upper()
    if t in ('A', 'AS', 'ACE', '1', '11'):
        return 11
    if t in ('K', 'Q', 'J', '10'):
        return 10
    if t.isdigit():
        v = int(t)
        if 2 <= v <= 10:
            return v
    return None


def evaluasi_daftar_kartu(tokens):
    """Konversi daftar token kartu (mis. ['A', '6']) -> dict(total, is_soft, num_cards, cards)."""
    vals = []
    for tok in tokens:
        v = _nilai_token_kartu(tok)
        if v is not None:
            vals.append(v)
    if not vals:
        return None
    total = 0
    aces_11 = 0
    for v in vals:
        total += v
        if v == 11:
            aces_11 += 1
    while total > 21 and aces_11 > 0:
        total -= 10
        aces_11 -= 1
    return {
        'total': total,
        'is_soft': aces_11 > 0,
        'num_cards': len(vals),
        'cards': vals,
    }


def parse_kartu_dari_segmen(segmen):
    """Ekstrak kartu dari satu baris teks (prioritaskan kartu bersimbol suit ♠♥♦♣, fallback token polos)."""
    s = _bersihkan_format_wa(segmen or '').strip()
    if not s:
        return None
    suit_hits = [m.group(1) or m.group(2) for m in _POLA_KARTU_SUIT.finditer(s)]
    if suit_hits:
        return evaluasi_daftar_kartu(suit_hits)

    # Buang angka total di dalam tanda kurung "(18)" sebelum memindai kartu polos
    tanpa_total = _POLA_TOTAL_DALAM_KURUNG.sub(' ', s)
    # Ambil hanya bagian setelah ":" atau "=" bila ada label
    if ':' in tanpa_total:
        tanpa_total = tanpa_total.split(':', 1)[1]
    polos_hits = _POLA_KARTU_POLOS.findall(tanpa_total)
    if polos_hits:
        return evaluasi_daftar_kartu(polos_hits)
    return None


def parse_blackjack_hand_aktif(teks):
    """Parse pesan kondisi tangan Blackjack aktif (tengah ronde) dari bot teman.

    Mengembalikan dict:
      {player_total, is_soft, num_cards, dealer_upcard, can_double_hint, raw_player_cards}
    atau None jika bukan pesan tangan aktif.
    """
    s = _bersihkan_format_wa(teks or '').strip()
    if not s:
        return None
    # Jangan salah baca pesan command user singkat
    if _POLA_COMMAND_SINGKAT.match(s) and '\n' not in s and len(s) < 80:
        return None
    # Jika ini sudah pesan hasil akhir ronde -> bukan hand aktif
    if _ekstrak_ronde_blackjack(s) is not None:
        return None

    player_info = None
    player_has_suit = False
    dealer_up = None
    dealer_has_suit = False

    for baris in s.splitlines():
        m_p_line = _POLA_BARIS_PLAYER.search(baris)
        if m_p_line and not player_has_suit:
            seg_p = baris[m_p_line.start():]
            m_d = _POLA_BARIS_DEALER.search(seg_p)
            if m_d:
                seg_p = seg_p[:m_d.start()]
            # Lewati baris identitas seperti "Player: @Budi" atau "Pemain: Budi 7" tanpa suit/kartu
            ada_suit_p = bool(_POLA_KARTU_SUIT.search(seg_p))
            if not ada_suit_p and re.match(r'^(?:player|pemain|user)\s*[:=]\s*@', seg_p.strip(), re.IGNORECASE):
                seg_p = ''
            if seg_p:
                info_k = parse_kartu_dari_segmen(seg_p)
                if info_k and 2 <= info_k['total'] <= 21 and (ada_suit_p or info_k['num_cards'] >= 2):
                    player_info = info_k
                    player_has_suit = ada_suit_p
                elif player_info is None:
                    m_tot = _POLA_TOTAL_DALAM_KURUNG.search(seg_p) or re.search(r'[:=]\s*([1-2]?\d)\b', seg_p)
                    if m_tot:
                        val = int(m_tot.group(1) or (m_tot.group(2) if m_tot.lastindex >= 2 else 0) or (m_tot.group(3) if m_tot.lastindex >= 3 else 0))
                        if 4 <= val <= 21:
                            player_info = {
                                'total': val,
                                'is_soft': bool(re.search(r'\bsoft\b', seg_p, re.IGNORECASE)),
                                'num_cards': 2,
                                'cards': [],
                            }

        m_d_line = _POLA_BARIS_DEALER.search(baris)
        if m_d_line and not dealer_has_suit:
            seg_d = baris[m_d_line.start():]
            m_p = _POLA_BARIS_PLAYER.search(seg_d)
            if m_p:
                seg_d = seg_d[:m_p.start()]
            ada_suit_d = bool(_POLA_KARTU_SUIT.search(seg_d))
            info_d = parse_kartu_dari_segmen(seg_d)
            if info_d and info_d['cards'] and (ada_suit_d or dealer_up is None):
                dealer_up = info_d['cards'][0]
                dealer_has_suit = ada_suit_d
            elif dealer_up is None:
                m_dt = _POLA_TOTAL_DALAM_KURUNG.search(seg_d) or re.search(r'[:=]\s*(10|11|[2-9]|[AJQK])\b', seg_d, re.IGNORECASE)
                if m_dt:
                    tok = m_dt.group(1) or (m_dt.group(2) if m_dt.lastindex >= 2 else '') or (m_dt.group(3) if m_dt.lastindex >= 3 else '')
                    dealer_up = _nilai_token_kartu(tok)

    if player_info is None or dealer_up is None:
        return None
    # Pastikan ada konteks blackjack (suit kartu, prompt hit/stand, atau kata blackjack/dealer)
    if not (_POLA_PROMPT_AKSI_BJ.search(s) or re.search(r'(?:blackjack|\bbj\b|dealer|bandar|♠|♥|♦|♣|🃏)', s, re.IGNORECASE)):
        return None

    return {
        'player_total': int(player_info['total']),
        'is_soft': bool(player_info['is_soft']),
        'num_cards': int(player_info['num_cards']),
        'dealer_upcard': int(dealer_up),
        'raw_player_cards': player_info.get('cards') or [],
    }


def parse_input_manual_bj(teks_arg):
    """Parse input singkat user mis. 'A 6 vs 10', '16 lawan 10', 'soft 17 vs 6', '10♠ 6♥ vs A'."""
    s = _bersihkan_format_wa(teks_arg or '').strip()
    if not s:
        raise ValueError('Format kartu kosong. Contoh: `A 6 vs 6` atau `16 vs 10`.')
    bagian = re.split(r'\b(?:vs|lawan|v|dealer|bandar)\b', s, maxsplit=1, flags=re.IGNORECASE)
    if len(bagian) != 2:
        raise ValueError('Pisahkan kartu kamu dan dealer dengan `vs` atau `lawan`, mis. `A 6 vs 6` atau `16 vs 10`.')
    kiri, kanan = bagian[0].strip(), bagian[1].strip()

    # Parse dealer upcard
    d_info = parse_kartu_dari_segmen(kanan)
    if d_info and d_info['cards']:
        dealer_up = d_info['cards'][0]
    else:
        m_d = re.search(r'\b(11|10|[2-9]|[AJQK]|as|ace)\b', kanan, re.IGNORECASE)
        dealer_up = _nilai_token_kartu(m_d.group(1)) if m_d else None
    if dealer_up is None:
        raise ValueError(f'Kartu terbuka dealer tidak dikenali: "{kanan}". Gunakan 2-10, J, Q, K, atau A.')

    # Parse kartu pemain (bisa daftar kartu "A 6" / "10♠ 6♥" atau total langsung "16" / "soft 17")
    is_soft_manual = bool(re.search(r'\bsoft\b', kiri, re.IGNORECASE))
    suit_hits = [m.group(1) or m.group(2) for m in _POLA_KARTU_SUIT.finditer(kiri)]
    if suit_hits:
        p_info = evaluasi_daftar_kartu(suit_hits)
        return p_info['total'], p_info['is_soft'], p_info['num_cards'], dealer_up

    tokens_kiri = re.findall(r'\b(2[0-1]|1[0-9]|[2-9]|[AJQK]|as|ace)\b', kiri, re.IGNORECASE)
    if not tokens_kiri:
        raise ValueError(f'Kartu/total pemain tidak dikenali: "{kiri}".')
    if len(tokens_kiri) == 1 and tokens_kiri[0].isdigit() and 4 <= int(tokens_kiri[0]) <= 21:
        tot = int(tokens_kiri[0])
        return tot, is_soft_manual, 2, dealer_up
    p_info = evaluasi_daftar_kartu(tokens_kiri)
    if not p_info or not (2 <= p_info['total'] <= 21):
        raise ValueError(f'Total kartu pemain tidak valid: "{kiri}".')
    return p_info['total'], (p_info['is_soft'] or is_soft_manual), p_info['num_cards'], dealer_up


def ekstrak_profil_blackjack_arsip(db, chat_id, pengirim='', batas=50000):
    """Hitung profil empiris bot Blackjack teman dari arsip SQLite untuk kalibrasi keputusan & bet."""
    if not db or not chat_id:
        return {'n': 0, 'dealer_bust_rate': None, 'dealer_bust_p': 1.0, 'bust_scale': 1.0, 'winrate_decided': None, 'wr_p': 1.0}
    pesan = db.ambil_pesan_arsip(chat_id, pengirim=pengirim, batas=batas, urut='asc')
    ronde = []
    for m in pesan:
        rec = _ekstrak_ronde_blackjack(m.get('text') or '')
        if rec:
            ronde.append(rec)
    n = len(ronde)
    if n == 0:
        return {'n': 0, 'dealer_bust_rate': None, 'dealer_bust_p': 1.0, 'bust_scale': 1.0, 'winrate_decided': None, 'wr_p': 1.0}

    n_menang = sum(1 for r in ronde if r['hasil'] in ('menang', 'blackjack'))
    n_kalah = sum(1 for r in ronde if r['hasil'] == 'kalah')
    n_dec = n_menang + n_kalah
    n_dbust = sum(1 for r in ronde if r['dealer_bust'])
    n_ada_skor_d = sum(1 for r in ronde if r['skor_dealer'] is not None or r['dealer_bust'])

    wr_dec = (n_menang / n_dec) if n_dec > 0 else None
    _, wr_p = binomial_z_p_value(n_menang, n_dec, 0.463) if n_dec >= 20 else (0.0, 1.0)

    # Hanya kalibrasi dealer bust bila arsip benar-benar mencatat info bust/skor dealer & signifikan (p < 0.05)
    bust_rate = (n_dbust / n) if (n_ada_skor_d >= max(15, n // 3)) else None
    bust_p = 1.0
    bust_scale = 1.0
    if bust_rate is not None and n >= 40:
        _, bust_p = binomial_z_p_value(n_dbust, n, 0.282)
        if bust_p < 0.05:
            # Bayesian shrinkage agar kalibrasi halus dan tidak ekstrem
            post_bust = (n_dbust + 40.0 * 0.282) / (n + 40.0)
            bust_scale = max(0.55, min(1.75, post_bust / 0.282))

    return {
        'n': n,
        'dealer_bust_rate': bust_rate,
        'dealer_bust_p': bust_p,
        'bust_scale': bust_scale,
        'winrate_decided': wr_dec,
        'wr_p': wr_p,
        'n_decided': n_dec,
    }


def keputusan_blackjack(
    player_total,
    dealer_upcard,
    *,
    is_soft=False,
    num_cards=2,
    can_double=True,
    hit_soft_17=False,
    db=None,
    chat_id='',
    pengirim='',
    profil_arsip=None,
    prefix_cmd='/',
    cmd_hit='hit',
    cmd_stand='stand',
    cmd_double='double',
):
    """Hitung keputusan lokal eksak Blackjack (/hit, /stand, atau /double) + alasan lengkap."""
    p_tot = int(player_total)
    d_up = int(dealer_upcard)
    if p_tot >= 21:
        aksi = 'stand'
        ev_info = {
            'aksi': 'stand',
            'ev_terbaik': 1.0 if p_tot == 21 else -1.0,
            'ev_stand': 1.0 if p_tot == 21 else -1.0,
            'ev_hit': -1.0,
            'ev_double': None,
            'p_bust_hit': 1.0,
            'p_dealer_bust': _distribusi_dealer_teori(d_up, hit_soft_17=hit_soft_17)[5],
            'stand_probs': {'win': 1.0 if p_tot == 21 else 0.0, 'push': 0.0, 'lose': 0.0 if p_tot == 21 else 1.0},
        }
        profil = profil_arsip or {'n': 0, 'bust_scale': 1.0, 'dealer_bust_rate': None, 'dealer_bust_p': 1.0}
    else:
        profil = profil_arsip if profil_arsip is not None else ekstrak_profil_blackjack_arsip(db, chat_id, pengirim=pengirim)
        boleh_double = bool(can_double and int(num_cards) <= 2)
        ev_info = _hitung_ev_blackjack(
            p_tot,
            bool(is_soft),
            d_up,
            can_double=boleh_double,
            hit_soft_17=hit_soft_17,
            bust_scale=float(profil.get('bust_scale', 1.0)),
        )
        aksi = ev_info['aksi']

    peta_cmd = {'hit': cmd_hit, 'stand': cmd_stand, 'double': cmd_double}
    cmd_siap = f'{prefix_cmd}{peta_cmd[aksi]}'
    label_hand = f'Soft {p_tot}' if is_soft else f'Hard {p_tot}'
    label_dealer = 'A' if d_up == 11 else str(d_up)

    catatan_kalib = ''
    if profil.get('n', 0) >= 40 and abs(float(profil.get('bust_scale', 1.0)) - 1.0) > 1e-3:
        catatan_kalib = (
            f' (dikalibrasi dari {profil["n"]:,} ronde arsip: dealer bust '
            f'{profil["dealer_bust_rate"] * 100:.1f}% vs teori 28.2%, p={profil["dealer_bust_p"]:.4f})'
        )
    elif profil.get('n', 0) > 0:
        catatan_kalib = f' (acuan Basic Strategy + cek {profil["n"]:,} ronde arsip: dealer normal)'

    ev_str = f'Stand {ev_info["ev_stand"]:+.3f} | Hit {ev_info["ev_hit"]:+.3f}'
    if ev_info['ev_double'] is not None:
        ev_str += f' | Double {ev_info["ev_double"]:+.3f}'

    ringkasan = (
        f'Decision Lokal Blackjack ({label_hand} vs Dealer {label_dealer}):\n'
        f'- Rekomendasi: `{cmd_siap}` (EV {ev_info["ev_terbaik"]:+.3f}){catatan_kalib}\n'
        f'- Perbandingan EV: {ev_str}\n'
        f'- Peluang bust jika Hit: {ev_info["p_bust_hit"] * 100:.1f}% | Est. dealer bust: {ev_info["p_dealer_bust"] * 100:.1f}%'
    )
    return {
        'aksi': aksi,
        'command': cmd_siap,
        'player_total': p_tot,
        'is_soft': bool(is_soft),
        'dealer_upcard': d_up,
        'ev': ev_info,
        'profil_arsip': profil,
        'ringkasan': ringkasan,
    }


def hitung_bet_blackjack(saldo, min_bet, max_bet, profil_arsip=None):
    """Hitung nominal taruhan /bj <bet> (Quarter-Kelly bila arsip membuktikan edge positif, else flat min_bet)."""
    s = max(0, int(saldo))
    mn = max(1, int(min_bet))
    mx = max(mn, int(max_bet))
    if s < mn:
        return 0, 'Saldo di bawah min_bet.'

    p = profil_arsip or {}
    wr = p.get('winrate_decided')
    n_dec = int(p.get('n_decided') or 0)
    wr_p = float(p.get('wr_p', 1.0))
    if wr is not None and n_dec >= 40 and wr_p < 0.05 and wr > 0.515:
        edge = (2.0 * wr) - 1.0
        f_kelly = min(0.05, 0.25 * edge)
        bet = max(mn, min(mx, s, int(round(s * f_kelly))))
        return bet, f'Quarter-Kelly (winrate arsip {wr * 100:.1f}%, p={wr_p:.4f})'
    return min(mn, s), 'Flat min_bet (konservatif / RNG normal)'


# ---------------------------------------------------------------------------
# 2. Roulette Adaptive EV + Bayesian + Markov Engine (Pure Python stdlib)
# ---------------------------------------------------------------------------
def _cocok_pilihan_roulette(choice, angka_str, warna):
    """Periksa apakah hasil spin (angka_str, warna) memenangkan taruhan `choice`."""
    c = str(choice or '').strip().lower()
    if c == 'merah':
        return warna == 'Merah'
    if c == 'hitam':
        return warna == 'Hitam'
    if c == 'hijau':
        return warna == 'Hijau'
    if angka_str is None:
        return None
    if c == angka_str:
        return True
    if c.isdigit():
        return angka_str == c
    if angka_str in ('0', '00'):
        return False
    try:
        n = int(angka_str)
    except ValueError:
        return None
    if c == 'ganjil':
        return n % 2 == 1
    if c == 'genap':
        return n % 2 == 0
    if c == 'd1':
        return 1 <= n <= 12
    if c == 'd2':
        return 13 <= n <= 24
    if c == 'd3':
        return 25 <= n <= 36
    return False


def payout_roulette(choice):
    """Rasio profit bersih per 1 unit taruhan saat menang (1:1, 2:1, atau 35:1)."""
    c = str(choice or '').strip().lower()
    if c in ('merah', 'hitam', 'ganjil', 'genap'):
        return 1.0
    if c in ('d1', 'd2', 'd3'):
        return 2.0
    return 35.0


def keputusan_roulette(
    db,
    chat_id,
    *,
    saldo=10000,
    min_bet=100,
    max_bet=500,
    pengirim='',
    hanya_saat_bias=False,
    spin_tambahan=None,
    sumber_chat_id='',
    pilihan_diizinkan=None,
    prefix_cmd='/',
    cmd_roulette='roulette',
    alias_pilihan=None,
    batas_scan=50000,
):
    """Hitung keputusan lokal terbaik Roulette (Adaptive EV + Bayesian + Markov + Quarter-Kelly)."""
    ronde = []
    dilihat_id = set()
    cid_data = sumber_chat_id or chat_id
    if db and cid_data:
        pesan = db.ambil_pesan_arsip(cid_data, pengirim=pengirim, batas=batas_scan, urut='asc')
        for m in pesan:
            rec = _ekstrak_ronde_roulette(m.get('text') or '')
            if rec:
                mid = m.get('msg_id') or f'id_{m.get("id")}'
                if mid not in dilihat_id:
                    dilihat_id.add(mid)
                    ronde.append(rec)
    for rec in (spin_tambahan or ()):
        if isinstance(rec, dict) and rec.get('warna'):
            mid = rec.get('msg_id')
            if mid and mid in dilihat_id:
                continue
            if mid:
                dilihat_id.add(mid)
            ronde.append(rec)

    n_total = len(ronde)
    berangka = [r for r in ronde if r.get('angka') is not None]
    n_angka = len(berangka)
    ada_00 = any(r.get('angka') == '00' for r in berangka)
    total_slot = 38.0 if ada_00 else 37.0

    # Daftar kandidat yang dievaluasi
    boleh_set = set(pilihan_diizinkan) if pilihan_diizinkan else {'merah', 'hitam', 'ganjil', 'genap', 'd1', 'd2', 'd3'}
    # Tambahkan top-3 angka terhangat bila data berangka cukup besar (>= 150)
    kandidat_angka = []
    if n_angka >= 150:
        dist_num = Counter(r['angka'] for r in berangka if r['angka'] != '00')
        for num_s, _ in dist_num.most_common(3):
            if pilihan_diizinkan is None or num_s in boleh_set:
                kandidat_angka.append(num_s)

    last_warna = ronde[-1]['warna'] if ronde else ''
    kandidat_evaluasi = []

    def _evaluasi_opsi(choice, p_theory, b_odds, prior_m, min_n_bias, pakai_berangka=False):
        data_src = berangka if pakai_berangka else ronde
        n_src = len(data_src)
        hits = 0
        # Hitung juga transisi Markov dari warna terakhir (jika relevan)
        n_after = 0
        hits_after = 0
        for idx, r in enumerate(data_src):
            ok = _cocok_pilihan_roulette(choice, r.get('angka'), r.get('warna'))
            if ok:
                hits += 1
            if last_warna and idx > 0 and data_src[idx - 1].get('warna') == last_warna:
                n_after += 1
                if ok:
                    hits_after += 1

        p_emp = (hits / n_src) if n_src > 0 else p_theory
        p_post = (hits + prior_m * p_theory) / (n_src + prior_m)
        _, p_val = binomial_z_p_value(hits, n_src, p_theory) if n_src >= 20 else (0.0, 1.0)

        p_final = p_post
        sumber_bias = 'marginal'
        p_val_terbaik = p_val
        if last_warna and n_after >= 25:
            p_cond = (hits_after + 40.0 * p_post) / (n_after + 40.0)
            _, p_val_m = binomial_z_p_value(hits_after, n_after, p_theory)
            if p_val_m < 0.05 and p_cond > p_post:
                p_final = p_cond
                sumber_bias = f'markov(setelah {last_warna})'
                p_val_terbaik = min(p_val, p_val_m)
            else:
                # Bobot ringan 15% untuk sinyal transisi lokal tanpa overfitting
                p_final = 0.85 * p_post + 0.15 * p_cond

        ev_post = (b_odds + 1.0) * p_final - 1.0
        bias_valid = bool(n_src >= min_n_bias and ev_post > 0.005 and p_val_terbaik < 0.05)
        return {
            'choice': choice,
            'hits': hits,
            'n': n_src,
            'p_emp': p_emp,
            'p_theory': p_theory,
            'p_final': p_final,
            'odds': b_odds,
            'ev': ev_post,
            'p_value': p_val_terbaik,
            'bias_valid': bias_valid,
            'sumber_bias': sumber_bias,
            'variansi_rendah': b_odds <= 1.0,
        }

    # Evaluasi opsi even-money (merah, hitam, ganjil, genap)
    p_even = 18.0 / total_slot
    for ch in ('merah', 'hitam'):
        if ch in boleh_set:
            kandidat_evaluasi.append(_evaluasi_opsi(ch, p_even, 1.0, prior_m=60.0, min_n_bias=30, pakai_berangka=False))
    if n_angka > 0:
        for ch in ('ganjil', 'genap'):
            if ch in boleh_set:
                kandidat_evaluasi.append(_evaluasi_opsi(ch, p_even, 1.0, prior_m=60.0, min_n_bias=30, pakai_berangka=True))
        p_doz = 12.0 / total_slot
        for ch in ('d1', 'd2', 'd3'):
            if ch in boleh_set:
                kandidat_evaluasi.append(_evaluasi_opsi(ch, p_doz, 2.0, prior_m=60.0, min_n_bias=40, pakai_berangka=True))
        p_num = 1.0 / total_slot
        for num_s in kandidat_angka:
            kandidat_evaluasi.append(_evaluasi_opsi(num_s, p_num, 35.0, prior_m=185.0, min_n_bias=185, pakai_berangka=True))

    if not kandidat_evaluasi:
        kandidat_evaluasi.append(_evaluasi_opsi('merah', p_even, 1.0, prior_m=60.0, min_n_bias=30, pakai_berangka=False))

    kandidat_bias = [k for k in kandidat_evaluasi if k['bias_valid']]
    s_int = max(0, int(saldo))
    mn_bet = max(1, int(min_bet))
    mx_bet = max(mn_bet, int(max_bet))

    peta_alias = dict(_ALIAS_PILIHAN_DEFAULT)
    if isinstance(alias_pilihan, dict):
        for k, v in alias_pilihan.items():
            if str(v or '').strip():
                peta_alias[str(k).strip().lower()] = str(v).strip()

    if kandidat_bias:
        terpilih = max(kandidat_bias, key=lambda k: k['ev'])
        f_kelly = min(0.05, 0.25 * (terpilih['ev'] / max(1.0, terpilih['odds'])))
        bet_dipilih = max(mn_bet, min(mx_bet, s_int, int(round(s_int * f_kelly)))) if s_int >= mn_bet else 0
        mode_keputusan = 'bias_ev_positif'
        alasan = (
            f'Bias signifikan terdeteksi pada `{terpilih["choice"]}` ({terpilih["sumber_bias"]}): '
            f'aktual {terpilih["p_emp"] * 100:.1f}% vs teori {terpilih["p_theory"] * 100:.1f}%, '
            f'EV posterior {terpilih["ev"] * 100:+.2f}%, p={terpilih["p_value"]:.4f} -> Quarter-Kelly bet {bet_dipilih:,}.'
        )
    else:
        # Tidak ada bias signifikan -> prioritaskan opsi variansi rendah (even-money) dengan EV posterior terbaik
        even_list = [k for k in kandidat_evaluasi if k['variansi_rendah']]
        terpilih = max(even_list or kandidat_evaluasi, key=lambda k: (k['ev'], k['p_final']))
        if hanya_saat_bias:
            return {
                'aksi': 'skip',
                'choice': terpilih['choice'],
                'bet': 0,
                'command': '',
                'mode': 'skip_no_bias',
                'n_spin': n_total,
                'ev': terpilih['ev'],
                'p_value': terpilih['p_value'],
                'bias_terdeteksi': False,
                'kandidat_top': sorted(kandidat_evaluasi, key=lambda k: -k['ev'])[:5],
                'ringkasan': (
                    f'Decision Lokal Roulette (n={n_total:,} spin): SKIP (mode hanya_saat_bias aktif).\n'
                    f'- Tidak ditemukan bias statistik signifikan (opsi tertinggi `{terpilih["choice"]}` '
                    f'EV {terpilih["ev"] * 100:+.2f}%, p={terpilih["p_value"]:.4f}).'
                ),
            }
        bet_dipilih = min(mn_bet, s_int) if s_int >= mn_bet else 0
        mode_keputusan = 'konservatif_rng_adil'
        alasan = (
            f'RNG terukur adil/sampel masih netral (n={n_total:,} spin, p={terpilih["p_value"]:.4f}). '
            f'Main konservatif flat min_bet {bet_dipilih:,} di `{terpilih["choice"]}` (variansi terendah, '
            f'skor posterior {terpilih["p_final"] * 100:.2f}%).'
        )

    choice_out = peta_alias.get(terpilih['choice'], terpilih['choice'])
    cmd_siap = f'{prefix_cmd}{cmd_roulette} {bet_dipilih} {choice_out}' if bet_dipilih > 0 else ''
    top_str = ', '.join(
        f'{k["choice"]}({k["p_final"] * 100:.1f}%, EV {k["ev"] * 100:+.1f}%)'
        for k in sorted(kandidat_evaluasi, key=lambda x: -x['ev'])[:4]
    )
    ringkasan = (
        f'Decision Lokal Roulette (arsip {n_total:,} spin, berangka {n_angka:,}):\n'
        f'- Rekomendasi: `{cmd_siap or "(saldo tidak cukup)"}`\n'
        f'- Alasan: {alasan}\n'
        f'- Top opsi: {top_str}'
    )
    return {
        'aksi': 'bet' if bet_dipilih > 0 else 'skip',
        'choice': terpilih['choice'],
        'choice_cmd': choice_out,
        'bet': bet_dipilih,
        'command': cmd_siap,
        'mode': mode_keputusan,
        'n_spin': n_total,
        'ev': terpilih['ev'],
        'p_value': terpilih['p_value'],
        'bias_terdeteksi': bool(kandidat_bias),
        'kandidat_top': sorted(kandidat_evaluasi, key=lambda k: -k['ev'])[:5],
        'ringkasan': ringkasan,
    }


def _ekstrak_saldo_dari_teks(teks, custom_re=None):
    """Baca angka saldo terbaru dari pesan bot teman bila ditampilkan (standar + custom regex kalibrasi)."""
    val = ekstrak_saldo_teks(teks)
    if val is not None:
        return val
    if custom_re is not None:
        m = custom_re.search(str(teks or ''))
        if m:
            grp = m.group(1) if m.lastindex and m.lastindex >= 1 else m.group(0)
            return parse_nominal_koin(grp)
    return None


def _hitung_bet_otomatis(saldo):
    """Skala min_bet default secara proporsional (~1% saldo, dibulatkan rapi 10..500)."""
    s = max(1, int(saldo or 10000))
    raw = max(10, int(round(s * 0.01 / 10.0) * 10))
    return max(1, min(s, min(500, raw)))


def _kompilasi_regex_opsional(pola):
    s = str(pola or '').strip()
    if not s:
        return None
    try:
        return kompilasi_regex_aman(s)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# 3. State Machine Auto-Play Mandiri & Guardrails (`GameAutoManager`)
# ---------------------------------------------------------------------------
class GameAutoManager:
    """Pengelola sesi Auto-Play mandiri (Roulette & Blackjack) thread-safe dengan guardrails & hybrid AI fallback."""

    def __init__(self, db):
        self.db = db
        self._lock = threading.RLock()
        self._sesi = {}  # chat_id -> dict state
        self._dm_target_chat_id = ''

    def grup_aktif(self):
        with self._lock:
            return [cid for cid, s in self._sesi.items() if s.get('aktif')]

    def ada_sesi_aktif(self):
        return bool(self.grup_aktif())

    def target_dm_terakhir(self):
        with self._lock:
            return self._dm_target_chat_id

    def set_target_dm(self, chat_id):
        with self._lock:
            self._dm_target_chat_id = str(chat_id or '').strip()

    def status_ringkas(self, chat_id=''):
        with self._lock:
            target_list = [self._sesi[chat_id]] if (chat_id and chat_id in self._sesi) else list(self._sesi.values())
            aktif_list = [s for s in target_list if s.get('aktif')]
            if not aktif_list:
                if target_list:
                    terakhir = sorted(target_list, key=lambda x: x.get('updated_at', 0), reverse=True)[0]
                    return self._format_rekap_sesi(terakhir, judul='Status Terakhir (Tidak Ada Sesi Aktif)')
                return 'ℹ️ Tidak ada sesi Auto-Play game yang sedang berjalan.'
            return '\n\n'.join(self._format_rekap_sesi(s, judul='Status Sesi Auto-Play Aktif') for s in aktif_list)

    def _format_rekap_sesi(self, s, judul='Rekap Sesi Auto-Play'):
        profit = int(s['saldo'] - s['modal_awal'])
        tanda = '+' if profit >= 0 else ''
        total_r = int(s['ronde_selesai'])
        wr = (s['menang'] / max(1, s['menang'] + s['kalah']) * 100.0) if (s['menang'] + s['kalah']) > 0 else 0.0
        nama = f'{s["chat_name"]} ({s["chat_id"]})' if s.get('chat_name') else s['chat_id']
        ket_saldo = '' if s.get('saldo_tersinkron', True) else ' _(otomatis sinkron saat balasan pertama)_'
        bot_lbl = s.get('bot_sender') or 'auto-detect'
        baris = [
            f'🎮 *{judul}*',
            f'• Grup: {nama} | Bot target: `{bot_lbl}`',
            f'• Game: {s["game"].upper()} | Mode: {s["mode"]} | State: {s["state"]}',
            f'• Ronde: {total_r}/{s["max_ronde"]} (Menang: {s["menang"]}, Kalah: {s["kalah"]}, Seri: {s["seri"]} | WR: {wr:.1f}%)',
            f'• Saldo: {s["saldo"]:,} (Modal: {s["modal_awal"]:,} | P/L: {tanda}{profit:,}){ket_saldo}',
            f'• Guardrails: Bet {s["min_bet"]:,}–{s["max_bet"]:,} | SL -{s["stop_loss"]:,} | TP +{s["take_profit"]:,}',
        ]
        if s.get('alasan_berhenti'):
            baris.append(f'• Alasan berhenti: {s["alasan_berhenti"]}')
        elif s.get('last_decision_note'):
            baris.append(f'• Langkah terakhir: {s["last_decision_note"]}')
        return '\n'.join(baris)

    def _sesuaikan_guardrails_dari_saldo(self, s, saldo_baru):
        """Sinkronkan saldo & skala ulang parameter otomatis (bet/SL/TP) setelah cek saldo awal berhasil."""
        sb = max(0, int(saldo_baru))
        s['modal_awal'] = sb
        s['saldo'] = sb
        s['saldo_tersinkron'] = True
        if sb <= 0:
            return
        if s.get('min_bet_auto'):
            s['min_bet'] = _hitung_bet_otomatis(sb)
        else:
            s['min_bet'] = min(sb, s['min_bet'])
        if s.get('max_bet_auto'):
            s['max_bet'] = max(s['min_bet'], min(sb, s['min_bet'] * 5))
        else:
            s['max_bet'] = max(s['min_bet'], min(sb, s['max_bet']))
        if s.get('sl_auto'):
            s['stop_loss'] = max(s['min_bet'], max(s['min_bet'] * 5, int(sb * 0.25)))
        if s.get('tp_auto'):
            s['take_profit'] = max(s['min_bet'], max(s['min_bet'] * 5, int(sb * 0.50)))

    def mulai_sesi(
        self,
        chat_id,
        *,
        game='roulette',
        chat_name='',
        sumber_chat_id='',
        modal_awal=None,
        min_bet=None,
        max_bet=None,
        stop_loss=None,
        take_profit=None,
        max_ronde=None,
        hanya_saat_bias=None,
        bot_sender='',
        reply_to_bot=None,
        delay_min=4.0,
        delay_max=9.0,
        timeout_balasan=35.0,
        mode='auto',
        prefix_cmd='',
        cmd_roulette='',
        cmd_bj='',
        cmd_hit='',
        cmd_stand='',
        cmd_double='',
        cmd_saldo='',
        alias_pilihan=None,
        bot_phone='',
        bot_lid='',
        sekarang_mono=None,
    ):
        cid = str(chat_id or '').strip()
        if not cid or cid.startswith('import:'):
            raise ValueError(
                'Target grup live WhatsApp (@g.us) wajib valid untuk Auto-Play. '
                '(Arsip `import:...` hanya bisa dipakai sebagai `sumber` analisis, bukan tujuan kirim chat.)'
            )
        g = str(game or 'roulette').strip().lower()
        if g in ('bj', '21'):
            g = 'blackjack'
        elif g in ('rl', 'rolet'):
            g = 'roulette'
        if g not in ('roulette', 'blackjack'):
            raise ValueError('Game harus `roulette` (`rl`) atau `blackjack` (`bj`).')

        # Auto-muat profil grup tersimpan & intel cepat dari arsip SQLite (0 ms, tanpa AI)
        pref = self.db.baca_pref_game(cid) if hasattr(self.db, 'baca_pref_game') else {}
        sumber_intel = str(sumber_chat_id or '').strip() or cid
        intel = ekstrak_intel_grup(
            self.db,
            sumber_intel,
            bot_sender=bot_sender,
            bot_phone=bot_phone,
            bot_lid=bot_lid,
            batas=3000,
            izinkan_ai_fallback=False,
        )
        pref_info = intel.get('prefix_info') or {}

        bot_eff = str(bot_sender or '').strip() or str(pref.get('bot_sender') or '').strip() or intel.get('bot_terdeteksi') or ''
        pref_eff = str(prefix_cmd or '').strip() or str(pref.get('prefix') or '').strip() or pref_info.get('prefix') or '/'
        cmd_rl_eff = str(cmd_roulette or '').strip() or str(pref.get('cmd_roulette') or '').strip() or pref_info.get('cmd_roulette') or 'roulette'
        cmd_bj_eff = str(cmd_bj or '').strip() or str(pref.get('cmd_bj') or '').strip() or pref_info.get('cmd_bj') or 'bj'
        cmd_hit_eff = str(cmd_hit or '').strip() or str(pref.get('cmd_hit') or '').strip() or 'hit'
        cmd_stand_eff = str(cmd_stand or '').strip() or str(pref.get('cmd_stand') or '').strip() or 'stand'
        cmd_double_eff = str(cmd_double or '').strip() or str(pref.get('cmd_double') or '').strip() or 'double'
        cmd_saldo_eff = str(cmd_saldo or '').strip() or str(pref.get('cmd_saldo') or '').strip() or pref_info.get('cmd_saldo') or ''
        reply_eff = bool(pref.get('reply_to_bot', False)) if reply_to_bot is None else bool(reply_to_bot)
        bias_eff = bool(pref.get('hanya_saat_bias', False)) if hanya_saat_bias is None else bool(hanya_saat_bias)
        m_mode = 'dry_run' if str(mode or 'auto').strip().lower() in ('dry_run', 'dry', 'simulasi', 'tes') else 'auto'

        # Penentuan saldo awal otomatis (explicit > saldo BotKita di chat > cek saldo otomatis > default 10000 + auto-rebase)
        cek_saldo_dulu = False
        saldo_tersinkron = True
        if modal_awal is not None:
            m_awal = max(1, int(modal_awal))
        elif intel.get('saldo_bot_kita') and int(intel['saldo_bot_kita'].get('saldo') or 0) > 0:
            m_awal = int(intel['saldo_bot_kita']['saldo'])
        else:
            m_awal = max(1, int(pref.get('modal_awal') or 10000))
            saldo_tersinkron = False
            if m_mode == 'auto' and cmd_saldo_eff:
                cek_saldo_dulu = True

        min_bet_auto = min_bet is None and not pref.get('min_bet')
        max_bet_auto = max_bet is None and not pref.get('max_bet')
        sl_auto = stop_loss is None
        tp_auto = take_profit is None

        b_min_raw = min_bet if min_bet is not None else (pref.get('min_bet') or _hitung_bet_otomatis(m_awal))
        b_min = max(1, min(m_awal, int(b_min_raw)))
        b_max_raw = max_bet if max_bet is not None else (pref.get('max_bet') or min(m_awal, b_min * 5))
        b_max = max(b_min, min(m_awal, int(b_max_raw)))
        sl = max(b_min, int(stop_loss if stop_loss is not None else max(b_min * 5, int(m_awal * 0.25))))
        tp = max(b_min, int(take_profit if take_profit is not None else max(b_min * 5, int(m_awal * 0.50))))
        r_max = max(1, min(500, int(max_ronde if max_ronde is not None else (pref.get('max_ronde') or 20))))
        d_min = max(1.0, min(60.0, float(delay_min)))
        d_max = max(d_min, min(120.0, float(delay_max)))
        kini = time.monotonic() if sekarang_mono is None else float(sekarang_mono)

        with self._lock:
            sesi = {
                'chat_id': cid,
                'chat_name': str(chat_name or '').strip(),
                'sumber_chat_id': str(sumber_chat_id or '').strip(),
                'game': g,
                'mode': m_mode,
                'aktif': True,
                'state': 'IDLE',
                'modal_awal': m_awal,
                'saldo': m_awal,
                'saldo_tersinkron': saldo_tersinkron,
                'min_bet': b_min,
                'max_bet': b_max,
                'min_bet_auto': min_bet_auto,
                'max_bet_auto': max_bet_auto,
                'sl_auto': sl_auto,
                'tp_auto': tp_auto,
                'stop_loss': sl,
                'take_profit': tp,
                'max_ronde': r_max,
                'hanya_saat_bias': bias_eff,
                'bot_sender': bot_eff.lower(),
                'reply_to_bot': reply_eff,
                'delay_min': d_min,
                'delay_max': d_max,
                'timeout_balasan': max(10.0, min(180.0, float(timeout_balasan))),
                'prefix_cmd': pref_eff,
                'cmd_roulette': cmd_rl_eff,
                'cmd_bj': cmd_bj_eff,
                'cmd_hit': cmd_hit_eff,
                'cmd_stand': cmd_stand_eff,
                'cmd_double': cmd_double_eff,
                'cmd_saldo': cmd_saldo_eff,
                'regex_roulette': _kompilasi_regex_opsional(pref.get('regex_roulette')),
                'regex_bj': _kompilasi_regex_opsional(pref.get('regex_bj')),
                'regex_saldo': _kompilasi_regex_opsional(pref.get('regex_saldo')),
                'alias_pilihan': dict(alias_pilihan or {}),
                'ronde_selesai': 0,
                'menang': 0,
                'kalah': 0,
                'seri': 0,
                'current_bet': 0,
                'current_choice': '',
                'last_action': '',
                'hand_steps': 0,
                'last_sent_msg_ids': [],
                'waiting_since': None,
                'parse_errors': 0,
                'cooldown_hits': 0,
                'spin_live': [],
                'pending_action': None,
                'last_decision_note': '',
                'alasan_berhenti': '',
                'owner_dm_pending': '',
                'updated_at': kini,
            }
            self._sesi[cid] = sesi
            self._dm_target_chat_id = cid

            if cek_saldo_dulu:
                cmd_bal = f'{pref_eff}{cmd_saldo_eff}'
                sesi['state'] = 'QUEUED_BAL_CHECK'
                sesi['last_decision_note'] = f'Cek saldo dulu: {cmd_bal}'
                sesi['pending_action'] = {
                    'chat_id': cid,
                    'text': cmd_bal,
                    'reply_msg_key': None,
                    'execute_after': kini + 1.0,
                    'next_state': 'CHECKING_BALANCE',
                    'dry_run': False,
                }
            else:
                self._jadwalkan_ronde_berikutnya(sesi, sekarang_mono=kini, jeda_override=1.0)

            ring = self._format_rekap_sesi(sesi, judul='Sesi Auto-Play Dimulai')
            return {
                'ok': True,
                'teks': ring,
                'active_groups': self.grup_aktif(),
                'game_session_active': self.ada_sesi_aktif(),
                'next_command': sesi['pending_action']['text'] if sesi.get('pending_action') else '',
            }

    def hentikan_sesi(self, chat_id='', alasan='Dihentikan oleh Owner (Kill-Switch)', sekarang_mono=None):
        kini = time.monotonic() if sekarang_mono is None else float(sekarang_mono)
        with self._lock:
            target_cids = [chat_id] if (chat_id and chat_id in self._sesi) else self.grup_aktif()
            if not target_cids:
                return {
                    'ok': True,
                    'stopped': 0,
                    'teks': 'ℹ️ Tidak ada sesi Auto-Play aktif untuk dihentikan.',
                    'active_groups': [],
                    'game_session_active': False,
                }
            laporan = []
            for cid in target_cids:
                s = self._sesi.get(cid)
                if not s:
                    continue
                s['aktif'] = False
                s['state'] = 'STOPPED'
                s['pending_action'] = None
                s['waiting_since'] = None
                s['alasan_berhenti'] = alasan
                s['updated_at'] = kini
                laporan.append(self._format_rekap_sesi(s, judul='Sesi Auto-Play Dihentikan'))
            return {
                'ok': True,
                'stopped': len(laporan),
                'teks': '\n\n'.join(laporan),
                'active_groups': self.grup_aktif(),
                'game_session_active': self.ada_sesi_aktif(),
            }

    def _hentikan_internal(self, s, alasan, kini):
        s['aktif'] = False
        s['state'] = 'STOPPED'
        s['pending_action'] = None
        s['waiting_since'] = None
        s['alasan_berhenti'] = alasan
        s['updated_at'] = kini
        rekap = self._format_rekap_sesi(s, judul='Sesi Auto-Play Selesai')
        s['owner_dm_pending'] = rekap
        return rekap

    def _cek_guardrails(self, s, kini):
        profit = s['saldo'] - s['modal_awal']
        if s['ronde_selesai'] >= s['max_ronde']:
            return self._hentikan_internal(s, f'Mencapai batas maksimal {s["max_ronde"]} ronde.', kini)
        if profit <= -s['stop_loss']:
            return self._hentikan_internal(s, f'Stop-Loss tercapai (P/L {profit:,} <= -{s["stop_loss"]:,}).', kini)
        if profit >= s['take_profit']:
            return self._hentikan_internal(s, f'Take-Profit tercapai! (P/L +{profit:,} >= +{s["take_profit"]:,}).', kini)
        if s['saldo'] < s['min_bet']:
            return self._hentikan_internal(s, f'Saldo tersisa ({s["saldo"]:,}) di bawah min_bet ({s["min_bet"]:,}).', kini)
        return ''

    def _jeda_acak(self, s, skala=1.0):
        lo = max(1.0, s['delay_min'] * skala)
        hi = max(lo, s['delay_max'] * skala)
        return random.uniform(lo, hi)

    def _jadwalkan_ronde_berikutnya(self, s, sekarang_mono, jeda_override=None):
        stop_msg = self._cek_guardrails(s, sekarang_mono)
        if stop_msg:
            return
        jeda = float(jeda_override) if jeda_override is not None else self._jeda_acak(s)

        if s['game'] == 'roulette':
            dec = keputusan_roulette(
                self.db,
                s['chat_id'],
                saldo=s['saldo'],
                min_bet=s['min_bet'],
                max_bet=s['max_bet'],
                pengirim=s['bot_sender'],
                hanya_saat_bias=s['hanya_saat_bias'],
                spin_tambahan=s['spin_live'],
                sumber_chat_id=s['sumber_chat_id'],
                prefix_cmd=s['prefix_cmd'],
                cmd_roulette=s['cmd_roulette'],
                alias_pilihan=s['alias_pilihan'],
            )
            if dec['aksi'] != 'bet' or not dec['command']:
                self._hentikan_internal(s, dec['ringkasan'].splitlines()[0], sekarang_mono)
                return
            s['current_bet'] = int(dec['bet'])
            s['current_choice'] = dec['choice']
            s['last_action'] = 'roulette'
            s['hand_steps'] = 0
            s['last_decision_note'] = f'{dec["command"]} ({dec["mode"]})'
            s['state'] = 'QUEUED_BET'
            s['pending_action'] = {
                'chat_id': s['chat_id'],
                'text': dec['command'],
                'reply_msg_key': None,
                'execute_after': sekarang_mono + jeda,
                'next_state': 'WAITING_RESULT',
                'dry_run': s['mode'] == 'dry_run',
            }
            return

        # Game Blackjack: mulai ronde baru /bj <bet>
        profil = ekstrak_profil_blackjack_arsip(
            self.db,
            s['sumber_chat_id'] or s['chat_id'],
            pengirim=s['bot_sender'],
        )
        bet, alasan_b = hitung_bet_blackjack(s['saldo'], s['min_bet'], s['max_bet'], profil_arsip=profil)
        if bet <= 0:
            self._hentikan_internal(s, 'Saldo tidak cukup untuk memulai ronde Blackjack.', sekarang_mono)
            return
        cmd_bj = f'{s["prefix_cmd"]}{s["cmd_bj"]} {bet}'
        s['current_bet'] = int(bet)
        s['current_choice'] = ''
        s['last_action'] = 'bj'
        s['hand_steps'] = 0
        s['last_decision_note'] = f'{cmd_bj} ({alasan_b})'
        s['state'] = 'QUEUED_BET'
        s['pending_action'] = {
            'chat_id': s['chat_id'],
            'text': cmd_bj,
            'reply_msg_key': None,
            'execute_after': sekarang_mono + jeda,
            'next_state': 'WAITING_BJ_DEAL',
            'dry_run': s['mode'] == 'dry_run',
        }

    def poll_aksi(self, sekarang_mono=None):
        """Dipanggil berkala oleh bot-baileys untuk mengambil command siap kirim & cek timeout balasan."""
        kini = time.monotonic() if sekarang_mono is None else float(sekarang_mono)
        aksi_siap = []
        notifikasi_owner = []
        with self._lock:
            for s in self._sesi.values():
                if not s.get('aktif'):
                    if s.get('owner_dm_pending'):
                        notifikasi_owner.append(s['owner_dm_pending'])
                        s['owner_dm_pending'] = ''
                    continue

                # 1. Cek aksi terjadwal yang waktunya sudah tiba
                pa = s.get('pending_action')
                if pa and kini >= float(pa['execute_after']):
                    s['pending_action'] = None
                    if pa.get('dry_run'):
                        s['last_decision_note'] = f'[DRY-RUN] {pa["text"]}'
                        rekap = self._hentikan_internal(
                            s,
                            f'Dry-run selesai. Command siap kirim: `{pa["text"]}`',
                            kini,
                        )
                        notifikasi_owner.append(rekap)
                        s['owner_dm_pending'] = ''
                        continue
                    s['state'] = pa['next_state']
                    s['waiting_since'] = kini
                    s['updated_at'] = kini
                    aksi_siap.append({
                        'chat_id': pa['chat_id'],
                        'text': pa['text'],
                        'reply_msg_key': pa.get('reply_msg_key'),
                    })
                    continue

                # 2. Timeout cek saldo awal (10 detik) -> jangan hentikan sesi, lanjut ke ronde 1 otomatis!
                if s['state'] == 'CHECKING_BALANCE' and s.get('waiting_since') is not None:
                    if (kini - float(s['waiting_since'])) > 10.0:
                        s['waiting_since'] = None
                        self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini, jeda_override=1.5)
                        continue

                # 3. Cek timeout balasan bot teman
                if s.get('waiting_since') is not None and (kini - float(s['waiting_since'])) > s['timeout_balasan']:
                    rekap = self._hentikan_internal(
                        s,
                        f'Bot teman tidak membalas selama >{int(s["timeout_balasan"])} detik (timeout fail-safe).',
                        kini,
                    )
                    notifikasi_owner.append(rekap)
                    s['owner_dm_pending'] = ''

        return {
            'ok': True,
            'actions': aksi_siap,
            'owner_dms': notifikasi_owner,
            'active_groups': self.grup_aktif(),
            'game_session_active': self.ada_sesi_aktif(),
        }

    def catat_command_terkirim(self, chat_id, wa_msg_id):
        """Simpan msg_id pesan yang baru dikirim bot kita untuk proteksi quote multiplayer."""
        if not chat_id or not wa_msg_id:
            return
        with self._lock:
            s = self._sesi.get(chat_id)
            if s:
                s['last_sent_msg_ids'].append(str(wa_msg_id))
                del s['last_sent_msg_ids'][:-6]

    def _pesan_untuk_bot_kita(self, s, *, sender_jid='', sender_name='', sender_phone='', text='',
                              quoted_stanza_id='', mentioned_jids=(), bot_phone='', bot_lid=''):
        """Filter pengirim bot teman & cegah salah baca giliran pemain lain di grup ramai."""
        if _POLA_COMMAND_SINGKAT.match(str(text or '').strip()) and '\n' not in str(text or '') and len(str(text or '')) < 80:
            return False

        if s['bot_sender']:
            kandidat_s = f'{sender_name} {sender_jid} {sender_phone}'.lower()
            if s['bot_sender'] not in kandidat_s:
                return False

        # Jika pesan me-reply pesan tertentu: pastikan itu pesan kita (bukan pesan pemain lain!)
        q_id = str(quoted_stanza_id or '').strip()
        if q_id and s['last_sent_msg_ids']:
            if q_id not in s['last_sent_msg_ids']:
                return False

        # Jika pesan menyebut @mention tertentu: pastikan bot kita termasuk di dalamnya
        mentions = [str(j or '') for j in (mentioned_jids or ()) if j]
        if mentions and (bot_phone or bot_lid):
            ada_kita = False
            for j in mentions:
                base = j.split('@')[0].split(':')[0]
                digits = re.sub(r'\D', '', base)
                if (bot_phone and digits == bot_phone) or (bot_lid and base == bot_lid):
                    ada_kita = True
                    break
            if not ada_kita:
                return False

        return True

    def _perbarui_saldo_ronde(self, s, saldo_teks, delta_est):
        """Perbarui saldo sesi + auto-rebase modal awal jika ronde pertama baru menyinkronkan saldo asli."""
        if saldo_teks is not None:
            if not s.get('saldo_tersinkron', True):
                s['modal_awal'] = max(0, int(saldo_teks) - int(delta_est))
                s['saldo_tersinkron'] = True
            s['saldo'] = int(saldo_teks)
        else:
            s['saldo'] = max(0, int(s['saldo']) + int(delta_est))

    def _kunci_bot_sender_jika_kosong(self, s, sender_name):
        if not s['bot_sender'] and sender_name and str(sender_name).strip().lower() != 'botkita':
            s['bot_sender'] = str(sender_name).strip().lower()

    def proses_event_grup(
        self,
        *,
        chat_id,
        msg_id='',
        sender_jid='',
        sender_name='',
        sender_phone='',
        text='',
        quoted_stanza_id='',
        mentioned_jids=(),
        bot_phone='',
        bot_lid='',
        msg_key=None,
        sekarang_mono=None,
    ):
        """Proses pesan grup live dari bot teman (regex lokal dulu, AI JSON fallback jika meleset)."""
        kini = time.monotonic() if sekarang_mono is None else float(sekarang_mono)
        with self._lock:
            s = self._sesi.get(chat_id)
            if not s or not s.get('aktif'):
                return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
            if s['state'] not in ('CHECKING_BALANCE', 'WAITING_RESULT', 'WAITING_BJ_DEAL', 'IN_BJ_HAND'):
                return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

            if not self._pesan_untuk_bot_kita(
                s,
                sender_jid=sender_jid,
                sender_name=sender_name,
                sender_phone=sender_phone,
                text=text,
                quoted_stanza_id=quoted_stanza_id,
                mentioned_jids=mentioned_jids,
                bot_phone=bot_phone,
                bot_lid=bot_lid,
            ):
                return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

            # 0. Cek saldo awal sebelum ronde 1 (CHECKING_BALANCE)
            if s['state'] == 'CHECKING_BALANCE':
                bal = _ekstrak_saldo_dari_teks(text, custom_re=s.get('regex_saldo'))
                if bal is None and ai_parser_tersedia():
                    ev_ai = parse_event_game_ai(text, game_aktif='balance')
                    if ev_ai and ev_ai.get('saldo') is not None:
                        bal = ev_ai['saldo']
                if bal is None:
                    return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                self._kunci_bot_sender_jika_kosong(s, sender_name)
                s['waiting_since'] = None
                self._sesuaikan_guardrails_dari_saldo(s, bal)
                if bal < s['min_bet']:
                    rekap = self._hentikan_internal(s, f'Saldo terdeteksi ({bal:,}) di bawah min_bet ({s["min_bet"]:,}).', kini)
                    s['owner_dm_pending'] = ''
                    return {
                        'handled': True,
                        'owner_dm': rekap,
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }
                self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini, jeda_override=2.0)
                return {
                    'handled': True,
                    'active_groups': self.grup_aktif(),
                    'game_session_active': self.ada_sesi_aktif(),
                }

            # 1. Cek saldo habis / tidak cukup pada balasan bot teman
            if _POLA_SALDO_KURANG.search(text or ''):
                rekap = self._hentikan_internal(s, 'Bot teman melaporkan saldo/koin tidak cukup.', kini)
                s['owner_dm_pending'] = ''
                return {
                    'handled': True,
                    'owner_dm': rekap,
                    'active_groups': self.grup_aktif(),
                    'game_session_active': self.ada_sesi_aktif(),
                }

            # 2. Cek cooldown bot teman -> mundurkan jeda lalu ulang perintah terakhir (maks 3x)
            m_cd = _POLA_COOLDOWN_BOT.search(text or '')
            if m_cd:
                s['cooldown_hits'] += 1
                if s['cooldown_hits'] >= 3:
                    rekap = self._hentikan_internal(s, 'Bot teman membalas cooldown 3x berturut-turut (auto-stop anti-spam).', kini)
                    s['owner_dm_pending'] = ''
                    return {
                        'handled': True,
                        'owner_dm': rekap,
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }
                detik_cd = int(m_cd.group(1) or m_cd.group(2) or 8)
                jeda_baru = max(s['delay_max'], min(45.0, float(detik_cd) + 2.0))
                s['waiting_since'] = None
                self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini, jeda_override=jeda_baru)
                return {
                    'handled': True,
                    'active_groups': self.grup_aktif(),
                    'game_session_active': self.ada_sesi_aktif(),
                }

            ai_cache = None

            def _ambil_ai_event():
                nonlocal ai_cache
                if ai_cache is None:
                    ai_cache = parse_event_game_ai(text, game_aktif=s['game']) if ai_parser_tersedia() else {}
                return ai_cache or {}

            # 3. Proses balasan Roulette
            if s['game'] == 'roulette' and s['state'] == 'WAITING_RESULT':
                rec = _ekstrak_ronde_roulette(text)
                if rec is None and s.get('regex_roulette') is not None:
                    rec = _ekstrak_ronde_roulette(text, custom_re=s['regex_roulette'])
                saldo_ai = None
                delta_ai = None
                if rec is None:
                    ev_ai = _ambil_ai_event()
                    if ev_ai.get('event_type') == 'insufficient_balance':
                        rekap = self._hentikan_internal(s, 'Bot teman melaporkan saldo/koin tidak cukup.', kini)
                        s['owner_dm_pending'] = ''
                        return {'handled': True, 'owner_dm': rekap, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                    if ev_ai.get('event_type') == 'cooldown':
                        jeda_baru = max(s['delay_max'], min(45.0, float(ev_ai.get('cooldown_seconds') or 8) + 2.0))
                        s['waiting_since'] = None
                        self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini, jeda_override=jeda_baru)
                        return {'handled': True, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                    if ev_ai.get('event_type') == 'roulette_result' and (ev_ai.get('roulette_color') or ev_ai.get('roulette_number') is not None):
                        col_ai = ev_ai.get('roulette_color')
                        num_ai = ev_ai.get('roulette_number')
                        if not col_ai and num_ai is not None:
                            col_ai = 'Hijau' if num_ai in ('0', '00') else ('Merah' if num_ai in ROULETTE_RED else 'Hitam')
                        rec = {
                            'angka': num_ai,
                            'warna': col_ai or 'Merah',
                            'menang': True if ev_ai.get('outcome') == 'menang' else (False if ev_ai.get('outcome') == 'kalah' else None),
                        }
                        saldo_ai = ev_ai.get('saldo')
                        delta_ai = ev_ai.get('delta_koin')
                if rec is None:
                    return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

                self._kunci_bot_sender_jika_kosong(s, sender_name)
                s['cooldown_hits'] = 0
                s['parse_errors'] = 0
                s['waiting_since'] = None
                rec['msg_id'] = msg_id
                s['spin_live'].append(rec)
                del s['spin_live'][:-500]

                cocok = _cocok_pilihan_roulette(s['current_choice'], rec.get('angka'), rec.get('warna'))
                if cocok is None:
                    cocok = bool(rec.get('menang'))
                bet_eff = int(s['current_bet'])
                odds = payout_roulette(s['current_choice'])

                saldo_teks = _ekstrak_saldo_dari_teks(text, custom_re=s.get('regex_saldo'))
                if saldo_teks is None:
                    saldo_teks = saldo_ai
                delta_teks = delta_ai if delta_ai is not None else ekstrak_delta_koin(text, outcome='menang' if cocok else 'kalah')
                delta_est = delta_teks if delta_teks is not None else (int(round(bet_eff * odds)) if cocok else -bet_eff)
                self._perbarui_saldo_ronde(s, saldo_teks, delta_est)

                if cocok:
                    s['menang'] += 1
                else:
                    s['kalah'] += 1
                s['ronde_selesai'] += 1
                s['updated_at'] = kini

                self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini)
                owner_dm = s['owner_dm_pending']
                s['owner_dm_pending'] = ''
                return {
                    'handled': True,
                    'owner_dm': owner_dm,
                    'active_groups': self.grup_aktif(),
                    'game_session_active': self.ada_sesi_aktif(),
                }

            # 4. Proses balasan Blackjack
            if s['game'] == 'blackjack' and s['state'] in ('WAITING_BJ_DEAL', 'IN_BJ_HAND'):
                rec_bj = _ekstrak_ronde_blackjack(text)
                if rec_bj is None and s.get('regex_bj') is not None:
                    rec_bj = _ekstrak_ronde_blackjack(text, custom_re=s['regex_bj'])
                saldo_ai = None
                delta_ai = None
                hand = None if rec_bj is not None else parse_blackjack_hand_aktif(text)

                # Jika regex lokal gagal mengenali hasil maupun tangan aktif -> fallback AI JSON (< 1 detik)
                if rec_bj is None and hand is None:
                    ev_ai = _ambil_ai_event()
                    et = ev_ai.get('event_type')
                    if et == 'insufficient_balance':
                        rekap = self._hentikan_internal(s, 'Bot teman melaporkan saldo/koin tidak cukup.', kini)
                        s['owner_dm_pending'] = ''
                        return {'handled': True, 'owner_dm': rekap, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                    if et == 'cooldown':
                        jeda_baru = max(s['delay_max'], min(45.0, float(ev_ai.get('cooldown_seconds') or 8) + 2.0))
                        s['waiting_since'] = None
                        self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini, jeda_override=jeda_baru)
                        return {'handled': True, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                    if et == 'bj_result' and ev_ai.get('outcome'):
                        rec_bj = {'hasil': ev_ai['outcome']}
                        saldo_ai = ev_ai.get('saldo')
                        delta_ai = ev_ai.get('delta_koin')
                    elif et == 'bj_hand' and ev_ai.get('player_total') and ev_ai.get('dealer_upcard'):
                        hand = {
                            'player_total': int(ev_ai['player_total']),
                            'is_soft': bool(ev_ai.get('is_soft', False)),
                            'num_cards': int(ev_ai.get('num_cards') or 2),
                            'dealer_upcard': int(ev_ai['dealer_upcard']),
                        }

                # 4a. Ronde selesai (Menang / Blackjack / Kalah / Seri)
                if rec_bj is not None:
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None
                    bet_eff = int(s['current_bet'] * (2 if s['last_action'] == 'double' else 1))
                    saldo_teks = _ekstrak_saldo_dari_teks(text, custom_re=s.get('regex_saldo'))
                    if saldo_teks is None:
                        saldo_teks = saldo_ai
                    delta_teks = delta_ai if delta_ai is not None else ekstrak_delta_koin(text, outcome=rec_bj['hasil'])
                    if delta_teks is not None:
                        delta_est = delta_teks
                    elif rec_bj['hasil'] == 'blackjack':
                        delta_est = int(round(bet_eff * 1.5))
                    elif rec_bj['hasil'] == 'menang':
                        delta_est = bet_eff
                    elif rec_bj['hasil'] == 'kalah':
                        delta_est = -bet_eff
                    else:
                        delta_est = 0
                    self._perbarui_saldo_ronde(s, saldo_teks, delta_est)

                    if rec_bj['hasil'] in ('menang', 'blackjack'):
                        s['menang'] += 1
                    elif rec_bj['hasil'] == 'kalah':
                        s['kalah'] += 1
                    else:
                        s['seri'] += 1
                    s['ronde_selesai'] += 1
                    s['updated_at'] = kini

                    self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini)
                    owner_dm = s['owner_dm_pending']
                    s['owner_dm_pending'] = ''
                    return {
                        'handled': True,
                        'owner_dm': owner_dm,
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }

                # 4b. Pesan tangan aktif (tengah ronde -> pilih /hit, /stand, atau /double)
                if hand is not None:
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None
                    can_dbl = bool(hand['num_cards'] <= 2 and s['hand_steps'] == 0 and s['saldo'] >= s['current_bet'] * 2)
                    dec_bj = keputusan_blackjack(
                        hand['player_total'],
                        hand['dealer_upcard'],
                        is_soft=hand['is_soft'],
                        num_cards=hand['num_cards'],
                        can_double=can_dbl,
                        db=self.db,
                        chat_id=s['sumber_chat_id'] or s['chat_id'],
                        pengirim=s['bot_sender'],
                        prefix_cmd=s['prefix_cmd'],
                        cmd_hit=s['cmd_hit'],
                        cmd_stand=s['cmd_stand'],
                        cmd_double=s['cmd_double'],
                    )
                    s['last_action'] = dec_bj['aksi']
                    s['hand_steps'] += 1
                    s['last_decision_note'] = (
                        f'{dec_bj["command"]} ({"Soft" if hand["is_soft"] else "Hard"} '
                        f'{hand["player_total"]} vs {hand["dealer_upcard"]}, EV {dec_bj["ev"]["ev_terbaik"]:+.3f})'
                    )
                    s['state'] = 'QUEUED_BJ_ACTION'
                    s['pending_action'] = {
                        'chat_id': s['chat_id'],
                        'text': dec_bj['command'],
                        'reply_msg_key': msg_key if s['reply_to_bot'] else None,
                        'execute_after': kini + self._jeda_acak(s, skala=0.65),
                        'next_state': 'IN_BJ_HAND',
                        'dry_run': False,
                    }
                    s['updated_at'] = kini
                    return {
                        'handled': True,
                        'decision': dec_bj['command'],
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }

                # Jika pesan dari bot_sender jelas tapi gagal diparse 3x beruntun -> fail-safe stop
                if s['bot_sender']:
                    s['parse_errors'] += 1
                    if s['parse_errors'] >= 3:
                        rekap = self._hentikan_internal(
                            s,
                            '3x pesan bot teman tidak dikenali formatnya (fail-safe). Jalankan `/gm scan` untuk kalibrasi format bot.',
                            kini,
                        )
                        s['owner_dm_pending'] = ''
                        return {
                            'handled': True,
                            'owner_dm': rekap,
                            'active_groups': self.grup_aktif(),
                            'game_session_active': self.ada_sesi_aktif(),
                        }

            return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}


# ---------------------------------------------------------------------------
# 4. Parser Perintah Ringkas `/gm` / `/game` / `/auto` & `/stopgame`
# ---------------------------------------------------------------------------
def _parse_kv_tokens(teks):
    """Parse pasangan key=value serta argumen posisional bertanda kutip dari `/gm` / `/game`."""
    hasil = {}
    sisa = []
    pola = r'([a-zA-Z0-9_]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|(\S+))|"([^"]*)"|\'([^\']*)\'|(\S+)'
    for m in re.finditer(pola, str(teks or '')):
        if m.group(1):
            k = m.group(1).strip().lower()
            v = m.group(2) if m.group(2) is not None else (m.group(3) if m.group(3) is not None else m.group(4))
            hasil[k] = str(v or '').strip()
        else:
            pos_v = m.group(5) if m.group(5) is not None else (m.group(6) if m.group(6) is not None else m.group(7))
            if pos_v is not None and str(pos_v).strip():
                sisa.append(str(pos_v).strip())
    return hasil, sisa


def _parse_angka_singkat(tok):
    """Parse angka singkat ('100', '10rb', '2.5k', '1jt') -> int > 0 atau None."""
    m = re.fullmatch(r'([0-9]+(?:[.,][0-9]+)?)\s*(rb|ribu|k|jt|juta|m)?', str(tok or '').strip(), re.IGNORECASE)
    if not m:
        return None
    val = parse_nominal_koin(m.group(1), m.group(2) or '')
    return val if (val is not None and val > 0) else None


def _parse_opsi_autoplay(teks):
    """Parse opsi bebas urutan tanpa wajib `key=`:
    mendukung `dry`, `bias`, `reply`, `20x`, `100-500`, `-2rb` (SL), `+5rb` (TP),
    `sl 2rb`, `tp 5rb`, `modal 10rb`, `bet 200`, `@BotTeman`, angka polos, dan `key=value` lama.
    """
    kv, pos = _parse_kv_tokens(teks)
    opsi = {
        'grup': kv.get('grup') or kv.get('chat') or '',
        'sumber': kv.get('sumber') or '',
        'bot': kv.get('bot') or '',
        'prefix': kv.get('prefix') or '',
        'cmd_saldo': kv.get('saldo_cmd') or kv.get('cmd_saldo') or '',
        'modal': _parse_angka_singkat(kv.get('modal') or kv.get('saldo')) if (kv.get('modal') or kv.get('saldo')) else None,
        'min_bet': _parse_angka_singkat(kv.get('min') or kv.get('bet')) if (kv.get('min') or kv.get('bet')) else None,
        'max_bet': _parse_angka_singkat(kv.get('max')) if kv.get('max') else None,
        'sl': _parse_angka_singkat(kv.get('sl') or kv.get('stoploss')) if (kv.get('sl') or kv.get('stoploss')) else None,
        'tp': _parse_angka_singkat(kv.get('tp') or kv.get('takeprofit')) if (kv.get('tp') or kv.get('takeprofit')) else None,
        'ronde': int(kv['ronde']) if kv.get('ronde', '').isdigit() else (int(kv['max_ronde']) if kv.get('max_ronde', '').isdigit() else None),
        'bias': True if kv.get('bias', '').lower() in ('1', 'true', 'yes', 'ya', 'on') else (False if kv.get('bias', '').lower() in ('0', 'false', 'no', 'off') else None),
        'reply': True if kv.get('reply', '').lower() in ('1', 'true', 'yes', 'ya', 'on') else (False if kv.get('reply', '').lower() in ('0', 'false', 'no', 'off') else None),
        'dry': kv.get('dry', '').lower() in ('1', 'true', 'yes', 'ya', 'on'),
        'delay_min': float(kv['delay_min']) if kv.get('delay_min') else 4.0,
        'delay_max': float(kv['delay_max']) if kv.get('delay_max') else 9.0,
    }

    angka_polos = []
    kata_sisa = []
    i = 0
    while i < len(pos):
        tok = pos[i]
        low = tok.lower()

        if low in ('dry', 'tes', 'test', 'simulasi', 'sim'):
            opsi['dry'] = True
            i += 1
            continue
        if low in ('live', 'asli'):
            opsi['dry'] = False
            i += 1
            continue
        if low in ('bias', 'bias_only'):
            opsi['bias'] = True
            i += 1
            continue
        if low in ('nobias', 'bebas'):
            opsi['bias'] = False
            i += 1
            continue
        if low in ('reply', 'quote'):
            opsi['reply'] = True
            i += 1
            continue
        if low in ('noreply', 'noquote'):
            opsi['reply'] = False
            i += 1
            continue

        # Pasangan kata kunci tanpa '=' (mis. "sl 2rb", "tp 5rb", "modal 10rb", "bet 200", "bot BotTeman")
        if low in ('sl', 'stoploss', 'tp', 'takeprofit', 'modal', 'saldo', 'bet', 'min', 'max', 'ronde', 'bot', 'grup', 'sumber', 'prefix', 'saldo_cmd') and i + 1 < len(pos):
            nxt = pos[i + 1]
            if low in ('sl', 'stoploss'):
                v = _parse_angka_singkat(nxt.lstrip('-'))
                if v:
                    opsi['sl'] = v
            elif low in ('tp', 'takeprofit'):
                v = _parse_angka_singkat(nxt.lstrip('+'))
                if v:
                    opsi['tp'] = v
            elif low in ('modal', 'saldo'):
                v = _parse_angka_singkat(nxt)
                if v:
                    opsi['modal'] = v
            elif low in ('bet', 'min'):
                v = _parse_angka_singkat(nxt)
                if v:
                    opsi['min_bet'] = v
            elif low == 'max':
                v = _parse_angka_singkat(nxt)
                if v:
                    opsi['max_bet'] = v
            elif low == 'ronde':
                m_r = re.fullmatch(r'(\d+)[xr]?', nxt, re.IGNORECASE)
                if m_r:
                    opsi['ronde'] = int(m_r.group(1))
            elif low == 'bot':
                opsi['bot'] = nxt.lstrip('@')
            elif low == 'grup':
                opsi['grup'] = nxt
            elif low == 'sumber':
                opsi['sumber'] = nxt
            elif low == 'prefix':
                opsi['prefix'] = nxt
            elif low == 'saldo_cmd':
                opsi['cmd_saldo'] = nxt.lstrip('/.!#')
            i += 2
            continue

        # @NamaBot
        if tok.startswith('@') and len(tok) > 1:
            opsi['bot'] = tok[1:].strip()
            i += 1
            continue

        # Rentang bet: 100-500 atau 1rb-5rb
        m_rng = re.fullmatch(r'([0-9]+(?:[.,][0-9]+)?(?:rb|ribu|k|jt|m)?)\s*-\s*([0-9]+(?:[.,][0-9]+)?(?:rb|ribu|k|jt|m)?)', tok, re.IGNORECASE)
        if m_rng:
            v1 = _parse_angka_singkat(m_rng.group(1))
            v2 = _parse_angka_singkat(m_rng.group(2))
            if v1 and v2:
                opsi['min_bet'] = min(v1, v2)
                opsi['max_bet'] = max(v1, v2)
                i += 1
                continue

        # Jumlah ronde: 20x / 20r / 20ronde
        m_rnd = re.fullmatch(r'(\d+)\s*(?:x|r|ronde|round)', low)
        if m_rnd:
            opsi['ronde'] = int(m_rnd.group(1))
            i += 1
            continue

        # Stop-Loss / Take-Profit bertanda: -2rb / +5rb
        if tok.startswith('-') and len(tok) > 1:
            v = _parse_angka_singkat(tok[1:])
            if v:
                opsi['sl'] = v
                i += 1
                continue
        if tok.startswith('+') and len(tok) > 1:
            v = _parse_angka_singkat(tok[1:])
            if v:
                opsi['tp'] = v
                i += 1
                continue

        # Angka polos (mis. 100, 10rb, 50k)
        v_num = _parse_angka_singkat(tok)
        if v_num is not None:
            angka_polos.append(v_num)
            i += 1
            continue

        kata_sisa.append(tok)
        i += 1

    # Petakan angka polos secara intuitif
    if len(angka_polos) == 1:
        v = angka_polos[0]
        if v < 2000 and opsi['min_bet'] is None:
            opsi['min_bet'] = v
        elif opsi['modal'] is None:
            opsi['modal'] = v
        elif opsi['min_bet'] is None:
            opsi['min_bet'] = v
    elif len(angka_polos) == 2:
        a, b = angka_polos
        if a >= 2000 and b < a and opsi['modal'] is None and opsi['min_bet'] is None:
            opsi['modal'] = a
            opsi['min_bet'] = b
        else:
            if opsi['min_bet'] is None:
                opsi['min_bet'] = min(a, b)
            if opsi['max_bet'] is None:
                opsi['max_bet'] = max(a, b)
    elif len(angka_polos) >= 3:
        if opsi['modal'] is None:
            opsi['modal'] = angka_polos[0]
        if opsi['min_bet'] is None:
            opsi['min_bet'] = angka_polos[1]
        if opsi['max_bet'] is None:
            opsi['max_bet'] = angka_polos[2]

    if kata_sisa and not opsi['grup']:
        opsi['grup_kandidat'] = ' '.join(kata_sisa).strip()
    else:
        opsi['grup_kandidat'] = ''
    return opsi


def jalankan_perintah_game_lokal(
    manager,
    db,
    teks_perintah,
    *,
    chat_id='',
    is_group=False,
    bot_phone='',
    bot_lid='',
    sender_name='',
):
    """Jalankan seluruh perintah game & intel grup (`/gm`, `/game`, `/auto`, `/stopgame`, `/stopauto`)."""
    raw = str(teks_perintah or '').strip()
    if re.fullmatch(r'/(?:stopgame|stopauto)(?:@\S+)?', raw, re.IGNORECASE):
        return manager.hentikan_sesi(chat_id=chat_id if is_group else '')

    m = re.match(r'^/(?:gm|game|auto)(?:@\S+)?(?:\s+([\s\S]+))?$', raw, re.IGNORECASE)
    if not m:
        return {'ok': False, 'teks': '⚠️ Format tidak dikenal. Ketik `/gm` untuk melihat panduan singkat.'}

    arg = (m.group(1) or '').strip()
    if not arg or arg.lower() in ('help', 'bantuan'):
        ai_stat = 'aktif' if ai_parser_tersedia() else 'nonaktif (opsional)'
        return {
            'ok': True,
            'teks': (
                '🎮 *Panduan Cepat Auto-Play & Intel Grup (`/gm` atau `/game`):*\n'
                '_(Tanpa ribet nulis `grup=`, `modal=`, atau `bot=` — semua auto-detect!)_\n\n'
                '🚀 *Mulai Auto-Play LIVE:*\n'
                '• `/gm rl` — langsung main *Roulette* (auto saldo, auto bot, auto bet/SL/TP)\n'
                '• `/gm bj` — langsung main *Blackjack* (Exact Basic Strategy + kalibrasi dealer)\n'
                '• Opsi singkat bebas urutan: `dry` (simulasi), `bias`, `reply`, `20x` (ronde), `100-500` (bet), `10rb` (modal), `-2rb` (SL), `+5rb` (TP)\n'
                '  _Contoh: `/gm rl 100-500 30x` · `/gm bj 200 dry` · `/gm rl bias`_\n'
                '• `/gm status` — pantau ronde, saldo live, & P/L\n'
                '• `/gm stop` atau `/stopgame` — hentikan sesi seketika\n\n'
                '📡 *Ekstrak Info Grup Otomatis:*\n'
                '• `/gm info` — ringkasan bot game, saldo pemain, top pemenang, & 5 hasil terakhir\n'
                '• `/gm saldo [nama]` — cek sisa saldo semua pemain & bot kita di grup\n'
                '• `/gm menang [n]` (alias `/gm lb`) — leaderboard pemenang, win streak, & hasil terakhir\n'
                '• `/gm scan` — kalibrasi format bot game teman otomatis _(AI parser: ' + ai_stat + ')_\n\n'
                '📊 *Statistik, Saran & Utilitas:*\n'
                '• `/gm stats [rl|bj|umum|chat]` — distribusi, streak, Markov, & uji RNG\n'
                '• `/gm saran [rl | bj A 6 vs 6]` — saran keputusan lokal *(bisa juga `/gm bj A 6 vs 6`)*\n'
                '• `/gm cari <kata>` · `/gm pola <regex>` — intip teks mentah / hitung pola kustom\n'
                '• `/gm set [opsi|reset]` — lihat/simpan pengaturan bawaan grup ini\n'
                '• `/gm arsip` & `/gm pilih <grup>` *(DM)* · Kirim `.txt` Export Chat WA ke DM untuk impor massal'
            ),
            'active_groups': manager.grup_aktif(),
            'game_session_active': manager.ada_sesi_aktif(),
        }

    parts = arg.split(None, 1)
    sub = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ''

    def _pilih_cid(target_q='', wajib_live=False):
        if is_group:
            if target_q and target_q != chat_id:
                # Izinkan jika user menyebut nama grup ini sendiri
                nama_kini = ''
                for item in db.daftar_chat_tersimpan(limit=50):
                    if item['chat_id'] == chat_id:
                        nama_kini = item.get('chat_name') or ''
                        break
                if nama_kini and target_q.lower() in nama_kini.lower():
                    return chat_id, nama_kini
                raise ValueError('Di dalam grup, perintah `/gm` otomatis memakai grup ini saja.')
            for item in db.daftar_chat_tersimpan(limit=50):
                if item['chat_id'] == chat_id:
                    return chat_id, item.get('chat_name') or ''
            return chat_id, ''

        # Di DM: target eksplisit -> target tersimpan (/gm pilih) -> sesi aktif -> 1 grup tunggal -> grup live paling aktif
        if target_q:
            cid_r, nm_r = db.resolusi_chat_id(target_q)
            if cid_r:
                if not wajib_live or cid_r.endswith('@g.us'):
                    return cid_r, nm_r
                raise ValueError(f'"{nm_r or cid_r}" adalah arsip impor, bukan grup live. Jalankan dari grup target atau pilih grup live via `/gm arsip`.')
            if wajib_live and target_q.endswith('@g.us'):
                return target_q, ''
            raise ValueError(f'Arsip grup "{target_q}" tidak ditemukan. Cek daftar via `/gm arsip`.')

        semua = db.daftar_chat_tersimpan(limit=50)
        peta_nama = {c['chat_id']: (c.get('chat_name') or '') for c in semua}

        aktif_g = manager.grup_aktif()
        if aktif_g:
            return aktif_g[0], peta_nama.get(aktif_g[0], '')

        dm_pref = manager.target_dm_terakhir()
        if dm_pref and (not wajib_live or dm_pref.endswith('@g.us')):
            if dm_pref in peta_nama or dm_pref.endswith('@g.us'):
                return dm_pref, peta_nama.get(dm_pref, '')

        if wajib_live:
            live_g = [c for c in semua if str(c['chat_id']).endswith('@g.us')]
            if len(live_g) == 1:
                return live_g[0]['chat_id'], live_g[0].get('chat_name') or ''
            if len(live_g) > 1:
                # Pilih grup live dengan pesan terbanyak otomatis jika sebelumnya sudah terkalibrasi
                for c in live_g:
                    if hasattr(db, 'baca_pref_game') and db.baca_pref_game(c['chat_id']):
                        return c['chat_id'], c.get('chat_name') or ''
                daftar = ', '.join(f'`{c.get("chat_name") or c["chat_id"]}`' for c in live_g[:5])
                raise ValueError(f'Ada {len(live_g)} grup live ({daftar}). Pilih dulu pakai `/gm pilih <nama>` atau jalankan langsung di grup target.')
            raise ValueError('Belum ada grup live terekam. Jalankan `/gm rl` atau `/gm bj` langsung di dalam grup target.')

        grup_list = [c for c in semua if c['chat_id'] != chat_id and (c.get('is_group') or str(c['chat_id']).startswith('import:'))]
        if len(grup_list) == 1:
            return grup_list[0]['chat_id'], grup_list[0].get('chat_name') or ''
        if len(grup_list) > 1:
            # Pilih arsip paling aktif pertama agar tetap praktis di DM
            return grup_list[0]['chat_id'], grup_list[0].get('chat_name') or ''
        return chat_id, ''

    # 1. `/gm arsip` & `/gm pilih <grup>` (khusus DM)
    if sub in ('arsip', 'daftar', 'list'):
        if is_group:
            return {'ok': False, 'teks': '🔒 Daftar semua arsip chat hanya bisa dilihat di DM pribadi Owner.'}
        return {
            'ok': True,
            'teks': format_daftar_chat(db),
            'active_groups': manager.grup_aktif(),
            'game_session_active': manager.ada_sesi_aktif(),
        }

    if sub in ('pilih', 'select', 'target'):
        if is_group:
            manager.set_target_dm(chat_id)
            return {'ok': True, 'teks': '✅ Grup ini sudah ditetapkan sebagai target default `/gm` di DM juga.'}
        if not rest:
            return {'ok': False, 'teks': '⚠️ Contoh: `/gm pilih olduj` (cek daftar via `/gm arsip`).'}
        cid_p, nm_p = db.resolusi_chat_id(rest)
        if not cid_p:
            return {'ok': False, 'teks': f'⚠️ Grup "{rest}" tidak ditemukan. Cek `/gm arsip`.'}
        manager.set_target_dm(cid_p)
        return {'ok': True, 'teks': f'✅ Target default DM ditetapkan ke *{nm_p or cid_p}* (`{cid_p}`).'}

    # 2. `/gm scan` — Kalibrasi otomatis format bot teman (lokal + AI ringan)
    if sub in ('scan', 'kalibrasi', 'deteksi', 'detect'):
        kv, pos = _parse_kv_tokens(rest)
        target_g = kv.get('grup') or kv.get('chat') or (' '.join(pos).strip() if pos else '')
        try:
            cid_t, nm_t = _pilih_cid(target_g)
            return kalibrasi_grup(db, cid_t, chat_name=nm_t)
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    # 3. `/gm info`, `/gm saldo`, `/gm menang` — Ekstraksi info grup otomatis
    if sub in ('info', 'ringkasan', 'rekap', 'intel', 'dashboard'):
        kv, pos = _parse_kv_tokens(rest)
        target_g = kv.get('grup') or kv.get('chat') or (' '.join(pos).strip() if pos else '')
        try:
            cid_t, nm_t = _pilih_cid(target_g)
            intel = ekstrak_intel_grup(
                db,
                cid_t,
                bot_sender=kv.get('bot') or '',
                bot_phone=bot_phone,
                bot_lid=bot_lid,
            )
            return {'ok': True, 'teks': format_info_grup(intel, nm_t or cid_t)}
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    if sub in ('saldo', 'koin', 'bal', 'balance', 'dompet', 'uang'):
        kv, pos = _parse_kv_tokens(rest)
        target_g = kv.get('grup') or kv.get('chat') or ''
        filter_nm = kv.get('nama') or kv.get('pemain') or (' '.join(pos).strip() if pos else '')
        try:
            cid_t, nm_t = _pilih_cid(target_g)
            intel = ekstrak_intel_grup(
                db,
                cid_t,
                bot_sender=kv.get('bot') or '',
                bot_phone=bot_phone,
                bot_lid=bot_lid,
            )
            return {'ok': True, 'teks': format_saldo_grup(intel, nm_t or cid_t, filter_nama=filter_nm)}
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    if sub in ('menang', 'pemenang', 'winner', 'winners', 'lb', 'leaderboard', 'top', 'hasil', 'riwayat'):
        kv, pos = _parse_kv_tokens(rest)
        target_g = kv.get('grup') or kv.get('chat') or ''
        limit_n = int(kv.get('n') or kv.get('limit') or 10)
        if pos and pos[0].isdigit():
            limit_n = int(pos[0])
            if len(pos) > 1 and not target_g:
                target_g = ' '.join(pos[1:]).strip()
        elif pos and not target_g:
            target_g = ' '.join(pos).strip()
        try:
            cid_t, nm_t = _pilih_cid(target_g)
            intel = ekstrak_intel_grup(
                db,
                cid_t,
                bot_sender=kv.get('bot') or '',
                bot_phone=bot_phone,
                bot_lid=bot_lid,
            )
            return {'ok': True, 'teks': format_pemenang_grup(intel, nm_t or cid_t, limit=limit_n)}
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    # 4. `/gm set` — Lihat / ubah / reset preferensi default grup ini
    if sub in ('set', 'cfg', 'config', 'setting'):
        try:
            cid_t, nm_t = _pilih_cid('')
            pref = db.baca_pref_game(cid_t) if hasattr(db, 'baca_pref_game') else {}
            if not rest:
                if not pref:
                    return {
                        'ok': True,
                        'teks': (
                            f'⚙️ *Pengaturan Grup ({nm_t or cid_t}):* _(belum ada override manual — memakai auto-detect)_\n'
                            f'• AI Parser: `{info_provider_ai()}`\n'
                            '• Jalankan `/gm scan` untuk kalibrasi otomatis, atau `/gm set bot NamaBot bet 100 ronde 20 saldo_cmd bal`'
                        ),
                    }
                baris_p = [f'⚙️ *Pengaturan Tersimpan — {nm_t or cid_t}*']
                for k, v in pref.items():
                    if v not in ('', None):
                        baris_p.append(f'• `{k}`: `{v}`')
                baris_p.append('\n_Ketik `/gm set reset` untuk menghapus pengaturan grup ini._')
                return {'ok': True, 'teks': '\n'.join(baris_p)}
            if rest.lower() in ('reset', 'hapus', 'clear'):
                if hasattr(db, 'simpan_pref_game'):
                    db.simpan_pref_game(cid_t, {})
                return {'ok': True, 'teks': f'✅ Pengaturan grup *{nm_t or cid_t}* direset ke auto-detect.'}
            opsi = _parse_opsi_autoplay(rest)
            if opsi['bot']:
                pref['bot_sender'] = opsi['bot']
            if opsi['prefix']:
                pref['prefix'] = opsi['prefix']
            if opsi['cmd_saldo']:
                pref['cmd_saldo'] = opsi['cmd_saldo']
            if opsi['modal'] is not None:
                pref['modal_awal'] = opsi['modal']
            if opsi['min_bet'] is not None:
                pref['min_bet'] = opsi['min_bet']
            if opsi['max_bet'] is not None:
                pref['max_bet'] = opsi['max_bet']
            if opsi['ronde'] is not None:
                pref['max_ronde'] = opsi['ronde']
            if opsi['reply'] is not None:
                pref['reply_to_bot'] = opsi['reply']
            if opsi['bias'] is not None:
                pref['hanya_saat_bias'] = opsi['bias']
            if hasattr(db, 'simpan_pref_game'):
                db.simpan_pref_game(cid_t, pref)
            return {'ok': True, 'teks': f'✅ Pengaturan grup *{nm_t or cid_t}* disimpan! Ketik `/gm set` untuk melihat detail.'}
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    # 5. `/gm stats`, `/gm cari`, `/gm pola`
    if sub in ('stats', 'statistik', 'analisis', 'analisa'):
        sp = rest.split(None, 1) if rest else []
        jenis = sp[0].lower() if sp else 'roulette'
        arg_s = sp[1].strip() if len(sp) > 1 else ''
        if jenis not in ('roulette', 'rolet', 'rl', 'bj', 'blackjack', 'umum', 'chat', 'aktivitas'):
            arg_s = rest
            jenis = 'roulette'
        kv, pos = _parse_kv_tokens(arg_s)
        target_g = kv.get('grup') or kv.get('chat') or (' '.join(pos).strip() if pos else '')
        try:
            cid_t, nm_t = _pilih_cid(target_g)
            pref = db.baca_pref_game(cid_t) if hasattr(db, 'baca_pref_game') else {}
            bot_q = kv.get('bot') or kv.get('pengirim') or str(pref.get('bot_sender') or '')
            if jenis in ('chat', 'aktivitas'):
                teks_st = ringkas_statistik_arsip(
                    db,
                    cid_t,
                    chat_name=nm_t,
                    pengirim=bot_q,
                    dari_ts=kv.get('dari') or '',
                    sampai_ts=kv.get('sampai') or '',
                )
            else:
                g_norm = 'blackjack' if jenis in ('bj', 'blackjack') else ('umum' if jenis == 'umum' else 'roulette')
                cre_kal = pref.get('regex_bj', '') if g_norm == 'blackjack' else (pref.get('regex_roulette', '') if g_norm == 'roulette' else '')
                teks_st = analisis_game_arsip(
                    db,
                    cid_t,
                    game=g_norm,
                    chat_name=nm_t,
                    pengirim=bot_q,
                    dari_ts=kv.get('dari') or '',
                    sampai_ts=kv.get('sampai') or '',
                    batas_ronde=int(kv.get('batas') or 50000),
                    custom_regex=kv.get('regex') or cre_kal or '',
                )
            return {'ok': True, 'teks': teks_st}
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    if sub == 'cari':
        kv, pos = _parse_kv_tokens(rest)
        target_g = kv.get('grup') or kv.get('chat') or ''
        kata_q = kv.get('kata') or kv.get('q') or (' '.join(pos).strip() if pos else '')
        try:
            cid_t, nm_t = _pilih_cid(target_g)
            teks_c = cari_sampel_arsip(
                db,
                cid_t,
                chat_name=nm_t,
                kata_kunci=kata_q,
                regex=kv.get('regex') or '',
                pengirim=kv.get('bot') or kv.get('pengirim') or '',
                dari_ts=kv.get('dari') or '',
                sampai_ts=kv.get('sampai') or '',
                batas_sampel=int(kv.get('n') or kv.get('limit') or 15),
            )
            return {'ok': True, 'teks': teks_c}
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    if sub == 'pola':
        kv, pos = _parse_kv_tokens(rest)
        target_g = kv.get('grup') or kv.get('chat') or ''
        regex_q = kv.get('regex') or (' '.join(pos).strip() if pos else '')
        try:
            cid_t, nm_t = _pilih_cid(target_g)
            teks_p = hitung_pola_arsip(
                db,
                cid_t,
                chat_name=nm_t,
                kata_kunci=kv.get('kata') or '',
                extract_regex=regex_q,
                pengirim=kv.get('bot') or kv.get('pengirim') or '',
                dari_ts=kv.get('dari') or '',
                sampai_ts=kv.get('sampai') or '',
            )
            return {'ok': True, 'teks': teks_p}
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    # 6. `/gm status` & `/gm stop`
    if sub == 'status':
        return {
            'ok': True,
            'teks': manager.status_ringkas(chat_id=chat_id if is_group else ''),
            'active_groups': manager.grup_aktif(),
            'game_session_active': manager.ada_sesi_aktif(),
        }

    if sub in ('stop', 'berhenti', 'off'):
        return manager.hentikan_sesi(chat_id=chat_id if is_group else '')

    # Helper menjalankan saran Blackjack manual
    def _jalankan_saran_bj(arg_kartu):
        kv, _ = _parse_kv_tokens(arg_kartu)
        teks_kartu = re.sub(r'\b(?:grup|chat|bot|double)\s*=\s*(?:"[^"]*"|\'[^\']*\'|\S+)', '', arg_kartu, flags=re.IGNORECASE).strip()
        p_tot, is_soft, num_c, d_up = parse_input_manual_bj(teks_kartu)
        cid_t = ''
        if kv.get('grup') or kv.get('chat'):
            cid_t, _ = _pilih_cid(kv.get('grup') or kv.get('chat'))
        elif is_group:
            cid_t = chat_id
        else:
            try:
                cid_t, _ = _pilih_cid('')
            except ValueError:
                cid_t = ''
        pref = db.baca_pref_game(cid_t) if (cid_t and hasattr(db, 'baca_pref_game')) else {}
        can_dbl = kv.get('double', 'true').lower() not in ('0', 'false', 'no', 'off')
        dec = keputusan_blackjack(
            p_tot,
            d_up,
            is_soft=is_soft,
            num_cards=num_c,
            can_double=can_dbl,
            db=db,
            chat_id=cid_t,
            pengirim=kv.get('bot') or str(pref.get('bot_sender') or ''),
        )
        return {'ok': True, 'teks': dec['ringkasan'], 'decision': dec}

    # 7. `/gm saran` (default: roulette untuk grup ini)
    if sub in ('saran', 'advise', 'cek'):
        if not rest:
            sp = ['roulette']
        else:
            sp = rest.split(None, 1)
        jenis = sp[0].lower()
        arg_j = sp[1].strip() if len(sp) > 1 else ''
        if jenis not in ('roulette', 'rolet', 'rl', 'bj', 'blackjack'):
            # Jika langsung tulis `/gm saran A 6 vs 6` -> BJ; selainnya -> Roulette
            if re.search(r'\bvs\b', rest, re.IGNORECASE):
                jenis = 'bj'
                arg_j = rest
            else:
                jenis = 'roulette'
                arg_j = rest
        try:
            if jenis in ('bj', 'blackjack'):
                return _jalankan_saran_bj(arg_j)
            opsi = _parse_opsi_autoplay(arg_j)
            target_g = opsi['grup'] or opsi['grup_kandidat']
            cid_t, _ = _pilih_cid(target_g)
            pref = db.baca_pref_game(cid_t) if hasattr(db, 'baca_pref_game') else {}
            intel = ekstrak_intel_grup(db, cid_t, bot_sender=opsi['bot'], bot_phone=bot_phone, bot_lid=bot_lid, batas=3000, izinkan_ai_fallback=False)
            saldo_ref = opsi['modal'] or (intel['saldo_bot_kita']['saldo'] if intel.get('saldo_bot_kita') else 10000)
            mn_b = opsi['min_bet'] or _hitung_bet_otomatis(saldo_ref)
            mx_b = opsi['max_bet'] or max(500, mn_b * 5)
            dec = keputusan_roulette(
                db,
                cid_t,
                saldo=saldo_ref,
                min_bet=mn_b,
                max_bet=mx_b,
                pengirim=opsi['bot'] or str(pref.get('bot_sender') or '') or intel.get('bot_terdeteksi') or '',
                hanya_saat_bias=bool(opsi['bias']),
            )
            return {'ok': True, 'teks': dec['ringkasan'], 'decision': dec}
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    # 8. Mulai Auto-Play langsung via `/gm rl ...`, `/gm bj ...`, atau `/gm start rl|bj ...`
    if sub in ('rl', 'roulette', 'rolet', 'bj', 'blackjack', 'start', 'mulai', 'auto'):
        if sub in ('start', 'mulai', 'auto'):
            if not rest:
                return {'ok': False, 'teks': '⚠️ Cukup ketik `/gm rl` (Roulette) atau `/gm bj` (Blackjack)!'}
            sp = rest.split(None, 1)
            jenis = sp[0].lower()
            arg_play = sp[1].strip() if len(sp) > 1 else ''
        else:
            jenis = sub
            arg_play = rest

        # Shortcut super natural: `/gm bj A 6 vs 6` -> saran keputusan BJ!
        if jenis in ('bj', 'blackjack') and re.search(r'\bvs\b', arg_play, re.IGNORECASE):
            try:
                return _jalankan_saran_bj(arg_play)
            except ValueError as e:
                return {'ok': False, 'teks': f'⚠️ {e}'}

        opsi = _parse_opsi_autoplay(arg_play)
        try:
            q_grup = opsi['grup'] or (opsi['grup_kandidat'] if not is_group else '')
            target_cid, target_name = _pilih_cid(q_grup, wajib_live=True)
            sumber_cid = ''
            if opsi['sumber']:
                s_cid, _ = db.resolusi_chat_id(opsi['sumber'])
                if s_cid:
                    sumber_cid = s_cid

            return manager.mulai_sesi(
                target_cid,
                game=jenis,
                chat_name=target_name,
                sumber_chat_id=sumber_cid,
                modal_awal=opsi['modal'],
                min_bet=opsi['min_bet'],
                max_bet=opsi['max_bet'],
                stop_loss=opsi['sl'],
                take_profit=opsi['tp'],
                max_ronde=opsi['ronde'],
                hanya_saat_bias=opsi['bias'],
                bot_sender=opsi['bot'],
                reply_to_bot=opsi['reply'],
                delay_min=opsi['delay_min'],
                delay_max=opsi['delay_max'],
                mode='dry_run' if opsi['dry'] else 'auto',
                prefix_cmd=opsi['prefix'],
                cmd_saldo=opsi['cmd_saldo'],
                bot_phone=bot_phone,
                bot_lid=bot_lid,
            )
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    return {'ok': False, 'teks': f'⚠️ Perintah `/gm {sub}` tidak dikenal. Ketik `/gm` untuk melihat daftar perintah singkat.'}

