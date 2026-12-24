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
    _ekstrak_baris_multiplayer,
    _ekstrak_blok_pemain_sunday,
    ekstrak_delta_koin,
    ekstrak_intel_grup,
    ekstrak_saldo_teks,
    format_info_grup,
    format_pemenang_grup,
    format_rekor_saldo_grup,
    format_saldo_grup,
    format_streak_grup,
    format_wr_grup,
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
    deteksi_lobby_roulette,
    deteksi_lobby_togel,
    format_daftar_chat,
    hitung_pola_arsip,
    kompilasi_regex_aman,
    ringkas_statistik_arsip,
)
from game_engine.togel_engine import (
    _ekstrak_ronde_togel,
    keputusan_togel,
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
    r'(?:(10|[2-9]|[AJQK])\s*[♠♥♦♣♤♡♢♧❤]\ufe0f?|[♠♥♦♣♤♡♢♧❤]\ufe0f?\s*(10|[2-9]|[AJQK]))',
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
# 1. Blackjack Exact Local DP EV Solver (52-Card Composition + Peek + Goal-Aware, < 1 ms)
# ---------------------------------------------------------------------------
_NILAI_KARTU_DEK = (2, 3, 4, 5, 6, 7, 8, 9, 10, 11)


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


def _peluang_kartu_dari_dek(kartu_terlihat=None, jumlah_dek=1):
    """Hitung bobot peluang sisa kartu 52-dek setelah mengeluarkan kartu yang sudah terlihat di meja."""
    if not kartu_terlihat:
        return _PELUANG_KARTU_BJ
    n_dek = max(1, int(jumlah_dek or 1))
    sisa = {v: (16 if v == 10 else 4) * n_dek for v in _NILAI_KARTU_DEK}
    for c in kartu_terlihat:
        try:
            ci = int(c)
        except (TypeError, ValueError):
            continue
        cv = 11 if ci in (1, 11) else max(2, min(10, ci))
        if sisa.get(cv, 0) > 0:
            sisa[cv] -= 1
    total_sisa = sum(sisa.values())
    if total_sisa <= 0:
        return _PELUANG_KARTU_BJ
    return tuple((v, sisa[v] / float(total_sisa)) for v in _NILAI_KARTU_DEK if sisa[v] > 0)


def _distribusi_dealer_komposisi(upcard, probs_kartu, hit_soft_17=False, dealer_peek=True):
    """Distribusi probabilitas eksak skor akhir dealer (17..21, bust) memakai bobot dek & koreksi Dealer-Peek."""
    up = max(2, min(11, int(upcard)))
    memo_d = {}

    def _rec(total, is_soft):
        k = (total, bool(is_soft))
        if k in memo_d:
            return memo_d[k]
        if total > 21:
            return (0.0, 0.0, 0.0, 0.0, 0.0, 1.0)  # (17, 18, 19, 20, 21, bust)
        if total > 17 or (total == 17 and (not is_soft or not hit_soft_17)):
            idx = total - 17
            res = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            res[idx] = 1.0
            tup = tuple(res)
            memo_d[k] = tup
            return tup
        acc = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        for c, prob in probs_kartu:
            nt, ns = _tambah_kartu_bj(total, is_soft, c)
            sub = _rec(nt, ns)
            for i in range(6):
                acc[i] += prob * sub[i]
        tup = tuple(acc)
        memo_d[k] = tup
        return tup

    # Dealer-Peek Conditioning: jika bot mengecek Blackjack dealer di awal ronde & ronde masih berlanjut,
    # kartu tertutup dealer pada upcard 10 dipastikan BUKAN Ace (11), dan pada upcard A dipastikan BUKAN 10.
    if dealer_peek and up in (10, 11):
        larang = 11 if up == 10 else 10
        boleh = [(c, p) for c, p in probs_kartu if c != larang]
        tot_p = sum(p for _, p in boleh)
        if tot_p > 1e-9:
            acc = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            for c, p in boleh:
                nt, ns = _tambah_kartu_bj(up, up == 11, c)
                sub = _rec(nt, ns)
                w = p / tot_p
                for i in range(6):
                    acc[i] += w * sub[i]
            return tuple(acc)

    return _rec(up, up == 11)


@lru_cache(maxsize=256)
def _distribusi_dealer_teori(upcard, hit_soft_17=False, dealer_peek=True):
    """Distribusi probabilitas eksak skor akhir dealer (17..21, bust) dari kartu terbuka 2..11."""
    return _distribusi_dealer_komposisi(upcard, _PELUANG_KARTU_BJ, hit_soft_17=hit_soft_17, dealer_peek=dealer_peek)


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


def _hitung_ev_split_blackjack(
    pair_card,
    dealer_upcard,
    *,
    can_das=True,
    hit_soft_17=False,
    bust_scale=1.0,
    dealer_peek=True,
    split_aces_one_card=False,
):
    """Hitung EV eksak `/split` (2 tangan) memakai 52-Card Composition DP + DAS + Dealer-Peek."""
    pc = max(2, min(11, int(pair_card)))
    up = max(2, min(11, int(dealer_upcard)))
    probs_next = _peluang_kartu_dari_dek([pc, pc, up], jumlah_dek=1)
    ev_1_tangan = 0.0
    for c_next, prob in probs_next:
        nt, ns = _tambah_kartu_bj(pc, pc == 11, c_next)
        res_sub = _hitung_ev_blackjack(
            nt,
            ns,
            up,
            can_double=(False if (pc == 11 and split_aces_one_card) else bool(can_das)),
            hit_soft_17=hit_soft_17,
            bust_scale=bust_scale,
            player_cards=[pc, c_next],
            extra_removed_cards=[pc],
            dealer_peek=dealer_peek,
            can_split=False,
        )
        ev_1_tangan += prob * (res_sub['ev_stand'] if (pc == 11 and split_aces_one_card) else res_sub['ev_terbaik'])
    return 2.0 * ev_1_tangan


def _hitung_ev_blackjack(
    player_total,
    is_soft,
    dealer_upcard,
    *,
    can_double=True,
    can_split=False,
    can_das=True,
    hit_soft_17=False,
    bust_scale=1.0,
    player_cards=None,
    extra_removed_cards=None,
    dealer_peek=True,
    sisa_tp=None,
    sisa_sl=None,
    current_bet=None,
):
    """Hitung EV eksak untuk Stand, Hit, Double, dan Split memakai 52-Card Composition DP, Dealer-Peek, & Goal-Aware Guard."""
    up = max(2, min(11, int(dealer_upcard)))
    kartu_p = [int(c) for c in (player_cards or []) if c is not None]
    kartu_extra = [int(c) for c in (extra_removed_cards or []) if c is not None]
    comp_dep = bool(kartu_p or kartu_extra)
    if comp_dep:
        probs_kartu = _peluang_kartu_dari_dek(kartu_p + kartu_extra + [up], jumlah_dek=1)
        dist_teori = _distribusi_dealer_komposisi(up, probs_kartu, hit_soft_17=hit_soft_17, dealer_peek=dealer_peek)
    else:
        probs_kartu = _PELUANG_KARTU_BJ
        dist_teori = _distribusi_dealer_teori(up, hit_soft_17=hit_soft_17, dealer_peek=dealer_peek)
    dist_d = _kalibrasi_distribusi_dealer(dist_teori, bust_scale=bust_scale)

    memo = {}

    def _ev_stand(t):
        return _ev_stand_dari_dist(t, dist_d)

    def _ev_hit(t, soft):
        kunci = (t, bool(soft))
        if kunci in memo:
            return memo[kunci]
        ev = 0.0
        for c, prob in probs_kartu:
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
    ev_d_eff = None
    double_goal_adjusted = False
    if can_double and player_total < 21:
        pw_d = 0.0
        pl_d = 0.0
        for c, prob in probs_kartu:
            nt, _ = _tambah_kartu_bj(player_total, is_soft, c)
            if nt > 21:
                pl_d += prob
            else:
                pw_c, _, pl_c = _peluang_stand_dari_dist(nt, dist_d)
                pw_d += prob * pw_c
                pl_d += prob * pl_c
        ev_d = 2.0 * (pw_d - pl_d)
        ev_d_eff = ev_d

        # Goal-Aware Double Control:
        # - Dekat Take-Profit (sisa_tp < 2*bet): batasi utilitas upside di sisa_tp/bet agar tidak double berisiko
        #   saat 1 kemenangan biasa sudah langsung menembus target TP!
        # - Dekat Stop-Loss (sisa_sl < 2*bet): beri penalti overshoot SL 1.5x sehingga double tipis (9 vs 2, 11 vs A)
        #   dilewati, namun double monster (11 vs 6, 10 vs 6) tetap diambil!
        if current_bet is not None and float(current_bet) > 0:
            cb = float(current_bet)
            win_u = 2.0
            loss_u = 2.0
            if sisa_tp is not None and 0 < float(sisa_tp) < cb * 2.0:
                win_u = min(2.0, float(sisa_tp) / cb)
                double_goal_adjusted = True
            if sisa_sl is not None and 0 < float(sisa_sl) < cb * 2.0:
                rasio_sl = float(sisa_sl) / cb
                loss_u = rasio_sl + 1.5 * max(0.0, 2.0 - rasio_sl)
                double_goal_adjusted = True
            if double_goal_adjusted:
                ev_d_eff = (pw_d * win_u) - (pl_d * loss_u)

    ev_sp = None
    ev_sp_eff = None
    split_goal_adjusted = False
    if can_split and len(kartu_p) == 2 and kartu_p[0] == kartu_p[1]:
        ev_sp = _hitung_ev_split_blackjack(
            kartu_p[0],
            up,
            can_das=can_das,
            hit_soft_17=hit_soft_17,
            bust_scale=bust_scale,
            dealer_peek=dealer_peek,
        )
        ev_sp_eff = ev_sp
        if current_bet is not None and float(current_bet) > 0:
            cb = float(current_bet)
            penalti_sp = 0.0
            if sisa_tp is not None and 0 < float(sisa_tp) <= cb and ev_sp > 0:
                # 1 kemenangan biasa sudah menembus TP -> kurangi insentif split tipis berisiko 2x
                penalti_sp += 0.12
                split_goal_adjusted = True
            if sisa_sl is not None and 0 < float(sisa_sl) < cb * 2.0:
                # Dekat Stop-Loss -> beri penalti overshoot SL sehingga split tipis (2-2/3-3/4-4) dilewati,
                # namun split krusial (A-A, 8-8) tetap dijalankan!
                penalti_sp += 0.15 * max(0.0, 2.0 - (float(sisa_sl) / cb))
                split_goal_adjusted = True
            if split_goal_adjusted:
                ev_sp_eff = ev_sp - penalti_sp

    p_bust_hit = sum(
        prob for c, prob in probs_kartu
        if _tambah_kartu_bj(player_total, is_soft, c)[0] > 21
    )
    pw_s, pp_s, pl_s = _peluang_stand_dari_dist(player_total, dist_d)

    kandidat = [('stand', ev_s), ('hit', ev_h)]
    if ev_d_eff is not None:
        kandidat.append(('double', ev_d_eff))
    if ev_sp_eff is not None:
        kandidat.append(('split', ev_sp_eff))
    aksi_terbaik, ev_skor = max(kandidat, key=lambda kv: kv[1])
    if aksi_terbaik == 'double':
        ev_terbaik = ev_d
    elif aksi_terbaik == 'split':
        ev_terbaik = ev_sp
    else:
        ev_terbaik = ev_skor
    return {
        'aksi': aksi_terbaik,
        'ev_terbaik': ev_terbaik,
        'ev_stand': ev_s,
        'ev_hit': ev_h,
        'ev_double': ev_d,
        'ev_double_goal': ev_d_eff,
        'ev_split': ev_sp,
        'ev_split_goal': ev_sp_eff,
        'double_goal_adjusted': double_goal_adjusted or split_goal_adjusted,
        'composition_dependent': comp_dep,
        'dealer_peek': bool(dealer_peek),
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
    """Parse pesan kondisi tangan Blackjack aktif (tengah ronde, termasuk mode `/split` 2 tangan) dari bot teman.

    Mengembalikan dict:
      {player_total, is_soft, num_cards, dealer_upcard, can_double_prompt, can_split_prompt,
       in_split, split_hand_idx, raw_player_cards, extra_removed_cards}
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

    # Deteksi mode /split Sunday:
    # "@Ataya, giliran tangan 1\n👉 Tangan 1: K♠️ 5♣️ (15)\nTangan 2: J❤️ 10♦️ (20)\nDealer: 9♠️ (9) + 1 tertutup"
    m_giliran = re.search(r'\bgiliran\s+tangan\s*([12])\b', s, re.IGNORECASE)
    active_split_idx = int(m_giliran.group(1)) if m_giliran else 0
    tangan_split = {}
    tangan_split_marked = 0

    player_info = None
    player_has_suit = False
    dealer_up = None
    dealer_has_suit = False

    for baris in s.splitlines():
        m_sp = re.match(r'^\s*(👉|▶|►|->|•)?\s*tangan\s*([12])\s*:\s*(.+)$', baris.strip(), re.IGNORECASE)
        if m_sp:
            idx_sp = int(m_sp.group(2))
            if m_sp.group(1) and m_sp.group(1).strip() in ('👉', '▶', '►', '->'):
                tangan_split_marked = idx_sp
            info_sp = parse_kartu_dari_segmen(m_sp.group(3))
            if info_sp:
                tangan_split[idx_sp] = info_sp
            continue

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
        # Format bot Sunday: "@Ataya: Q♣ 3♥ (13)" atau "@Ataya 🃏: Q♣ 3♥ (13)" tanpa label "Player:" / "Kamu:"
        if not m_p_line and not m_d_line and not player_has_suit:
            m_at_bj = re.match(r'^\s*@[^:\n]{1,40}\s*:\s*(.+)$', baris.strip())
            if m_at_bj and _POLA_KARTU_SUIT.search(m_at_bj.group(1)):
                info_at = parse_kartu_dari_segmen(m_at_bj.group(1))
                if info_at and 2 <= info_at['total'] <= 21:
                    player_info = info_at
                    player_has_suit = True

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

    in_split = False
    split_hand_idx = 0
    extra_removed_cards = []
    if tangan_split:
        in_split = True
        pilih_idx = tangan_split_marked or active_split_idx or min(tangan_split.keys())
        if pilih_idx in tangan_split and 2 <= tangan_split[pilih_idx]['total'] <= 21:
            player_info = tangan_split[pilih_idx]
            split_hand_idx = pilih_idx
            for idx_other, info_other in tangan_split.items():
                if idx_other != pilih_idx:
                    extra_removed_cards.extend(info_other.get('cards') or [])

    if player_info is None or dealer_up is None:
        return None
    # Pastikan ada konteks blackjack (suit kartu, prompt hit/stand, atau kata blackjack/dealer)
    if not (_POLA_PROMPT_AKSI_BJ.search(s) or re.search(r'(?:blackjack|\bbj\b|dealer|bandar|♠|♥|♦|♣|🃏)', s, re.IGNORECASE)):
        return None

    # Bot seperti Sunday mendukung `/double` pada 2 kartu awal (termasuk setelah `/split` = DAS).
    # Hanya matikan `/double` jika pesan bot secara eksplisit melarang double.
    double_dilarang = bool(
        re.search(
            r'(?:tidak\s+bisa|nggak\s+bisa|gak\s+bisa|tanpa|no|not\s+allowed|disabled)\s+double\b'
            r'|\bdouble\s+(?:tidak\s+tersedia|dilarang|nonaktif|disabled|off)\b',
            s,
            re.IGNORECASE,
        )
    )
    can_double_prompt = not double_dilarang
    # `/split` aktif saat prompt bot secara eksplisit menawarkan `/split` (mis. `/hit • /stand • /double • /split`)
    can_split_prompt = bool(re.search(r'[/.!#]split\b', s, re.IGNORECASE))

    return {
        'player_total': int(player_info['total']),
        'is_soft': bool(player_info['is_soft']),
        'num_cards': int(player_info['num_cards']),
        'dealer_upcard': int(dealer_up),
        'can_double_prompt': can_double_prompt,
        'can_split_prompt': can_split_prompt,
        'in_split': in_split,
        'split_hand_idx': split_hand_idx,
        'raw_player_cards': player_info.get('cards') or [],
        'extra_removed_cards': extra_removed_cards,
    }


def parse_input_manual_bj_detail(teks_arg):
    """Parse input singkat user -> (total, is_soft, num_cards, dealer_up, player_cards)."""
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

    # Parse kartu pemain (bisa daftar kartu "A 6" / "5 6 5" / "10♠ 6♥" atau total langsung "16" / "soft 17")
    is_soft_manual = bool(re.search(r'\bsoft\b', kiri, re.IGNORECASE))
    suit_hits = [m.group(1) or m.group(2) for m in _POLA_KARTU_SUIT.finditer(kiri)]
    if suit_hits:
        p_info = evaluasi_daftar_kartu(suit_hits)
        return p_info['total'], p_info['is_soft'], p_info['num_cards'], dealer_up, list(p_info.get('cards') or [])

    tokens_kiri = re.findall(r'\b(2[0-1]|1[0-9]|[2-9]|[AJQK]|as|ace)\b', kiri, re.IGNORECASE)
    if not tokens_kiri:
        raise ValueError(f'Kartu/total pemain tidak dikenali: "{kiri}".')
    if len(tokens_kiri) == 1 and tokens_kiri[0].isdigit() and 4 <= int(tokens_kiri[0]) <= 21:
        tot = int(tokens_kiri[0])
        return tot, is_soft_manual, 2, dealer_up, []
    p_info = evaluasi_daftar_kartu(tokens_kiri)
    if not p_info or not (2 <= p_info['total'] <= 21):
        raise ValueError(f'Total kartu pemain tidak valid: "{kiri}".')
    return p_info['total'], (p_info['is_soft'] or is_soft_manual), p_info['num_cards'], dealer_up, list(p_info.get('cards') or [])


def parse_input_manual_bj(teks_arg):
    """Parse input singkat user mis. 'A 6 vs 10', '16 lawan 10', 'soft 17 vs 6', '10♠ 6♥ vs A'."""
    tot, is_soft, num_c, dealer_up, _ = parse_input_manual_bj_detail(teks_arg)
    return tot, is_soft, num_c, dealer_up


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
    # Hanya hitung ronde showdown di mana dealer benar-benar bermain (kecualikan player bust & natural blackjack,
    # karena saat player bust dealer tidak menarik kartu lagi — sebelumnya ikut masuk penyebut dan memicu false bust_scale ~0.60!)
    ronde_dealer_main = [
        r for r in ronde
        if not r.get('player_bust')
        and r.get('hasil') != 'blackjack'
        and (r.get('skor_dealer') is not None or r.get('dealer_bust'))
    ]
    n_dealer_main = len(ronde_dealer_main)
    n_dbust = sum(1 for r in ronde_dealer_main if r.get('dealer_bust'))

    wr_dec = (n_menang / n_dec) if n_dec > 0 else None
    _, wr_p = binomial_z_p_value(n_menang, n_dec, 0.463) if n_dec >= 20 else (0.0, 1.0)

    # Hanya kalibrasi dealer bust bila sampel showdown cukup (>= 40) & deviasi sangat signifikan (p < 0.01)
    bust_rate = (n_dbust / n_dealer_main) if (n_dealer_main >= max(15, n // 4)) else None
    bust_p = 1.0
    bust_scale = 1.0
    if bust_rate is not None and n_dealer_main >= 40:
        _, bust_p = binomial_z_p_value(n_dbust, n_dealer_main, 0.282)
        if bust_p < 0.01:
            # Bayesian shrinkage agar kalibrasi halus dan tidak ekstrem
            post_bust = (n_dbust + 40.0 * 0.282) / (n_dealer_main + 40.0)
            bust_scale = max(0.55, min(1.75, post_bust / 0.282))

    return {
        'n': n,
        'n_dealer_played': n_dealer_main,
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
    can_split=False,
    can_das=True,
    hit_soft_17=False,
    player_cards=None,
    extra_removed_cards=None,
    dealer_peek=True,
    sisa_tp=None,
    sisa_sl=None,
    current_bet=None,
    db=None,
    chat_id='',
    pengirim='',
    profil_arsip=None,
    prefix_cmd='/',
    cmd_hit='hit',
    cmd_stand='stand',
    cmd_double='double',
    cmd_split='split',
):
    """Hitung keputusan lokal eksak Blackjack (/hit, /stand, /double, atau /split) dengan 52-Card DP, Dealer-Peek, & Goal-Aware."""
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
            'ev_double_goal': None,
            'ev_split': None,
            'ev_split_goal': None,
            'double_goal_adjusted': False,
            'composition_dependent': bool(player_cards or extra_removed_cards),
            'dealer_peek': bool(dealer_peek),
            'p_bust_hit': 1.0,
            'p_dealer_bust': _distribusi_dealer_teori(d_up, hit_soft_17=hit_soft_17, dealer_peek=dealer_peek)[5],
            'stand_probs': {'win': 1.0 if p_tot == 21 else 0.0, 'push': 0.0, 'lose': 0.0 if p_tot == 21 else 1.0},
        }
        profil = profil_arsip or {'n': 0, 'bust_scale': 1.0, 'dealer_bust_rate': None, 'dealer_bust_p': 1.0}
    else:
        profil = profil_arsip if profil_arsip is not None else ekstrak_profil_blackjack_arsip(db, chat_id, pengirim=pengirim)
        boleh_double = bool(can_double and int(num_cards) <= 2)
        kartu_cek = [int(c) for c in (player_cards or []) if c is not None]
        boleh_split = bool(can_split and len(kartu_cek) == 2 and kartu_cek[0] == kartu_cek[1])
        ev_info = _hitung_ev_blackjack(
            p_tot,
            bool(is_soft),
            d_up,
            can_double=boleh_double,
            can_split=boleh_split,
            can_das=can_das,
            hit_soft_17=hit_soft_17,
            bust_scale=float(profil.get('bust_scale', 1.0)),
            player_cards=player_cards,
            extra_removed_cards=extra_removed_cards,
            dealer_peek=dealer_peek,
            sisa_tp=sisa_tp,
            sisa_sl=sisa_sl,
            current_bet=current_bet,
        )
        aksi = ev_info['aksi']

    peta_cmd = {'hit': cmd_hit, 'stand': cmd_stand, 'double': cmd_double, 'split': cmd_split}
    cmd_siap = f'{prefix_cmd}{peta_cmd[aksi]}'
    label_hand = f'Soft {p_tot}' if is_soft else f'Hard {p_tot}'
    label_dealer = 'A' if d_up == 11 else str(d_up)

    tag_solver = []
    if ev_info.get('composition_dependent'):
        tag_solver.append('52-Dek Eksak')
    if ev_info.get('dealer_peek') and d_up in (10, 11):
        tag_solver.append('Peek')
    if ev_info.get('ev_split') is not None:
        tag_solver.append('Split+DAS' if can_das else 'Split')
    if ev_info.get('double_goal_adjusted') and (ev_info.get('ev_double') is not None or ev_info.get('ev_split') is not None):
        tag_solver.append('Sadar Target')
    prefix_tag = f' [{" + ".join(tag_solver)}]' if tag_solver else ''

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
    if ev_info.get('ev_split') is not None:
        ev_str += f' | Split {ev_info["ev_split"]:+.3f}'

    ringkasan = (
        f'Decision Lokal Blackjack ({label_hand} vs Dealer {label_dealer}){prefix_tag}:\n'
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


def _normalisasi_mode_bet(mode_bet):
    """Normalisasi nama strategi taruhan -> 'paroli' | 'bold' | 'pct' | 'flat'."""
    m = str(mode_bet or 'paroli').strip().lower()
    if m in ('flat', 'tetap', 'konservatif'):
        return 'flat'
    if m in ('bold', 'boldplay', 'bold_play', 'agresif', 'gas', 'allin', 'yolo'):
        return 'bold'
    if m in ('pct', 'persen', 'percent', 'percentage', 'proporsional', 'prop'):
        return 'pct'
    return 'paroli'


def hitung_bet_adaptif(
    saldo,
    min_bet,
    max_bet,
    *,
    modal_awal=None,
    win_streak=0,
    lose_streak=0,
    take_profit=None,
    stop_loss=None,
    sisakan_double=False,
    genapkan=False,
    profit_mult=1.0,
    kelipatan_bulat=0,
    faktor_streak=2.0,
    siklus_streak=4,
    mode_bet='paroli',
    bet_pct=5.0,
):
    """Hitung nominal taruhan dalam rentang [min_bet, max_bet] sesuai strategi pilihan user:

    1. `paroli` (default / `adaptif`): naik mengikuti `faktor_streak^step` saat menang beruntun
       (BJ: `2^step` 4 langkah; Mines: `M^step` 5 langkah agar rugi 1 siklus tetap ~-1x base),
       reset kunci untung di akhir siklus & balik ke `min_bet` saat kalah.
    2. `bold` (Bold Play / Dubins-Savage): pasang sebesar mungkin `min(max_bet, saldo, sisa_sl, butuh_tp)`
       agar target TP tercapai dalam sesedikit mungkin ronde sambil tetap menjaga lantai Stop-Loss!
    3. `pct` (Percentage / Proportional): pasang persentase tetap (`bet_pct`, default 5%) dari saldo berjalan.
    4. `flat`: selalu `min_bet` (tetap).
    """
    s = max(0, int(saldo))
    mn = max(1, int(min_bet))
    mx = max(mn, int(max_bet))
    if s < mn:
        return 0, 'Saldo di bawah min_bet.'

    mode_norm = _normalisasi_mode_bet(mode_bet)
    profit = (s - int(modal_awal)) if modal_awal is not None else 0
    pm = max(0.05, float(profit_mult or 1.0))

    if stop_loss is not None and int(stop_loss) > 0:
        if (int(stop_loss) + profit) <= 0:
            return 0, 'Batas Stop-Loss sudah tercapai.'

    if mode_norm == 'flat' or (mode_norm == 'paroli' and mx <= mn):
        return min(mn, s), 'Bet tetap (min_bet)'

    catatan_cap = []

    # --- STRATEGI 2: BOLD PLAY (Dubins-Savage Optimal Target Chasing) ---
    if mode_norm == 'bold':
        butuh_tp = mx
        pas_tp = False
        if take_profit is not None and int(take_profit) > 0:
            sisa_tp = int(take_profit) - profit
            if sisa_tp > 0:
                butuh_tp = int(math.ceil(sisa_tp / pm)) if pm < 0.999 else sisa_tp
                if butuh_tp < mx:
                    pas_tp = True
        batas_sl_bold = mx
        kena_sl_cap = False
        if stop_loss is not None and int(stop_loss) > 0:
            sisa_sl = int(stop_loss) + profit
            if sisa_sl < batas_sl_bold:
                batas_sl_bold = sisa_sl
                kena_sl_cap = True

        bet = min(mx, s, batas_sl_bold, butuh_tp)
        if pas_tp and bet == butuh_tp:
            catatan_cap.append('pas target TP')
        elif kena_sl_cap and bet == batas_sl_bold:
            catatan_cap.append('batas lantai SL')

        # Bulatkan rapi kecuali saat nominal pas untuk menembus TP dalam 1 kemenangan
        kel = max(0, int(kelipatan_bulat or 0))
        if not (pas_tp and bet == butuh_tp):
            if kel >= 2 and bet > mn and bet >= kel:
                bet_k = (bet // kel) * kel
                if bet_k >= mn:
                    bet = bet_k
            elif genapkan and bet > mn:
                if bet >= 20:
                    bet_r = (bet // 10) * 10
                    if bet_r >= mn:
                        bet = bet_r
                if bet % 2 == 1 and bet - 1 >= mn:
                    bet -= 1

        bet = max(min(mn, s), min(mx, s, int(bet)))
        suf_cap = f' [{", ".join(catatan_cap)}]' if catatan_cap else ''
        return bet, f'Bold Play ({bet:,} dari saldo {s:,}){suf_cap}'

    # --- STRATEGI 3: PERCENTAGE / PROPORTIONAL BETTING (`pct`) ---
    if mode_norm == 'pct':
        pct_val = max(1.0, min(50.0, float(bet_pct or 5.0)))
        raw_pct = int(round(s * (pct_val / 100.0)))
        bet = max(mn, min(mx, raw_pct))

        if sisakan_double and s >= mn * 2 and bet > s // 2:
            bet = max(mn, s // 2)
            catatan_cap.append('cadangan /double')

        if take_profit is not None and int(take_profit) > 0:
            sisa_tp = int(take_profit) - profit
            if sisa_tp > 0:
                butuh_bet = int(math.ceil(sisa_tp / pm)) if pm < 0.999 else sisa_tp
                if bet > max(mn, butuh_bet):
                    bet = max(mn, butuh_bet)
                    catatan_cap.append('pas target TP')

        if stop_loss is not None and int(stop_loss) > 0:
            sl_i = int(stop_loss)
            sisa_sl = sl_i + profit
            batas_sl = min(sl_i, sisa_sl)
            if bet > max(mn, batas_sl):
                bet = max(mn, batas_sl)
                catatan_cap.append('jaga SL')

        kel = max(0, int(kelipatan_bulat or 0))
        if kel >= 2 and bet > mn and bet >= kel:
            bet_k = (bet // kel) * kel
            if bet_k >= mn:
                bet = bet_k
        elif genapkan and bet > mn:
            if bet >= 20:
                bet_r = (bet // 10) * 10
                if bet_r >= mn:
                    bet = bet_r
            if bet % 2 == 1 and bet - 1 >= mn:
                bet -= 1

        bet = max(min(mn, s), min(mx, s, int(bet)))
        pct_lbl = f'{pct_val:.1f}'.rstrip('0').rstrip('.')
        suf_cap = f' [{", ".join(catatan_cap)}]' if catatan_cap else ''
        return bet, f'Pct {pct_lbl}% saldo ({s:,}){suf_cap}'

    # --- STRATEGI 1: PAROLI (Default / Adaptif Positive Progression) ---
    ws = max(0, int(win_streak or 0))
    ls = max(0, int(lose_streak or 0))

    # Base bet naik halus & kontinu (tanpa lonjakan tiba-tiba) hanya ketika profit melewati 3x min_bet
    base = mn
    pakai_surplus = False
    surplus_bersih = profit - (mn * 3)
    if surplus_bersih > 0 and ls == 0:
        base_surplus = min(max(mn, mx // 2), mn + int(surplus_bersih * 0.08))
        if base_surplus > mn:
            base = base_surplus
            pakai_surplus = True

    faktor = max(1.05, float(faktor_streak or 2.0))
    siklus = max(2, int(siklus_streak or 4))
    is_double_step = abs(faktor - 2.0) < 1e-6

    # Naikkan bet saat menang beruntun sesuai pengali game, lalu reset kunci untung di akhir siklus
    step = ws % siklus if ws > 0 else 0
    kunci_siklus = ws > 0 and step == 0
    mult_step = float(1 << step) if is_double_step else (faktor ** step)
    raw_bet = (base * (1 << step)) if is_double_step else int(base * mult_step)
    bet = max(mn, min(mx, raw_bet))

    # Cadangan /double khusus Blackjack: jangan pasang > 50% saldo bila saldo >= 2*min_bet
    if sisakan_double and s >= mn * 2 and bet > s // 2:
        bet = max(mn, s // 2)
        catatan_cap.append('cadangan /double')

    # Anti-overbet saat tinggal sedikit lagi menyentuh Take-Profit (hitung sesuai rasio profit per menang)
    if take_profit is not None and int(take_profit) > 0:
        sisa_tp = int(take_profit) - profit
        if sisa_tp > 0:
            butuh_bet = int(math.ceil(sisa_tp / pm)) if pm < 0.999 else sisa_tp
            if bet > max(mn, butuh_bet):
                bet = max(mn, butuh_bet)
                catatan_cap.append('pas target TP')

    # Jaga agar 1 ronde tidak pernah melampaui batas Stop-Loss maupun sisa ruang Stop-Loss
    if stop_loss is not None and int(stop_loss) > 0:
        sl_i = int(stop_loss)
        sisa_sl = sl_i + profit
        batas_sl = min(sl_i, sisa_sl)
        if bet > max(mn, batas_sl):
            bet = max(mn, batas_sl)
            catatan_cap.append('jaga SL')

    # Pembulatan rapi (kelipatan khusus Mines 10/50 agar hemat floor(), atau genap BJ 3:2)
    kel = max(0, int(kelipatan_bulat or 0))
    if kel >= 2 and bet > mn and bet >= kel:
        bet_k = (bet // kel) * kel
        if bet_k >= mn:
            bet = bet_k
    elif genapkan and bet > mn:
        if bet >= 20:
            bet_r = (bet // 10) * 10
            if bet_r >= mn:
                bet = bet_r
        if bet % 2 == 1 and bet - 1 >= mn:
            bet -= 1

    bet = max(min(mn, s), min(mx, s, int(bet)))
    suf_cap = f' [{", ".join(catatan_cap)}]' if catatan_cap else ''

    if step > 0 and bet > mn:
        lbl_mult = f'{1 << step}x' if is_double_step else f'{mult_step:.2f}x'
        return bet, f'Paroli naik {lbl_mult} (menang beruntun {ws}x){suf_cap}'
    if kunci_siklus:
        return bet, f'Paroli kunci untung siklus {ws}x menang -> balik base{suf_cap}'
    if pakai_surplus and bet > mn:
        return bet, f'Paroli surplus profit (+{profit:,}){suf_cap}'
    return bet, f'Paroli aman (min_bet){suf_cap}'


def hitung_bet_blackjack(
    saldo,
    min_bet,
    max_bet,
    profil_arsip=None,
    *,
    modal_awal=None,
    win_streak=0,
    lose_streak=0,
    take_profit=None,
    stop_loss=None,
    mode_bet='paroli',
    bet_pct=5.0,
):
    """Hitung nominal taruhan /bj <bet> sesuai strategi pilihan (paroli/bold/pct/flat, atau Quarter-Kelly bila ada edge arsip)."""
    s = max(0, int(saldo))
    mn = max(1, int(min_bet))
    mx = max(mn, int(max_bet))
    if s < mn:
        return 0, 'Saldo di bawah min_bet.'

    mode_norm = _normalisasi_mode_bet(mode_bet)
    p = profil_arsip or {}
    wr = p.get('winrate_decided')
    n_dec = int(p.get('n_decided') or 0)
    wr_p = float(p.get('wr_p', 1.0))
    if mode_norm == 'paroli' and wr is not None and n_dec >= 40 and wr_p < 0.05 and wr > 0.515:
        edge = (2.0 * wr) - 1.0
        f_kelly = min(0.05, 0.25 * edge)
        bet = max(mn, min(mx, s, int(round(s * f_kelly))))
        if s >= mn * 2:
            bet = min(bet, max(mn, s // 2))
        if stop_loss is not None and int(stop_loss) > 0:
            sl_i = int(stop_loss)
            profit_k = (s - int(modal_awal)) if modal_awal is not None else 0
            sisa_sl_k = sl_i + profit_k
            if sisa_sl_k <= 0:
                return 0, 'Batas Stop-Loss sudah tercapai.'
            bet = min(bet, max(mn, min(sl_i, sisa_sl_k)))
        return bet, f'Quarter-Kelly (winrate arsip {wr * 100:.1f}%, p={wr_p:.4f})'

    return hitung_bet_adaptif(
        s,
        mn,
        mx,
        modal_awal=modal_awal,
        win_streak=win_streak,
        lose_streak=lose_streak,
        take_profit=take_profit,
        stop_loss=stop_loss,
        sisakan_double=True,
        genapkan=True,
        mode_bet=mode_norm,
        bet_pct=bet_pct,
    )


# ---------------------------------------------------------------------------
# 1b. Mines 5x5 Adaptive Engine (Buka N Kotak Acak -> /cashout)
# ---------------------------------------------------------------------------
_POLA_MULT_MINES = re.compile(r'(?:\bx\s*(\d+(?:[.,]\d+)?)|(\d+(?:[.,]\d+)?)\s*x\b)', re.IGNORECASE)
_POLA_MINES_SUDAH_BUKA = re.compile(
    r'(?:sudah\s+(?:dibuka|terbuka|dipilih)|already\s+open(?:ed)?|kotak\s+(?:itu|tersebut|ini)\s+sudah'
    r'|nomor\s+(?:tidak\s+valid|harus\s+1)|pilih\s+(?:kotak|nomor)\s+lain)',
    re.IGNORECASE,
)
_POLA_BELUM_LANGKAH = re.compile(
    r'(?:belum\s+(?:naik|buka|membuka|memilih|pilih)(?:\s+satupun|\s+satu|\s+sama\s+sekali|\s+\d+)?'
    r'|\b(?:minimal|min\.?|harus)\s+(?:naik|buka|membuka)\s*(?:dulu\s+)?\d*\s*(?:lantai|kotak|langkah)?'
    r'|\b(?:naik|buka|membuka)\s+(?:minimal|min\.?|dulu)\s*(?:minimal\s+)?\d*\s*(?:lantai|kotak)'
    r'|\b(?:minimal|min\.?)\s+1\s*(?:lantai|kotak)\s+(?:buat|untuk|dulu|baru)'
    r'|\b(?:tidak|nggak|ngga|gak|ga|belum)\s+bisa\s+cash\s*out\b'
    r'|\bcan\'?t\s+cash\s*out\b|\bcash\s*out\s+(?:belum|tidak|nggak|ngga|gak|ga)\s+(?:bisa|tersedia))',
    re.IGNORECASE,
)
_POLA_TIDAK_AKTIF = re.compile(
    r'(?:\b(?:tidak|nggak|ngga|gak|ga|tak)\s+ada\s+(?:permainan|game|sesi|menara|papan|tower|dragon|mines|yang\s+(?:aktif|jalan|bisa\s+di-?cash\s*out))\b'
    r'|\b(?:kamu\s+)?(?:tidak|nggak|ngga|gak|ga|belum)\s+(?:lagi|sedang)\s+(?:bermain|main)\b'
    r'|\bbelum\s+(?:memulai|mulai|ada|main)\s+(?:permainan|game|sesi|tower|dragon|mines)\b'
    r'|\b(?:mulai|main)\s+dulu\s+(?:pakai|dengan|ketik)?\s*[/.!#]?(?:tower|mines)\b'
    r'|\bno\s+active\s+game\b'
    r'|\b(?:permainan|game|sesi)\s+sudah\s+(?:selesai|berakhir|habis)\b)',
    re.IGNORECASE,
)
_POLA_MASIH_AKTIF = re.compile(
    r'(?:\bmasih\s+(?:ada|punya)\s+(?:permainan|game|sesi)\b'
    r'|\b(?:kamu\s+)?(?:lagi|sedang)\s+(?:bermain|main)\s+(?:dragon|tower|mines|permainan|game)\b'
    r'|\b(?:permainan|game|sesi)\s+(?:sebelumnya\s+)?belum\s+selesai\b'
    r'|\bselesaikan\s+(?:dulu|terlebih\s+dahulu)\b'
    r'|\balready\s+(?:in|have)\s+a\s+game\b)',
    re.IGNORECASE,
)
_POLA_NEGASI_CASHOUT = re.compile(
    r'\b(?:belum|tidak|nggak|ngga|gak|ga|gagal|minimal|harus|tidak\s+ada|can\'?t|cannot|invalid)\b',
    re.IGNORECASE,
)
_POLA_CASHOUT_NOL = re.compile(
    r'(?:\bcash\s*out\s*x1(?:\.0+)?(?![.,]\d|\d)'
    r'|\b0\s+(?:lantai|kotak)\s+aman\b'
    r'|\b(?:kembali|dikembalikan|refund)\s+(?:modal|taruhan)\b)',
    re.IGNORECASE,
)
_POLA_MINES_PROMPT_BUKA = re.compile(
    r'(?:[/.!#]buka\b|\bketik\s+[/.!#]?buka\b|\bpilih\s+(?:kotak|nomor)\b)',
    re.IGNORECASE,
)
_POLA_MINES_KALAH = re.compile(
    r'(?:\b(?:kena\s*(?:bom|ranjau)|bom\s*meledak|meledak|boom|duar+|ranjau\s*(?:meledak|terinjak|kena)'
    r'|zonk|terjebak|busted|bust|gagal|tewas|kalah|hangus|lost|lose)\b'
    r'|\bx0(?:\.0+)?\b|❌|💥|💸|💀)',
    re.IGNORECASE,
)
_POLA_MINES_MENANG = re.compile(
    r'(?:\bcash\s*out\b[^\n]{0,30}\b(?:berhasil|sukses|menang|selesai|diambil|ditarik|cair)\b'
    r'|\b(?:berhasil|sukses)\s+cash\s*out\b'
    r'|(?:✅|🎉|🏆)\s*[*_]{0,2}(?:cash\s*out|menang|berhasil|mines\s+selesai|aman\s+semua)'
    r'|\bmines\s*✅|\bmenang\b)',
    re.IGNORECASE,
)


def estimasi_mult_mines(bom=3, buka=3):
    """Hitung pengali teoritis Mines 5x5 (25 kotak, house edge 4% dibulatkan ke bawah 2 desimal seperti Sunday)."""
    b = max(1, min(24, int(bom or 3)))
    k = max(1, min(25 - b, int(buka or 3)))
    p = 1.0
    for i in range(k):
        p *= float(25 - b - i) / float(25 - i)
    if p <= 0:
        return 1.0
    return max(1.0, math.floor((0.96 / p) * 100.0) / 100.0)


def hitung_bet_mines(
    saldo,
    min_bet,
    max_bet,
    *,
    bom=3,
    target_buka=3,
    modal_awal=None,
    win_streak=0,
    lose_streak=0,
    take_profit=None,
    stop_loss=None,
    mode_bet='paroli',
    bet_pct=5.0,
):
    """Hitung nominal taruhan /mines <bet> sesuai strategi pilihan (paroli `M^step`, bold, pct, atau flat)."""
    mult_est = estimasi_mult_mines(bom=bom, buka=target_buka)
    profit_m = max(0.05, mult_est - 1.0)
    faktor_m = max(1.05, min(2.0, mult_est))
    if mult_est <= 1.25:
        siklus_m = 6
    elif mult_est <= 1.55:
        siklus_m = 5
    elif mult_est <= 2.0:
        siklus_m = 4
    else:
        siklus_m = 3

    mn_i = max(1, int(min_bet or 1))
    # Pembulatan rapi per-10 (atau per-50 bila min_bet >= 1.000) agar step 1.43x halus dan hemat floor() Sunday
    if mn_i >= 1000:
        kel = 50
    elif mn_i >= 50:
        kel = 10
    else:
        kel = 0

    return hitung_bet_adaptif(
        saldo,
        min_bet,
        max_bet,
        modal_awal=modal_awal,
        win_streak=win_streak,
        lose_streak=lose_streak,
        take_profit=take_profit,
        stop_loss=stop_loss,
        sisakan_double=False,
        genapkan=False,
        profit_mult=profit_m,
        kelipatan_bulat=kel,
        faktor_streak=faktor_m,
        siklus_streak=siklus_m,
        mode_bet=mode_bet,
        bet_pct=bet_pct,
    )


def parse_event_mines(teks, *, state='', custom_re_saldo=None):
    """Parse pesan live bot teman untuk Mines 5x5 -> dict(tipe: stiker|belum_buka|tidak_aktif|masih_aktif|kotak_sudah_buka|kalah|menang|aktif)."""
    raw = str(teks or '').strip()
    if not raw:
        return None
    if raw == '[STICKER]':
        return {'tipe': 'stiker'}
    s = _bersihkan_format_wa(raw).strip()
    if not s:
        return None
    if _POLA_COMMAND_SINGKAT.match(s) and '\n' not in s and len(s) < 80:
        return None

    # 0. Cek pesan error/status khusus SEBELUM menang/aktif agar tidak pernah salah dianggap cashout berhasil!
    if _POLA_BELUM_LANGKAH.search(s):
        return {'tipe': 'belum_buka'}
    if _POLA_TIDAK_AKTIF.search(s):
        return {'tipe': 'tidak_aktif'}
    if _POLA_MASIH_AKTIF.search(s):
        return {'tipe': 'masih_aktif'}
    if _POLA_MINES_SUDAH_BUKA.search(s):
        return {'tipe': 'kotak_sudah_buka'}

    saldo = _ekstrak_saldo_dari_teks(raw, custom_re=custom_re_saldo)
    mult = None
    m_mul = _POLA_MULT_MINES.search(s)
    if m_mul:
        tok_m = (m_mul.group(1) or m_mul.group(2) or '').replace(',', '.')
        try:
            mult = float(tok_m)
        except ValueError:
            mult = None

    ada_prompt_buka = bool(_POLA_MINES_PROMPT_BUKA.search(s))
    delta_kalah = ekstrak_delta_koin(raw, outcome='kalah')
    delta_menang = ekstrak_delta_koin(raw, outcome='menang')

    # 0b. Cashout x1 / 0 kotak aman (+0 kredit) -> refund modal, BUKAN menang & BUKAN bounty selesai!
    if not ada_prompt_buka and (
        _POLA_CASHOUT_NOL.search(s)
        or (
            state == 'WAITING_MINES_CASHOUT'
            and mult is not None
            and mult <= 1.0
            and (delta_menang is None or delta_menang <= 0)
        )
    ):
        return {'tipe': 'batal_x1', 'saldo': saldo, 'delta': 0, 'mult': 1.0}

    # 1. Cek kena bom / kalah (prioritas tertinggi saat bukan pesan prompt lanjut /buka)
    if not ada_prompt_buka and state != 'WAITING_MINES_START':
        is_bom_loss = bool(_POLA_MINES_KALAH.search(s))
        if not is_bom_loss and '💣' in s and (saldo is not None or (delta_kalah is not None and delta_kalah < 0)):
            is_bom_loss = True
        if not is_bom_loss and delta_kalah is not None and delta_kalah < 0 and (
            saldo is not None or re.search(r'\b(?:mines?|bom|kredit|koin)\b', s, re.IGNORECASE)
        ):
            is_bom_loss = True
        if is_bom_loss:
            return {
                'tipe': 'kalah',
                'saldo': saldo,
                'delta': delta_kalah if (delta_kalah is not None and delta_kalah < 0) else None,
                'mult': 0.0,
            }

    # 2. Cek cashout selesai / menang (pastikan bukan kalimat negasi/error!)
    if state == 'WAITING_MINES_CASHOUT' and not ada_prompt_buka:
        bukan_negasi = not bool(_POLA_NEGASI_CASHOUT.search(s))
        if (
            _POLA_MINES_MENANG.search(s)
            or saldo is not None
            or (delta_menang is not None and delta_menang > 0)
            or (bukan_negasi and re.search(r'\b(?:cash\s*out|ambil|berhasil|sukses|kredit|koin)\b|✅|🎉|🏆', s, re.IGNORECASE))
        ):
            return {
                'tipe': 'menang',
                'saldo': saldo,
                'delta': delta_menang if (delta_menang is not None and delta_menang > 0) else None,
                'mult': mult,
            }

    if not ada_prompt_buka and (
        _POLA_MINES_MENANG.search(s)
        or (state == 'IN_MINES_ROUND' and saldo is not None and delta_menang is not None and delta_menang > 0)
    ):
        return {
            'tipe': 'menang',
            'saldo': saldo,
            'delta': delta_menang if (delta_menang is not None and delta_menang > 0) else None,
            'mult': mult,
        }

    # 3. Cek papan Mines aktif / kotak berhasil dibuka dengan aman
    if ada_prompt_buka or (
        state in ('WAITING_MINES_START', 'IN_MINES_ROUND', 'QUEUED_MINES_ACTION')
        and (
            mult is not None
            or re.search(
                r'(?:\b(?:mines?|ranjau|papan|5x5|kotak|aman|berlian|diamond|gem|cash\s*out|bom|lanjut)\b|💎|✨|⭐|💣)',
                s,
                re.IGNORECASE,
            )
        )
    ):
        return {'tipe': 'aktif', 'mult': mult, 'saldo': saldo}

    return None


# ---------------------------------------------------------------------------
# 1c. Dragon Tower (9 Lantai, `/tower <bet> [level]` -> `/naik n1 n2 ...` -> `/cashout`)
# ---------------------------------------------------------------------------
_TOWER_LEVELS = {
    'easy': {'safe': 3, 'boxes': 4, 'label': 'easy'},
    'medium': {'safe': 2, 'boxes': 3, 'label': 'medium'},
    'hard': {'safe': 1, 'boxes': 2, 'label': 'hard'},
    'expert': {'safe': 1, 'boxes': 3, 'label': 'expert'},
    'master': {'safe': 1, 'boxes': 4, 'label': 'master'},
}
_TOWER_ALIAS_LEVEL = {
    'easy': 'easy',
    'biasa': 'easy',
    'ez': 'easy',
    'mudah': 'easy',
    'gampang': 'easy',
    'medium': 'medium',
    'med': 'medium',
    'sedang': 'medium',
    'normal': 'medium',
    'hard': 'hard',
    'sulit': 'hard',
    'expert': 'expert',
    'exp': 'expert',
    'susah': 'expert',
    'pro': 'expert',
    'master': 'master',
    'mst': 'master',
    'dewa': 'master',
    'gila': 'master',
}
_POLA_TOWER_INVALID = re.compile(
    r'(?:kotak\s+(?:tidak\s+valid|harus\s+1)|pilihan\s+(?:tidak\s+valid|salah)|nomor\s+(?:tidak\s+valid|harus\s+1)|invalid\s+(?:box|tile|floor))',
    re.IGNORECASE,
)
_POLA_TOWER_LANTAI = re.compile(r'\b(?:lantai|floor)\s*(\d{1,2})\s*/\s*9\b', re.IGNORECASE)
_POLA_TOWER_LANTAI_PILIH = re.compile(
    r'\b(?:lantai|floor)\s*(\d{1,2})\s*[:\-–]?\s*(?:pilih|choose|pick)\b',
    re.IGNORECASE,
)
_POLA_TOWER_START_HEADER = re.compile(
    r'(?:\d+\s+telur\s+dari\s+\d+\s+kotak|\btaruhan\s+\d+[^\n]{0,40}\blantai\s*1\b)',
    re.IGNORECASE,
)
_POLA_TOWER_PROMPT_NAIK = re.compile(
    r'(?:[/.!#]naik\b|\bketik\s+[/.!#]?naik\b|\bpilih\s+(?:kotak|telur)\b)',
    re.IGNORECASE,
)
_POLA_TOWER_KALAH = re.compile(
    r'(?:\b(?:tengkorak|skull|hangus|terjatuh|jatuh|gagal|tewas|mati|kalah|busted|bust|lost|lose|game\s+over'
    r'|jebakan|terperangkap|zonk|boom|duar+|sial|apes)\b'
    r'|\bx0(?:\.0+)?\b|💀|❌|💥|💸)',
    re.IGNORECASE,
)
_POLA_TOWER_MENANG = re.compile(
    r'(?:\bcash\s*out\b[^\n]{0,30}\b(?:berhasil|sukses|menang|selesai|diambil|ditarik|cair)\b'
    r'|\b(?:berhasil|sukses)\s+cash\s*out\b'
    r'|\b(?:puncak|menara\s+(?:selesai|tamat|ditaklukkan))\b'
    r'|(?:✅|🎉|🏆)\s*[*_]{0,2}(?:cash\s*out|menang|berhasil|puncak|tower\s+selesai|naik)'
    r'|\btower\s*✅|\bmenang\b)',
    re.IGNORECASE,
)


def normalisasi_level_tower(level):
    """Normalisasi alias level Dragon Tower Sunday (`easy`/`medium`/`hard`/`expert`/`master`)."""
    raw = str(level or 'easy').strip().lower()
    return _TOWER_ALIAS_LEVEL.get(raw, 'easy')


def info_level_tower(level):
    """Kembalikan konfigurasi {safe, boxes, label} untuk level Dragon Tower Sunday."""
    return dict(_TOWER_LEVELS[normalisasi_level_tower(level)])


def estimasi_mult_tower(level='easy', naik=1):
    """Hitung pengali teoritis Dragon Tower Sunday (9 lantai, house edge 4%, floor 2 desimal)."""
    info = info_level_tower(level)
    k = max(1, min(9, int(naik or 1)))
    p = (float(info['safe']) / float(info['boxes'])) ** k
    if p <= 0:
        return 1.0
    return max(1.0, math.floor((0.96 / p) * 100.0) / 100.0)


def hitung_bet_tower(
    saldo,
    min_bet,
    max_bet,
    *,
    level='easy',
    target_naik=2,
    modal_awal=None,
    win_streak=0,
    lose_streak=0,
    take_profit=None,
    stop_loss=None,
    mode_bet='paroli',
    bet_pct=5.0,
):
    """Hitung nominal taruhan `/tower <bet> [level]` sesuai strategi pilihan (paroli, bold, pct, atau flat)."""
    mult_est = estimasi_mult_tower(level=level, naik=target_naik)
    profit_m = max(0.05, mult_est - 1.0)
    faktor_m = max(1.05, min(2.0, mult_est))
    if mult_est <= 1.35:
        siklus_m = 6
    elif mult_est <= 1.65:
        siklus_m = 5
    elif mult_est <= 2.2:
        siklus_m = 4
    else:
        siklus_m = 3

    mn_i = max(1, int(min_bet or 1))
    if mn_i >= 1000:
        kel = 50
    elif mn_i >= 50:
        kel = 10
    else:
        kel = 0

    return hitung_bet_adaptif(
        saldo,
        min_bet,
        max_bet,
        modal_awal=modal_awal,
        win_streak=win_streak,
        lose_streak=lose_streak,
        take_profit=take_profit,
        stop_loss=stop_loss,
        sisakan_double=False,
        genapkan=False,
        profit_mult=profit_m,
        kelipatan_bulat=kel,
        faktor_streak=faktor_m,
        siklus_streak=siklus_m,
        mode_bet=mode_bet,
        bet_pct=bet_pct,
    )


def parse_event_tower(teks, *, state='', custom_re_saldo=None):
    """Parse pesan live bot teman untuk Dragon Tower -> dict(tipe: stiker|belum_naik|tidak_aktif|masih_aktif|invalid|batal_x1|kalah|menang|aktif)."""
    raw = str(teks or '').strip()
    if not raw:
        return None
    if raw == '[STICKER]':
        return {'tipe': 'stiker'}
    s = _bersihkan_format_wa(raw).strip()
    if not s:
        return None
    if _POLA_COMMAND_SINGKAT.match(s) and '\n' not in s and len(s) < 80:
        return None

    # 0. Cek pesan error/status khusus SEBELUM menang/aktif agar tidak pernah salah dianggap menang atau kirim /cashout ulang!
    if _POLA_BELUM_LANGKAH.search(s):
        return {'tipe': 'belum_naik'}
    if _POLA_TIDAK_AKTIF.search(s):
        return {'tipe': 'tidak_aktif'}
    if _POLA_MASIH_AKTIF.search(s):
        return {'tipe': 'masih_aktif'}
    if _POLA_TOWER_INVALID.search(s):
        return {'tipe': 'invalid'}

    saldo = _ekstrak_saldo_dari_teks(raw, custom_re=custom_re_saldo)
    mult = None
    m_mul = _POLA_MULT_MINES.search(s)
    if m_mul:
        tok_m = (m_mul.group(1) or m_mul.group(2) or '').replace(',', '.')
        try:
            mult = float(tok_m)
        except ValueError:
            mult = None

    # Format Sunday asli: "Lantai 1: pilih kotak 1-4, x3.84" berarti baru mau memilih lantai 1 -> floor selesai = 0!
    # Format progres "Lantai 3/9" berarti sudah melewati 3 lantai -> floor selesai = 3.
    floor = None
    m_fl_p = _POLA_TOWER_LANTAI_PILIH.search(s)
    if m_fl_p:
        try:
            floor = max(0, int(m_fl_p.group(1)) - 1)
        except ValueError:
            floor = None
    if floor is None:
        m_fl = _POLA_TOWER_LANTAI.search(s)
        if m_fl:
            try:
                floor = int(m_fl.group(1))
            except ValueError:
                floor = None
    if floor is None and _POLA_TOWER_START_HEADER.search(s):
        floor = 0

    ada_prompt_naik = bool(_POLA_TOWER_PROMPT_NAIK.search(s))
    delta_kalah = ekstrak_delta_koin(raw, outcome='kalah')
    delta_menang = ekstrak_delta_koin(raw, outcome='menang')

    # 0b. Cashout x1 / 0 lantai aman (+0 kredit) -> refund modal lantai 0, BUKAN menang & BUKAN bounty selesai!
    if not ada_prompt_naik and (
        _POLA_CASHOUT_NOL.search(s)
        or (
            state == 'WAITING_TOWER_CASHOUT'
            and mult is not None
            and mult <= 1.0
            and (delta_menang is None or delta_menang <= 0)
        )
    ):
        return {'tipe': 'batal_x1', 'saldo': saldo, 'delta': 0, 'mult': 1.0, 'floor': 0}

    # 1. Cek kena tengkorak / kalah (prioritas tertinggi saat bukan pesan prompt lanjut /naik)
    if not ada_prompt_naik and state != 'WAITING_TOWER_START':
        is_loss = bool(_POLA_TOWER_KALAH.search(s))
        if not is_loss and delta_kalah is not None and delta_kalah < 0 and (
            saldo is not None or re.search(r'\b(?:tower|menara|dragon|lantai|tengkorak|telur|kredit|koin)\b', s, re.IGNORECASE)
        ):
            is_loss = True
        if is_loss:
            return {
                'tipe': 'kalah',
                'saldo': saldo,
                'delta': delta_kalah if (delta_kalah is not None and delta_kalah < 0) else None,
                'mult': 0.0,
                'floor': floor,
            }

    # 2. Cek cashout berhasil / sampai puncak (menang — pastikan bukan kalimat negasi/error!)
    if state == 'WAITING_TOWER_CASHOUT' and not ada_prompt_naik:
        bukan_negasi = not bool(_POLA_NEGASI_CASHOUT.search(s))
        if (
            _POLA_TOWER_MENANG.search(s)
            or saldo is not None
            or (delta_menang is not None and delta_menang > 0)
            or (bukan_negasi and re.search(r'\b(?:cash\s*out|ambil|berhasil|sukses|puncak|kredit|koin)\b|✅|🎉|🏆', s, re.IGNORECASE))
        ):
            return {
                'tipe': 'menang',
                'saldo': saldo,
                'delta': delta_menang if (delta_menang is not None and delta_menang > 0) else None,
                'mult': mult,
                'floor': floor,
            }

    if not ada_prompt_naik and (
        _POLA_TOWER_MENANG.search(s)
        or (state == 'IN_TOWER_ROUND' and saldo is not None and delta_menang is not None and delta_menang > 0)
    ):
        return {
            'tipe': 'menang',
            'saldo': saldo,
            'delta': delta_menang if (delta_menang is not None and delta_menang > 0) else None,
            'mult': mult,
            'floor': floor,
        }

    # 3. Cek menara aktif / lantai aman
    if ada_prompt_naik or (
        state in ('WAITING_TOWER_START', 'IN_TOWER_ROUND', 'QUEUED_TOWER_ACTION')
        and (
            mult is not None
            or floor is not None
            or re.search(
                r'(?:\b(?:tower|menara|dragon|lantai|telur|egg|kotak|aman|naik|cash\s*out|level|easy|medium|hard|expert|master)\b|🥚|🐉|🗼|🪜|✨)',
                s,
                re.IGNORECASE,
            )
        )
    ):
        return {'tipe': 'aktif', 'mult': mult, 'saldo': saldo, 'floor': floor}

    return None


# ---------------------------------------------------------------------------
# 1d. Sunday Bounty Parser & Auto-Hunter (`/bounty` -> `/gm bounty <id>`)
# ---------------------------------------------------------------------------
_KUNCI_PREF_BOUNTY_CACHE = '__bounty_cache__'
_POLA_BOUNTY_HEADER = re.compile(
    r'(?:bounty\s+yang\s+lagi\s+jalan|daftar\s+bounty|active\s+bount(?:y|ies)|tidak\s+ada\s+bounty)',
    re.IGNORECASE,
)
_POLA_BOUNTY_SELESAI = re.compile(
    r'(?:🎯[^\n]{0,40}bounty[^\n]{0,50}(?:selesai|berhasil|diklaim|klaim|claim|hangus|menang|hadiah|didapat|diselesaikan)'
    r'|\bbounty\s*#?\d*[^\n]{0,40}(?:selesai|berhasil|diklaim|klaim|claim|hangus|menang|didapat|diselesaikan))',
    re.IGNORECASE,
)
_POLA_BOUNTY_SELESAI_ID = re.compile(
    r'\bbounty\s*#?(\d{1,5})\s*(?:selesai|berhasil|diklaim|klaim|claim|hangus|diselesaikan)\b',
    re.IGNORECASE,
)


def parse_pengumuman_bounty_selesai(teks):
    """Deteksi pengumuman Sunday seperti `🎯 BOUNTY #30 SELESAI! ...` beserta ID bounty & pemenang."""
    raw = str(teks or '').strip()
    if not raw or 'bounty' not in raw.lower():
        return None
    s = _bersihkan_format_wa(raw).strip()
    if not s:
        return None
    # Jangan salah tangkap daftar `/bounty` ("BOUNTY YANG LAGI JALAN") sebagai bounty selesai!
    if _POLA_BOUNTY_HEADER.search(s) and not _POLA_BOUNTY_SELESAI_ID.search(s):
        return None
    ids = []
    for m_id in _POLA_BOUNTY_SELESAI_ID.finditer(s):
        try:
            bid = int(m_id.group(1))
            if bid not in ids:
                ids.append(bid)
        except ValueError:
            pass
    umum = bool(_POLA_BOUNTY_SELESAI.search(s))
    if not ids and not umum:
        return None
    pemenang = ''
    m_pm = re.search(r'@([^\n:@]{1,40})\s*:', s)
    if m_pm:
        pemenang = '@' + m_pm.group(1).strip()
    else:
        m_pm2 = re.search(r'@(\S{2,35})', s)
        if m_pm2:
            pemenang = '@' + m_pm2.group(1).strip(':,')
    hadiah = 0
    m_hd = re.search(r'hadiah(?:nya)?\s*\+?\s*([0-9][0-9.,]*(?:\s*(?:rb|ribu|k|jt|m))?)', s, re.IGNORECASE)
    if m_hd:
        pv = _parse_angka_singkat(m_hd.group(1).replace(' ', '').rstrip('.,'))
        if pv:
            hadiah = int(pv)
    return {
        'bounty_ids': ids,
        'umum': umum,
        'pemenang': pemenang,
        'hadiah': hadiah,
    }


def parse_daftar_bounty(teks):
    """Parse balasan `/bounty` bot Sunday menjadi list dict bounty terstruktur + peluang/EV."""
    raw = str(teks or '').strip()
    if not raw:
        return None
    s = _bersihkan_format_wa(raw).strip()
    if not s:
        return None
    if re.search(r'(?:tidak|nggak|gak|belum)\s+ada\s+bounty', s, re.IGNORECASE):
        return []

    matches = list(re.finditer(r'(?m)^\s*#(\d+)\s+([^:\n]+?)\s*:\s*(.+)$', s))
    if not matches and not _POLA_BOUNTY_HEADER.search(s):
        return None
    if not matches:
        return []

    hasil = []
    for idx, m in enumerate(matches):
        bid = int(m.group(1))
        game_raw = m.group(2).strip()
        desc_first = m.group(3).strip()
        blok_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(s)
        blok = s[m.start():blok_end].strip()

        m_bet = re.search(r'bet\s+minimal\s+([0-9][0-9.,]*(?:\s*(?:rb|ribu|k|jt|m))?)', blok, re.IGNORECASE)
        min_bet = 10
        if m_bet:
            parsed_b = _parse_angka_singkat(m_bet.group(1).replace(' ', ''))
            if parsed_b and parsed_b > 0:
                min_bet = int(parsed_b)

        m_had = re.search(r'hadiah\s+([0-9][0-9.,]*(?:\s*(?:rb|ribu|k|jt|m))?)', blok, re.IGNORECASE)
        hadiah = 0
        if m_had:
            parsed_h = _parse_angka_singkat(m_had.group(1).replace(' ', ''))
            if parsed_h and parsed_h > 0:
                hadiah = int(parsed_h)

        g_low = game_raw.lower()
        item = {
            'id': bid,
            'game_raw': game_raw,
            'game': 'lainnya',
            'deskripsi': desc_first,
            'min_bet': min_bet,
            'hadiah': hadiah,
            'supported': False,
            'peluang': None,
            'estimasi_ronde': None,
            'mult_est': None,
        }

        if 'tower' in g_low or 'menara' in g_low or g_low == 'dt':
            item['game'] = 'tower'
            m_fl = re.search(r'(?:minimal\s+)?(\d{1,2})\s+lantai', blok, re.IGNORECASE)
            naik_n = max(1, min(9, int(m_fl.group(1)))) if m_fl else 9
            m_lv = re.search(r'level\s+(easy|biasa|medium|sedang|hard|sulit|expert|susah|master)', blok, re.IGNORECASE)
            lvl = normalisasi_level_tower(m_lv.group(1)) if m_lv else 'easy'
            info_t = info_level_tower(lvl)
            p_win = (float(info_t['safe']) / float(info_t['boxes'])) ** naik_n
            item.update({
                'supported': True,
                'tower_level': lvl,
                'tower_target_naik': naik_n,
                'peluang': p_win,
                'estimasi_ronde': int(round(1.0 / p_win)) if p_win > 0 else None,
                'mult_est': estimasi_mult_tower(level=lvl, naik=naik_n),
            })
        elif 'mine' in g_low or 'ranjau' in g_low:
            item['game'] = 'mines'
            m_bk = re.search(r'buka\s+(?:minimal\s+)?(\d{1,2})\s+kotak', blok, re.IGNORECASE)
            buka_n = max(1, min(24, int(m_bk.group(1)))) if m_bk else 1
            m_bm = re.search(r'(?:minimal\s+)?(\d{1,2})\s+bom', blok, re.IGNORECASE)
            bom_n = max(1, min(24, int(m_bm.group(1)))) if m_bm else 3
            buka_n = min(buka_n, max(1, 25 - bom_n))
            p_win = 1.0
            for j in range(buka_n):
                p_win *= float(25 - bom_n - j) / float(25 - j)
            item.update({
                'supported': True,
                'mines_bom': bom_n,
                'mines_target_buka': buka_n,
                'peluang': p_win,
                'estimasi_ronde': int(round(1.0 / p_win)) if p_win > 0 else None,
                'mult_est': estimasi_mult_mines(bom=bom_n, buka=buka_n),
            })
        elif 'blackjack' in g_low or g_low == 'bj':
            item['game'] = 'blackjack'
            item['supported'] = True
            item['need_blackjack'] = bool(re.search(r'\b(?:natural|blackjack)\b', desc_first, re.IGNORECASE))
            m_wn = re.search(r'menang\s+(?:minimal\s+)?(\d{1,2})\s*(?:kali|x|beruntun)', desc_first, re.IGNORECASE)
            item['target_wins'] = int(m_wn.group(1)) if m_wn else 1
        elif 'roulette' in g_low or 'rolet' in g_low:
            item['game'] = 'roulette'
            item['supported'] = True
            m_ch = re.search(r'\b(hijau|green|merah|red|hitam|black|ganjil|genap|0)\b', desc_first, re.IGNORECASE)
            if m_ch:
                tok_c = m_ch.group(1).lower()
                item['roulette_choice'] = 'hijau' if tok_c in ('hijau', 'green', '0') else ('merah' if tok_c in ('merah', 'red') else ('hitam' if tok_c in ('hitam', 'black') else tok_c))
        elif 'togel' in g_low:
            item['game'] = 'togel'
            item['supported'] = True
        elif 'slot' in g_low:
            item['game'] = 'slot'
        elif 'plinko' in g_low:
            item['game'] = 'plinko'

        hasil.append(item)

    return hasil


def format_daftar_bounty(daftar, sumber_label='', mode_dm=False):
    """Format daftar bounty Sunday menjadi ringkasan WhatsApp siap pilih."""
    if not daftar:
        return (
            '🎯 *Bounty Saat Ini:* Tidak ada bounty yang sedang berjalan.\n'
            '_Coba cek lagi nanti dengan `/gm bounty` atau `/gm bounty dm`._'
        )
    ekor_dm = ' dm' if mode_dm else ''
    judul = f'🎯 *Bounty Aktif ({len(daftar)} tersedia)*'
    if sumber_label:
        judul += f' — {sumber_label}'
    baris = [judul, '']
    contoh_ids = []
    for item in daftar:
        bid = item['id']
        bet = int(item.get('min_bet') or 10)
        had = int(item.get('hadiah') or 0)
        if item['game'] == 'tower':
            spec = f'`{item["tower_level"]}` • naik `{item["tower_target_naik"]}` lantai'
        elif item['game'] == 'mines':
            spec = f'`{item["mines_bom"]}` bom • buka `{item["mines_target_buka"]}` kotak'
        else:
            spec = item.get('deskripsi', '')[:60]
        baris.append(f'• *#{bid} {item["game_raw"]}* ({spec})')
        info_b = [f'Bet min: *{bet:,}*', f'Hadiah: *{had:,}*']
        est_r = item.get('estimasi_ronde')
        if est_r:
            modal_est = est_r * bet
            info_b.append(f'Peluang: ~1:{est_r:,} (rata-rata biaya {modal_est:,})')
        status_b = '✅ Siap Auto-Hunt' if item.get('supported') else 'ℹ️ Manual'
        baris.append(f'   {" • ".join(info_b)} | {status_b}')
        if item.get('supported'):
            contoh_ids.append(bid)
    if contoh_ids:
        baris.append('')
        baris.append('🚀 *Jalankan terus-menerus sampai selesai:*')
        for bid in contoh_ids[:4]:
            baris.append(f'• `/gm bounty {bid}{ekor_dm}`')
        baris.append('_Opsional tambah batas rugi mis. `/gm bounty ' + f'{contoh_ids[0]}{ekor_dm} -50rb` atau hentikan kapan saja dengan `/gm stop`._')
    return '\n'.join(baris)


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
    izinkan_angka=False,
    prefix_cmd='/',
    cmd_roulette='roulette',
    alias_pilihan=None,
    custom_re=None,
    batas_scan=50000,
):
    """Hitung keputusan lokal terbaik Roulette (Adaptive EV + Bayesian + Markov + Streak + Quarter-Kelly).

    Secara bawaan HANYA mengevaluasi taruhan probabilitas tinggi (merah, hitam, ganjil, genap, d1, d2, d3)
    agar tidak pernah memilih Hijau/0 (peluang 2.7%) akibat noise atau multiple-testing bias.
    """
    ronde = []
    dilihat_id = set()
    cid_data = sumber_chat_id or chat_id
    cre_rl = custom_re
    if db and cid_data:
        if cre_rl is None and hasattr(db, 'baca_pref_game'):
            pref_rl = db.baca_pref_game(cid_data)
            cre_rl = _kompilasi_regex_opsional(pref_rl.get('regex_roulette'))
        pesan = db.ambil_pesan_arsip(cid_data, pengirim=pengirim, batas=batas_scan, urut='asc')
        for m in pesan:
            tx = m.get('text') or ''
            rec = _ekstrak_ronde_roulette(tx)
            if rec is None and cre_rl is not None:
                rec = _ekstrak_ronde_roulette(tx, custom_re=cre_rl)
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

    # Daftar kandidat aman bawaan: HANYA even-money (48.6%) & dozen (32.4%), TIDAK PERNAH 0/Hijau kecuali diminta eksplisit!
    boleh_set = set(pilihan_diizinkan) if pilihan_diizinkan else {'merah', 'hitam', 'ganjil', 'genap', 'd1', 'd2', 'd3'}
    kandidat_angka = []
    if pilihan_diizinkan is not None:
        for ch_x in pilihan_diizinkan:
            if str(ch_x).isdigit() and 0 <= int(ch_x) <= 36:
                kandidat_angka.append(str(ch_x))
    elif izinkan_angka and n_angka >= 300:
        dist_num = Counter(r['angka'] for r in berangka if r['angka'] not in ('0', '00'))
        for num_s, cnt_n in dist_num.most_common(3):
            if cnt_n >= 15:
                kandidat_angka.append(num_s)

    last_warna = ronde[-1]['warna'] if ronde else ''
    streak_warna_len = 0
    if last_warna:
        for r in reversed(ronde):
            if r.get('warna') == last_warna:
                streak_warna_len += 1
            else:
                break

    kandidat_evaluasi = []

    def _evaluasi_opsi(choice, p_theory, b_odds, prior_m, min_n_bias, pakai_berangka=False, alpha_sig=0.05):
        data_src = berangka if pakai_berangka else ronde
        n_src = len(data_src)
        hits = 0
        # 1. Transisi Markov orde-1 (setelah warna terakhir)
        n_after = 0
        hits_after = 0
        # 2. Pola streak-run orde-2 (setelah 2+ warna sama berturut-turut)
        n_streak = 0
        hits_streak = 0
        # 3. EWMA jendela terbaru (50 spin terakhir) untuk deteksi shift halus & tie-break
        ewma_hit = 0.0
        ewma_tot = 0.0
        jendela_awal = max(0, n_src - 50)

        for idx, r in enumerate(data_src):
            ok = _cocok_pilihan_roulette(choice, r.get('angka'), r.get('warna'))
            if ok:
                hits += 1
            if idx >= jendela_awal:
                w_rec = 0.94 ** (n_src - 1 - idx)
                ewma_tot += w_rec
                if ok:
                    ewma_hit += w_rec
            if last_warna and idx > 0 and data_src[idx - 1].get('warna') == last_warna:
                n_after += 1
                if ok:
                    hits_after += 1
                if streak_warna_len >= 2 and idx >= 2 and data_src[idx - 2].get('warna') == last_warna:
                    n_streak += 1
                    if ok:
                        hits_streak += 1

        p_emp = (hits / n_src) if n_src > 0 else p_theory
        p_post = (hits + prior_m * p_theory) / (n_src + prior_m)
        z_m, p_val = binomial_z_p_value(hits, n_src, p_theory) if n_src >= 20 else (0.0, 1.0)
        # Hanya anggap p-value marginal bermakna jika arahnya positif (di atas teori!)
        p_val_pos = p_val if z_m > 0 else 1.0

        p_final = p_post
        sumber_bias = 'marginal'
        p_val_terbaik = p_val_pos

        if last_warna and n_after >= 15:
            p_cond = (hits_after + 30.0 * p_post) / (n_after + 30.0)
            z_mk, p_val_m = binomial_z_p_value(hits_after, n_after, p_theory)
            if z_mk > 0 and p_val_m < alpha_sig and p_cond > p_post:
                p_final = p_cond
                sumber_bias = f'markov(setelah {last_warna})'
                p_val_terbaik = min(p_val_terbaik, p_val_m)
            else:
                p_final = 0.85 * p_post + 0.15 * p_cond

        if streak_warna_len >= 2 and n_streak >= 12:
            p_st = (hits_streak + 25.0 * p_post) / (n_streak + 25.0)
            z_st, p_val_st = binomial_z_p_value(hits_streak, n_streak, p_theory)
            if z_st > 0 and p_val_st < alpha_sig and p_st > p_final:
                p_final = p_st
                sumber_bias = f'streak({streak_warna_len}x {last_warna})'
                p_val_terbaik = min(p_val_terbaik, p_val_st)
            else:
                p_final = 0.90 * p_final + 0.10 * p_st

        # Sedikit bobot recency (5%) agar adaptif terhadap perubahan pola terkini tanpa overfit
        if ewma_tot > 0:
            p_ewma = ewma_hit / ewma_tot
            p_skor = 0.95 * p_final + 0.05 * p_ewma
        else:
            p_skor = p_final

        ev_post = (b_odds + 1.0) * p_final - 1.0
        bias_valid = bool(
            n_src >= min_n_bias
            and ev_post > 0.008
            and p_val_terbaik < alpha_sig
        )
        return {
            'choice': choice,
            'hits': hits,
            'n': n_src,
            'p_emp': p_emp,
            'p_theory': p_theory,
            'p_final': p_final,
            'p_skor': p_skor,
            'odds': b_odds,
            'ev': ev_post,
            'p_value': p_val_terbaik,
            'bias_valid': bias_valid,
            'sumber_bias': sumber_bias,
            'variansi_rendah': b_odds <= 1.0,
        }

    # Evaluasi opsi even-money (merah, hitam, ganjil, genap) & dozen (d1, d2, d3)
    p_even = 18.0 / total_slot
    for ch in ('merah', 'hitam'):
        if ch in boleh_set:
            kandidat_evaluasi.append(_evaluasi_opsi(ch, p_even, 1.0, prior_m=50.0, min_n_bias=25, pakai_berangka=False))
    if n_angka > 0:
        for ch in ('ganjil', 'genap'):
            if ch in boleh_set:
                kandidat_evaluasi.append(_evaluasi_opsi(ch, p_even, 1.0, prior_m=50.0, min_n_bias=25, pakai_berangka=True))
        p_doz = 12.0 / total_slot
        for ch in ('d1', 'd2', 'd3'):
            if ch in boleh_set:
                kandidat_evaluasi.append(_evaluasi_opsi(ch, p_doz, 2.0, prior_m=55.0, min_n_bias=35, pakai_berangka=True))
        if kandidat_angka:
            p_num = 1.0 / total_slot
            alpha_num = 0.05 / total_slot  # Koreksi Bonferroni ketat (p < 0.00135) agar tidak false-positive!
            for num_s in kandidat_angka:
                kandidat_evaluasi.append(
                    _evaluasi_opsi(num_s, p_num, 35.0, prior_m=220.0, min_n_bias=300, pakai_berangka=True, alpha_sig=alpha_num)
                )

    if not kandidat_evaluasi:
        kandidat_evaluasi.append(_evaluasi_opsi('merah', p_even, 1.0, prior_m=50.0, min_n_bias=25, pakai_berangka=False))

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
        terpilih = max(kandidat_bias, key=lambda k: (k['ev'], k['p_final']))
        f_kelly = min(0.05, 0.25 * (terpilih['ev'] / max(1.0, terpilih['odds'])))
        bet_dipilih = max(mn_bet, min(mx_bet, s_int, int(round(s_int * f_kelly)))) if s_int >= mn_bet else 0
        mode_keputusan = 'bias_ev_positif'
        alasan = (
            f'Bias signifikan terdeteksi pada `{terpilih["choice"]}` ({terpilih["sumber_bias"]}): '
            f'aktual {terpilih["p_emp"] * 100:.1f}% vs teori {terpilih["p_theory"] * 100:.1f}%, '
            f'EV posterior {terpilih["ev"] * 100:+.2f}%, p={terpilih["p_value"]:.4f} -> Quarter-Kelly bet {bet_dipilih:,}.'
        )
    else:
        # Tidak ada bias signifikan -> prioritaskan opsi even-money (merah/hitam/ganjil/genap, peluang 48.6%) dengan skor terbaik
        even_list = [k for k in kandidat_evaluasi if k['variansi_rendah']]
        terpilih = max(even_list or kandidat_evaluasi, key=lambda k: (k['ev'], k['p_skor'], k['p_final']))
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
            f'Main konservatif flat min_bet {bet_dipilih:,} di `{terpilih["choice"]}` (peluang ~48.6%, variansi terendah, '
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


_KUNCI_PREF_DM_GLOBAL = '__dm_default__'


def _is_dm_jid(chat_id):
    cid = str(chat_id or '').strip()
    return cid.endswith('@s.whatsapp.net') or cid.endswith('@lid')


def _ekstrak_digits_dm(chat_id):
    cid = str(chat_id or '').strip()
    if not cid or cid.endswith('@g.us') or cid.endswith('@lid'):
        return ''
    base = cid.split('@', 1)[0].split(':', 1)[0]
    digits = re.sub(r'\D', '', base)
    if digits.startswith('08'):
        digits = '62' + digits[1:]
    elif digits.startswith('8') and 9 <= len(digits) <= 13:
        digits = '62' + digits
    return digits if 8 <= len(digits) <= 16 else ''


def _normalisasi_jid_dm(raw):
    """Normalisasi nomor WA / JID DM (mis. `0812-3456-789`, `+62812...`, `12345:2@lid`) ke JID DM bersih."""
    s = str(raw or '').strip()
    if not s:
        return ''
    s = s.lstrip('@') if not s.endswith(('@s.whatsapp.net', '@lid', '@g.us')) else s
    if s.startswith('import:') or s.endswith('@g.us'):
        return ''
    if s.endswith('@lid'):
        base = s.split('@', 1)[0].split(':', 1)[0].strip()
        return f'{base}@lid' if base and re.fullmatch(r'\d{5,24}', base) else ''
    if s.endswith('@s.whatsapp.net'):
        base = s.split('@', 1)[0].split(':', 1)[0].strip()
        digits = re.sub(r'\D', '', base)
    else:
        digits = re.sub(r'\D', '', s)
    if digits.startswith('08'):
        digits = '62' + digits[1:]
    elif digits.startswith('8') and 9 <= len(digits) <= 13:
        digits = '62' + digits
    if 8 <= len(digits) <= 16:
        return f'{digits}@s.whatsapp.net'
    return ''


# ---------------------------------------------------------------------------
# 3. State Machine Auto-Play Mandiri & Guardrails (`GameAutoManager`)
# ---------------------------------------------------------------------------
class GameAutoManager:
    """Pengelola sesi Auto-Play mandiri (Grup & DM: Roulette/Frenzy, Blackjack, Mines, & Togel) thread-safe dengan guardrails."""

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
        game_lbl = s['game'].upper()
        if s['game'] == 'roulette' and s.get('frenzy'):
            game_lbl += f' ⚡FRENZY ({s["prefix_cmd"]}{s["cmd_spin"]} instan)'
        elif s['game'] == 'togel':
            if s.get('togel_mode'):
                game_lbl += f' ({s["togel_mode"].upper()})'
            if s.get('frenzy'):
                game_lbl += f' ⚡FRENZY ({s["prefix_cmd"]}{s["cmd_undi"]} instan)'
        elif s['game'] == 'mines':
            m_est = estimasi_mult_mines(bom=s.get('mines_bom', 3), buka=s.get('mines_target_buka', 3))
            game_lbl += f' ({s.get("mines_bom", 3)} bom • buka {s.get("mines_target_buka", 3)} sekaligus -> cashout ~x{m_est:.2f})'
        elif s['game'] == 'tower':
            lvl_t = normalisasi_level_tower(s.get('tower_level', 'easy'))
            naik_t = max(1, min(9, int(s.get('tower_target_naik') or 2)))
            m_est = estimasi_mult_tower(level=lvl_t, naik=naik_t)
            game_lbl = f'DRAGON TOWER ({lvl_t} • naik {naik_t} lantai acak -> cashout ~x{m_est:.2f})'
        label_tujuan = 'Tujuan DM' if s.get('is_dm') else 'Grup'
        b_info = s.get('bounty') or None
        baris = [
            f'🎮 *{judul}*',
            f'• {label_tujuan}: {nama} | Bot target: `{bot_lbl}`',
            f'• Game: {game_lbl} | Mode: {s["mode"]} | State: {s["state"]}',
        ]
        if b_info:
            baris.append(
                f'• 🎯 Bounty: *#{b_info["id"]}* (Hadiah *{int(b_info.get("hadiah") or 0):,}* • jalan terus sampai selesai!)'
            )
        baris.extend([
            f'• Ronde: {total_r}/{s["max_ronde"]} (Menang: {s["menang"]}, Kalah: {s["kalah"]}, Seri: {s["seri"]} | WR: {wr:.1f}%)',
            f'• Saldo: {s["saldo"]:,} (Modal: {s["modal_awal"]:,} | P/L: {tanda}{profit:,}){ket_saldo}',
        ])
        bm_lbl = _normalisasi_mode_bet(s.get('bet_mode'))
        if bm_lbl == 'flat':
            bet_lbl = 'flat'
        elif bm_lbl == 'bold':
            bet_lbl = 'bold'
        elif bm_lbl == 'pct':
            pv = float(s.get('bet_pct') or 5.0)
            pv_s = f'{pv:.1f}'.rstrip('0').rstrip('.')
            bet_lbl = f'pct {pv_s}%'
        else:
            bet_lbl = 'paroli'
        baris.append(
            f'• Guardrails: Bet {s["min_bet"]:,}–{s["max_bet"]:,} ({bet_lbl}) | SL -{s["stop_loss"]:,} | TP +{s["take_profit"]:,}'
        )
        info_extra = []
        if s.get('win_streak', 0) > 0:
            info_extra.append(f'Streak menang: {s["win_streak"]}x')
        elif s.get('lose_streak', 0) > 0:
            info_extra.append(f'Streak kalah: {s["lose_streak"]}x')
        peak_p = int(s.get('peak_profit') or 0)
        if peak_p > 0:
            info_extra.append(f'Puncak P/L: +{peak_p:,}')
            ambang_k = max(s['min_bet'] * 4, int(s['take_profit'] * 0.65))
            if s.get('kunci_untung', True) and ambang_k < s['take_profit'] and peak_p >= ambang_k:
                batas_k = max(s['min_bet'], int(peak_p * 0.50))
                info_extra.append(f'🔒 Kunci untung aktif (min +{batas_k:,})')
        if info_extra:
            baris.append('• Momentum: ' + ' | '.join(info_extra))
        if s.get('alasan_berhenti'):
            baris.append(f'• Alasan berhenti: {s["alasan_berhenti"]}')
        elif s.get('last_decision_note'):
            baris.append(f'• Langkah terakhir: {s["last_decision_note"]}')
        return '\n'.join(baris)

    @staticmethod
    def _max_bet_otomatis(saldo, min_bet, stop_loss, bet_mode='paroli', bet_pct=5.0):
        sb = max(1, int(saldo))
        mn = max(1, int(min_bet))
        bm = _normalisasi_mode_bet(bet_mode)
        if bm == 'bold':
            return max(mn, sb)
        if bm == 'pct':
            pct_f = max(10.0, min(50.0, float(bet_pct or 5.0)))
            return max(mn, min(sb, max(mn * 8, int(sb * (pct_f / 100.0)))))
        return max(mn, min(sb, max(mn * 8, int(sb * 0.10))))

    @staticmethod
    def _max_bet_ronde(s):
        mx = int(s['max_bet'])
        if not s.get('max_bet_auto'):
            return mx
        bm = _normalisasi_mode_bet(s.get('bet_mode'))
        sb = max(1, int(s.get('saldo') or 0))
        if bm == 'bold':
            return max(mx, sb)
        if bm == 'pct':
            pv = max(1.0, min(50.0, float(s.get('bet_pct') or 5.0)))
            return max(mx, int(round(sb * (pv / 100.0))))
        return mx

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
        elif not s.get('bounty'):
            s['min_bet'] = min(sb, s['min_bet'])
        if s.get('sl_auto'):
            s['stop_loss'] = max(s['min_bet'], max(s['min_bet'] * 5, int(sb * 0.25)))
        if s.get('max_bet_auto'):
            s['max_bet'] = self._max_bet_otomatis(
                sb, s['min_bet'], s['stop_loss'], bet_mode=s.get('bet_mode', 'paroli'), bet_pct=s.get('bet_pct', 5.0)
            )
        else:
            s['max_bet'] = max(s['min_bet'], s['max_bet'])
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
        frenzy=None,
        auto_spin_delay=None,
        bet_mode='',
        bet_pct=None,
        kunci_untung=None,
        mines_bom=None,
        mines_target_buka=None,
        tower_level='',
        tower_target_naik=None,
        bot_sender='',
        reply_to_bot=None,
        delay_min=None,
        delay_max=None,
        timeout_balasan=150.0,
        resend_interval=30.0,
        mode='auto',
        prefix_cmd='',
        cmd_roulette='',
        cmd_spin='',
        cmd_bj='',
        cmd_hit='',
        cmd_stand='',
        cmd_double='',
        cmd_split='',
        cmd_togel='',
        cmd_undi='',
        cmd_mines='',
        cmd_buka='',
        cmd_tower='',
        cmd_naik='',
        cmd_cashout='',
        cmd_saldo='',
        togel_mode='',
        togel_arg_order='',
        alias_pilihan=None,
        bounty_info=None,
        bot_phone='',
        bot_lid='',
        sekarang_mono=None,
    ):
        cid = str(chat_id or '').strip()
        is_dm = _is_dm_jid(cid)
        if not cid or cid.startswith('import:') or (not cid.endswith('@g.us') and not is_dm):
            raise ValueError(
                'Target grup live WhatsApp (`@g.us`) atau DM bot game (`628xxx@s.whatsapp.net` / `@lid`) wajib valid untuk Auto-Play. '
                '(Arsip `import:...` hanya bisa dipakai sebagai `sumber` analisis, bukan tujuan kirim chat.)'
            )
        if is_dm:
            cid_norm = _normalisasi_jid_dm(cid)
            if cid_norm:
                cid = cid_norm
        g = str(game or 'roulette').strip().lower()
        if g in ('frenzy', 'rlfrenzy', 'roulette_frenzy'):
            g = 'roulette'
            frenzy = True
        elif g in ('bj', '21'):
            g = 'blackjack'
        elif g in ('rl', 'rolet'):
            g = 'roulette'
        elif g in ('tg', 'tebak', 'tebakangka', 'angka', 'lotre', 'lottery'):
            g = 'togel'
        elif g in ('mine', 'mines', 'ranjau', 'bom'):
            g = 'mines'
        elif g in ('dt', 'tower', 'dragontower', 'dragon_tower', 'menara'):
            g = 'tower'
        if g not in ('roulette', 'blackjack', 'togel', 'mines', 'tower'):
            raise ValueError('Game harus `roulette` (`rl` / `frenzy`), `blackjack` (`bj`), `mines`, `tower` (`dt`), atau `togel` (`tebak`).')

        # Auto-muat profil grup/DM tersimpan & intel cepat dari arsip SQLite (0 ms, tanpa AI)
        pref = {}
        if hasattr(self.db, 'baca_pref_game'):
            if is_dm:
                pref_glob = self.db.baca_pref_game(_KUNCI_PREF_DM_GLOBAL) or {}
                pref_dm = self.db.baca_pref_game(cid) or {}
                pref = {**pref_glob, **pref_dm}
            else:
                pref = self.db.baca_pref_game(cid) or {}
        sumber_intel = str(sumber_chat_id or '').strip() or ('' if is_dm else cid)
        intel = (
            ekstrak_intel_grup(
                self.db,
                sumber_intel,
                bot_sender=bot_sender,
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                batas=3000,
                izinkan_ai_fallback=False,
            )
            if sumber_intel
            else {}
        )
        pref_info = intel.get('prefix_info') or {}

        if is_dm:
            bot_eff = str(bot_sender or '').strip()
        else:
            bot_eff = str(bot_sender or '').strip() or str(pref.get('bot_sender') or '').strip() or intel.get('bot_terdeteksi') or ''

        # Sanitasi nama command tersimpan di DB/auto-detect agar typo seperti `/baj` tidak pernah terkirim!
        def _pilih_cmd(explicit_val, pref_val, info_val, default_val, allowed_set):
            exp = str(explicit_val or '').strip().lstrip('/.!#')
            if exp:
                return exp
            for cand in (pref_val, info_val):
                c = str(cand or '').strip().lstrip('/.!#').lower()
                if c and c in allowed_set:
                    return c
            return default_val

        pref_eff = str(prefix_cmd or '').strip() or str(pref.get('prefix') or '').strip() or pref_info.get('prefix') or '/'
        if pref_eff not in ('/', '.', '!', '#'):
            pref_eff = '/'
        cmd_rl_eff = _pilih_cmd(cmd_roulette, pref.get('cmd_roulette'), pref_info.get('cmd_roulette'), 'roulette', {'roulette', 'rolet', 'rl'})
        cmd_spin_eff = _pilih_cmd(cmd_spin, pref.get('cmd_spin'), pref_info.get('cmd_spin'), 'spin', {'spin', 'putar'})
        cmd_bj_eff = _pilih_cmd(cmd_bj, pref.get('cmd_bj'), pref_info.get('cmd_bj'), 'bj', {'bj', 'blackjack'})
        cmd_hit_eff = _pilih_cmd(cmd_hit, pref.get('cmd_hit'), '', 'hit', {'hit'})
        cmd_stand_eff = _pilih_cmd(cmd_stand, pref.get('cmd_stand'), '', 'stand', {'stand'})
        cmd_double_eff = _pilih_cmd(cmd_double, pref.get('cmd_double'), '', 'double', {'double', 'dbl'})
        cmd_split_eff = _pilih_cmd(cmd_split, pref.get('cmd_split'), '', 'split', {'split'})
        cmd_togel_eff = _pilih_cmd(cmd_togel, pref.get('cmd_togel'), pref_info.get('cmd_togel'), 'togel', {'togel', 'tg', 'tebak', 'tebakangka', 'lotre', 'lottery'})
        cmd_undi_eff = _pilih_cmd(cmd_undi, pref.get('cmd_undi'), pref_info.get('cmd_undi'), 'undi', {'undi', 'draw'})
        cmd_mines_eff = _pilih_cmd(cmd_mines, pref.get('cmd_mines'), '', 'mines', {'mines', 'mine'})
        cmd_buka_eff = _pilih_cmd(cmd_buka, pref.get('cmd_buka'), '', 'buka', {'buka', 'open', 'klik', 'pilih'})
        cmd_tower_eff = _pilih_cmd(cmd_tower, pref.get('cmd_tower'), '', 'tower', {'tower', 'dt', 'dragontower'})
        cmd_naik_eff = _pilih_cmd(cmd_naik, pref.get('cmd_naik'), '', 'naik', {'naik', 'climb', 'pilih'})
        cmd_cashout_eff = _pilih_cmd(cmd_cashout, pref.get('cmd_cashout'), '', 'cashout', {'cashout', 'co', 'ambil'})
        cmd_saldo_eff = _pilih_cmd(
            cmd_saldo,
            pref.get('cmd_saldo'),
            pref_info.get('cmd_saldo'),
            'saldo' if is_dm else '',
            {'saldo', 'bal', 'balance', 'koin', 'coins', 'dompet', 'wallet', 'ceksaldo'},
        )
        # Bot Sunday selalu memakai `/saldo` (bukan `/bal`) -> otomatis perbaiki bila DB lama sempat menyimpan `bal`
        if not str(cmd_saldo or '').strip():
            if (is_dm or 'sunday' in bot_eff.lower()) and cmd_saldo_eff and cmd_saldo_eff != 'saldo':
                cmd_saldo_eff = 'saldo'
            elif pref_info.get('cmd_saldo') == 'saldo' and cmd_saldo_eff in ('bal', 'balance'):
                cmd_saldo_eff = 'saldo'

        togel_mode_eff = str(togel_mode or '').strip() or str(pref.get('togel_mode') or '').strip()
        togel_order_eff = str(togel_arg_order or '').strip() or str(pref.get('togel_arg_order') or '').strip()
        mines_bom_eff = max(1, min(24, int(mines_bom if mines_bom is not None else (pref.get('mines_bom') or 3))))
        mines_buka_eff = max(1, min(25 - mines_bom_eff, int(mines_target_buka if mines_target_buka is not None else (pref.get('mines_target_buka') or 3))))
        tower_level_eff = normalisasi_level_tower(tower_level or pref.get('tower_level') or 'easy')
        tower_naik_eff = max(1, min(9, int(tower_target_naik if tower_target_naik is not None else (pref.get('tower_target_naik') or 2))))
        reply_eff = bool(pref.get('reply_to_bot', False)) if reply_to_bot is None else bool(reply_to_bot)
        bias_eff = bool(pref.get('hanya_saat_bias', False)) if hanya_saat_bias is None else bool(hanya_saat_bias)
        frenzy_eff = (bool(pref.get('frenzy', False)) if frenzy is None else bool(frenzy)) if g in ('roulette', 'togel') else False
        is_bounty = bool(isinstance(bounty_info, dict) and bounty_info.get('id') is not None)
        if is_bounty:
            bet_mode_eff = _normalisasi_mode_bet(bet_mode or 'flat')
            kunci_untung_eff = False if kunci_untung is None else bool(kunci_untung)
        else:
            bet_mode_raw = str(bet_mode or pref.get('bet_mode') or 'paroli').strip().lower()
            bet_mode_eff = _normalisasi_mode_bet(bet_mode_raw)
            kunci_untung_eff = bool(pref.get('kunci_untung', True)) if kunci_untung is None else bool(kunci_untung)
        bet_pct_raw = bet_pct if bet_pct is not None else (pref.get('bet_pct') if pref.get('bet_pct') is not None else 5.0)
        bet_pct_eff = max(1.0, min(50.0, float(bet_pct_raw or 5.0)))
        m_mode = 'dry_run' if str(mode or 'auto').strip().lower() in ('dry_run', 'dry', 'simulasi', 'tes') else 'auto'

        # Penentuan saldo awal otomatis (explicit > estimasi saldo BotKita di chat + auto-rebase > cek saldo otomatis > default 10000 + auto-rebase)
        cek_saldo_dulu = False
        saldo_tersinkron = True
        if modal_awal is not None:
            m_awal = max(1, int(modal_awal))
        elif intel.get('saldo_bot_kita') and int(intel['saldo_bot_kita'].get('saldo') or 0) > 0:
            m_awal = int(intel['saldo_bot_kita']['saldo'])
            # Arsip `/top` bisa sudah basi -> tetap auto-rebase modal_awal dari saldo real balasan ronde pertama!
            saldo_tersinkron = False
        else:
            m_awal = max(1, int(pref.get('modal_awal') or 10000))
            saldo_tersinkron = False
            if m_mode == 'auto' and cmd_saldo_eff:
                cek_saldo_dulu = True

        min_bet_auto = (not is_bounty) and (min_bet is None and not pref.get('min_bet'))
        max_bet_auto = (not is_bounty) and (max_bet is None and not pref.get('max_bet'))
        sl_auto = (not is_bounty) and (stop_loss is None)
        tp_auto = (not is_bounty) and (take_profit is None)

        if is_bounty:
            b_bounty_min = max(1, int(bounty_info.get('min_bet') or 10))
            b_min = max(b_bounty_min, int(min_bet or 0))
            sl = max(1, int(stop_loss)) if stop_loss is not None else max(m_awal, 10_000_000)
            b_max = max(b_min, int(max_bet)) if max_bet is not None else b_min
            tp = max(b_min, int(take_profit)) if take_profit is not None else 100_000_000
            r_max = max(1, min(1_000_000, int(max_ronde if max_ronde is not None else 1_000_000)))
        else:
            b_min_raw = min_bet if min_bet is not None else (pref.get('min_bet') or _hitung_bet_otomatis(m_awal))
            b_min = max(1, min(m_awal, int(b_min_raw)))
            if stop_loss is not None:
                # Hormati batas Stop-Loss eksplisit user: jangan pernah diam-diam dinaikkan melebihi angka user!
                sl = max(1, int(stop_loss))
                if b_min > sl:
                    b_min = sl
            else:
                sl = max(b_min, max(b_min * 5, int(m_awal * 0.25)))
            b_max_auto_val = self._max_bet_otomatis(m_awal, b_min, sl, bet_mode=bet_mode_eff, bet_pct=bet_pct_eff)
            b_max_raw = max_bet if max_bet is not None else (pref.get('max_bet') or b_max_auto_val)
            # Pertahankan max_bet eksplisit meski di atas modal_awal (agar tetap bisa naik saat saldo tumbuh);
            # hitung_bet_adaptif selalu membatasi bet aktual <= saldo berjalan & <= stop_loss!
            b_max = max(b_min, min(m_awal, int(b_max_raw)) if max_bet_auto else int(b_max_raw))
            tp = max(b_min, int(take_profit if take_profit is not None else max(b_min * 5, int(m_awal * 0.50))))
            r_max = max(1, min(500, int(max_ronde if max_ronde is not None else (pref.get('max_ronde') or 20))))

        # Mode Frenzy & Bounty memakai jeda cepat antar ronde (1.5-2.5 dtk), mode normal tetap 4-9 dtk
        default_dmin = 1.5 if (frenzy_eff or is_bounty) else 4.0
        default_dmax = 2.5 if (frenzy_eff or is_bounty) else 9.0
        d_min = max(1.0, min(60.0, float(default_dmin if delay_min is None else delay_min)))
        d_max = max(d_min, min(120.0, float(default_dmax if delay_max is None else delay_max)))
        kini = time.monotonic() if sekarang_mono is None else float(sekarang_mono)

        with self._lock:
            sesi = {
                'chat_id': cid,
                'is_dm': is_dm,
                'dm_phone': _ekstrak_digits_dm(cid) if is_dm else '',
                'alt_chat_id': '',
                'chat_name': str(chat_name or '').strip(),
                'sumber_chat_id': str(sumber_chat_id or '').strip(),
                'game': g,
                'mode': m_mode,
                'frenzy': frenzy_eff,
                'bounty': dict(bounty_info) if is_bounty else None,
                'bounty_pending_id': None,
                'bounty_pending_opts': None,
                'bet_mode': bet_mode_eff,
                'bet_pct': bet_pct_eff,
                'kunci_untung': kunci_untung_eff,
                'auto_spin_delay': float(auto_spin_delay) if auto_spin_delay is not None else None,
                'spin_sent_this_round': False,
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
                'timeout_balasan': max(10.0, min(300.0, float(timeout_balasan))),
                'resend_interval': max(10.0, min(120.0, float(resend_interval))),
                'prefix_cmd': pref_eff,
                'cmd_roulette': cmd_rl_eff,
                'cmd_spin': cmd_spin_eff,
                'cmd_bj': cmd_bj_eff,
                'cmd_hit': cmd_hit_eff,
                'cmd_stand': cmd_stand_eff,
                'cmd_double': cmd_double_eff,
                'cmd_split': cmd_split_eff,
                'cmd_togel': cmd_togel_eff,
                'cmd_undi': cmd_undi_eff,
                'cmd_mines': cmd_mines_eff,
                'cmd_buka': cmd_buka_eff,
                'cmd_tower': cmd_tower_eff,
                'cmd_naik': cmd_naik_eff,
                'cmd_cashout': cmd_cashout_eff,
                'cmd_saldo': cmd_saldo_eff,
                'togel_mode': togel_mode_eff,
                'togel_arg_order': togel_order_eff,
                'togel_payout': 70.0,
                'mines_bom': mines_bom_eff,
                'mines_target_buka': mines_buka_eff,
                'mines_plan': [],
                'mines_opened': [],
                'mines_steps': 0,
                'mines_last_tile': None,
                'mines_last_batch': [],
                'mines_last_mult': 1.0,
                'mines_start_sticker_seen': False,
                'mines_buka_sent': False,
                'tower_level': tower_level_eff,
                'tower_target_naik': tower_naik_eff,
                'tower_plan': [],
                'tower_steps': 0,
                'tower_last_batch': [],
                'tower_last_mult': 1.0,
                'tower_start_sticker_seen': False,
                'tower_naik_sent': False,
                'regex_roulette': _kompilasi_regex_opsional(pref.get('regex_roulette')),
                'regex_bj': _kompilasi_regex_opsional(pref.get('regex_bj')),
                'regex_togel': _kompilasi_regex_opsional(pref.get('regex_togel')),
                'regex_saldo': _kompilasi_regex_opsional(pref.get('regex_saldo')),
                'alias_pilihan': dict(alias_pilihan or {}),
                'ronde_selesai': 0,
                'menang': 0,
                'kalah': 0,
                'seri': 0,
                'win_streak': 0,
                'lose_streak': 0,
                'peak_profit': 0,
                'pnl_ronde': 0,
                'current_bet': 0,
                'current_choice': '',
                'last_action': '',
                'last_bj_hand': None,
                'bj_in_split': False,
                'bj_split_idx': 0,
                'bj_split_doubles': 0,
                'bj_hand_turn_steps': 0,
                'hand_steps': 0,
                'last_sent_msg_ids': [],
                'last_action_msg_id': '',
                'last_sent_action': None,
                'last_sent_at': None,
                'resend_count': 0,
                'waiting_since': None,
                'parse_errors': 0,
                'cooldown_hits': 0,
                'spin_live': [],
                'togel_live': [],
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

            judul_mulai = f'Auto-Hunt Bounty #{bounty_info["id"]} Dimulai' if is_bounty else 'Sesi Auto-Play Dimulai'
            ring = self._format_rekap_sesi(sesi, judul=judul_mulai)
            return {
                'ok': True,
                'teks': ring,
                'active_groups': self.grup_aktif(),
                'game_session_active': self.ada_sesi_aktif(),
                'next_command': sesi['pending_action']['text'] if sesi.get('pending_action') else '',
            }

    def mulai_cek_bounty(
        self,
        chat_id,
        *,
        chat_name='',
        bot_sender='',
        pending_bounty_id=None,
        bounty_opts=None,
        prefix_cmd='/',
        bot_phone='',
        bot_lid='',
        sekarang_mono=None,
    ):
        """Kirim `/bounty` live ke target grup/DM Sunday untuk membaca daftar bounty terbaru (dan opsional langsung jalankan ID pilihan)."""
        cid = str(chat_id or '').strip()
        is_dm = _is_dm_jid(cid)
        if not cid or cid.startswith('import:') or (not cid.endswith('@g.us') and not is_dm):
            raise ValueError('Target grup live (`@g.us`) atau DM Sunday (`08xxx` / `@s.whatsapp.net`) wajib valid.')
        if is_dm:
            cid = _normalisasi_jid_dm(cid) or cid
        pref = self.db.baca_pref_game(cid) if hasattr(self.db, 'baca_pref_game') else {}
        bot_eff = '' if is_dm else (str(bot_sender or '').strip() or str(pref.get('bot_sender') or '').strip())
        pref_eff = str(prefix_cmd or pref.get('prefix') or '/').strip()
        if pref_eff not in ('/', '.', '!', '#'):
            pref_eff = '/'
        cmd_bty = f'{pref_eff}bounty'
        kini = time.monotonic() if sekarang_mono is None else float(sekarang_mono)

        with self._lock:
            sesi = {
                'chat_id': cid,
                'is_dm': is_dm,
                'dm_phone': _ekstrak_digits_dm(cid) if is_dm else '',
                'alt_chat_id': '',
                'chat_name': str(chat_name or '').strip(),
                'sumber_chat_id': '',
                'game': 'bounty_check',
                'mode': 'auto',
                'frenzy': False,
                'bounty': None,
                'bounty_pending_id': int(pending_bounty_id) if pending_bounty_id is not None else None,
                'bounty_pending_opts': dict(bounty_opts or {}) if bounty_opts else None,
                'bounty_bot_phone': str(bot_phone or ''),
                'bounty_bot_lid': str(bot_lid or ''),
                'bet_mode': 'flat',
                'bet_pct': 5.0,
                'kunci_untung': False,
                'auto_spin_delay': None,
                'spin_sent_this_round': False,
                'aktif': True,
                'state': 'QUEUED_BOUNTY_CHECK',
                'modal_awal': 10000,
                'saldo': 10000,
                'saldo_tersinkron': False,
                'min_bet': 10,
                'max_bet': 10,
                'min_bet_auto': False,
                'max_bet_auto': False,
                'sl_auto': False,
                'tp_auto': False,
                'stop_loss': 10000,
                'take_profit': 10000,
                'max_ronde': 1,
                'hanya_saat_bias': False,
                'bot_sender': bot_eff.lower(),
                'reply_to_bot': False,
                'delay_min': 1.5,
                'delay_max': 2.5,
                'timeout_balasan': 60.0,
                'resend_interval': 25.0,
                'prefix_cmd': pref_eff,
                'cmd_saldo': 'saldo',
                'ronde_selesai': 0,
                'menang': 0,
                'kalah': 0,
                'seri': 0,
                'win_streak': 0,
                'lose_streak': 0,
                'peak_profit': 0,
                'pnl_ronde': 0,
                'current_bet': 0,
                'current_choice': '',
                'last_action': 'bounty',
                'last_bj_hand': None,
                'hand_steps': 0,
                'last_sent_msg_ids': [],
                'last_sent_action': None,
                'last_sent_at': None,
                'resend_count': 0,
                'waiting_since': None,
                'parse_errors': 0,
                'cooldown_hits': 0,
                'spin_live': [],
                'togel_live': [],
                'pending_action': {
                    'chat_id': cid,
                    'text': cmd_bty,
                    'reply_msg_key': None,
                    'execute_after': kini + 0.8,
                    'next_state': 'CHECKING_BOUNTY',
                    'dry_run': False,
                },
                'last_decision_note': f'Baca daftar bounty: {cmd_bty}',
                'alasan_berhenti': '',
                'owner_dm_pending': '',
                'updated_at': kini,
            }
            self._sesi[cid] = sesi
            tujuan_lbl = f'DM `{cid}`' if is_dm else f'*{chat_name or cid}*'
            if pending_bounty_id is not None:
                teks_k = f'🎯 Mengirim `{cmd_bty}` ke {tujuan_lbl} untuk mengecek & langsung menjalankan *Bounty #{pending_bounty_id}*...'
            else:
                teks_k = f'🎯 Mengirim `{cmd_bty}` ke {tujuan_lbl} — daftar bounty aktif akan langsung dikirim ke DM begitu Sunday membalas.'
            return {
                'ok': True,
                'teks': teks_k,
                'active_groups': self.grup_aktif(),
                'game_session_active': self.ada_sesi_aktif(),
                'next_command': cmd_bty,
            }

    def mulai_bounty(
        self,
        chat_id,
        bounty_item,
        *,
        chat_name='',
        opsi=None,
        bot_phone='',
        bot_lid='',
        sekarang_mono=None,
    ):
        """Mulai sesi Auto-Hunt terus-menerus untuk 1 item bounty sampai selesai."""
        if not isinstance(bounty_item, dict) or not bounty_item.get('supported'):
            raise ValueError(f'Bounty #{(bounty_item or {}).get("id", "?")} ({(bounty_item or {}).get("game_raw", "?")}) belum didukung untuk Auto-Hunt.')
        op = dict(opsi or {})
        g = bounty_item['game']
        kwargs = {
            'game': g,
            'chat_name': chat_name,
            'modal_awal': op.get('modal'),
            'min_bet': max(int(bounty_item.get('min_bet') or 10), int(op.get('min_bet') or 0)),
            'max_bet': op.get('max_bet'),
            'stop_loss': op.get('sl'),
            'take_profit': op.get('tp'),
            'max_ronde': op.get('ronde'),
            'bet_mode': op.get('bet_mode') or 'flat',
            'bet_pct': op.get('bet_pct'),
            'kunci_untung': False if op.get('kunci_untung') is None else op.get('kunci_untung'),
            'bot_sender': op.get('bot') or '',
            'reply_to_bot': op.get('reply'),
            'delay_min': op.get('delay_min'),
            'delay_max': op.get('delay_max'),
            'timeout_balasan': op.get('timeout') if op.get('timeout') is not None else 150.0,
            'resend_interval': op.get('resend') if op.get('resend') is not None else 30.0,
            'mode': 'dry_run' if op.get('dry') else 'auto',
            'prefix_cmd': op.get('prefix') or '',
            'cmd_saldo': op.get('cmd_saldo') or '',
            'bounty_info': bounty_item,
            'bot_phone': bot_phone,
            'bot_lid': bot_lid,
            'sekarang_mono': sekarang_mono,
        }
        if g == 'tower':
            kwargs['tower_level'] = bounty_item.get('tower_level') or 'easy'
            kwargs['tower_target_naik'] = int(bounty_item.get('tower_target_naik') or 9)
        elif g == 'mines':
            kwargs['mines_bom'] = int(bounty_item.get('mines_bom') or 3)
            kwargs['mines_target_buka'] = int(bounty_item.get('mines_target_buka') or 1)
        elif g == 'roulette':
            kwargs['frenzy'] = True if op.get('frenzy') is None else op.get('frenzy')
        return self.mulai_sesi(chat_id, **kwargs)

    def ada_bounty_aktif(self):
        with self._lock:
            return any(bool(s.get('aktif') and s.get('bounty')) for s in self._sesi.values())

    def _cek_bounty_terpenuhi(self, s, *, text='', hasil_ronde='menang', kini=0.0):
        """Hentikan sesi Bounty HANYA jika Sunday benar-benar mengumumkan tulisan BOUNTY #ID SELESAI (bukan sekadar cashout biasa)."""
        b = s.get('bounty')
        if not b:
            return False
        info_bs = parse_pengumuman_bounty_selesai(text or '')
        if not info_bs:
            return False
        bid = int(b['id'])
        if info_bs['bounty_ids'] and bid not in info_bs['bounty_ids']:
            return False
        had = int(info_bs.get('hadiah') or b.get('hadiah') or 0)
        self._hentikan_internal(
            s,
            f'🏆 BOUNTY #{bid} ({b.get("game_raw", s["game"])}) BERHASIL DISELESAIKAN! (Hadiah {had:,})',
            kini,
        )
        return True

    def cek_pengumuman_bounty_eksternal(
        self,
        *,
        chat_id,
        chat_name='',
        sender_jid='',
        sender_name='',
        sender_phone='',
        text='',
        mentioned_jids=(),
        bot_phone='',
        bot_lid='',
        sekarang_mono=None,
    ):
        """Pantau aktif pengumuman `BOUNTY #ID SELESAI` di grup lain (mis. saat Auto-Hunt berjalan di DM Sunday)."""
        if not text or 'bounty' not in str(text).lower():
            return None
        info_bs = parse_pengumuman_bounty_selesai(text)
        if not info_bs or not info_bs.get('bounty_ids'):
            return None
        kini = time.monotonic() if sekarang_mono is None else float(sekarang_mono)
        laporan = []
        with self._lock:
            for cid_s, s in list(self._sesi.items()):
                if not s.get('aktif') or not s.get('bounty'):
                    continue
                # Untuk grup yang sama, biarkan proses_event_grup menanganinya agar saldo/kemenangan kita tercatat dulu
                if cid_s == str(chat_id or '').strip():
                    continue
                bid = int(s['bounty']['id'])
                if bid not in info_bs['bounty_ids']:
                    continue
                # Pastikan pesan berasal dari bot (bukan chat biasa pemain / command)
                if _POLA_COMMAND_SINGKAT.match(str(text or '').strip()) and '\n' not in str(text or ''):
                    continue
                ada_kita = self._ada_mention_kita(mentioned_jids, bot_phone=bot_phone, bot_lid=bot_lid)
                had = int(info_bs.get('hadiah') or s['bounty'].get('hadiah') or 0)
                sumber_g = chat_name or chat_id
                if ada_kita is True:
                    alasan = (
                        f'🏆 BOUNTY #{bid} ({s["bounty"].get("game_raw", s["game"])}) BERHASIL DISELESAIKAN '
                        f'di grup {sumber_g}! (Hadiah {had:,})'
                    )
                else:
                    pm = info_bs.get('pemenang') or 'pemain lain'
                    alasan = (
                        f'🛑 BOUNTY #{bid} ({s["bounty"].get("game_raw", s["game"])}) sudah diselesaikan di grup '
                        f'{sumber_g} oleh {pm}! Bounty hangus — Auto-Hunt dihentikan otomatis.'
                    )
                rekap = self._hentikan_internal(s, alasan, kini)
                s['owner_dm_pending'] = ''
                laporan.append(rekap)
            if not laporan:
                return None
            return {
                'handled': True,
                'owner_dm': '\n\n'.join(laporan),
                'active_groups': self.grup_aktif(),
                'game_session_active': self.ada_sesi_aktif(),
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
                s['last_sent_action'] = None
                s['last_sent_at'] = None
                s['resend_count'] = 0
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
        s['last_sent_action'] = None
        s['last_sent_at'] = None
        s['resend_count'] = 0
        s['alasan_berhenti'] = alasan
        s['updated_at'] = kini
        rekap = self._format_rekap_sesi(s, judul='Sesi Auto-Play Selesai')
        s['owner_dm_pending'] = rekap
        return rekap

    def _cek_guardrails(self, s, kini):
        profit = s['saldo'] - s['modal_awal']
        pnl_ronde = int(s.get('pnl_ronde') or 0)
        profit_sl = min(profit, pnl_ronde) if int(s.get('ronde_selesai') or 0) > 0 else profit
        if s['ronde_selesai'] >= s['max_ronde']:
            return self._hentikan_internal(s, f'Mencapai batas maksimal {s["max_ronde"]} ronde.', kini)
        if profit_sl <= -s['stop_loss']:
            return self._hentikan_internal(s, f'Stop-Loss tercapai (P/L {profit_sl:,} <= -{s["stop_loss"]:,}).', kini)
        if profit >= s['take_profit']:
            return self._hentikan_internal(s, f'Take-Profit tercapai! (P/L +{profit:,} >= +{s["take_profit"]:,}).', kini)
        # Kunci Untung otomatis (Trailing Profit Lock): jika sempat profit tinggi (>= 65% TP) lalu turun
        # kembali ke <= 50% puncak profit, langsung berhenti saat masih untung agar tidak berbalik jadi rugi!
        if s.get('kunci_untung', True) and s.get('saldo_tersinkron', True) and s['ronde_selesai'] >= 2:
            peak_p = int(s.get('peak_profit') or 0)
            ambang_kunci = max(s['min_bet'] * 4, int(s['take_profit'] * 0.65))
            if ambang_kunci < s['take_profit'] and peak_p >= ambang_kunci:
                batas_aman = max(s['min_bet'], int(peak_p * 0.50))
                if profit <= batas_aman:
                    return self._hentikan_internal(
                        s,
                        f'Kunci Untung otomatis! Puncak profit +{peak_p:,}, diamankan di +{profit:,} agar tidak balik rugi.',
                        kini,
                    )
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

        mx_ronde = self._max_bet_ronde(s)

        if s['game'] == 'roulette':
            b_rl_choice = (s.get('bounty') or {}).get('roulette_choice') or ''
            if b_rl_choice:
                bet_rl = min(int(s['min_bet']), int(s['saldo']))
                if bet_rl <= 0:
                    self._hentikan_internal(s, 'Saldo tidak cukup untuk taruhan Bounty Roulette.', sekarang_mono)
                    return
                peta_a = dict(_ALIAS_PILIHAN_DEFAULT)
                for k_a, v_a in (s.get('alias_pilihan') or {}).items():
                    if str(v_a or '').strip():
                        peta_a[str(k_a).strip().lower()] = str(v_a).strip()
                choice_out = peta_a.get(b_rl_choice, b_rl_choice)
                cmd_rl = f'{s["prefix_cmd"]}{s["cmd_roulette"]} {bet_rl} {choice_out}'
                catatan_rl = f'bounty #{s["bounty"]["id"]} ({b_rl_choice})'
                dec = {'choice': b_rl_choice}
            else:
                dec = keputusan_roulette(
                    self.db,
                    s['chat_id'],
                    saldo=s['saldo'],
                    min_bet=s['min_bet'],
                    max_bet=mx_ronde,
                    pengirim=s['bot_sender'],
                    hanya_saat_bias=s['hanya_saat_bias'],
                    spin_tambahan=s['spin_live'],
                    sumber_chat_id=s['sumber_chat_id'],
                    prefix_cmd=s['prefix_cmd'],
                    cmd_roulette=s['cmd_roulette'],
                    alias_pilihan=s['alias_pilihan'],
                    custom_re=s.get('regex_roulette'),
                )
                if dec['aksi'] != 'bet' or not dec['command']:
                    self._hentikan_internal(s, dec['ringkasan'].splitlines()[0], sekarang_mono)
                    return
                bet_rl = int(dec['bet'])
                cmd_rl = dec['command']
                catatan_rl = dec['mode']
                if dec['mode'] == 'konservatif_rng_adil' and _normalisasi_mode_bet(s.get('bet_mode')) != 'flat' and mx_ronde > s['min_bet']:
                    bet_adp, alasan_adp = hitung_bet_adaptif(
                        s['saldo'],
                        s['min_bet'],
                        mx_ronde,
                        modal_awal=s['modal_awal'],
                        win_streak=s.get('win_streak', 0),
                        lose_streak=s.get('lose_streak', 0),
                        take_profit=s['take_profit'],
                        stop_loss=s['stop_loss'],
                        sisakan_double=False,
                        genapkan=False,
                        profit_mult=payout_roulette(dec['choice']),
                        mode_bet=s.get('bet_mode', 'paroli'),
                        bet_pct=s.get('bet_pct', 5.0),
                    )
                    if bet_adp > 0:
                        bet_rl = int(bet_adp)
                        choice_out = dec.get('choice_cmd') or dec['choice']
                        cmd_rl = f'{s["prefix_cmd"]}{s["cmd_roulette"]} {bet_rl} {choice_out}'
                        catatan_rl = alasan_adp
            s['current_bet'] = bet_rl
            s['current_choice'] = dec['choice']
            s['last_action'] = 'roulette'
            s['hand_steps'] = 0
            s['spin_sent_this_round'] = False
            s['last_decision_note'] = f'{cmd_rl} ({catatan_rl})'
            s['state'] = 'QUEUED_BET'
            s['pending_action'] = {
                'chat_id': s['chat_id'],
                'text': cmd_rl,
                'reply_msg_key': None,
                'execute_after': sekarang_mono + jeda,
                'next_state': 'WAITING_BET_CONFIRM' if s.get('frenzy') else 'WAITING_RESULT',
                'dry_run': s['mode'] == 'dry_run',
            }
            return

        if s['game'] == 'togel':
            dec_tg = keputusan_togel(
                self.db,
                s['chat_id'],
                saldo=s['saldo'],
                min_bet=s['min_bet'],
                max_bet=s['max_bet'],
                pengirim=s['bot_sender'],
                hanya_saat_bias=s['hanya_saat_bias'],
                ronde_tambahan=s['togel_live'],
                sumber_chat_id=s['sumber_chat_id'],
                mode_override=s['togel_mode'],
                prefix_cmd=s['prefix_cmd'],
                cmd_togel=s['cmd_togel'],
                arg_order=s['togel_arg_order'],
                custom_re=s.get('regex_togel'),
            )
            if dec_tg['aksi'] != 'bet' or not dec_tg['command']:
                self._hentikan_internal(s, dec_tg['ringkasan'].splitlines()[0], sekarang_mono)
                return
            s['current_bet'] = int(dec_tg['bet'])
            s['current_choice'] = str(dec_tg['angka'])
            s['togel_mode'] = dec_tg.get('togel_mode') or s['togel_mode']
            s['togel_payout'] = float(dec_tg.get('payout') or 70.0)
            if dec_tg.get('cmd_undi') and not s.get('cmd_undi'):
                s['cmd_undi'] = dec_tg['cmd_undi']
            s['last_action'] = 'togel'
            s['hand_steps'] = 0
            s['spin_sent_this_round'] = False
            s['last_decision_note'] = f'{dec_tg["command"]} ({dec_tg["mode"]})'
            s['state'] = 'QUEUED_BET'
            s['pending_action'] = {
                'chat_id': s['chat_id'],
                'text': dec_tg['command'],
                'reply_msg_key': None,
                'execute_after': sekarang_mono + jeda,
                'next_state': 'WAITING_TOGEL_CONFIRM' if s.get('frenzy') else 'WAITING_TOGEL_RESULT',
                'dry_run': s['mode'] == 'dry_run',
            }
            return

        if s['game'] == 'mines':
            bom_n = max(1, min(24, int(s.get('mines_bom') or 3)))
            buka_n = max(1, min(25 - bom_n, int(s.get('mines_target_buka') or 3)))
            bet_m, alasan_m = hitung_bet_mines(
                s['saldo'],
                s['min_bet'],
                mx_ronde,
                bom=bom_n,
                target_buka=buka_n,
                modal_awal=s['modal_awal'],
                win_streak=s.get('win_streak', 0),
                lose_streak=s.get('lose_streak', 0),
                take_profit=s['take_profit'],
                stop_loss=s['stop_loss'],
                mode_bet=s.get('bet_mode', 'paroli'),
                bet_pct=s.get('bet_pct', 5.0),
            )
            if bet_m <= 0:
                self._hentikan_internal(s, 'Saldo tidak cukup untuk memulai ronde Mines.', sekarang_mono)
                return
            cmd_mines = (
                f'{s["prefix_cmd"]}{s["cmd_mines"]} {bet_m}'
                if bom_n == 3
                else f'{s["prefix_cmd"]}{s["cmd_mines"]} {bet_m} {bom_n}'
            )
            rencana_kotak = sorted(random.sample(range(1, 26), buka_n))
            str_kotak = ' '.join(str(x) for x in rencana_kotak)
            s['current_bet'] = int(bet_m)
            s['current_choice'] = str_kotak
            s['last_action'] = 'mines'
            s['hand_steps'] = 0
            s['mines_plan'] = list(rencana_kotak)
            s['mines_opened'] = []
            s['mines_steps'] = 0
            s['mines_last_tile'] = None
            s['mines_last_batch'] = []
            s['mines_last_mult'] = 1.0
            s['mines_start_sticker_seen'] = False
            s['mines_buka_sent'] = False
            s['last_decision_note'] = (
                f'{cmd_mines} (plan {s["prefix_cmd"]}{s["cmd_buka"]} {str_kotak} -> '
                f'{s["prefix_cmd"]}{s["cmd_cashout"]} | {alasan_m})'
            )
            s['state'] = 'QUEUED_BET'
            s['pending_action'] = {
                'chat_id': s['chat_id'],
                'text': cmd_mines,
                'reply_msg_key': None,
                'execute_after': sekarang_mono + jeda,
                'next_state': 'WAITING_MINES_START',
                'dry_run': s['mode'] == 'dry_run',
            }
            return

        if s['game'] == 'tower':
            lvl_t = normalisasi_level_tower(s.get('tower_level', 'easy'))
            info_t = info_level_tower(lvl_t)
            naik_n = max(1, min(9, int(s.get('tower_target_naik') or 2)))
            bet_t, alasan_t = hitung_bet_tower(
                s['saldo'],
                s['min_bet'],
                mx_ronde,
                level=lvl_t,
                target_naik=naik_n,
                modal_awal=s['modal_awal'],
                win_streak=s.get('win_streak', 0),
                lose_streak=s.get('lose_streak', 0),
                take_profit=s['take_profit'],
                stop_loss=s['stop_loss'],
                mode_bet=s.get('bet_mode', 'paroli'),
                bet_pct=s.get('bet_pct', 5.0),
            )
            if bet_t <= 0:
                self._hentikan_internal(s, 'Saldo tidak cukup untuk memulai ronde Dragon Tower.', sekarang_mono)
                return
            cmd_tower = (
                f'{s["prefix_cmd"]}{s["cmd_tower"]} {bet_t}'
                if lvl_t == 'easy'
                else f'{s["prefix_cmd"]}{s["cmd_tower"]} {bet_t} {lvl_t}'
            )
            rencana_naik = [random.randint(1, info_t['boxes']) for _ in range(naik_n)]
            str_naik = ' '.join(str(x) for x in rencana_naik)
            s['current_bet'] = int(bet_t)
            s['current_choice'] = str_naik
            s['last_action'] = 'tower'
            s['hand_steps'] = 0
            s['tower_plan'] = list(rencana_naik)
            s['tower_steps'] = 0
            s['tower_last_batch'] = []
            s['tower_last_mult'] = 1.0
            s['tower_start_sticker_seen'] = False
            s['tower_naik_sent'] = False
            ekor_co = '' if naik_n >= 9 else f' -> {s["prefix_cmd"]}{s["cmd_cashout"]}'
            s['last_decision_note'] = (
                f'{cmd_tower} (plan {s["prefix_cmd"]}{s["cmd_naik"]} {str_naik}{ekor_co} | {alasan_t})'
            )
            s['state'] = 'QUEUED_BET'
            s['pending_action'] = {
                'chat_id': s['chat_id'],
                'text': cmd_tower,
                'reply_msg_key': None,
                'execute_after': sekarang_mono + jeda,
                'next_state': 'WAITING_TOWER_START',
                'dry_run': s['mode'] == 'dry_run',
            }
            return

        # Game Blackjack: mulai ronde baru /bj <bet>
        profil = ekstrak_profil_blackjack_arsip(
            self.db,
            s['sumber_chat_id'] or s['chat_id'],
            pengirim=s['bot_sender'],
        )
        bet, alasan_b = hitung_bet_blackjack(
            s['saldo'],
            s['min_bet'],
            mx_ronde,
            profil_arsip=profil,
            modal_awal=s['modal_awal'],
            win_streak=s.get('win_streak', 0),
            lose_streak=s.get('lose_streak', 0),
            take_profit=s['take_profit'],
            stop_loss=s['stop_loss'],
            mode_bet=s.get('bet_mode', 'paroli'),
            bet_pct=s.get('bet_pct', 5.0),
        )
        if bet <= 0:
            self._hentikan_internal(s, 'Saldo tidak cukup untuk memulai ronde Blackjack.', sekarang_mono)
            return
        cmd_bj = f'{s["prefix_cmd"]}{s["cmd_bj"]} {bet}'
        s['current_bet'] = int(bet)
        s['current_choice'] = ''
        s['last_action'] = 'bj'
        s['last_bj_hand'] = None
        s['bj_in_split'] = False
        s['bj_split_idx'] = 0
        s['bj_split_doubles'] = 0
        s['bj_hand_turn_steps'] = 0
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
                    if pa['next_state'] == 'IN_MINES_ROUND':
                        s['mines_buka_sent'] = True
                    elif pa['next_state'] == 'WAITING_MINES_START':
                        s['mines_buka_sent'] = False
                    if pa['next_state'] == 'IN_TOWER_ROUND':
                        s['tower_naik_sent'] = True
                    elif pa['next_state'] == 'WAITING_TOWER_START':
                        s['tower_naik_sent'] = False
                    if pa.get('is_spin'):
                        s['spin_sent_this_round'] = True
                    if pa.get('mines_step_on_send') is not None:
                        s['mines_steps'] = int(pa['mines_step_on_send'])
                    if pa.get('mines_tile_confirmed') is not None:
                        tc = int(pa['mines_tile_confirmed'])
                        if tc not in s['mines_opened']:
                            s['mines_opened'].append(tc)
                    if pa.get('mines_tiles_confirmed'):
                        for tc in pa['mines_tiles_confirmed']:
                            tci = int(tc)
                            if tci not in s['mines_opened']:
                                s['mines_opened'].append(tci)
                    if 'mines_next_tile' in pa:
                        s['mines_last_tile'] = pa['mines_next_tile']
                    if 'mines_next_batch' in pa:
                        s['mines_last_batch'] = list(pa['mines_next_batch'] or [])
                    if pa.get('tower_step_on_send') is not None:
                        s['tower_steps'] = int(pa['tower_step_on_send'])
                    if 'tower_next_batch' in pa:
                        s['tower_last_batch'] = list(pa['tower_next_batch'] or [])
                    aksi_kirim = {
                        'chat_id': pa['chat_id'],
                        'text': pa['text'],
                        'reply_msg_key': pa.get('reply_msg_key'),
                    }
                    s['waiting_since'] = kini
                    s['last_action_msg_id'] = ''
                    s['last_sent_action'] = dict(aksi_kirim)
                    s['last_sent_at'] = kini
                    s['resend_count'] = 0
                    s['updated_at'] = kini
                    aksi_siap.append(aksi_kirim)
                    continue

                # 2. Timeout cek saldo awal (10 detik) -> jangan hentikan sesi, lanjut ke ronde 1 otomatis!
                if s['state'] == 'CHECKING_BALANCE' and s.get('waiting_since') is not None:
                    if (kini - float(s['waiting_since'])) > 10.0:
                        s['waiting_since'] = None
                        s['last_sent_action'] = None
                        s['last_sent_at'] = None
                        s['resend_count'] = 0
                        self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini, jeda_override=1.5)
                        continue

                # 3. Cek batas total timeout fail-safe balasan bot teman (default 150 detik / 2.5 menit)
                if s.get('waiting_since') is not None and (kini - float(s['waiting_since'])) > s['timeout_balasan']:
                    rekap = self._hentikan_internal(
                        s,
                        f'Bot teman tidak membalas selama >{int(s["timeout_balasan"])} detik (timeout fail-safe).',
                        kini,
                    )
                    notifikasi_owner.append(rekap)
                    s['owner_dm_pending'] = ''
                    continue

                # 4. Auto-resend pesan terakhir jika bot teman lag / belum membalas dalam >= 30 detik
                jeda_ulang = float(s.get('resend_interval') or 30.0)
                if (
                    s.get('waiting_since') is not None
                    and s.get('pending_action') is None
                    and s.get('last_sent_action') is not None
                    and s.get('last_sent_at') is not None
                    and s['state'] != 'CHECKING_BALANCE'
                    and (kini - float(s['last_sent_at'])) >= jeda_ulang
                ):
                    s['last_sent_at'] = kini
                    s['resend_count'] = int(s.get('resend_count') or 0) + 1
                    s['updated_at'] = kini
                    aksi_ulang = dict(s['last_sent_action'])
                    s['last_decision_note'] = (
                        f'{aksi_ulang["text"]} (kirim ulang #{s["resend_count"]} karena bot lag >{int(jeda_ulang)}d)'
                    )
                    aksi_siap.append(aksi_ulang)

        return {
            'ok': True,
            'actions': aksi_siap,
            'owner_dms': notifikasi_owner,
            'active_groups': self.grup_aktif(),
            'game_session_active': self.ada_sesi_aktif(),
        }

    def _cari_sesi_event(self, chat_id, sender_jid='', sender_phone='', remote_jid_alt=''):
        cid = str(chat_id or '').strip()
        if cid in self._sesi:
            return self._sesi[cid]
        kandidat_jid = []
        for raw_j in (cid, remote_jid_alt, sender_jid):
            j = str(raw_j or '').strip()
            if not j:
                continue
            kandidat_jid.append(j)
            j_norm = _normalisasi_jid_dm(j)
            if j_norm and j_norm not in kandidat_jid:
                kandidat_jid.append(j_norm)
        kandidat_num = set()
        for raw_p in (sender_phone, cid, remote_jid_alt, sender_jid):
            num = _ekstrak_digits_dm(raw_p)
            if num:
                kandidat_num.add(num)
        for s in self._sesi.values():
            if not s.get('is_dm'):
                continue
            if s['chat_id'] in kandidat_jid or (s.get('alt_chat_id') and s['alt_chat_id'] in kandidat_jid):
                if _is_dm_jid(cid) and cid != s['chat_id'] and not s.get('alt_chat_id'):
                    s['alt_chat_id'] = _normalisasi_jid_dm(cid) or cid
                return s
            if s.get('dm_phone') and s['dm_phone'] in kandidat_num:
                if _is_dm_jid(cid) and cid != s['chat_id'] and not s.get('alt_chat_id'):
                    s['alt_chat_id'] = _normalisasi_jid_dm(cid) or cid
                return s
        return None

    def catat_command_terkirim(self, chat_id, wa_msg_id):
        """Simpan msg_id pesan yang baru dikirim bot kita untuk proteksi quote multiplayer."""
        if not chat_id or not wa_msg_id:
            return
        with self._lock:
            s = self._cari_sesi_event(chat_id)
            if s:
                mid_s = str(wa_msg_id)
                s['last_action_msg_id'] = mid_s
                s['last_sent_msg_ids'].append(mid_s)
                del s['last_sent_msg_ids'][:-10]

    def _sender_cocok_bot(self, s, *, sender_jid='', sender_name='', sender_phone='', text=''):
        """Cek cepat apakah pengirim cocok dengan bot_sender dan bukan pesan command singkat pemain."""
        if _POLA_COMMAND_SINGKAT.match(str(text or '').strip()) and '\n' not in str(text or '') and len(str(text or '')) < 80:
            return False
        if s.get('is_dm'):
            return True
        if s['bot_sender']:
            kandidat_s = f'{sender_name} {sender_jid} {sender_phone}'.lower()
            if s['bot_sender'] not in kandidat_s:
                return False
        return True

    @staticmethod
    def _jid_adalah_bot_kita(jid, bot_phone='', bot_lid=''):
        j = str(jid or '').strip()
        if not j or not (bot_phone or bot_lid):
            return None
        base = j.split('@')[0].split(':')[0].strip()
        digits = re.sub(r'\D', '', base)
        if digits.startswith('08'):
            digits = '62' + digits[1:]
        bp = re.sub(r'\D', '', str(bot_phone or ''))
        if bp.startswith('08'):
            bp = '62' + bp[1:]
        bl = str(bot_lid or '').split('@')[0].split(':')[0].strip()
        if (bp and digits and digits == bp) or (bl and base and base == bl):
            return True
        return False

    def _ada_mention_kita(self, mentioned_jids, bot_phone='', bot_lid=''):
        mentions = [str(j or '') for j in (mentioned_jids or ()) if j]
        if not mentions:
            return None  # Tidak ada mention sama sekali
        if not (bot_phone or bot_lid):
            return True
        for j in mentions:
            if self._jid_adalah_bot_kita(j, bot_phone=bot_phone, bot_lid=bot_lid):
                return True
        return False

    def _pesan_untuk_bot_kita(self, s, *, sender_jid='', sender_name='', sender_phone='', text='',
                              quoted_stanza_id='', quoted_participant='', mentioned_jids=(), bot_phone='', bot_lid=''):
        """Filter pengirim bot teman & wajibkan tag/quote ID bot kita di grup untuk mencegah baca game orang lain."""
        if not self._sender_cocok_bot(
            s,
            sender_jid=sender_jid,
            sender_name=sender_name,
            sender_phone=sender_phone,
            text=text,
        ):
            return False

        if s.get('is_dm'):
            return True

        ada_id_bot = bool(bot_phone or bot_lid)

        # 1. Jika pesan me-reply pesan tertentu: pastikan itu pesan kita (bukan pesan pemain lain!)
        q_id = str(quoted_stanza_id or '').strip()
        cocok_quote_id = False
        if q_id and s['last_sent_msg_ids']:
            if q_id not in s['last_sent_msg_ids']:
                return False
            cocok_quote_id = True

        # 2. Jika ada quoted_participant (termasuk dari stickerMessage.contextInfo.participant): wajib milik kita!
        q_part = str(quoted_participant or '').strip()
        cocok_quote_user = False
        if q_part and ada_id_bot:
            qp_ok = self._jid_adalah_bot_kita(q_part, bot_phone=bot_phone, bot_lid=bot_lid)
            if qp_ok is False:
                return False
            cocok_quote_user = bool(qp_ok)

        # 3. Cek @mention ID bot kita di grup
        ada_kita = self._ada_mention_kita(mentioned_jids, bot_phone=bot_phone, bot_lid=bot_lid)
        if ada_kita is False:
            return False

        cocok_teks_tag = False
        if ada_kita is None and ada_id_bot and text and str(text).strip() != '[STICKER]':
            tx_s = str(text)
            bp = re.sub(r'\D', '', str(bot_phone or ''))
            bl = str(bot_lid or '').split('@')[0].split(':')[0].strip()
            if (bp and re.search(rf'@{re.escape(bp)}\b', tx_s)) or (bl and re.search(rf'@{re.escape(bl)}\b', tx_s)):
                cocok_teks_tag = True

        # 4. Aturan ketat di grup: untuk game solo (BJ, Mines, Dragon Tower), stiker, & cek saldo,
        # WAJIB memiliki bukti tag ID bot kita atau quote pesan kita agar TIDAK PERNAH salah baca game orang lain!
        wajib_tag_grup = (
            ada_id_bot
            and (
                s['game'] in ('blackjack', 'mines', 'tower')
                or s['state'] == 'CHECKING_BALANCE'
                or str(text or '').strip() == '[STICKER]'
            )
        )
        if wajib_tag_grup and not (ada_kita is True or cocok_quote_id or cocok_quote_user or cocok_teks_tag):
            return False

        return True

    def _perbarui_saldo_ronde(self, s, saldo_teks, delta_est, delta_teks=None):
        """Perbarui saldo sesi, akumulasi P/L ronde, puncak profit, & auto-rebase guardrails saat sinkronisasi awal."""
        saldo_sebelum = int(s['saldo'])
        sudah_sinkron = bool(s.get('saldo_tersinkron', True))
        if delta_teks is not None:
            delta_nyata = int(delta_teks)
        elif sudah_sinkron and saldo_teks is not None:
            delta_nyata = int(saldo_teks) - saldo_sebelum
        else:
            delta_nyata = int(delta_est)
        s['pnl_ronde'] = int(s.get('pnl_ronde') or 0) + delta_nyata

        if saldo_teks is not None:
            if not sudah_sinkron:
                sb_awal = max(0, int(saldo_teks) - delta_nyata)
                s['modal_awal'] = sb_awal
                s['saldo_tersinkron'] = True
                if sb_awal > 0:
                    if s.get('sl_auto'):
                        s['stop_loss'] = max(s['min_bet'], max(s['min_bet'] * 5, int(sb_awal * 0.25)))
                    if s.get('max_bet_auto'):
                        s['max_bet'] = self._max_bet_otomatis(
                            sb_awal,
                            s['min_bet'],
                            s['stop_loss'],
                            bet_mode=s.get('bet_mode', 'paroli'),
                            bet_pct=s.get('bet_pct', 5.0),
                        )
                    if s.get('tp_auto'):
                        s['take_profit'] = max(s['min_bet'], max(s['min_bet'] * 5, int(sb_awal * 0.50)))
            s['saldo'] = int(saldo_teks)
        else:
            s['saldo'] = max(0, saldo_sebelum + delta_nyata)
        if s.get('saldo_tersinkron', True):
            prof = s['saldo'] - s['modal_awal']
            if prof > int(s.get('peak_profit') or 0):
                s['peak_profit'] = prof

    def _kunci_bot_sender_jika_kosong(self, s, sender_name):
        if not s['bot_sender'] and sender_name and str(sender_name).strip().lower() != 'botkita':
            s['bot_sender'] = str(sender_name).strip().lower()

    def _ekstrak_saldo_delta_personal(self, s, text, *, outcome, mentioned_jids=(), bot_phone='', bot_lid='', saldo_ai=None, delta_ai=None):
        """Ekstrak saldo & delta KHUSUS milik BotKita tanpa pernah menyalin angka pemain lain pada pesan multiplayer."""
        peta_id = self.db.ambil_peta_identitas_chat(s['chat_id']) if hasattr(self.db, 'ambil_peta_identitas_chat') else {}
        ada_kita = self._ada_mention_kita(mentioned_jids, bot_phone=bot_phone, bot_lid=bot_lid)

        # Prioritaskan blok 2-baris gaya bot Sunday (`@Pemain: ...` + `   ±delta • Saldo: *X*`)
        blok_sb = _ekstrak_blok_pemain_sunday(
            text,
            peta_id,
            bot_phone=bot_phone,
            bot_lid=bot_lid,
            bot_sender_low=s['bot_sender'],
        )
        if blok_sb:
            for item in blok_sb:
                if item['pemain'] == 'BotKita':
                    return item['saldo'], item['delta']
            if len({x['pemain'] for x in blok_sb}) == 1 and ada_kita is not False:
                return blok_sb[0]['saldo'], blok_sb[0]['delta']
            return None, None

        mp = _ekstrak_baris_multiplayer(
            text,
            peta_id,
            bot_phone=bot_phone,
            bot_lid=bot_lid,
            bot_sender_low=s['bot_sender'],
        )
        if mp:
            for item in mp:
                if item['pemain'] == 'BotKita':
                    return item['saldo'], item['delta']
            # Pesan multiplayer tapi BotKita tidak punya baris khusus (mis. hanya pemenang yang disebut)
            return None, None

        if ada_kita is False and not s.get('is_dm'):
            # Pesan menyebut pemain lain (bukan kita) -> jangan salin saldo/delta mereka!
            return None, None

        saldo_teks = _ekstrak_saldo_dari_teks(text, custom_re=s.get('regex_saldo'))
        if saldo_teks is None:
            saldo_teks = saldo_ai
        delta_teks = delta_ai if delta_ai is not None else ekstrak_delta_koin(text, outcome=outcome)
        return saldo_teks, delta_teks

    def _selesaikan_ronde_roulette(self, s, rec, text, *, msg_id='', sender_name='', mentioned_jids=(),
                                   bot_phone='', bot_lid='', saldo_ai=None, delta_ai=None, kini=0.0):
        self._kunci_bot_sender_jika_kosong(s, sender_name)
        s['cooldown_hits'] = 0
        s['parse_errors'] = 0
        s['waiting_since'] = None
        s['pending_action'] = None
        s['spin_sent_this_round'] = False
        rec['msg_id'] = msg_id
        s['spin_live'].append(rec)
        del s['spin_live'][:-500]

        peta_id = self.db.ambil_peta_identitas_chat(s['chat_id']) if hasattr(self.db, 'ambil_peta_identitas_chat') else {}
        mp = _ekstrak_baris_multiplayer(
            text,
            peta_id,
            bot_phone=bot_phone,
            bot_lid=bot_lid,
            bot_sender_low=s['bot_sender'],
        )
        ada_kita = self._ada_mention_kita(mentioned_jids, bot_phone=bot_phone, bot_lid=bot_lid)

        cocok = _cocok_pilihan_roulette(s['current_choice'], rec.get('angka'), rec.get('warna'))
        if mp:
            for item_mp in mp:
                if item_mp['pemain'] == 'BotKita' and item_mp['outcome'] in ('menang', 'kalah'):
                    cocok = item_mp['outcome'] == 'menang'
                    break
        elif ada_kita is not False and rec.get('menang') is not None:
            # Pesan personal satu pemain dengan pernyataan tegas ("Kamu menang" / "Kamu kalah")
            cocok = bool(rec['menang'])
        elif cocok is None:
            cocok = bool(rec.get('menang'))

        bet_eff = int(s['current_bet'])
        odds = payout_roulette(s['current_choice'])

        saldo_teks, delta_teks = self._ekstrak_saldo_delta_personal(
            s,
            text,
            outcome='menang' if cocok else 'kalah',
            mentioned_jids=mentioned_jids,
            bot_phone=bot_phone,
            bot_lid=bot_lid,
            saldo_ai=saldo_ai,
            delta_ai=delta_ai,
        )
        delta_est = delta_teks if delta_teks is not None else (int(round(bet_eff * odds)) if cocok else -bet_eff)
        self._perbarui_saldo_ronde(s, saldo_teks, delta_est, delta_teks=delta_teks)

        if cocok:
            s['menang'] += 1
            s['win_streak'] = int(s.get('win_streak') or 0) + 1
            s['lose_streak'] = 0
        else:
            s['kalah'] += 1
            s['win_streak'] = 0
            s['lose_streak'] = int(s.get('lose_streak') or 0) + 1
        s['ronde_selesai'] += 1
        s['updated_at'] = kini

        if not (cocok and self._cek_bounty_terpenuhi(s, text=text, hasil_ronde='menang', kini=kini)):
            self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini)
        owner_dm = s['owner_dm_pending']
        s['owner_dm_pending'] = ''
        return {
            'handled': True,
            'owner_dm': owner_dm,
            'active_groups': self.grup_aktif(),
            'game_session_active': self.ada_sesi_aktif(),
        }

    def _selesaikan_ronde_togel(self, s, rec_tg, text, *, msg_id='', sender_name='', mentioned_jids=(),
                                bot_phone='', bot_lid='', saldo_ai=None, delta_ai=None, kini=0.0):
        self._kunci_bot_sender_jika_kosong(s, sender_name)
        s['cooldown_hits'] = 0
        s['parse_errors'] = 0
        s['waiting_since'] = None
        s['pending_action'] = None
        s['spin_sent_this_round'] = False
        rec_tg['msg_id'] = msg_id
        s['togel_live'].append(rec_tg)
        del s['togel_live'][:-500]

        pilihan_s = str(s.get('current_choice') or '').strip()
        hasil_s = str(rec_tg.get('angka_str') or '').strip()
        cocok = False
        if pilihan_s and hasil_s:
            if s.get('togel_mode') == 'colok' and len(pilihan_s) == 1 and len(hasil_s) >= 2:
                cocok = pilihan_s in hasil_s
            else:
                cocok = (pilihan_s == hasil_s) or (pilihan_s.isdigit() and hasil_s.isdigit() and int(pilihan_s) == int(hasil_s))
        elif rec_tg.get('menang') is not None:
            cocok = bool(rec_tg['menang'])

        bet_eff = int(s['current_bet'])
        payout = float(s.get('togel_payout') or 70.0)
        saldo_teks, delta_teks = self._ekstrak_saldo_delta_personal(
            s,
            text,
            outcome='menang' if cocok else 'kalah',
            mentioned_jids=mentioned_jids,
            bot_phone=bot_phone,
            bot_lid=bot_lid,
            saldo_ai=saldo_ai,
            delta_ai=delta_ai,
        )
        if delta_teks is not None and not (s.get('togel_mode') == 'colok' and pilihan_s and hasil_s):
            cocok = delta_teks > 0
        delta_est = delta_teks if delta_teks is not None else (int(round(bet_eff * payout)) if cocok else -bet_eff)
        self._perbarui_saldo_ronde(s, saldo_teks, delta_est, delta_teks=delta_teks)

        if cocok:
            s['menang'] += 1
            s['win_streak'] = int(s.get('win_streak') or 0) + 1
            s['lose_streak'] = 0
        else:
            s['kalah'] += 1
            s['win_streak'] = 0
            s['lose_streak'] = int(s.get('lose_streak') or 0) + 1
        s['ronde_selesai'] += 1
        s['updated_at'] = kini

        if not (cocok and self._cek_bounty_terpenuhi(s, text=text, hasil_ronde='menang', kini=kini)):
            self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini)
        owner_dm = s['owner_dm_pending']
        s['owner_dm_pending'] = ''
        return {
            'handled': True,
            'owner_dm': owner_dm,
            'active_groups': self.grup_aktif(),
            'game_session_active': self.ada_sesi_aktif(),
        }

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
        quoted_participant='',
        mentioned_jids=(),
        bot_phone='',
        bot_lid='',
        remote_jid_alt='',
        msg_key=None,
        sekarang_mono=None,
    ):
        """Proses pesan grup/DM live dari bot teman (regex lokal dulu, AI JSON fallback jika meleset)."""
        kini = time.monotonic() if sekarang_mono is None else float(sekarang_mono)
        with self._lock:
            s = self._cari_sesi_event(
                chat_id,
                sender_jid=sender_jid,
                sender_phone=sender_phone,
                remote_jid_alt=remote_jid_alt,
            )
            if not s or not s.get('aktif'):
                return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

            # 0. Monitor aktif pengumuman `BOUNTY #ID SELESAI` di grup (termasuk saat diselesaikan pemain lain / saat jeda QUEUED_BET!)
            if s.get('bounty') and str(text or '').strip() != '[STICKER]' and self._sender_cocok_bot(
                s,
                sender_jid=sender_jid,
                sender_name=sender_name,
                sender_phone=sender_phone,
                text=text,
            ):
                info_bs = parse_pengumuman_bounty_selesai(text)
                if info_bs:
                    target_bid = int(s['bounty']['id'])
                    id_cocok = (target_bid in info_bs['bounty_ids']) if info_bs['bounty_ids'] else bool(info_bs.get('umum'))
                    if id_cocok:
                        milik_kita = bool(
                            s.get('is_dm')
                            or self._pesan_untuk_bot_kita(
                                s,
                                sender_jid=sender_jid,
                                sender_name=sender_name,
                                sender_phone=sender_phone,
                                text=text,
                                quoted_stanza_id=quoted_stanza_id,
                                quoted_participant=quoted_participant,
                                mentioned_jids=mentioned_jids,
                                bot_phone=bot_phone,
                                bot_lid=bot_lid,
                            )
                        )
                        had_b = int(info_bs.get('hadiah') or s['bounty'].get('hadiah') or 0)
                        if not milik_kita:
                            pm_lbl = info_bs.get('pemenang') or 'pemain lain'
                            rekap_b = self._hentikan_internal(
                                s,
                                f'🛑 BOUNTY #{target_bid} ({s["bounty"].get("game_raw", s["game"])}) sudah diselesaikan pemain lain ({pm_lbl})! Bounty hangus — Auto-Hunt dihentikan otomatis.',
                                kini,
                            )
                            s['owner_dm_pending'] = ''
                            return {
                                'handled': True,
                                'owner_dm': rekap_b,
                                'active_groups': self.grup_aktif(),
                                'game_session_active': self.ada_sesi_aktif(),
                            }
                        if s['state'] in ('IDLE', 'QUEUED_BET', 'QUEUED_BAL_CHECK'):
                            rekap_b = self._hentikan_internal(
                                s,
                                f'🏆 BOUNTY #{target_bid} ({s["bounty"].get("game_raw", s["game"])}) BERHASIL DISELESAIKAN! (Hadiah {had_b:,})',
                                kini,
                            )
                            s['owner_dm_pending'] = ''
                            return {
                                'handled': True,
                                'owner_dm': rekap_b,
                                'active_groups': self.grup_aktif(),
                                'game_session_active': self.ada_sesi_aktif(),
                            }

            if s['state'] not in (
                'CHECKING_BOUNTY',
                'CHECKING_BALANCE',
                'WAITING_RESULT',
                'WAITING_BET_CONFIRM',
                'QUEUED_SPIN',
                'WAITING_SPIN_RESULT',
                'WAITING_BJ_DEAL',
                'IN_BJ_HAND',
                'WAITING_TOGEL_RESULT',
                'WAITING_TOGEL_CONFIRM',
                'QUEUED_UNDI',
                'WAITING_UNDI_RESULT',
                'WAITING_MINES_START',
                'IN_MINES_ROUND',
                'WAITING_MINES_CASHOUT',
                'QUEUED_MINES_ACTION',
                'WAITING_TOWER_START',
                'IN_TOWER_ROUND',
                'WAITING_TOWER_CASHOUT',
                'QUEUED_TOWER_ACTION',
            ):
                return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

            if str(text or '').strip() == '[STICKER]' and s['game'] not in ('mines', 'tower'):
                return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

            if not self._sender_cocok_bot(
                s,
                sender_jid=sender_jid,
                sender_name=sender_name,
                sender_phone=sender_phone,
                text=text,
            ):
                return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

            # 0a. Baca balasan live `/bounty` dari Sunday (CHECKING_BOUNTY)
            if s['state'] == 'CHECKING_BOUNTY':
                daftar_b = parse_daftar_bounty(text)
                if daftar_b is None:
                    return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                self._kunci_bot_sender_jika_kosong(s, sender_name)
                if hasattr(self.db, 'simpan_pref_game'):
                    self.db.simpan_pref_game(
                        _KUNCI_PREF_BOUNTY_CACHE,
                        {
                            'items': daftar_b,
                            'chat_id': s['chat_id'],
                            'chat_name': s.get('chat_name') or '',
                            'is_dm': bool(s.get('is_dm')),
                        },
                    )
                pending_bid = s.get('bounty_pending_id')
                pending_opts = dict(s.get('bounty_pending_opts') or {})
                target_cid_b = s['chat_id']
                target_nm_b = s.get('chat_name') or ''
                is_dm_b = bool(s.get('is_dm'))
                bp_b = s.get('bounty_bot_phone') or bot_phone
                bl_b = s.get('bounty_bot_lid') or bot_lid

                # Tutup sesi CHECKING_BOUNTY sementara dulu
                s['aktif'] = False
                s['state'] = 'STOPPED'
                s['pending_action'] = None
                s['waiting_since'] = None
                s['updated_at'] = kini

                if pending_bid is not None:
                    cocok_b = next((it for it in daftar_b if int(it.get('id') or -1) == int(pending_bid)), None)
                    if cocok_b is None:
                        ring_b = format_daftar_bounty(daftar_b, sumber_label=target_nm_b or target_cid_b, mode_dm=is_dm_b)
                        return {
                            'handled': True,
                            'owner_dm': f'⚠️ *Bounty #{pending_bid}* tidak ditemukan di daftar bounty aktif (mungkin sudah diselesaikan orang lain).\n\n{ring_b}',
                            'active_groups': self.grup_aktif(),
                            'game_session_active': self.ada_sesi_aktif(),
                        }
                    if not cocok_b.get('supported'):
                        return {
                            'handled': True,
                            'owner_dm': f'ℹ️ *Bounty #{pending_bid} ({cocok_b.get("game_raw")})* belum didukung untuk Auto-Hunt otomatis.',
                            'active_groups': self.grup_aktif(),
                            'game_session_active': self.ada_sesi_aktif(),
                        }
                    if not pending_opts.get('bot') and s.get('bot_sender') and not is_dm_b:
                        pending_opts['bot'] = s['bot_sender']
                    res_hunt = self.mulai_bounty(
                        target_cid_b,
                        cocok_b,
                        chat_name=target_nm_b,
                        opsi=pending_opts,
                        bot_phone=bp_b,
                        bot_lid=bl_b,
                        sekarang_mono=kini,
                    )
                    return {
                        'handled': True,
                        'owner_dm': res_hunt['teks'],
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }

                ring_b = format_daftar_bounty(daftar_b, sumber_label=target_nm_b or target_cid_b, mode_dm=is_dm_b)
                return {
                    'handled': True,
                    'owner_dm': ring_b,
                    'active_groups': self.grup_aktif(),
                    'game_session_active': self.ada_sesi_aktif(),
                }

            # Cek apakah ini hasil broadcast meja (Roulette / Togel) yang sah meski hanya me-mention pemenang lain!
            if s['game'] == 'roulette' and s['state'] in ('WAITING_RESULT', 'WAITING_BET_CONFIRM', 'QUEUED_SPIN', 'WAITING_SPIN_RESULT'):
                rec_rl_bcast = _ekstrak_ronde_roulette(text)
                if rec_rl_bcast is None and s.get('regex_roulette') is not None:
                    rec_rl_bcast = _ekstrak_ronde_roulette(text, custom_re=s['regex_roulette'])
                if rec_rl_bcast is not None:
                    return self._selesaikan_ronde_roulette(
                        s,
                        rec_rl_bcast,
                        text,
                        msg_id=msg_id,
                        sender_name=sender_name,
                        mentioned_jids=mentioned_jids,
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                        kini=kini,
                    )

            if s['game'] == 'togel' and s['state'] in ('WAITING_TOGEL_RESULT', 'WAITING_TOGEL_CONFIRM', 'QUEUED_UNDI', 'WAITING_UNDI_RESULT'):
                rec_tg_bcast = _ekstrak_ronde_togel(text)
                if rec_tg_bcast is None and s.get('regex_togel') is not None:
                    rec_tg_bcast = _ekstrak_ronde_togel(text, custom_re=s['regex_togel'])
                if rec_tg_bcast is not None:
                    return self._selesaikan_ronde_togel(
                        s,
                        rec_tg_bcast,
                        text,
                        msg_id=msg_id,
                        sender_name=sender_name,
                        mentioned_jids=mentioned_jids,
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                        kini=kini,
                    )

            # Untuk pesan personal (konfirmasi bet, cek saldo, BJ hand, Mines, Tower, cooldown, saldo kurang): wajib ditujukan ke kita
            if not self._pesan_untuk_bot_kita(
                s,
                sender_jid=sender_jid,
                sender_name=sender_name,
                sender_phone=sender_phone,
                text=text,
                quoted_stanza_id=quoted_stanza_id,
                quoted_participant=quoted_participant,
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
                if (
                    s['state'] in ('IN_TOWER_ROUND', 'WAITING_TOWER_CASHOUT', 'IN_MINES_ROUND', 'WAITING_MINES_CASHOUT')
                    and s.get('last_sent_action')
                ):
                    aksi_cd = dict(s['last_sent_action'])
                    next_st_cd = s['state']
                    s['state'] = 'QUEUED_TOWER_ACTION' if s['game'] == 'tower' else 'QUEUED_MINES_ACTION'
                    s['pending_action'] = {
                        'chat_id': aksi_cd['chat_id'],
                        'text': aksi_cd['text'],
                        'reply_msg_key': aksi_cd.get('reply_msg_key'),
                        'execute_after': kini + jeda_baru,
                        'next_state': next_st_cd,
                        'dry_run': False,
                        'from_sticker': False,
                        'origin_state': next_st_cd,
                    }
                else:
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

            # 3. Proses balasan Roulette (konfirmasi bet lobby -> /spin di Frenzy, atau fallback AI untuk hasil unik)
            if s['game'] == 'roulette' and s['state'] in ('WAITING_RESULT', 'WAITING_BET_CONFIRM', 'QUEUED_SPIN', 'WAITING_SPIN_RESULT'):
                is_lobby = deteksi_lobby_roulette(text)
                if (
                    not is_lobby
                    and s.get('frenzy')
                    and s['state'] == 'WAITING_BET_CONFIRM'
                    and not s.get('spin_sent_this_round')
                ):
                    # Di mode Frenzy: balasan non-hasil dari bot game setelah bet kita -> cek apakah konfirmasi taruhan
                    q_cocok = bool(quoted_stanza_id and quoted_stanza_id in s['last_sent_msg_ids'])
                    kata_konfirm = bool(re.search(
                        r'\b(?:bet|taruhan|pasang|roulette|rolet|spin|merah|hitam|ganjil|genap|d1|d2|d3|berhasil|diterima|masuk|tercatat|terpasang)\b',
                        text or '',
                        re.IGNORECASE,
                    ))
                    if q_cocok or (s['bot_sender'] and kata_konfirm):
                        is_lobby = True

                if is_lobby:
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    cmd_spin_full = f'{s["prefix_cmd"]}{s["cmd_spin"]}'
                    if s.get('frenzy') and not s.get('spin_sent_this_round'):
                        # ⚡ MODE FRENZY: langsung kirim /spin begitu bot teman membalas konfirmasi bet!
                        s['state'] = 'QUEUED_SPIN'
                        s['spin_sent_this_round'] = True
                        s['waiting_since'] = kini
                        s['last_decision_note'] = f'⚡ Frenzy -> {cmd_spin_full}'
                        s['pending_action'] = {
                            'chat_id': s['chat_id'],
                            'text': cmd_spin_full,
                            'reply_msg_key': msg_key if s['reply_to_bot'] else None,
                            'execute_after': kini + 0.8,
                            'next_state': 'WAITING_SPIN_RESULT',
                            'dry_run': False,
                            'is_spin': True,
                        }
                        s['updated_at'] = kini
                        return {
                            'handled': True,
                            'decision': cmd_spin_full,
                            'trigger_poll_ms': 850,
                            'active_groups': self.grup_aktif(),
                            'game_session_active': self.ada_sesi_aktif(),
                        }

                    # Mode normal 20 detik lobby: tunggu pemain lain, perpanjang timeout, & jadwalkan /spin cadangan
                    s['state'] = 'WAITING_SPIN_RESULT'
                    s['timeout_balasan'] = max(float(s['timeout_balasan']), 55.0)
                    s['waiting_since'] = kini
                    s['last_sent_action'] = None
                    s['last_sent_at'] = None
                    s['resend_count'] = 0
                    m_dtk = re.search(r'\b(\d{1,2})\s*(?:detik|dtk|sec|s\b)', text or '', re.IGNORECASE)
                    tunggu_s = float(m_dtk.group(1)) if m_dtk else 20.0
                    minta_spin = bool(re.search(r'(?:ketik|type)?\s*[/.!#]?spin\b', text or '', re.IGNORECASE))
                    if (s.get('auto_spin_delay') is not None or minta_spin) and not s.get('spin_sent_this_round') and not s.get('pending_action'):
                        jeda_spin = float(s['auto_spin_delay']) if s.get('auto_spin_delay') is not None else min(40.0, max(5.0, tunggu_s + 1.0))
                        s['last_decision_note'] = f'Lobby menunggu ({int(tunggu_s)}d) -> cadangan {cmd_spin_full}'
                        s['pending_action'] = {
                            'chat_id': s['chat_id'],
                            'text': cmd_spin_full,
                            'reply_msg_key': None,
                            'execute_after': kini + jeda_spin,
                            'next_state': 'WAITING_SPIN_RESULT',
                            'dry_run': False,
                            'is_spin': True,
                        }
                    s['updated_at'] = kini
                    return {
                        'handled': True,
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }

                # Fallback AI hanya jika regex lokal tidak mengenali pesan Roulette ini
                ev_ai = _ambil_ai_event()
                et_rl = ev_ai.get('event_type')
                if et_rl == 'insufficient_balance':
                    rekap = self._hentikan_internal(s, 'Bot teman melaporkan saldo/koin tidak cukup.', kini)
                    s['owner_dm_pending'] = ''
                    return {'handled': True, 'owner_dm': rekap, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                if et_rl == 'cooldown':
                    jeda_baru = max(s['delay_max'], min(45.0, float(ev_ai.get('cooldown_seconds') or 8) + 2.0))
                    s['waiting_since'] = None
                    self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini, jeda_override=jeda_baru)
                    return {'handled': True, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                if et_rl == 'roulette_lobby' and s.get('frenzy') and not s.get('spin_sent_this_round'):
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    cmd_spin_full = f'{s["prefix_cmd"]}{s["cmd_spin"]}'
                    s['state'] = 'QUEUED_SPIN'
                    s['spin_sent_this_round'] = True
                    s['waiting_since'] = kini
                    s['last_decision_note'] = f'⚡ Frenzy (AI) -> {cmd_spin_full}'
                    s['pending_action'] = {
                        'chat_id': s['chat_id'],
                        'text': cmd_spin_full,
                        'reply_msg_key': msg_key if s['reply_to_bot'] else None,
                        'execute_after': kini + 0.8,
                        'next_state': 'WAITING_SPIN_RESULT',
                        'dry_run': False,
                        'is_spin': True,
                    }
                    return {'handled': True, 'decision': cmd_spin_full, 'trigger_poll_ms': 850, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                if et_rl == 'roulette_result' and (ev_ai.get('roulette_color') or ev_ai.get('roulette_number') is not None):
                    col_ai = ev_ai.get('roulette_color')
                    num_ai = ev_ai.get('roulette_number')
                    if not col_ai and num_ai is not None:
                        col_ai = 'Hijau' if num_ai in ('0', '00') else ('Merah' if num_ai in ROULETTE_RED else 'Hitam')
                    rec_ai = {
                        'angka': num_ai,
                        'warna': col_ai or 'Merah',
                        'menang': True if ev_ai.get('outcome') == 'menang' else (False if ev_ai.get('outcome') == 'kalah' else None),
                    }
                    return self._selesaikan_ronde_roulette(
                        s,
                        rec_ai,
                        text,
                        msg_id=msg_id,
                        sender_name=sender_name,
                        mentioned_jids=mentioned_jids,
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                        saldo_ai=ev_ai.get('saldo'),
                        delta_ai=ev_ai.get('delta_koin'),
                        kini=kini,
                    )
                return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

            # 4. Proses balasan Togel / Tebak Angka (lobby -> /undi di Frenzy, atau fallback AI)
            if s['game'] == 'togel' and s['state'] in ('WAITING_TOGEL_RESULT', 'WAITING_TOGEL_CONFIRM', 'QUEUED_UNDI', 'WAITING_UNDI_RESULT'):
                is_lobby_tg = deteksi_lobby_togel(text)
                if (
                    not is_lobby_tg
                    and s.get('frenzy')
                    and s['state'] == 'WAITING_TOGEL_CONFIRM'
                    and not s.get('spin_sent_this_round')
                ):
                    q_cocok = bool(quoted_stanza_id and quoted_stanza_id in s['last_sent_msg_ids'])
                    kata_konfirm_tg = bool(re.search(
                        r'\b(?:togel|colok|pasang|undi|diundi|taruhan|tebakan|berhasil|diterima)\b',
                        text or '',
                        re.IGNORECASE,
                    ))
                    if q_cocok or (s['bot_sender'] and kata_konfirm_tg):
                        is_lobby_tg = True

                if is_lobby_tg:
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    cmd_undi_full = f'{s["prefix_cmd"]}{s["cmd_undi"]}'
                    if s.get('frenzy') and not s.get('spin_sent_this_round'):
                        # ⚡ TOGEL FRENZY: langsung kirim `/undi` begitu bot teman membalas "Togel dibuka!"
                        s['state'] = 'QUEUED_UNDI'
                        s['spin_sent_this_round'] = True
                        s['waiting_since'] = kini
                        s['last_decision_note'] = f'⚡ Togel Frenzy -> {cmd_undi_full}'
                        s['pending_action'] = {
                            'chat_id': s['chat_id'],
                            'text': cmd_undi_full,
                            'reply_msg_key': msg_key if s['reply_to_bot'] else None,
                            'execute_after': kini + 0.8,
                            'next_state': 'WAITING_UNDI_RESULT',
                            'dry_run': False,
                            'is_spin': True,
                        }
                        s['updated_at'] = kini
                        return {
                            'handled': True,
                            'decision': cmd_undi_full,
                            'trigger_poll_ms': 850,
                            'active_groups': self.grup_aktif(),
                            'game_session_active': self.ada_sesi_aktif(),
                        }

                    # Mode normal 60 detik lobby Togel: perpanjang timeout & jadwalkan /undi cadangan
                    s['state'] = 'WAITING_UNDI_RESULT'
                    s['timeout_balasan'] = max(float(s['timeout_balasan']), 85.0)
                    s['waiting_since'] = kini
                    s['last_sent_action'] = None
                    s['last_sent_at'] = None
                    s['resend_count'] = 0
                    m_dtk = re.search(r'\b(\d{1,3})\s*(?:detik|dtk|sec|s\b)', text or '', re.IGNORECASE)
                    tunggu_s = float(m_dtk.group(1)) if m_dtk else 60.0
                    minta_undi = bool(re.search(r'[/.!#]?undi\b', text or '', re.IGNORECASE))
                    if (s.get('auto_spin_delay') is not None or minta_undi) and not s.get('spin_sent_this_round') and not s.get('pending_action'):
                        jeda_undi = float(s['auto_spin_delay']) if s.get('auto_spin_delay') is not None else min(75.0, max(5.0, tunggu_s + 1.0))
                        s['last_decision_note'] = f'Lobby Togel ({int(tunggu_s)}d) -> cadangan {cmd_undi_full}'
                        s['pending_action'] = {
                            'chat_id': s['chat_id'],
                            'text': cmd_undi_full,
                            'reply_msg_key': None,
                            'execute_after': kini + jeda_undi,
                            'next_state': 'WAITING_UNDI_RESULT',
                            'dry_run': False,
                            'is_spin': True,
                        }
                    s['updated_at'] = kini
                    return {
                        'handled': True,
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }

                ev_ai = _ambil_ai_event()
                et_tg = ev_ai.get('event_type')
                if et_tg == 'insufficient_balance':
                    rekap = self._hentikan_internal(s, 'Bot teman melaporkan saldo/koin tidak cukup.', kini)
                    s['owner_dm_pending'] = ''
                    return {'handled': True, 'owner_dm': rekap, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                if et_tg == 'cooldown':
                    jeda_baru = max(s['delay_max'], min(45.0, float(ev_ai.get('cooldown_seconds') or 8) + 2.0))
                    s['waiting_since'] = None
                    self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini, jeda_override=jeda_baru)
                    return {'handled': True, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                if et_tg == 'togel_result' and ev_ai.get('togel_number'):
                    t_s = str(ev_ai['togel_number'])
                    rec_tg_ai = {
                        'angka_str': t_s,
                        'angka_int': int(t_s),
                        'panjang_digit': len(t_s),
                        'menang': True if ev_ai.get('outcome') == 'menang' else (False if ev_ai.get('outcome') == 'kalah' else None),
                    }
                    return self._selesaikan_ronde_togel(
                        s,
                        rec_tg_ai,
                        text,
                        msg_id=msg_id,
                        sender_name=sender_name,
                        mentioned_jids=mentioned_jids,
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                        saldo_ai=ev_ai.get('saldo'),
                        delta_ai=ev_ai.get('delta_koin'),
                        kini=kini,
                    )
                return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

            # 5. Proses balasan Blackjack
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

                # 5a. Ronde selesai (Menang / Blackjack / Kalah / Seri)
                if rec_bj is not None:
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None
                    s['last_bj_hand'] = None
                    if s.get('bj_in_split'):
                        mult_bet = 2 + int(s.get('bj_split_doubles') or 0)
                    else:
                        mult_bet = 2 if s['last_action'] == 'double' else 1
                    bet_eff = int(s['current_bet'] * mult_bet)
                    s['bj_in_split'] = False
                    s['bj_split_idx'] = 0
                    s['bj_split_doubles'] = 0
                    s['bj_hand_turn_steps'] = 0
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
                    self._perbarui_saldo_ronde(s, saldo_teks, delta_est, delta_teks=delta_teks)

                    if rec_bj['hasil'] in ('menang', 'blackjack'):
                        s['menang'] += 1
                        s['win_streak'] = int(s.get('win_streak') or 0) + 1
                        s['lose_streak'] = 0
                    elif rec_bj['hasil'] == 'kalah':
                        s['kalah'] += 1
                        s['win_streak'] = 0
                        s['lose_streak'] = int(s.get('lose_streak') or 0) + 1
                    else:
                        # Push/seri: pertahankan win_streak agar momentum tidak rusak oleh seri
                        s['seri'] += 1
                    s['ronde_selesai'] += 1
                    s['updated_at'] = kini

                    if not self._cek_bounty_terpenuhi(s, text=text, hasil_ronde=rec_bj['hasil'], kini=kini):
                        self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini)
                    owner_dm = s['owner_dm_pending']
                    s['owner_dm_pending'] = ''
                    return {
                        'handled': True,
                        'owner_dm': owner_dm,
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }

                # 5b. Pesan tangan aktif (tengah ronde -> pilih /hit, /stand, /double, atau /split)
                if hand is not None:
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None

                    in_split_now = bool(hand.get('in_split'))
                    split_idx_now = int(hand.get('split_hand_idx') or 0)
                    if in_split_now:
                        s['bj_in_split'] = True
                        if split_idx_now != int(s.get('bj_split_idx') or 0):
                            s['bj_split_idx'] = split_idx_now
                            s['bj_hand_turn_steps'] = 0

                    # Hitung total unit taruhan aktif di meja (normal = 1, split = 2 + jumlah double sebelumnya)
                    unit_aktif = (2 + int(s.get('bj_split_doubles') or 0)) if s.get('bj_in_split') else 1
                    butuh_saldo_tambah = s['current_bet'] * (unit_aktif + 1)
                    profit_now = s['saldo'] - s['modal_awal']
                    sisa_tp_eff = max(0, s['take_profit'] - profit_now) if s.get('saldo_tersinkron', True) else None
                    sisa_sl_eff = max(0, s['stop_loss'] + profit_now) if s.get('saldo_tersinkron', True) else None

                    step_tangan_ini = int(s.get('bj_hand_turn_steps') or 0) if in_split_now else int(s.get('hand_steps') or 0)
                    can_dbl = bool(
                        hand.get('can_double_prompt', True)
                        and hand['num_cards'] <= 2
                        and step_tangan_ini == 0
                        and s['saldo'] >= butuh_saldo_tambah
                    )
                    raw_c = hand.get('raw_player_cards') or []
                    is_pair = len(raw_c) == 2 and raw_c[0] == raw_c[1]
                    can_spl = bool(
                        is_pair
                        and not in_split_now
                        and not s.get('bj_in_split')
                        and hand.get('can_split_prompt', False)
                        and int(s.get('hand_steps') or 0) == 0
                        and s['saldo'] >= s['current_bet'] * 2
                    )
                    # Pada strategi Bold Play: jangan izinkan /double atau /split melampaui lantai Stop-Loss!
                    if _normalisasi_mode_bet(s.get('bet_mode')) == 'bold' and sisa_sl_eff is not None:
                        if sisa_sl_eff < butuh_saldo_tambah:
                            can_dbl = False
                            can_spl = False

                    dec_bj = keputusan_blackjack(
                        hand['player_total'],
                        hand['dealer_upcard'],
                        is_soft=hand['is_soft'],
                        num_cards=hand['num_cards'],
                        can_double=can_dbl,
                        can_split=can_spl,
                        can_das=True,
                        hit_soft_17=False,
                        player_cards=raw_c or None,
                        extra_removed_cards=hand.get('extra_removed_cards') or None,
                        dealer_peek=True,
                        sisa_tp=sisa_tp_eff,
                        sisa_sl=sisa_sl_eff,
                        current_bet=s['current_bet'],
                        db=self.db,
                        chat_id=s['sumber_chat_id'] or s['chat_id'],
                        pengirim=s['bot_sender'],
                        prefix_cmd=s['prefix_cmd'],
                        cmd_hit=s['cmd_hit'],
                        cmd_stand=s['cmd_stand'],
                        cmd_double=s['cmd_double'],
                        cmd_split=s.get('cmd_split', 'split'),
                    )
                    s['last_action'] = dec_bj['aksi']
                    s['last_bj_hand'] = dict(hand)
                    s['hand_steps'] += 1
                    if in_split_now:
                        s['bj_hand_turn_steps'] = int(s.get('bj_hand_turn_steps') or 0) + 1
                        if dec_bj['aksi'] == 'double':
                            s['bj_split_doubles'] = int(s.get('bj_split_doubles') or 0) + 1
                    elif dec_bj['aksi'] == 'split':
                        s['bj_in_split'] = True
                        s['bj_split_idx'] = 0
                        s['bj_split_doubles'] = 0
                        s['bj_hand_turn_steps'] = 0

                    lbl_tangan = f'Tangan {split_idx_now} • ' if in_split_now and split_idx_now else ''
                    s['last_decision_note'] = (
                        f'{dec_bj["command"]} ({lbl_tangan}{"Soft" if hand["is_soft"] else "Hard"} '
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

                # 5c. Fail-safe: jika bot teman menolak `/double` atau `/split` -> langsung fallback ke aksi terbaik berikutnya
                tolak_double = bool(
                    s.get('last_action') == 'double'
                    and s.get('last_bj_hand')
                    and re.search(
                        r'(?:tidak\s+bisa|nggak\s+bisa|gak\s+bisa|gagal|hanya\s+bisa|can\'?t|cannot|not\s+allowed)[^\n]{0,30}double'
                        r'|double[^\n]{0,30}(?:tidak\s+bisa|gagal|dilarang|tidak\s+tersedia|invalid)',
                        text or '',
                        re.IGNORECASE,
                    )
                )
                tolak_split = bool(
                    s.get('last_action') == 'split'
                    and s.get('last_bj_hand')
                    and re.search(
                        r'(?:tidak\s+bisa|nggak\s+bisa|gak\s+bisa|gagal|hanya\s+bisa|can\'?t|cannot|not\s+allowed)[^\n]{0,30}split'
                        r'|split[^\n]{0,30}(?:tidak\s+bisa|gagal|dilarang|tidak\s+tersedia|invalid)',
                        text or '',
                        re.IGNORECASE,
                    )
                )
                if tolak_double or tolak_split:
                    prev_h = s['last_bj_hand']
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None
                    if tolak_split:
                        s['bj_in_split'] = False
                        s['bj_split_idx'] = 0
                    elif s.get('bj_in_split') and int(s.get('bj_split_doubles') or 0) > 0:
                        s['bj_split_doubles'] = int(s['bj_split_doubles']) - 1
                    dec_fb = keputusan_blackjack(
                        prev_h['player_total'],
                        prev_h['dealer_upcard'],
                        is_soft=prev_h['is_soft'],
                        num_cards=prev_h['num_cards'],
                        can_double=False if tolak_double else bool(prev_h.get('can_double_prompt', True) and s['saldo'] >= s['current_bet'] * 2),
                        can_split=False,
                        hit_soft_17=False,
                        player_cards=prev_h.get('raw_player_cards') or None,
                        extra_removed_cards=prev_h.get('extra_removed_cards') or None,
                        dealer_peek=True,
                        db=self.db,
                        chat_id=s['sumber_chat_id'] or s['chat_id'],
                        pengirim=s['bot_sender'],
                        prefix_cmd=s['prefix_cmd'],
                        cmd_hit=s['cmd_hit'],
                        cmd_stand=s['cmd_stand'],
                        cmd_double=s['cmd_double'],
                        cmd_split=s.get('cmd_split', 'split'),
                    )
                    s['last_action'] = dec_fb['aksi']
                    s['hand_steps'] += 1
                    aksi_ditolak = '/split' if tolak_split else '/double'
                    s['last_decision_note'] = f'{dec_fb["command"]} (fallback setelah {aksi_ditolak} ditolak)'
                    s['state'] = 'QUEUED_BJ_ACTION'
                    s['pending_action'] = {
                        'chat_id': s['chat_id'],
                        'text': dec_fb['command'],
                        'reply_msg_key': msg_key if s['reply_to_bot'] else None,
                        'execute_after': kini + 1.0,
                        'next_state': 'IN_BJ_HAND',
                        'dry_run': False,
                    }
                    s['updated_at'] = kini
                    return {
                        'handled': True,
                        'decision': dec_fb['command'],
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

            # 6. Proses balasan Mines (5x5: /mines <bet> -> /buka n1 n2 n3 sekaligus -> /cashout)
            if s['game'] == 'mines' and s['state'] in (
                'WAITING_MINES_START',
                'IN_MINES_ROUND',
                'WAITING_MINES_CASHOUT',
                'QUEUED_MINES_ACTION',
            ):
                pa_m = s.get('pending_action')
                sedang_antre_stiker = bool(s['state'] == 'QUEUED_MINES_ACTION' and pa_m and pa_m.get('from_sticker'))
                state_parse = (
                    pa_m.get('origin_state', 'IN_MINES_ROUND')
                    if (s['state'] == 'QUEUED_MINES_ACTION' and pa_m)
                    else s['state']
                )
                ev_m = parse_event_mines(text, state=state_parse, custom_re_saldo=s.get('regex_saldo'))
                if s['state'] == 'QUEUED_MINES_ACTION' and not sedang_antre_stiker:
                    # Tetap tangkap event akhir ronde / error kritis walau ada aksi yang sedang antre!
                    if ev_m is None or ev_m.get('tipe') not in ('kalah', 'menang', 'batal_x1', 'belum_buka', 'tidak_aktif'):
                        return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                if ev_m is None:
                    if s['bot_sender'] and not sedang_antre_stiker:
                        s['parse_errors'] += 1
                        if s['parse_errors'] >= 3:
                            rekap = self._hentikan_internal(
                                s,
                                '3x pesan bot teman untuk Mines tidak dikenali formatnya (fail-safe).',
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

                tipe_m = ev_m['tipe']

                def _ambil_batch_mines(jumlah, hindari_terakhir=False):
                    n_butuh = max(1, min(25, int(jumlah or 1)))
                    sudah = set(s.get('mines_opened') or [])
                    if hindari_terakhir:
                        for kt in (s.get('mines_last_batch') or []):
                            sudah.add(int(kt))
                        if s.get('mines_last_tile') is not None:
                            sudah.add(int(s['mines_last_tile']))
                    pilihan = []
                    for k_plan in (s.get('mines_plan') or []):
                        ki = int(k_plan)
                        if ki not in sudah and 1 <= ki <= 25 and ki not in pilihan:
                            pilihan.append(ki)
                            if len(pilihan) >= n_butuh:
                                break
                    if len(pilihan) < n_butuh:
                        kandidat = [k for k in range(1, 26) if k not in sudah and k not in pilihan]
                        if len(kandidat) >= (n_butuh - len(pilihan)):
                            pilihan.extend(random.sample(kandidat, n_butuh - len(pilihan)))
                        else:
                            pilihan.extend(kandidat)
                            sisa_pool = [k for k in range(1, 26) if k not in pilihan]
                            pilihan.extend(random.sample(sisa_pool, min(len(sisa_pool), n_butuh - len(pilihan))))
                    return sorted(pilihan[:n_butuh])

                # 6a0. Cashout x1 / 0 kotak aman (+0 kredit) -> refund modal, BUKAN menang & BUKAN bounty selesai!
                if tipe_m == 'batal_x1':
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['pending_action'] = None
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None
                    saldo_teks, _ = self._ekstrak_saldo_delta_personal(
                        s,
                        text,
                        outcome='seri',
                        mentioned_jids=mentioned_jids,
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                    )
                    if saldo_teks is None:
                        saldo_teks = ev_m.get('saldo')
                    if saldo_teks is not None:
                        self._perbarui_saldo_ronde(s, saldo_teks, 0, delta_teks=0)
                    s['mines_plan'] = []
                    s['mines_opened'] = []
                    s['mines_steps'] = 0
                    s['mines_last_tile'] = None
                    s['mines_last_batch'] = []
                    s['mines_start_sticker_seen'] = False
                    s['mines_buka_sent'] = False
                    s['last_decision_note'] = 'Cashout x1 (0 kotak aman — bukan menang, ulang ronde Mines)'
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

                # 6a. Kena bom (Kalah) atau ronde sudah tidak aktif -> batalkan antrean stiker & mulai ronde baru!
                if tipe_m in ('kalah', 'tidak_aktif'):
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['pending_action'] = None
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None
                    bet_eff = int(s['current_bet'])
                    saldo_teks, delta_teks = self._ekstrak_saldo_delta_personal(
                        s,
                        text,
                        outcome='kalah',
                        mentioned_jids=mentioned_jids,
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                    )
                    if saldo_teks is None:
                        saldo_teks = ev_m.get('saldo')
                    if delta_teks is None:
                        delta_teks = ev_m.get('delta')
                    delta_est = delta_teks if (delta_teks is not None and delta_teks < 0) else -bet_eff
                    self._perbarui_saldo_ronde(
                        s,
                        saldo_teks,
                        delta_est,
                        delta_teks=delta_teks if (delta_teks is not None and delta_teks < 0) else None,
                    )
                    s['kalah'] += 1
                    s['win_streak'] = 0
                    s['lose_streak'] = int(s.get('lose_streak') or 0) + 1
                    s['ronde_selesai'] += 1
                    s['mines_plan'] = []
                    s['mines_opened'] = []
                    s['mines_steps'] = 0
                    s['mines_last_tile'] = None
                    s['mines_last_batch'] = []
                    s['mines_start_sticker_seen'] = False
                    s['mines_buka_sent'] = False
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

                # 6b. Cashout berhasil (Menang)
                if tipe_m == 'menang':
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['pending_action'] = None
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None
                    bet_eff = int(s['current_bet'])
                    mult_eff = float(
                        ev_m.get('mult')
                        or (s.get('mines_last_mult') if float(s.get('mines_last_mult') or 1.0) > 1.0 else 0.0)
                        or estimasi_mult_mines(
                            bom=s.get('mines_bom', 3),
                            buka=max(1, int(s.get('mines_steps') or s.get('mines_target_buka', 3))),
                        )
                    )
                    saldo_teks, delta_teks = self._ekstrak_saldo_delta_personal(
                        s,
                        text,
                        outcome='menang',
                        mentioned_jids=mentioned_jids,
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                    )
                    if saldo_teks is None:
                        saldo_teks = ev_m.get('saldo')
                    if delta_teks is None:
                        delta_teks = ev_m.get('delta')
                    delta_est = (
                        delta_teks
                        if (delta_teks is not None and delta_teks > 0)
                        else max(0, int(math.floor(bet_eff * mult_eff)) - bet_eff)
                    )
                    self._perbarui_saldo_ronde(
                        s,
                        saldo_teks,
                        delta_est,
                        delta_teks=delta_teks if (delta_teks is not None and delta_teks > 0) else None,
                    )
                    s['menang'] += 1
                    s['win_streak'] = int(s.get('win_streak') or 0) + 1
                    s['lose_streak'] = 0
                    s['ronde_selesai'] += 1
                    s['mines_plan'] = []
                    s['mines_opened'] = []
                    s['mines_steps'] = 0
                    s['mines_last_tile'] = None
                    s['mines_last_batch'] = []
                    s['mines_start_sticker_seen'] = False
                    s['mines_buka_sent'] = False
                    s['updated_at'] = kini
                    if not self._cek_bounty_terpenuhi(s, text=text, hasil_ronde='menang', kini=kini):
                        self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini)
                    owner_dm = s['owner_dm_pending']
                    s['owner_dm_pending'] = ''
                    return {
                        'handled': True,
                        'owner_dm': owner_dm,
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }

                # 6c. Belum buka kotak / papan sudah aktif / kotak sudah dibuka -> kirim `/buka` acak baru (JANGAN cashout!)
                if tipe_m in ('belum_buka', 'masih_aktif') or (
                    tipe_m == 'kotak_sudah_buka' and state_parse in ('IN_MINES_ROUND', 'WAITING_MINES_START')
                ):
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['pending_action'] = None
                    s['waiting_since'] = None
                    s['parse_errors'] = 0
                    target_buka = max(1, int(s.get('mines_target_buka') or 3))
                    if tipe_m in ('belum_buka', 'masih_aktif'):
                        s['mines_steps'] = 0
                        s['mines_opened'] = []
                        sisa_butuh = target_buka
                        hindari = False
                    else:
                        sisa_butuh = max(1, target_buka - int(s.get('mines_steps') or 0))
                        hindari = True
                    batch_baru = _ambil_batch_mines(sisa_butuh, hindari_terakhir=hindari)
                    if not batch_baru:
                        cmd_m = f'{s["prefix_cmd"]}{s["cmd_cashout"]}'
                        next_st = 'WAITING_MINES_CASHOUT'
                    else:
                        cmd_m = f'{s["prefix_cmd"]}{s["cmd_buka"]} ' + ' '.join(str(x) for x in batch_baru)
                        next_st = 'IN_MINES_ROUND'
                    s['state'] = 'QUEUED_MINES_ACTION'
                    s['last_action'] = 'cashout' if not batch_baru else 'buka'
                    s['last_decision_note'] = f'{cmd_m} (pulihkan ronde Mines: {tipe_m})'
                    s['pending_action'] = {
                        'chat_id': s['chat_id'],
                        'text': cmd_m,
                        'reply_msg_key': msg_key if s['reply_to_bot'] else None,
                        'execute_after': kini + 1.2,
                        'next_state': next_st,
                        'dry_run': False,
                        'from_sticker': False,
                        'origin_state': 'WAITING_MINES_START' if tipe_m in ('belum_buka', 'masih_aktif') else state_parse,
                        'mines_next_tile': batch_baru[-1] if batch_baru else None,
                        'mines_next_batch': list(batch_baru),
                    }
                    s['updated_at'] = kini
                    return {
                        'handled': True,
                        'decision': cmd_m,
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }

                # 6d. Papan Mines aktif / kotak aman (teks nyata atau stiker papan)
                if tipe_m in ('aktif', 'stiker') and state_parse in ('WAITING_MINES_START', 'IN_MINES_ROUND'):
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None
                    if ev_m.get('mult') and float(ev_m['mult']) > 0:
                        s['mines_last_mult'] = float(ev_m['mult'])

                    if tipe_m == 'stiker' and state_parse == 'WAITING_MINES_START':
                        s['mines_start_sticker_seen'] = True

                    # Abaikan stiker lama dari `/mines` yang me-quote pesan sebelumnya (bukan pesan `/buka` terakhir!)
                    q_id_m = str(quoted_stanza_id or '').strip()
                    last_mid_m = str(s.get('last_action_msg_id') or '').strip()
                    if (
                        tipe_m == 'stiker'
                        and state_parse == 'IN_MINES_ROUND'
                        and q_id_m
                        and last_mid_m
                        and q_id_m != last_mid_m
                    ):
                        return {'handled': True, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

                    # Abaikan stiker susulan super cepat (< 0.8d) dari `/mines` setelah `/buka` baru saja dikirim
                    if (
                        tipe_m == 'stiker'
                        and state_parse == 'IN_MINES_ROUND'
                        and not sedang_antre_stiker
                        and s.get('last_sent_at') is not None
                        and (kini - float(s['last_sent_at'])) < 0.8
                    ):
                        s['mines_start_sticker_seen'] = True
                        return {'handled': True, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

                    # Jika di IN_MINES_ROUND malah menerima teks papan x1 (belum buka 1 kotak pun) -> abaikan & batalkan cashout stiker!
                    if (
                        tipe_m == 'aktif'
                        and state_parse == 'IN_MINES_ROUND'
                        and ev_m.get('mult') is not None
                        and float(ev_m['mult']) <= 1.0
                    ):
                        if sedang_antre_stiker:
                            s['pending_action'] = None
                            s['state'] = 'IN_MINES_ROUND'
                        return {'handled': True, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

                    # Jika stiker datang duluan lalu teks 'aktif' menyusul -> cukup konfirmasi tanpa double-step!
                    if sedang_antre_stiker and tipe_m == 'aktif' and pa_m:
                        pa_m['from_sticker'] = False
                        pa_m['execute_after'] = min(float(pa_m['execute_after']), kini + self._jeda_acak(s, skala=0.5))
                        s['updated_at'] = kini
                        return {
                            'handled': True,
                            'decision': pa_m['text'],
                            'active_groups': self.grup_aktif(),
                            'game_session_active': self.ada_sesi_aktif(),
                        }
                    if sedang_antre_stiker and tipe_m == 'stiker':
                        return {'handled': True, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

                    dari_stiker = tipe_m == 'stiker'
                    target_buka = max(1, int(s.get('mines_target_buka') or 3))
                    if state_parse == 'WAITING_MINES_START' or not s.get('mines_buka_sent'):
                        step_terkonfirmasi = 0
                        batch_terkonfirmasi = []
                    else:
                        # Batch `/buka n1 n2 n3` sudah lolos aman -> semua kotak target terkonfirmasi!
                        batch_terkonfirmasi = list(s.get('mines_last_batch') or [])
                        tambahan = len(batch_terkonfirmasi) if batch_terkonfirmasi else target_buka
                        step_terkonfirmasi = min(target_buka, int(s.get('mines_steps') or 0) + tambahan)

                    jeda_m = 3.2 if dari_stiker else self._jeda_acak(s, skala=0.55)

                    if step_terkonfirmasi >= target_buka:
                        cmd_next = f'{s["prefix_cmd"]}{s["cmd_cashout"]}'
                        next_st = 'WAITING_MINES_CASHOUT'
                        next_batch = []
                        s['last_action'] = 'cashout'
                        s['last_decision_note'] = f'{cmd_next} ({step_terkonfirmasi}/{target_buka} kotak aman!)'
                    else:
                        sisa_butuh = max(1, target_buka - step_terkonfirmasi)
                        next_batch = _ambil_batch_mines(sisa_butuh, hindari_terakhir=False)
                        if not next_batch:
                            cmd_next = f'{s["prefix_cmd"]}{s["cmd_cashout"]}'
                            next_st = 'WAITING_MINES_CASHOUT'
                            s['last_action'] = 'cashout'
                            s['last_decision_note'] = f'{cmd_next} (fallback cashout)'
                        else:
                            cmd_next = f'{s["prefix_cmd"]}{s["cmd_buka"]} ' + ' '.join(str(x) for x in next_batch)
                            next_st = 'IN_MINES_ROUND'
                            s['last_action'] = 'buka'
                            s['last_decision_note'] = f'{cmd_next} (buka {len(next_batch)} kotak acak sekaligus)'

                    s['state'] = 'QUEUED_MINES_ACTION'
                    s['pending_action'] = {
                        'chat_id': s['chat_id'],
                        'text': cmd_next,
                        'reply_msg_key': msg_key if s['reply_to_bot'] else None,
                        'execute_after': kini + jeda_m,
                        'next_state': next_st,
                        'dry_run': False,
                        'from_sticker': dari_stiker,
                        'origin_state': state_parse,
                        'mines_step_on_send': step_terkonfirmasi,
                        'mines_tiles_confirmed': batch_terkonfirmasi,
                        'mines_next_tile': next_batch[-1] if next_batch else None,
                        'mines_next_batch': list(next_batch),
                    }
                    s['updated_at'] = kini
                    return {
                        'handled': True,
                        'decision': cmd_next,
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }

            # 7. Proses balasan Dragon Tower (9 lantai: /tower <bet> [level] -> /naik n1 n2 ... acak -> /cashout)
            if s['game'] == 'tower' and s['state'] in (
                'WAITING_TOWER_START',
                'IN_TOWER_ROUND',
                'WAITING_TOWER_CASHOUT',
                'QUEUED_TOWER_ACTION',
            ):
                pa_t = s.get('pending_action')
                sedang_antre_stiker_t = bool(s['state'] == 'QUEUED_TOWER_ACTION' and pa_t and pa_t.get('from_sticker'))
                state_parse_t = (
                    pa_t.get('origin_state', 'IN_TOWER_ROUND')
                    if (s['state'] == 'QUEUED_TOWER_ACTION' and pa_t)
                    else s['state']
                )
                ev_t = parse_event_tower(text, state=state_parse_t, custom_re_saldo=s.get('regex_saldo'))
                if s['state'] == 'QUEUED_TOWER_ACTION' and not sedang_antre_stiker_t:
                    if ev_t is None or ev_t.get('tipe') not in ('kalah', 'menang', 'batal_x1', 'belum_naik', 'tidak_aktif'):
                        return {'handled': False, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}
                if ev_t is None:
                    if s['bot_sender'] and not sedang_antre_stiker_t:
                        s['parse_errors'] += 1
                        if s['parse_errors'] >= 3:
                            rekap = self._hentikan_internal(
                                s,
                                '3x pesan bot teman untuk Dragon Tower tidak dikenali formatnya (fail-safe).',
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

                tipe_t = ev_t['tipe']
                lvl_t = normalisasi_level_tower(s.get('tower_level', 'easy'))
                boxes_t = info_level_tower(lvl_t)['boxes']
                target_naik = max(1, min(9, int(s.get('tower_target_naik') or 2)))

                def _ambil_batch_tower(jumlah):
                    n_butuh = max(1, min(9, int(jumlah or 1)))
                    plan_sisa = [int(x) for x in (s.get('tower_plan') or []) if 1 <= int(x) <= boxes_t]
                    if len(plan_sisa) >= n_butuh:
                        return plan_sisa[:n_butuh]
                    return [random.randint(1, boxes_t) for _ in range(n_butuh)]

                # 7a0. Cashout x1 / 0 lantai aman (+0 kredit) -> refund modal lantai 0, BUKAN menang & BUKAN bounty selesai!
                if tipe_t == 'batal_x1':
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['pending_action'] = None
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None
                    saldo_teks, _ = self._ekstrak_saldo_delta_personal(
                        s,
                        text,
                        outcome='seri',
                        mentioned_jids=mentioned_jids,
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                    )
                    if saldo_teks is None:
                        saldo_teks = ev_t.get('saldo')
                    if saldo_teks is not None:
                        self._perbarui_saldo_ronde(s, saldo_teks, 0, delta_teks=0)
                    s['tower_plan'] = []
                    s['tower_steps'] = 0
                    s['tower_last_batch'] = []
                    s['tower_start_sticker_seen'] = False
                    s['tower_naik_sent'] = False
                    s['last_decision_note'] = 'Cashout x1 (0 lantai aman — bukan menang, ulang ronde DT)'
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

                # 7a. Kena tengkorak (Kalah) atau game sudah selesai (`tidak_aktif`) -> segera batalkan antrean stiker & mulai ronde baru!
                if tipe_t in ('kalah', 'tidak_aktif'):
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['pending_action'] = None
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None
                    bet_eff = int(s['current_bet'])
                    saldo_teks, delta_teks = self._ekstrak_saldo_delta_personal(
                        s,
                        text,
                        outcome='kalah',
                        mentioned_jids=mentioned_jids,
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                    )
                    if saldo_teks is None:
                        saldo_teks = ev_t.get('saldo')
                    if delta_teks is None:
                        delta_teks = ev_t.get('delta')
                    delta_est = delta_teks if (delta_teks is not None and delta_teks < 0) else -bet_eff
                    self._perbarui_saldo_ronde(
                        s,
                        saldo_teks,
                        delta_est,
                        delta_teks=delta_teks if (delta_teks is not None and delta_teks < 0) else None,
                    )
                    s['kalah'] += 1
                    s['win_streak'] = 0
                    s['lose_streak'] = int(s.get('lose_streak') or 0) + 1
                    s['ronde_selesai'] += 1
                    s['tower_plan'] = []
                    s['tower_steps'] = 0
                    s['tower_last_batch'] = []
                    s['tower_start_sticker_seen'] = False
                    s['tower_naik_sent'] = False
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

                # 7b. Cashout / sampai puncak (Menang)
                if tipe_t == 'menang':
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['pending_action'] = None
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None
                    bet_eff = int(s['current_bet'])
                    mult_eff = float(
                        ev_t.get('mult')
                        or (s.get('tower_last_mult') if float(s.get('tower_last_mult') or 1.0) > 1.0 else 0.0)
                        or estimasi_mult_tower(
                            level=lvl_t,
                            naik=max(1, min(9, int(s.get('tower_steps') or target_naik))),
                        )
                    )
                    saldo_teks, delta_teks = self._ekstrak_saldo_delta_personal(
                        s,
                        text,
                        outcome='menang',
                        mentioned_jids=mentioned_jids,
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                    )
                    if saldo_teks is None:
                        saldo_teks = ev_t.get('saldo')
                    if delta_teks is None:
                        delta_teks = ev_t.get('delta')
                    delta_est = (
                        delta_teks
                        if (delta_teks is not None and delta_teks > 0)
                        else max(0, int(math.floor(bet_eff * mult_eff)) - bet_eff)
                    )
                    self._perbarui_saldo_ronde(
                        s,
                        saldo_teks,
                        delta_est,
                        delta_teks=delta_teks if (delta_teks is not None and delta_teks > 0) else None,
                    )
                    s['menang'] += 1
                    s['win_streak'] = int(s.get('win_streak') or 0) + 1
                    s['lose_streak'] = 0
                    s['ronde_selesai'] += 1
                    s['tower_plan'] = []
                    s['tower_steps'] = 0
                    s['tower_last_batch'] = []
                    s['tower_start_sticker_seen'] = False
                    s['tower_naik_sent'] = False
                    s['updated_at'] = kini
                    if not self._cek_bounty_terpenuhi(s, text=text, hasil_ronde='menang', kini=kini):
                        self._jadwalkan_ronde_berikutnya(s, sekarang_mono=kini)
                    owner_dm = s['owner_dm_pending']
                    s['owner_dm_pending'] = ''
                    return {
                        'handled': True,
                        'owner_dm': owner_dm,
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }

                # 7c. Belum naik 1 lantai / game sudah terbuka / nomor kotak tidak valid -> langsung kirim `/naik` acak baru (JANGAN cashout!)
                if tipe_t in ('belum_naik', 'masih_aktif') or (
                    tipe_t == 'invalid' and state_parse_t in ('IN_TOWER_ROUND', 'WAITING_TOWER_START')
                ):
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['pending_action'] = None
                    s['waiting_since'] = None
                    s['parse_errors'] = 0
                    if tipe_t in ('belum_naik', 'masih_aktif'):
                        s['tower_steps'] = 0
                        sisa_butuh = target_naik
                    else:
                        sisa_butuh = max(1, target_naik - int(s.get('tower_steps') or 0))
                    batch_baru = [random.randint(1, boxes_t) for _ in range(sisa_butuh)]
                    cmd_t = f'{s["prefix_cmd"]}{s["cmd_naik"]} ' + ' '.join(str(x) for x in batch_baru)
                    s['state'] = 'QUEUED_TOWER_ACTION'
                    s['last_action'] = 'naik'
                    s['last_decision_note'] = f'{cmd_t} (pulihkan ronde DT: {tipe_t})'
                    s['pending_action'] = {
                        'chat_id': s['chat_id'],
                        'text': cmd_t,
                        'reply_msg_key': msg_key if s['reply_to_bot'] else None,
                        'execute_after': kini + 1.2,
                        'next_state': 'IN_TOWER_ROUND',
                        'dry_run': False,
                        'from_sticker': False,
                        'origin_state': 'WAITING_TOWER_START' if tipe_t in ('belum_naik', 'masih_aktif') else state_parse_t,
                        'tower_step_on_send': 0 if tipe_t in ('belum_naik', 'masih_aktif') else int(s.get('tower_steps') or 0),
                        'tower_next_batch': list(batch_baru),
                    }
                    s['updated_at'] = kini
                    return {
                        'handled': True,
                        'decision': cmd_t,
                        'active_groups': self.grup_aktif(),
                        'game_session_active': self.ada_sesi_aktif(),
                    }

                # 7d. Menara aktif / naik lantai aman (teks atau stiker papan)
                if tipe_t in ('aktif', 'stiker') and state_parse_t in ('WAITING_TOWER_START', 'IN_TOWER_ROUND'):
                    self._kunci_bot_sender_jika_kosong(s, sender_name)
                    s['cooldown_hits'] = 0
                    s['parse_errors'] = 0
                    s['waiting_since'] = None
                    if ev_t.get('mult') and float(ev_t['mult']) > 0:
                        s['tower_last_mult'] = float(ev_t['mult'])

                    if tipe_t == 'stiker' and state_parse_t == 'WAITING_TOWER_START':
                        s['tower_start_sticker_seen'] = True

                    # Abaikan stiker lama dari `/tower` yang me-quote pesan sebelumnya (bukan pesan `/naik` terakhir!)
                    q_id_t = str(quoted_stanza_id or '').strip()
                    last_mid_t = str(s.get('last_action_msg_id') or '').strip()
                    if (
                        tipe_t == 'stiker'
                        and state_parse_t == 'IN_TOWER_ROUND'
                        and q_id_t
                        and last_mid_t
                        and q_id_t != last_mid_t
                    ):
                        return {'handled': True, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

                    # Abaikan stiker susulan dari `/tower` yang terlambat masuk tepat setelah `/naik` baru dikirim!
                    if (
                        tipe_t == 'stiker'
                        and state_parse_t == 'IN_TOWER_ROUND'
                        and not sedang_antre_stiker_t
                        and s.get('last_sent_at') is not None
                        and (kini - float(s['last_sent_at'])) < 0.8
                    ):
                        s['tower_start_sticker_seen'] = True
                        return {'handled': True, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

                    # Jika di IN_TOWER_ROUND menerima teks papan lantai 0 (`Lantai 1: pilih kotak` / `Lantai 0/9` / `x1`) -> batalkan antrean /cashout & abaikan!
                    if (
                        tipe_t == 'aktif'
                        and state_parse_t == 'IN_TOWER_ROUND'
                        and (
                            ev_t.get('floor') == 0
                            or (ev_t.get('mult') is not None and float(ev_t['mult']) <= 1.0)
                        )
                    ):
                        if sedang_antre_stiker_t:
                            s['pending_action'] = None
                            s['state'] = 'IN_TOWER_ROUND'
                        return {'handled': True, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

                    if sedang_antre_stiker_t and tipe_t == 'aktif' and pa_t:
                        # Jika teks menunjukkan lantai parsial < target_naik, perbaiki rencana dari `/cashout` menjadi `/naik` sisa lantai!
                        fl_now = ev_t.get('floor')
                        if state_parse_t == 'IN_TOWER_ROUND' and fl_now is not None and 0 < fl_now < target_naik:
                            sisa_b = max(1, target_naik - fl_now)
                            nb = _ambil_batch_tower(sisa_b)
                            cmd_fix = f'{s["prefix_cmd"]}{s["cmd_naik"]} ' + ' '.join(str(x) for x in nb)
                            pa_t['text'] = cmd_fix
                            pa_t['next_state'] = 'IN_TOWER_ROUND'
                            pa_t['tower_step_on_send'] = fl_now
                            pa_t['tower_next_batch'] = list(nb)
                            s['last_action'] = 'naik'
                            s['last_decision_note'] = f'{cmd_fix} (lanjut lantai {fl_now + 1}..{target_naik})'
                        pa_t['from_sticker'] = False
                        pa_t['execute_after'] = min(float(pa_t['execute_after']), kini + self._jeda_acak(s, skala=0.5))
                        s['updated_at'] = kini
                        return {
                            'handled': True,
                            'decision': pa_t['text'],
                            'active_groups': self.grup_aktif(),
                            'game_session_active': self.ada_sesi_aktif(),
                        }
                    if sedang_antre_stiker_t and tipe_t == 'stiker':
                        return {'handled': True, 'active_groups': self.grup_aktif(), 'game_session_active': self.ada_sesi_aktif()}

                    dari_stiker_t = tipe_t == 'stiker'
                    if state_parse_t == 'WAITING_TOWER_START' or not s.get('tower_naik_sent'):
                        step_ok = 0
                    elif ev_t.get('floor') is not None and 1 <= int(ev_t['floor']) <= 9:
                        step_ok = min(target_naik, int(ev_t['floor']))
                    else:
                        batch_ok = list(s.get('tower_last_batch') or [])
                        tambahan = len(batch_ok) if batch_ok else target_naik
                        step_ok = min(target_naik, int(s.get('tower_steps') or 0) + tambahan)

                    # Di IN_TOWER_ROUND, beri jeda aman (7.5d untuk bounty/target>=3, 5.5d normal) untuk stiker agar teks tengkorak sempat membatalkan /cashout!
                    if dari_stiker_t:
                        jeda_t = 2.8 if state_parse_t == 'WAITING_TOWER_START' else (7.5 if (s.get('bounty') or target_naik >= 3) else 5.5)
                    else:
                        jeda_t = self._jeda_acak(s, skala=0.55)

                    if step_ok >= target_naik:
                        cmd_next = f'{s["prefix_cmd"]}{s["cmd_cashout"]}'
                        next_st = 'WAITING_TOWER_CASHOUT'
                        next_batch = []
                        s['last_action'] = 'cashout'
                        s['last_decision_note'] = f'{cmd_next} ({step_ok}/{target_naik} lantai aman!)'
                    else:
                        sisa_butuh = max(1, target_naik - step_ok)
                        next_batch = _ambil_batch_tower(sisa_butuh)
                        cmd_next = f'{s["prefix_cmd"]}{s["cmd_naik"]} ' + ' '.join(str(x) for x in next_batch)
                        next_st = 'IN_TOWER_ROUND'
                        s['last_action'] = 'naik'
                        s['last_decision_note'] = f'{cmd_next} (naik {len(next_batch)} lantai acak • {lvl_t})'

                    s['state'] = 'QUEUED_TOWER_ACTION'
                    s['pending_action'] = {
                        'chat_id': s['chat_id'],
                        'text': cmd_next,
                        'reply_msg_key': msg_key if s['reply_to_bot'] else None,
                        'execute_after': kini + jeda_t,
                        'next_state': next_st,
                        'dry_run': False,
                        'from_sticker': dari_stiker_t,
                        'origin_state': state_parse_t,
                        'tower_step_on_send': step_ok,
                        'tower_next_batch': list(next_batch),
                    }
                    s['updated_at'] = kini
                    return {
                        'handled': True,
                        'decision': cmd_next,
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


def _parse_opsi_autoplay(teks, game_hint=''):
    """Parse opsi bebas urutan tanpa wajib `key=`:
    mendukung `frenzy`, `autospin`, `dry`, `bias`, `reply`, `2d`/`3d`/`4d`, `20x`, `100-500`,
    `-2rb` (SL), `+5rb` (TP), `sl 2rb`, `tp 5rb`, `modal 10rb`, `bet 200`, `@BotTeman`, dan `key=value` lama.
    """
    kv, pos = _parse_kv_tokens(teks)
    opsi = {
        'grup': kv.get('grup') or kv.get('chat') or '',
        'sumber': kv.get('sumber') or '',
        'dm': bool(kv.get('dm') or kv.get('pc') or kv.get('pm')),
        'dm_target': (kv.get('dm') or kv.get('pc') or kv.get('pm') or '').strip(),
        'bot': kv.get('bot') or '',
        'prefix': kv.get('prefix') or '',
        'cmd_spin': (kv.get('spin') or kv.get('cmd_spin') or '').lstrip('/.!#'),
        'cmd_togel': (kv.get('togel_cmd') or kv.get('cmd_togel') or '').lstrip('/.!#'),
        'cmd_undi': (kv.get('undi') or kv.get('undi_cmd') or kv.get('cmd_undi') or '').lstrip('/.!#'),
        'cmd_mines': (kv.get('mines_cmd') or kv.get('cmd_mines') or '').lstrip('/.!#'),
        'cmd_buka': (kv.get('buka_cmd') or kv.get('cmd_buka') or '').lstrip('/.!#'),
        'cmd_tower': (kv.get('tower_cmd') or kv.get('cmd_tower') or '').lstrip('/.!#'),
        'cmd_naik': (kv.get('naik_cmd') or kv.get('cmd_naik') or '').lstrip('/.!#'),
        'cmd_cashout': (kv.get('cashout_cmd') or kv.get('cmd_cashout') or '').lstrip('/.!#'),
        'cmd_split': (kv.get('split_cmd') or kv.get('cmd_split') or '').lstrip('/.!#'),
        'cmd_saldo': (kv.get('saldo_cmd') or kv.get('cmd_saldo') or '').lstrip('/.!#'),
        'togel_mode': kv.get('togel_mode') or kv.get('mode') or '',
        'togel_arg_order': kv.get('arg_order') or kv.get('urutan') or '',
        'mines_bom': int(kv['bom']) if kv.get('bom', '').isdigit() else (int(kv['mines_bom']) if kv.get('mines_bom', '').isdigit() else None),
        'mines_target_buka': (
            int(kv['buka']) if kv.get('buka', '').isdigit()
            else (int(kv['kotak']) if kv.get('kotak', '').isdigit()
                  else (int(kv['target_buka']) if kv.get('target_buka', '').isdigit() else None))
        ),
        'tower_level': (
            normalisasi_level_tower(kv.get('level') or kv.get('lvl') or kv.get('kesulitan') or kv.get('tower_level'))
            if (kv.get('level') or kv.get('lvl') or kv.get('kesulitan') or kv.get('tower_level'))
            else ''
        ),
        'tower_target_naik': (
            int(kv['naik']) if kv.get('naik', '').isdigit()
            else (int(kv['lantai']) if kv.get('lantai', '').isdigit()
                  else (int(kv['floors']) if kv.get('floors', '').isdigit()
                        else (int(kv['target_naik']) if kv.get('target_naik', '').isdigit()
                              else (int(kv['tower_naik']) if kv.get('tower_naik', '').isdigit() else None))))
        ),
        'modal': _parse_angka_singkat(kv.get('modal') or kv.get('saldo')) if (kv.get('modal') or kv.get('saldo')) else None,
        'min_bet': _parse_angka_singkat(kv.get('min') or kv.get('bet')) if (kv.get('min') or kv.get('bet')) else None,
        'max_bet': _parse_angka_singkat(kv.get('max')) if kv.get('max') else None,
        'sl': _parse_angka_singkat((kv.get('sl') or kv.get('stoploss') or '').lstrip('-')) if (kv.get('sl') or kv.get('stoploss')) else None,
        'tp': _parse_angka_singkat((kv.get('tp') or kv.get('takeprofit') or '').lstrip('+')) if (kv.get('tp') or kv.get('takeprofit')) else None,
        'ronde': int(kv['ronde']) if kv.get('ronde', '').isdigit() else (int(kv['max_ronde']) if kv.get('max_ronde', '').isdigit() else None),
        'bias': True if kv.get('bias', '').lower() in ('1', 'true', 'yes', 'ya', 'on') else (False if kv.get('bias', '').lower() in ('0', 'false', 'no', 'off') else None),
        'reply': True if kv.get('reply', '').lower() in ('1', 'true', 'yes', 'ya', 'on') else (False if kv.get('reply', '').lower() in ('0', 'false', 'no', 'off') else None),
        'frenzy': True if kv.get('frenzy', '').lower() in ('1', 'true', 'yes', 'ya', 'on') else (False if kv.get('frenzy', '').lower() in ('0', 'false', 'no', 'off') else None),
        'auto_spin_delay': float(kv['spin_delay']) if kv.get('spin_delay') else None,
        'bet_mode': (kv.get('strategi') or kv.get('strategy') or kv.get('bet_mode') or kv.get('gaya') or '').strip().lower(),
        'bet_pct': None,
        'kunci_untung': True if kv.get('kunci', '').lower() in ('1', 'true', 'yes', 'ya', 'on') else (False if kv.get('kunci', '').lower() in ('0', 'false', 'no', 'off') else None),
        'dry': kv.get('dry', '').lower() in ('1', 'true', 'yes', 'ya', 'on'),
        'delay_min': float(kv['delay_min']) if kv.get('delay_min') else None,
        'delay_max': float(kv['delay_max']) if kv.get('delay_max') else None,
        'timeout': float(kv['timeout']) if kv.get('timeout', '').replace('.', '', 1).isdigit() else None,
        'resend': float(kv['resend']) if kv.get('resend', '').replace('.', '', 1).isdigit() else None,
    }
    raw_pct_kv = (kv.get('pct') or kv.get('bet_pct') or kv.get('persen') or '').strip().rstrip('%').replace(',', '.')
    if raw_pct_kv:
        try:
            pv_kv = float(raw_pct_kv)
            if 1.0 <= pv_kv <= 50.0:
                opsi['bet_pct'] = pv_kv
                if not opsi['bet_mode']:
                    opsi['bet_mode'] = 'pct'
        except ValueError:
            pass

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
        if low in ('dm', 'pc', 'pm', 'private', 'japri'):
            opsi['dm'] = True
            if i + 1 < len(pos):
                nxt_dm = pos[i + 1].strip()
                nxt_dig = re.sub(r'\D', '', nxt_dm)
                mirip_hp = (
                    nxt_dm.endswith(('@s.whatsapp.net', '@lid'))
                    or (len(nxt_dig) >= 9 and nxt_dig.startswith(('08', '62')))
                    or len(nxt_dig) >= 10
                )
                if mirip_hp and _normalisasi_jid_dm(nxt_dm):
                    opsi['dm_target'] = nxt_dm
                    i += 2
                    continue
            i += 1
            continue
        if (low.endswith('@s.whatsapp.net') or low.endswith('@lid')) and _normalisasi_jid_dm(tok):
            opsi['dm'] = True
            opsi['dm_target'] = tok.strip()
            i += 1
            continue
        if low in ('flat', 'tetap', 'konservatif'):
            opsi['bet_mode'] = 'flat'
            i += 1
            continue
        if low in ('paroli', 'adaptif', 'dinamis', 'auto_bet'):
            opsi['bet_mode'] = 'paroli'
            i += 1
            continue
        if low in ('bold', 'boldplay', 'bold_play', 'agresif', 'gas', 'allin', 'yolo'):
            opsi['bet_mode'] = 'bold'
            i += 1
            continue
        if low in ('pct', 'persen', 'percent', 'percentage', 'proporsional', 'prop'):
            opsi['bet_mode'] = 'pct'
            if i + 1 < len(pos):
                m_pn = re.fullmatch(r'(\d{1,2}(?:[.,]\d+)?)%?', pos[i + 1].strip())
                if m_pn:
                    pv = float(m_pn.group(1).replace(',', '.'))
                    if 1.0 <= pv <= 50.0:
                        opsi['bet_pct'] = pv
                        i += 2
                        continue
            i += 1
            continue
        m_pct_tok = re.fullmatch(r'(?:pct|persen)(\d{1,2}(?:[.,]\d+)?)%?|(\d{1,2}(?:[.,]\d+)?)%', low)
        if m_pct_tok:
            pv = float((m_pct_tok.group(1) or m_pct_tok.group(2)).replace(',', '.'))
            if 1.0 <= pv <= 50.0:
                opsi['bet_mode'] = 'pct'
                opsi['bet_pct'] = pv
                i += 1
                continue
        if low in ('nokunci', 'nolock', 'tanpakunci'):
            opsi['kunci_untung'] = False
            i += 1
            continue
        if low in ('kunci', 'lock'):
            opsi['kunci_untung'] = True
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
        if low in ('frenzy', 'fast', 'cepat', 'turbo', 'instan'):
            opsi['frenzy'] = True
            i += 1
            continue
        if low in ('nofrenzy', 'normal', 'santai'):
            opsi['frenzy'] = False
            i += 1
            continue
        if low in ('autospin', 'spin20'):
            opsi['auto_spin_delay'] = 21.0
            i += 1
            continue
        if low in ('colok', 'cb', '1d', '2d', '3d', '4d', '0-9', '00-99', '000-999', '0000-9999'):
            opsi['togel_mode'] = low
            i += 1
            continue

        # Token ringkas Mines: `3kotak` / `4buka` / `3bom`
        m_mk = re.fullmatch(r'(\d{1,2})(?:kotak|buka|tile|pick)', low)
        if m_mk:
            opsi['mines_target_buka'] = int(m_mk.group(1))
            i += 1
            continue
        m_mb = re.fullmatch(r'(\d{1,2})(?:bom|bomb|mines?)', low)
        if m_mb:
            opsi['mines_bom'] = int(m_mb.group(1))
            i += 1
            continue

        # Token ringkas Dragon Tower: `easy`/`medium`/`hard`/`expert`/`master` & `3naik`/`2lantai`/`4floor`
        if low in (
            'easy', 'biasa', 'ez', 'mudah', 'gampang',
            'medium', 'med', 'sedang',
            'hard', 'sulit',
            'expert', 'exp', 'susah', 'pro',
            'master', 'mst', 'dewa', 'gila',
        ):
            opsi['tower_level'] = normalisasi_level_tower(low)
            i += 1
            continue
        m_tn = re.fullmatch(r'([1-9])(?:naik|lantai|floor|floors|fl|tingkat|lt)', low)
        if m_tn:
            opsi['tower_target_naik'] = int(m_tn.group(1))
            i += 1
            continue

        # Pasangan kata kunci tanpa '=' (mis. "sl 2rb", "tp 5rb", "modal 10rb", "bet 200", "naik 3", "level hard", "bot BotTeman")
        if low in (
            'sl', 'stoploss', 'tp', 'takeprofit', 'modal', 'saldo', 'bet', 'min', 'max', 'ronde',
            'buka', 'kotak', 'bom', 'bomb', 'mines_cmd', 'buka_cmd', 'cashout_cmd',
            'level', 'lvl', 'kesulitan', 'naik', 'lantai', 'floor', 'floors', 'tower_cmd', 'naik_cmd',
            'bot', 'grup', 'sumber', 'prefix', 'saldo_cmd', 'spin', 'spin_cmd', 'togel_cmd', 'undi', 'undi_cmd', 'mode',
        ) and i + 1 < len(pos):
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
            elif low in ('buka', 'kotak'):
                if nxt.isdigit():
                    opsi['mines_target_buka'] = int(nxt)
            elif low in ('bom', 'bomb'):
                if nxt.isdigit():
                    opsi['mines_bom'] = int(nxt)
            elif low in ('level', 'lvl', 'kesulitan'):
                opsi['tower_level'] = normalisasi_level_tower(nxt)
            elif low in ('naik', 'lantai', 'floor', 'floors'):
                if nxt.isdigit():
                    opsi['tower_target_naik'] = max(1, min(9, int(nxt)))
            elif low == 'tower_cmd':
                opsi['cmd_tower'] = nxt.lstrip('/.!#')
            elif low == 'naik_cmd':
                opsi['cmd_naik'] = nxt.lstrip('/.!#')
            elif low == 'mines_cmd':
                opsi['cmd_mines'] = nxt.lstrip('/.!#')
            elif low == 'buka_cmd':
                opsi['cmd_buka'] = nxt.lstrip('/.!#')
            elif low == 'cashout_cmd':
                opsi['cmd_cashout'] = nxt.lstrip('/.!#')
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
            elif low in ('spin', 'spin_cmd'):
                opsi['cmd_spin'] = nxt.lstrip('/.!#')
            elif low == 'togel_cmd':
                opsi['cmd_togel'] = nxt.lstrip('/.!#')
            elif low in ('undi', 'undi_cmd'):
                opsi['cmd_undi'] = nxt.lstrip('/.!#')
            elif low == 'mode':
                opsi['togel_mode'] = nxt.lower()
            i += 2
            continue

        # @NamaBot
        if tok.startswith('@') and len(tok) > 1:
            opsi['bot'] = tok[1:].strip()
            i += 1
            continue

        # Rentang togel khusus (mis. 1-10, 1-20, 1-100 saat game_hint='togel') vs rentang bet (100-500, 1rb-5rb)
        if game_hint == 'togel' and re.fullmatch(r'(?:0|1)\s*-\s*(?:9|10|20|50|99|100|999|9999)', tok):
            opsi['togel_mode'] = tok.replace(' ', '')
            i += 1
            continue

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

        # Untuk Dragon Tower (`dt`): angka polos 1..9 pertama otomatis dianggap jumlah lantai naik acak!
        if game_hint == 'tower' and opsi['tower_target_naik'] is None and re.fullmatch(r'[1-9]', tok):
            opsi['tower_target_naik'] = int(tok)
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
                '• `/gm rl` — *Roulette* normal (merah/hitam/ganjil/genap/dozen; tunggu lobby 20d)\n'
                '• `/gm frenzy` (atau `/gm rl frenzy`) — *Roulette Frenzy ⚡* (langsung kirim `/spin` begitu bot teman membalas!)\n'
                '• `/gm bj` — *Blackjack* (52-Dek Eksak + Peek + `/double` + `/split` DAS + Kunci Untung)\n'
                '• `/gm mines` — *Mines 5×5* (langsung `/buka n1 n2 n3` sekaligus -> `/cashout` + bet compounding `1.43^n`; opsional `4kotak`, `3bom`)\n'
                '• `/gm dt` (atau `/gm tower`) — *Dragon Tower 9 Lantai* (`/naik` acak sekaligus -> `/cashout`; opsional `easy`/`medium`/`hard`/`expert`/`master` & jumlah lantai, mis. `/gm dt hard 3`)\n'
                '• `/gm bounty` / `/gm bounty dm` — baca daftar *Bounty Sunday* aktif beserta peluang & estimasi biayanya\n'
                '• `/gm bounty <id> [dm]` — buru *Bounty* pilihanmu terus-menerus sampai selesai! _(mis. `/gm bounty 31 dm`, `/gm bounty 23 dm -50rb`)_\n'
                '• `/gm togel` / `/gm togel frenzy` — *Togel* (auto-detect Colok 4D x2.8 / 2D / 4D; mode `frenzy` langsung kirim `/undi`!)\n'
                '• *Pilih Strategi Bet:* `paroli` *(default)* · `bold` *(Bold Play agresif kejar TP)* · `pct` / `pct10` / `10%` *(% saldo)* · `flat` *(tetap)*\n'
                '• *Mode Private Chat (DM Sunday):* `/gm dm 0812xxx` *(simpan sekali)* lalu `/gm bj dm +10rb -4rb bold` atau `/gm mines dm +7rb -4rb pct10`\n'
                '• Opsi lain: `dry`, `nokunci`, `bias`, `reply`, `20x` (ronde), `200-2000` (bet), `10rb` (modal), `-2rb` (SL), `+5rb` (TP)\n'
                '  _Contoh: `/gm bj +10rb -4rb bold` · `/gm mines +7rb -4rb pct10` · `/gm mines 500-4000 +7rb -4rb paroli`_\n'
                '• `/gm status` — pantau ronde, saldo live, streak, & P/L\n'
                '• `/gm stop` atau `/stopgame` — hentikan sesi seketika\n\n'
                '📡 *Ekstrak Info Grup Otomatis (Roulette, BJ, Togel, Slot, Mines, Plinko):*\n'
                '• `/gm info` — ringkasan bot game, saldo `/top`, rekor ATH, WR tertinggi, top pemenang, & 5 hasil terakhir\n'
                '• `/gm saldo [nama]` — cek sisa saldo member (diambil khusus dari `/top` bila tersedia)\n'
                '• `/gm rekor [n|nama]` (alias `/gm ath`, `/gm puncak`) — *Top Rekor Saldo Tertinggi (ATH)* semua member\n'
                '• `/gm wr [n|nama]` (alias `/gm winrate`, `/gm hoki`) — *Top Winrate (WR) Tertinggi* member grup _(bisa `min=1`)_\n'
                '• `/gm streak [n|nama]` (alias `/gm ws`, `/gm ls`) — *Rekor Win/Lose Streak & Streak Saat Ini*\n'
                '• `/gm menang [n]` (alias `/gm lb`) — leaderboard pemenang, WR tertinggi, rekor streak, & hasil terakhir\n'
                '• `/gm scan` — kalibrasi format bot game teman otomatis _(AI parser: ' + ai_stat + ')_\n\n'
                '📊 *Statistik, Saran & Utilitas:*\n'
                '• `/gm stats [rl|bj|togel|umum|chat]` — distribusi, digit posisi, streak, Markov, & uji RNG\n'
                '• `/gm saran [rl | togel colok | bj A 6 vs 6]` — saran keputusan lokal *(bisa juga `/gm bj A 6 vs 6`)*\n'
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

        if target_q:
            dm_q = _normalisasi_jid_dm(target_q) if ('@s.whatsapp.net' in target_q or '@lid' in target_q) else ''
            if dm_q:
                return dm_q, f'DM {dm_q.split("@")[0]}'
            cid_r, nm_r = db.resolusi_chat_id(target_q)
            if cid_r:
                if not wajib_live or cid_r.endswith('@g.us') or _is_dm_jid(cid_r):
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
        if dm_pref and (not wajib_live or dm_pref.endswith('@g.us') or _is_dm_jid(dm_pref)):
            if dm_pref in peta_nama or dm_pref.endswith('@g.us') or _is_dm_jid(dm_pref):
                return dm_pref, peta_nama.get(dm_pref, '')

        if wajib_live:
            live_g = [c for c in semua if str(c['chat_id']).endswith('@g.us')]
            if len(live_g) == 1:
                return live_g[0]['chat_id'], live_g[0].get('chat_name') or ''
            if len(live_g) > 1:
                for c in live_g:
                    if hasattr(db, 'baca_pref_game') and db.baca_pref_game(c['chat_id']):
                        return c['chat_id'], c.get('chat_name') or ''
                daftar = ', '.join(f'`{c.get("chat_name") or c["chat_id"]}`' for c in live_g[:5])
                raise ValueError(f'Ada {len(live_g)} grup live ({daftar}). Pilih dulu pakai `/gm pilih <nama>` atau jalankan langsung di grup target.')
            raise ValueError('Belum ada grup live terekam. Jalankan `/gm rl`, `/gm bj`, atau `/gm mines` di grup target, atau pakai `/gm bj dm 0812xxx`.')

        grup_list = [c for c in semua if c['chat_id'] != chat_id and (c.get('is_group') or str(c['chat_id']).startswith('import:'))]
        if len(grup_list) == 1:
            return grup_list[0]['chat_id'], grup_list[0].get('chat_name') or ''
        if len(grup_list) > 1:
            return grup_list[0]['chat_id'], grup_list[0].get('chat_name') or ''
        return chat_id, ''

    # 1. `/gm arsip`, `/gm pilih <grup>`, & `/gm dm [nomor|reset]`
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

    if sub in ('dm', 'pc', 'pm', 'private'):
        pref_glob = db.baca_pref_game(_KUNCI_PREF_DM_GLOBAL) if hasattr(db, 'baca_pref_game') else {}
        if not rest:
            cur_dm = str(pref_glob.get('dm_target') or '').strip()
            if not cur_dm:
                return {
                    'ok': True,
                    'teks': (
                        'ℹ️ *Belum ada nomor DM bot game (Sunday) tersimpan.*\n'
                        '• Simpan sekali: `/gm dm 0812xxxxxxxx` *(atau `62812xxxxxxxx` / `xxx@lid`)*\n'
                        '• Atau langsung main: `/gm bj dm 0812xxxxxxxx +10rb -4rb bold`\n'
                        '• Contoh lain: `/gm mines dm 0812xxxxxxxx +7rb -4rb pct10`'
                    ),
                }
            return {
                'ok': True,
                'teks': (
                    f'📩 *Target DM Bot Game Tersimpan:* `{cur_dm}`\n'
                    '• Mulai BJ di DM: `/gm bj dm +10rb -4rb bold`\n'
                    '• Mulai Mines di DM: `/gm mines dm +7rb -4rb pct10`\n'
                    '• Cek & buru Bounty di DM: `/gm bounty dm` · `/gm bounty <id> dm`\n'
                    '• Hapus target DM: `/gm dm reset`'
                ),
            }
        if rest.lower() in ('reset', 'hapus', 'clear', 'off'):
            pref_glob.pop('dm_target', None)
            if hasattr(db, 'simpan_pref_game'):
                db.simpan_pref_game(_KUNCI_PREF_DM_GLOBAL, pref_glob)
            return {'ok': True, 'teks': '✅ Target DM bot game dihapus.'}
        tok_dm = rest.split()[0].strip()
        jid_dm = _normalisasi_jid_dm(tok_dm)
        if not jid_dm:
            return {
                'ok': False,
                'teks': '⚠️ Nomor/JID DM tidak valid. Contoh: `/gm dm 081234567890` atau `/gm dm 6281234567890@s.whatsapp.net`.',
            }
        pref_glob['dm_target'] = jid_dm
        if hasattr(db, 'simpan_pref_game'):
            db.simpan_pref_game(_KUNCI_PREF_DM_GLOBAL, pref_glob)
        return {
            'ok': True,
            'teks': (
                f'✅ Target DM bot game disimpan ke `{jid_dm}`!\n'
                'Sekarang kamu bisa langsung ketik:\n'
                '• `/gm bj dm +10rb -4rb bold`\n'
                '• `/gm mines dm +7rb -4rb pct10`\n'
                '• `/gm bounty dm` · `/gm bounty <id> dm`\n'
                '• `/gm status` · `/gm stop`'
            ),
        }

    # 1b. `/gm bounty` — Cek daftar bounty live Sunday & jalankan bounty pilihan terus-menerus sampai selesai
    if sub in ('bounty', 'bty', 'buru'):
        r_low_b = rest.strip().lower()
        if r_low_b in ('stop', 'berhenti', 'off'):
            return manager.hentikan_sesi(chat_id=chat_id if is_group else '')
        if r_low_b == 'status':
            return {
                'ok': True,
                'teks': manager.status_ringkas(chat_id='' if not is_group else chat_id),
                'active_groups': manager.grup_aktif(),
                'game_session_active': manager.ada_sesi_aktif(),
            }

        raw_toks = rest.split() if rest else []
        mode_cache = False
        mode_fresh = False
        bid_dipilih = None
        toks_opsi = []
        kw_butuh_val = {
            'dm', 'pc', 'pm', 'private', 'japri', 'sl', 'stoploss', 'tp', 'takeprofit',
            'modal', 'saldo', 'bet', 'min', 'max', 'ronde', 'bot', 'grup', 'sumber', 'prefix', 'saldo_cmd',
        }
        idx_t = 0
        while idx_t < len(raw_toks):
            tk = raw_toks[idx_t]
            tl = tk.lower()
            if tl in ('cache', 'list', 'lihat', 'daftar'):
                mode_cache = True
                idx_t += 1
                continue
            if tl in ('fresh', 'cek', 'refresh', 'baru', 'live'):
                mode_fresh = True
                idx_t += 1
                continue
            if tl in kw_butuh_val and idx_t + 1 < len(raw_toks):
                nxt_v = raw_toks[idx_t + 1]
                # Untuk `dm`/`pc`/`pm`, hanya serap token berikutnya jika memang nomor HP/JID (bukan ID bounty 1-5 digit!)
                if tl in ('dm', 'pc', 'pm', 'private', 'japri'):
                    dig_n = re.sub(r'\D', '', nxt_v)
                    if nxt_v.endswith(('@s.whatsapp.net', '@lid')) or len(dig_n) >= 9:
                        toks_opsi.extend([tk, nxt_v])
                        idx_t += 2
                        continue
                    toks_opsi.append(tk)
                    idx_t += 1
                    continue
                toks_opsi.extend([tk, nxt_v])
                idx_t += 2
                continue
            m_id = re.fullmatch(r'#?(\d{1,5})', tk)
            if bid_dipilih is None and m_id:
                bid_dipilih = int(m_id.group(1))
                idx_t += 1
                continue
            toks_opsi.append(tk)
            idx_t += 1

        opsi_b = _parse_opsi_autoplay(' '.join(toks_opsi))
        try:
            pref_glob = db.baca_pref_game(_KUNCI_PREF_DM_GLOBAL) if hasattr(db, 'baca_pref_game') else {}
            if opsi_b['dm'] or opsi_b['dm_target']:
                raw_dm = opsi_b['dm_target'] or str(pref_glob.get('dm_target') or '').strip()
                if not raw_dm:
                    raise ValueError(
                        'Belum ada nomor DM bot game (Sunday) tersimpan.\n'
                        'Simpan sekali via `/gm dm 0812xxxxxxxx` atau langsung tulis `/gm bounty dm 0812xxxxxxxx`.'
                    )
                target_cid = _normalisasi_jid_dm(raw_dm)
                if not target_cid:
                    raise ValueError(
                        f'Nomor/JID DM "{raw_dm}" tidak valid. Gunakan format `0812xxxxxxxx` atau `62812xxxxxxxx@s.whatsapp.net`.'
                    )
                if opsi_b['dm_target']:
                    pref_glob['dm_target'] = target_cid
                    if hasattr(db, 'simpan_pref_game'):
                        db.simpan_pref_game(_KUNCI_PREF_DM_GLOBAL, pref_glob)
                target_name = f'DM {target_cid.split("@")[0]}'
            else:
                q_grup = opsi_b['grup'] or (opsi_b['grup_kandidat'] if not is_group else '')
                try:
                    target_cid, target_name = _pilih_cid(q_grup, wajib_live=True)
                except ValueError:
                    saved_dm = str(pref_glob.get('dm_target') or '').strip()
                    if not is_group and not q_grup and saved_dm and _normalisasi_jid_dm(saved_dm):
                        target_cid = _normalisasi_jid_dm(saved_dm)
                        target_name = f'DM {target_cid.split("@")[0]}'
                    else:
                        raise
            pakai_dm = _is_dm_jid(target_cid)

            def _muat_cache_bounty():
                if hasattr(db, 'baca_pref_game'):
                    c_obj = db.baca_pref_game(_KUNCI_PREF_BOUNTY_CACHE) or {}
                    c_items = c_obj.get('items')
                    if isinstance(c_items, list) and c_items:
                        return c_items, str(c_obj.get('chat_name') or c_obj.get('chat_id') or '')
                if hasattr(db, 'ambil_pesan_arsip'):
                    cids_cek = [target_cid]
                    if pakai_dm and hasattr(db, 'daftar_chat_tersimpan'):
                        for c_row in db.daftar_chat_tersimpan(limit=5):
                            if str(c_row.get('chat_id') or '').endswith('@g.us') and c_row['chat_id'] not in cids_cek:
                                cids_cek.append(c_row['chat_id'])
                    for cid_sc in cids_cek:
                        for row_m in db.ambil_pesan_arsip(cid_sc, batas=200, urut='desc'):
                            parsed_c = parse_daftar_bounty(row_m.get('text') or '')
                            if parsed_c:
                                return parsed_c, cid_sc
                return [], ''

            if mode_cache and bid_dipilih is None:
                c_items, c_src = _muat_cache_bounty()
                if not c_items:
                    return {
                        'ok': True,
                        'teks': (
                            'ℹ️ Belum ada cache daftar bounty tersimpan.\n'
                            'Ketik `/gm bounty` (di grup) atau `/gm bounty dm` untuk mengambil daftar bounty terbaru langsung dari Sunday!'
                        ),
                    }
                return {
                    'ok': True,
                    'teks': format_daftar_bounty(c_items, sumber_label=c_src or target_name or target_cid, mode_dm=pakai_dm),
                    'active_groups': manager.grup_aktif(),
                    'game_session_active': manager.ada_sesi_aktif(),
                }

            if bid_dipilih is None:
                return manager.mulai_cek_bounty(
                    target_cid,
                    chat_name=target_name,
                    bot_sender=opsi_b['bot'],
                    prefix_cmd=opsi_b['prefix'] or '/',
                    bot_phone=bot_phone,
                    bot_lid=bot_lid,
                )

            if not mode_fresh:
                c_items, _ = _muat_cache_bounty()
                cocok_b = next((it for it in c_items if int(it.get('id') or -1) == bid_dipilih), None)
                if cocok_b is not None:
                    if not cocok_b.get('supported'):
                        return {
                            'ok': False,
                            'teks': f'ℹ️ *Bounty #{bid_dipilih} ({cocok_b.get("game_raw")})* belum didukung untuk Auto-Hunt otomatis.',
                        }
                    return manager.mulai_bounty(
                        target_cid,
                        cocok_b,
                        chat_name=target_name,
                        opsi=opsi_b,
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                    )

            # ID belum ada di cache (atau user minta fresh) -> kirim `/bounty` dulu lalu otomatis jalankan ID pilihan!
            return manager.mulai_cek_bounty(
                target_cid,
                chat_name=target_name,
                bot_sender=opsi_b['bot'],
                pending_bounty_id=bid_dipilih,
                bounty_opts=opsi_b,
                prefix_cmd=opsi_b['prefix'] or '/',
                bot_phone=bot_phone,
                bot_lid=bot_lid,
            )
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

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

    if sub in ('rekor', 'ath', 'puncak', 'topsaldo', 'rekorsaldo', 'rekor_saldo', 'terkaya', 'rich', 'sultan'):
        kv, pos = _parse_kv_tokens(rest)
        target_g = kv.get('grup') or kv.get('chat') or ''
        limit_n = int(kv.get('n') or kv.get('limit') or 15)
        filter_nm = kv.get('nama') or kv.get('pemain') or ''
        if pos:
            if pos[0].isdigit():
                limit_n = int(pos[0])
                if len(pos) > 1 and not filter_nm:
                    filter_nm = ' '.join(pos[1:]).strip()
            elif not filter_nm:
                filter_nm = ' '.join(pos).strip()
        try:
            cid_t, nm_t = _pilih_cid(target_g)
            intel = ekstrak_intel_grup(
                db,
                cid_t,
                bot_sender=kv.get('bot') or '',
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                batas=50000,
            )
            return {
                'ok': True,
                'teks': format_rekor_saldo_grup(intel, nm_t or cid_t, limit=limit_n, filter_nama=filter_nm),
            }
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    if sub in ('wr', 'winrate', 'topwr', 'top_wr', 'hoki', 'terhoki'):
        kv, pos = _parse_kv_tokens(rest)
        target_g = kv.get('grup') or kv.get('chat') or ''
        limit_n = int(kv.get('n') or kv.get('limit') or 15)
        min_r_raw = kv.get('min') or kv.get('min_ronde') or ''
        min_r_opt = int(min_r_raw) if str(min_r_raw).isdigit() else None
        filter_nm = kv.get('nama') or kv.get('pemain') or ''
        if pos:
            if pos[0].isdigit():
                limit_n = int(pos[0])
                if len(pos) > 1 and not filter_nm:
                    filter_nm = ' '.join(pos[1:]).strip()
            elif not filter_nm:
                filter_nm = ' '.join(pos).strip()
        try:
            cid_t, nm_t = _pilih_cid(target_g)
            intel = ekstrak_intel_grup(
                db,
                cid_t,
                bot_sender=kv.get('bot') or '',
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                batas=50000,
            )
            return {
                'ok': True,
                'teks': format_wr_grup(intel, nm_t or cid_t, limit=limit_n, filter_nama=filter_nm, min_ronde=min_r_opt),
            }
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    if sub in ('streak', 'streaks', 'ws', 'ls', 'winstreak', 'losestreak', 'win_streak', 'lose_streak'):
        kv, pos = _parse_kv_tokens(rest)
        target_g = kv.get('grup') or kv.get('chat') or ''
        limit_n = int(kv.get('n') or kv.get('limit') or 10)
        filter_nm = kv.get('nama') or kv.get('pemain') or ''
        if pos:
            if pos[0].isdigit():
                limit_n = int(pos[0])
                if len(pos) > 1 and not filter_nm:
                    filter_nm = ' '.join(pos[1:]).strip()
            elif not filter_nm:
                filter_nm = ' '.join(pos).strip()
        try:
            cid_t, nm_t = _pilih_cid(target_g)
            intel = ekstrak_intel_grup(
                db,
                cid_t,
                bot_sender=kv.get('bot') or '',
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                batas=50000,
            )
            return {
                'ok': True,
                'teks': format_streak_grup(intel, nm_t or cid_t, limit=limit_n, filter_nama=filter_nm),
            }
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

    # 4. `/gm set` — Lihat / ubah / reset preferensi default grup (atau DM global via `/gm set dm 0812xxx`)
    if sub in ('set', 'cfg', 'config', 'setting'):
        if rest and re.match(r'^dm(?:\s+|$)', rest, re.IGNORECASE):
            sisa_dm = rest.split(None, 1)[1].strip() if len(rest.split(None, 1)) > 1 else ''
            pref_glob = db.baca_pref_game(_KUNCI_PREF_DM_GLOBAL) if hasattr(db, 'baca_pref_game') else {}
            if not sisa_dm:
                cur_dm = str(pref_glob.get('dm_target') or '').strip()
                return {
                    'ok': True,
                    'teks': (
                        f'📩 *Target DM Bot Game:* `{cur_dm}`' if cur_dm
                        else 'ℹ️ Belum ada target DM. Contoh: `/gm set dm 0812xxxxxxxx`.'
                    ),
                }
            if sisa_dm.lower() in ('reset', 'hapus', 'clear', 'off'):
                pref_glob.pop('dm_target', None)
                if hasattr(db, 'simpan_pref_game'):
                    db.simpan_pref_game(_KUNCI_PREF_DM_GLOBAL, pref_glob)
                return {'ok': True, 'teks': '✅ Target DM bot game dihapus.'}
            jid_dm = _normalisasi_jid_dm(sisa_dm.split()[0])
            if not jid_dm:
                return {'ok': False, 'teks': '⚠️ Nomor/JID DM tidak valid. Contoh: `/gm set dm 081234567890`.'}
            pref_glob['dm_target'] = jid_dm
            if hasattr(db, 'simpan_pref_game'):
                db.simpan_pref_game(_KUNCI_PREF_DM_GLOBAL, pref_glob)
            return {'ok': True, 'teks': f'✅ Target DM bot game disimpan ke `{jid_dm}`! Pakai `/gm bj dm` atau `/gm mines dm`.'}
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
                            '• Jalankan `/gm scan` untuk kalibrasi otomatis, atau `/gm set bot NamaBot frenzy spin spin bet 100 ronde 20`'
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
            if opsi['cmd_spin']:
                pref['cmd_spin'] = opsi['cmd_spin']
            if opsi['cmd_togel']:
                pref['cmd_togel'] = opsi['cmd_togel']
            if opsi['cmd_undi']:
                pref['cmd_undi'] = opsi['cmd_undi']
            if opsi['cmd_saldo']:
                pref['cmd_saldo'] = opsi['cmd_saldo']
            if opsi['togel_mode']:
                pref['togel_mode'] = opsi['togel_mode']
            if opsi['togel_arg_order']:
                pref['togel_arg_order'] = opsi['togel_arg_order']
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
            if opsi['frenzy'] is not None:
                pref['frenzy'] = opsi['frenzy']
            if opsi['bet_mode']:
                pref['bet_mode'] = _normalisasi_mode_bet(opsi['bet_mode'])
            if opsi['bet_pct'] is not None:
                pref['bet_pct'] = float(opsi['bet_pct'])
            if opsi['kunci_untung'] is not None:
                pref['kunci_untung'] = opsi['kunci_untung']
            if opsi['mines_bom'] is not None:
                pref['mines_bom'] = opsi['mines_bom']
            if opsi['mines_target_buka'] is not None:
                pref['mines_target_buka'] = opsi['mines_target_buka']
            if opsi['cmd_mines']:
                pref['cmd_mines'] = opsi['cmd_mines']
            if opsi['cmd_buka']:
                pref['cmd_buka'] = opsi['cmd_buka']
            if opsi['cmd_cashout']:
                pref['cmd_cashout'] = opsi['cmd_cashout']
            if opsi['tower_level']:
                pref['tower_level'] = opsi['tower_level']
            if opsi['tower_target_naik'] is not None:
                pref['tower_target_naik'] = opsi['tower_target_naik']
            if opsi['cmd_tower']:
                pref['cmd_tower'] = opsi['cmd_tower']
            if opsi['cmd_naik']:
                pref['cmd_naik'] = opsi['cmd_naik']
            if opsi['cmd_split']:
                pref['cmd_split'] = opsi['cmd_split']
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
        if jenis not in ('roulette', 'rolet', 'rl', 'bj', 'blackjack', 'togel', 'tebak', 'tebakangka', 'tg', 'angka', 'umum', 'chat', 'aktivitas'):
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
                if jenis in ('bj', 'blackjack'):
                    g_norm = 'blackjack'
                    cre_kal = pref.get('regex_bj', '')
                elif jenis in ('togel', 'tebak', 'tebakangka', 'tg', 'angka'):
                    g_norm = 'togel'
                    cre_kal = pref.get('regex_togel', '')
                elif jenis == 'umum':
                    g_norm = 'umum'
                    cre_kal = ''
                else:
                    g_norm = 'roulette'
                    cre_kal = pref.get('regex_roulette', '')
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
        lihat_semua = (not is_group) or rest.strip().lower() in ('dm', 'all', 'semua')
        return {
            'ok': True,
            'teks': manager.status_ringkas(chat_id='' if lihat_semua else chat_id),
            'active_groups': manager.grup_aktif(),
            'game_session_active': manager.ada_sesi_aktif(),
        }

    if sub in ('stop', 'berhenti', 'off'):
        r_low = rest.strip().lower()
        if r_low in ('all', 'semua'):
            return manager.hentikan_sesi(chat_id='')
        if r_low in ('dm', 'pc', 'pm', 'private'):
            dm_cids = [c for c in manager.grup_aktif() if _is_dm_jid(c)]
            if not dm_cids:
                return {
                    'ok': True,
                    'stopped': 0,
                    'teks': 'ℹ️ Tidak ada sesi Auto-Play DM aktif untuk dihentikan.',
                    'active_groups': manager.grup_aktif(),
                    'game_session_active': manager.ada_sesi_aktif(),
                }
            hasil_stop = [manager.hentikan_sesi(chat_id=c) for c in dm_cids]
            return {
                'ok': True,
                'stopped': sum(int(h.get('stopped') or 0) for h in hasil_stop),
                'teks': '\n\n'.join(h['teks'] for h in hasil_stop if h.get('teks')),
                'active_groups': manager.grup_aktif(),
                'game_session_active': manager.ada_sesi_aktif(),
            }
        return manager.hentikan_sesi(chat_id=chat_id if is_group else '')

    # Helper menjalankan saran Blackjack manual
    def _jalankan_saran_bj(arg_kartu):
        kv, _ = _parse_kv_tokens(arg_kartu)
        teks_kartu = re.sub(r'\b(?:grup|chat|bot|double|split)\s*=\s*(?:"[^"]*"|\'[^\']*\'|\S+)', '', arg_kartu, flags=re.IGNORECASE).strip()
        p_tot, is_soft, num_c, d_up, p_cards = parse_input_manual_bj_detail(teks_kartu)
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
        can_spl = kv.get('split', 'true').lower() not in ('0', 'false', 'no', 'off')
        dec = keputusan_blackjack(
            p_tot,
            d_up,
            is_soft=is_soft,
            num_cards=num_c,
            can_double=can_dbl,
            can_split=can_spl,
            can_das=True,
            hit_soft_17=False,
            player_cards=p_cards or None,
            dealer_peek=True,
            db=db,
            chat_id=cid_t,
            pengirim=kv.get('bot') or str(pref.get('bot_sender') or ''),
        )
        return {'ok': True, 'teks': dec['ringkasan'], 'decision': dec}

    # 7. `/gm saran` (Roulette, Blackjack, atau Togel/Tebak Angka)
    if sub in ('saran', 'advise', 'cek'):
        if not rest:
            sp = ['roulette']
        else:
            sp = rest.split(None, 1)
        jenis = sp[0].lower()
        arg_j = sp[1].strip() if len(sp) > 1 else ''
        if jenis not in ('roulette', 'rolet', 'rl', 'bj', 'blackjack', 'togel', 'tebak', 'tebakangka', 'tg', 'angka'):
            if re.search(r'\bvs\b', rest, re.IGNORECASE):
                jenis = 'bj'
                arg_j = rest
            else:
                jenis = 'roulette'
                arg_j = rest
        try:
            if jenis in ('bj', 'blackjack'):
                return _jalankan_saran_bj(arg_j)
            is_tg = jenis in ('togel', 'tebak', 'tebakangka', 'tg', 'angka')
            opsi = _parse_opsi_autoplay(arg_j, game_hint='togel' if is_tg else 'roulette')
            target_g = opsi['grup'] or opsi['grup_kandidat']
            cid_t, _ = _pilih_cid(target_g)
            pref = db.baca_pref_game(cid_t) if hasattr(db, 'baca_pref_game') else {}
            intel = ekstrak_intel_grup(db, cid_t, bot_sender=opsi['bot'], bot_phone=bot_phone, bot_lid=bot_lid, batas=3000, izinkan_ai_fallback=False)
            saldo_ref = opsi['modal'] or (intel['saldo_bot_kita']['saldo'] if intel.get('saldo_bot_kita') else 10000)
            mn_b = opsi['min_bet'] or _hitung_bet_otomatis(saldo_ref)
            mx_b = opsi['max_bet'] or max(500, mn_b * 5)
            bot_eff = opsi['bot'] or str(pref.get('bot_sender') or '') or intel.get('bot_terdeteksi') or ''

            if is_tg:
                dec_t = keputusan_togel(
                    db,
                    cid_t,
                    saldo=saldo_ref,
                    min_bet=mn_b,
                    max_bet=mx_b,
                    pengirim=bot_eff,
                    hanya_saat_bias=bool(opsi['bias']),
                    mode_override=opsi['togel_mode'] or str(pref.get('togel_mode') or ''),
                    prefix_cmd=opsi['prefix'] or str(pref.get('prefix') or ''),
                    cmd_togel=opsi['cmd_togel'] or str(pref.get('cmd_togel') or ''),
                    arg_order=opsi['togel_arg_order'] or str(pref.get('togel_arg_order') or ''),
                    custom_re=_kompilasi_regex_opsional(pref.get('regex_togel')),
                )
                return {'ok': True, 'teks': dec_t['ringkasan'], 'decision': dec_t}

            dec = keputusan_roulette(
                db,
                cid_t,
                saldo=saldo_ref,
                min_bet=mn_b,
                max_bet=mx_b,
                pengirim=bot_eff,
                hanya_saat_bias=bool(opsi['bias']),
                prefix_cmd=opsi['prefix'] or str(pref.get('prefix') or '') or '/',
                cmd_roulette=str(pref.get('cmd_roulette') or '') or 'roulette',
            )
            return {'ok': True, 'teks': dec['ringkasan'], 'decision': dec}
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    # 8. Mulai Auto-Play langsung via `/gm rl`, `/gm frenzy`, `/gm bj`, `/gm mines`, `/gm dt` (`tower`), `/gm togel`, atau `/gm start ...`
    if sub in ('rl', 'roulette', 'rolet', 'frenzy', 'rlfrenzy', 'bj', 'blackjack', 'mines', 'mine', 'ranjau', 'dt', 'tower', 'dragontower', 'dragon_tower', 'menara', 'togel', 'tebak', 'tebakangka', 'tg', 'angka', 'start', 'mulai', 'auto'):
        if sub in ('start', 'mulai', 'auto'):
            if not rest:
                return {'ok': False, 'teks': '⚠️ Cukup ketik `/gm rl` (Roulette), `/gm frenzy`, `/gm bj` (Blackjack), `/gm mines` (Mines 5×5), `/gm dt` (Dragon Tower), atau `/gm togel`!'}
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

        if jenis in ('togel', 'tebak', 'tebakangka', 'tg', 'angka'):
            g_hint = 'togel'
        elif jenis in ('mines', 'mine', 'ranjau', 'bom'):
            g_hint = 'mines'
        elif jenis in ('dt', 'tower', 'dragontower', 'dragon_tower', 'menara'):
            g_hint = 'tower'
        else:
            g_hint = 'roulette'
        opsi = _parse_opsi_autoplay(arg_play, game_hint=g_hint)
        frenzy_flag = True if jenis in ('frenzy', 'rlfrenzy') else opsi['frenzy']
        try:
            if opsi['dm'] or opsi['dm_target']:
                pref_glob = db.baca_pref_game(_KUNCI_PREF_DM_GLOBAL) if hasattr(db, 'baca_pref_game') else {}
                raw_dm = opsi['dm_target'] or str(pref_glob.get('dm_target') or '').strip()
                if not raw_dm:
                    raise ValueError(
                        'Belum ada nomor DM bot game (Sunday) tersimpan.\n'
                        'Simpan sekali via `/gm dm 0812xxxxxxxx` atau langsung tulis `/gm bj dm 0812xxxxxxxx +10rb -4rb bold`.'
                    )
                target_cid = _normalisasi_jid_dm(raw_dm)
                if not target_cid:
                    raise ValueError(
                        f'Nomor/JID DM "{raw_dm}" tidak valid. Gunakan format `0812xxxxxxxx`, `62812xxxxxxxx`, atau `xxx@lid`.'
                    )
                if opsi['dm_target']:
                    pref_glob['dm_target'] = target_cid
                    if hasattr(db, 'simpan_pref_game'):
                        db.simpan_pref_game(_KUNCI_PREF_DM_GLOBAL, pref_glob)
                target_name = f'DM {target_cid.split("@")[0]}'
            else:
                q_grup = opsi['grup'] or (opsi['grup_kandidat'] if not is_group else '')
                target_cid, target_name = _pilih_cid(q_grup, wajib_live=True)
            sumber_cid = ''
            if opsi['sumber']:
                s_cid, _ = db.resolusi_chat_id(opsi['sumber'])
                if s_cid:
                    sumber_cid = s_cid

            hasil_mulai = manager.mulai_sesi(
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
                frenzy=frenzy_flag,
                auto_spin_delay=opsi['auto_spin_delay'],
                bet_mode=opsi['bet_mode'],
                bet_pct=opsi['bet_pct'],
                kunci_untung=opsi['kunci_untung'],
                mines_bom=opsi['mines_bom'],
                mines_target_buka=opsi['mines_target_buka'],
                tower_level=opsi['tower_level'],
                tower_target_naik=opsi['tower_target_naik'],
                bot_sender=opsi['bot'],
                reply_to_bot=opsi['reply'],
                delay_min=opsi['delay_min'],
                delay_max=opsi['delay_max'],
                timeout_balasan=opsi['timeout'] if opsi['timeout'] is not None else 150.0,
                resend_interval=opsi['resend'] if opsi['resend'] is not None else 30.0,
                mode='dry_run' if opsi['dry'] else 'auto',
                prefix_cmd=opsi['prefix'],
                cmd_spin=opsi['cmd_spin'],
                cmd_split=opsi['cmd_split'],
                cmd_togel=opsi['cmd_togel'],
                cmd_undi=opsi['cmd_undi'],
                cmd_mines=opsi['cmd_mines'],
                cmd_buka=opsi['cmd_buka'],
                cmd_tower=opsi['cmd_tower'],
                cmd_naik=opsi['cmd_naik'],
                cmd_cashout=opsi['cmd_cashout'],
                cmd_saldo=opsi['cmd_saldo'],
                togel_mode=opsi['togel_mode'],
                togel_arg_order=opsi['togel_arg_order'],
                bot_phone=bot_phone,
                bot_lid=bot_lid,
            )
            if _is_dm_jid(target_cid) and jenis in ('rl', 'roulette', 'rolet', 'frenzy', 'rlfrenzy', 'togel', 'tebak', 'tebakangka', 'tg', 'angka'):
                hasil_mulai['teks'] += (
                    '\n\n_⚠️ Catatan DM: di Sunday, `/spin` roulette & `/undi` togel biasanya khusus grup — '
                    'yang paling lancar di DM adalah `/gm bj dm` dan `/gm mines dm`._'
                )
            return hasil_mulai
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}

    return {'ok': False, 'teks': f'⚠️ Perintah `/gm {sub}` tidak dikenal. Ketik `/gm` untuk melihat daftar perintah singkat.'}

