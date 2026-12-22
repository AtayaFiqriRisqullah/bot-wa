"""Mesin analisis statistik & arsip chat deterministik (100% Pure Python + SQLite, ramah Termux).

Dirancang untuk memproses puluhan ribu pesan WhatsApp tanpa membebani token LLM dan tanpa
library berat (tanpa NumPy/SciPy/Pandas/PyTorch):
- Statistik aktivitas arsip, pencarian sampel format mentah, dan penghitungan pola regex + transisi Markov.
- Parser & uji statistik akurat (Chi-Square, Binomial Z-test, streak, hot/cold, transisi) untuk
  permainan peluang bot WhatsApp seperti Roulette, Blackjack, Dadu, Coinflip, Slot, dan Gacha.
"""
from collections import Counter, defaultdict
import math
import re

# ---------------------------------------------------------------------------
# Konstanta Roulette & Baseline Teoretis
# ---------------------------------------------------------------------------
ROULETTE_RED = frozenset({
    1, 3, 5, 7, 9, 12, 14, 16, 18,
    19, 21, 23, 25, 27, 30, 32, 34, 36,
})
ROULETTE_BLACK = frozenset({
    2, 4, 6, 8, 10, 11, 13, 15, 17,
    20, 22, 24, 26, 28, 29, 31, 33, 35,
})

# Regex anti-ReDoS dasar (tolak quantifier bersarang / backreference berbahaya)
_POLA_REDOS_BERBAHAYA = re.compile(r'(\([^)]*[+*][^)]*\)[+*?]|\(\?<=|\(\?<!|\\[1-9])')

# Deteksi baris command user (bukan output hasil bot)
_POLA_COMMAND_USER = re.compile(r'^[/.!#][a-zA-Z0-9_]+(?:\s|$)')

# --- Pola Pesan Non-Hasil (Leaderboard / Menu / Bantuan) & Lobby Roulette / Togel ---
_POLA_PESAN_NON_HASIL = re.compile(
    r'\b(?:leaderboard|paling\s+tajir|top\s+(?:saldo|koin|pemain|player|kaya|rich|win|menang)|'
    r'peringkat|ranking|daftar\s+perintah|cara\s+(?:main|bermain)|aturan\s+main|'
    r'command\s+list|help\s+menu|panduan\s+game)\b',
    re.IGNORECASE,
)
_POLA_ROULETTE_LOBBY = re.compile(
    r'(?:roulette\s+dibuka|rolet\s+dibuka|'
    r'taruhan\s*(?:berhasil|diterima|terpasang|dipasang|dicatat)|'
    r'berhasil\s+(?:memasang|pasang|bet|bertaruh)|'
    r'bet\s*(?:accepted|placed|confirmed|registered)|'
    r'(?:ketik|type|atau)\s*[/.!#]?spin\b|[/.!#]spin\s+buat\s+langsung|'
    r'yang\s+mau\s+ikut\s*:\s*[/.!#]?(?:roulette|rolet|rl)\b|'
    r'menunggu\s*(?:pemain|player|taruhan|bet|\d+\s*detik)|'
    r'waiting\s+for\s+(?:other\s+)?players?|'
    r'sesi\s+(?:roulette|rolet|taruhan)\s+(?:dibuka|dimulai)|'
    r'(?:akan\s+)?diputar\s+(?:dalam|otomatis)|'
    r'putar(?:an)?\s+dimulai\s+dalam)',
    re.IGNORECASE,
)
_POLA_TOGEL_LOBBY = re.compile(
    r'(?:togel\s+dibuka|undian\s+dibuka|'
    r'yang\s+mau\s+ikut\s*:\s*[/.!#]?(?:togel|tg|tebak)\b|'
    r'diundi\s+dalam\s+\d+\s*(?:detik|dtk|menit|mnt)|'
    r'(?:ketik|type|atau)\s*[/.!#]?undi\b|[/.!#]undi\s+buat\s+langsung)',
    re.IGNORECASE,
)
_POLA_HASIL_ROULETTE_TEGAS = re.compile(
    r'(?:hasil\s*(?:roulette|rolet|spin|putaran)?\s*[:=\-]|'
    r'bola\s*(?:berhenti|jatuh|mendarat)|roda\s+berhenti|'
    r'landed\s+on|winning\s*num(?:ber)?|angka\s*keluar|spin\s*result)',
    re.IGNORECASE,
)

# Unit bukan angka roulette (detik, koin, orang, kali, persen)
_BUKAN_UNIT_ROULETTE = r'(?!\s*(?:detik|dtk|menit|mnt|jam|hari|s\b|sec|orang|pemain|player|koin|coin|kredit|chips?|rb|ribu|k\b|jt|juta|%|x\b|kali))'

# --- Pola Roulette ---
_POLA_KONTEKS_ROULETTE = re.compile(
    r'(?:\b(?:roulette|rolet|roul|spin|putaran|wheel|roda|bola|ball|landed|merah|hitam|hijau|red|black|green)\b'
    r'|🔴|⚫|🟢|🟥|⬛|🟩|🎡|🎰)',
    re.IGNORECASE,
)
_POLA_NON_ROULETTE = re.compile(
    r'(?:\b(?:blackjack|dealer|bandar|kartu|hit\s*/\s*stand|togel|tebak\s*angka|mines|plinko|slot|slots)\b|'
    r'keluar\s*:\s*\d(?:\s+\d){2,3}\b|♠|♥|♦|♣|💣|🍒|🍋|🍇)',
    re.IGNORECASE,
)
_POLA_HASIL_ROULETTE_ANGKA = re.compile(
    r'(?:hasil(?:\s+(?:roulette|rolet|spin|putaran))?|result|landed(?:\s+on)?|jatuh(?:\s+di|\s+pada)?|keluar|'
    r'bola(?:\s+berhenti)?(?:\s+di)?|angka(?:\s+keluar)?|number|winning\s*num(?:ber)?|spin\s*(?:result|hasil)|rolled)\s*'
    r'[:=\-#>]?\s*(?:[🔴⚫🟢🟥⬛🟩⚪*_\s]{0,6})\b(00|[1-2]?\d|3[0-6])\b'
    + _BUKAN_UNIT_ROULETTE,
    re.IGNORECASE,
)
_POLA_EMOJI_ANGKA_ROULETTE = re.compile(
    r'(🔴|⚫|🟢|🟥|⬛|🟩)\s*[*_\[(]{0,3}\b(00|[1-2]?\d|3[0-6])\b' + _BUKAN_UNIT_ROULETTE
    + r'|\b(00|[1-2]?\d|3[0-6])\b' + _BUKAN_UNIT_ROULETTE + r'[*_\])]{0,3}\s*(🔴|⚫|🟢|🟥|⬛|🟩)'
)
_POLA_WARNA_ANGKA_ROULETTE = re.compile(
    r'\b(merah|hitam|hijau|red|black|green)\b\s*[*_\(\[:\-]{0,3}\s*\b(00|[1-2]?\d|3[0-6])\b' + _BUKAN_UNIT_ROULETTE
    + r'|\b(00|[1-2]?\d|3[0-6])\b' + _BUKAN_UNIT_ROULETTE + r'\s*[*_\(\[:\-]{0,3}\s*\b(merah|hitam|hijau|red|black|green)\b',
    re.IGNORECASE,
)
_POLA_HASIL_ROULETTE_WARNA = re.compile(
    r'(?:hasil|result|warna|color|landed(?:\s+on)?|jatuh(?:\s+di|\s+pada)?|keluar|bola(?:\s+berhenti)?)'
    r'[^\n]{0,40}(🔴|🟥|\bmerah\b|\bred\b|⚫|⬛|\bhitam\b|\bblack\b|🟢|🟩|\bhijau\b|\bgreen\b)',
    re.IGNORECASE,
)
_POLA_PREFIX_TARUHAN = re.compile(
    r'(?:bet|taruhan|pasang|saldo|balance|koin|coin|kredit|uang|money|hadiah|reward|rp|\$|putaran\s*ke|ronde\s*ke|#)\s*[:=\-]?\s*$',
    re.IGNORECASE,
)

# --- Pola Blackjack (TIDAK boleh hanya dari emoji 🃏 karena header MYSTERIES memakai 🃏 di semua game!) ---
_POLA_KONTEKS_BJ = re.compile(
    r'(?:\b(?:blackjack|bj|dealer|bandar|kartu|cards|bust(?:ed)?|push|lewat\s+dari\s+21)\b|♠|♥|♦|♣)',
    re.IGNORECASE,
)
_POLA_BJ_TENGAH_RONDE = re.compile(
    r'(?:\+\s*1\s*tertutup|\btertutup\b|[/.!#]hit\s*[•·/|]\s*[/.!#]stand\b|ketik\s+hit\s+atau\s+stand'
    r'|\bgiliran\s+tangan\s*[12]\b|👉\s*tangan\s*[12]\s*:)',
    re.IGNORECASE,
)
_POLA_BJ_DEALER_BJ = re.compile(r'\b(?:dealer|bandar|bot)\b[^\n]{0,25}\bblackjack\b', re.IGNORECASE)
_POLA_BJ_NATURAL = re.compile(
    r'(?:\b(?:natural\s+)?blackjack\b[^\n]{0,30}\b(?:menang|win|won|21|instant|🎉|🏆)\b'
    r'|\b(?:kamu|anda|player|you)\b[^\n]{0,25}\bblackjack\b'
    r'|(?:🎉|🏆|✨|⚡|🔥)\s*[*_]{0,2}(?:natural\s+)?blackjack\b'
    r'|\b(?:natural\s+)?blackjack!'
    r'|(?:hasil|result|status)\s*[:=\-]?\s*[*_]{0,2}blackjack\b)',
    re.IGNORECASE,
)
_POLA_BJ_SERI = re.compile(
    r'(?:(?:hasil|result|status)\s*[:=\-]?\s*[*_]{0,2}(?:seri|imbang|impas|draw|push|tie)\b'
    r'|\b(?:seri|imbang|impas|push|draw|tie)\b\s*[.!🤝⚖️]'
    r'|(?:🤝|⚖️)\s*[*_]{0,2}(?:seri|imbang|impas|draw|push|tie)\b'
    r'|\b(?:kamu|anda|you|permainan|game|ronde|round)\s+(?:seri|imbang|impas|draw|push|tie)\b'
    r'|\bit\'?s\s+a\s+(?:tie|draw|push)\b)',
    re.IGNORECASE,
)
_POLA_BJ_MENANG = re.compile(
    r'(?:(?:hasil|result|status)\s*[:=\-]?\s*[*_]{0,2}(?:menang|win|won|victory)\b'
    r'|\b(?:kamu|anda|player|you)\s+(?:menang|win|won)\b'
    r'|\b(?:dealer|bandar|bot)\s+(?:bust(?:ed)?|kalah|lose|lost|melebihi\s+21|lewat\s+dari\s+21)\b'
    r'|(?:🎉|🏆|✅)\s*[*_]{0,2}(?:kamu\s+|anda\s+|you\s+)?(?:menang|win|won)\b)',
    re.IGNORECASE,
)
_POLA_BJ_KALAH = re.compile(
    r'(?:(?:hasil|result|status)\s*[:=\-]?\s*[*_]{0,2}(?:kalah|lose|lost|bust(?:ed)?|rungkad)\b'
    r'|\b(?:kamu|anda|player|you)\s+(?:kalah|lose|lost|bust(?:ed)?|hangus|melebihi\s+21|lewat\s+dari\s+21)\b'
    r'|\b(?:dealer|bandar|bot)\s+(?:menang|win|won)\b'
    r'|(?:💀|❌|💥|💸|😢|😭)\s*[*_]{0,2}(?:kamu\s+|anda\s+|you\s+)?(?:kalah|lose|lost|bust(?:ed)?)\b'
    r'|\bbust!\s*(?:lewat\s+dari\s+21|melebihi\s+21))',
    re.IGNORECASE,
)
_POLA_BJ_PLAYER_BUST = re.compile(
    r'(?:\b(?:kamu|anda|player|you)\b[^\n]{0,16}\b(?:bust(?:ed)?|melebihi\s+21|lewat\s+dari\s+21|hangus)\b'
    r'|\bbust(?:ed)?\b[^\n]{0,20}\b(?:kalah|lose|lost|lewat\s+dari\s+21|melebihi\s+21)\b)',
    re.IGNORECASE,
)
_POLA_BJ_DEALER_BUST = re.compile(
    r'\b(?:dealer|bandar|bot)\b[^\n]{0,25}\b(?:bust(?:ed)?|melebihi\s+21|lewat\s+dari\s+21)\b',
    re.IGNORECASE,
)
_POLA_BJ_BARIS_PLAYER = re.compile(
    r'\b(?:player|pemain|kamu|anda|you|hand\s*(?:kamu|anda|player)|kartu\s*(?:kamu|anda|player))\b',
    re.IGNORECASE,
)
_POLA_BJ_BARIS_MENTION_KARTU = re.compile(
    r'^\s*@([^\n:]{1,40}?)\s*:\s*.*?(?:[♠♥♦♣♤♡♢♧]|\(\s*[1-2]?\d\s*\))',
)
_POLA_BJ_BARIS_DEALER = re.compile(
    r'\b(?:dealer|bandar|bot|hand\s*(?:dealer|bandar)|kartu\s*(?:dealer|bandar))\b',
    re.IGNORECASE,
)
_POLA_BJ_TOTAL_EKSPLISIT = re.compile(
    r'(?:\(\s*([1-2]?\d|30)\s*\)|(?:total|skor|score|poin|points?|nilai)\s*[:=]?\s*([1-2]?\d|30)\b|=\s*([1-2]?\d|30)\b)',
    re.IGNORECASE,
)
_POLA_BJ_ANGKA_SETELAH_LABEL = re.compile(r'[:=]\s*([1-2]?\d|30)\b')
_POLA_PEMAIN_DALAM_PESAN = re.compile(
    r'(?:\b(?:player|pemain|user)\s*[:=]\s*(@?[A-Za-z0-9_.-]{1,32})|@([A-Za-z0-9_.-]{1,24})(?=$|[\s,.:;!?)\]*_]))',
    re.IGNORECASE,
)


def _bersihkan_format_wa(teks):
    """Lepas markdown formatting WhatsApp (*bold*, _italic_, ~strike~, `code`) tanpa merusak baris/emoji."""
    return re.sub(r'[*_~`]', '', str(teks or ''))


def _ekstrak_skor_bj(teks_bersih, pola_label):
    """Ekstrak skor total kartu (2-30) dari baris Player/Dealer (mendukung `@Ataya: Q♣ 3♥ J♥ (23)` & `Dealer: 8♦ K♦ (18)`)."""
    for baris in teks_bersih.splitlines():
        m_lbl = pola_label.search(baris)
        if not m_lbl and pola_label is _POLA_BJ_BARIS_PLAYER:
            # Format Sunday MYSTERIES: `@Ataya: Q♣ 3♥ J♥ (23)` (bukan baris Dealer)
            if not _POLA_BJ_BARIS_DEALER.search(baris):
                m_lbl = _POLA_BJ_BARIS_MENTION_KARTU.search(baris)
        if not m_lbl:
            continue
        seg = baris[m_lbl.start():]
        # Jika kedua label (Player & Dealer) ada di satu baris, potong sebelum label lawan
        if pola_label is _POLA_BJ_BARIS_PLAYER:
            m_lawan = _POLA_BJ_BARIS_DEALER.search(seg, pos=max(1, m_lbl.end() - m_lbl.start()))
            if m_lawan:
                seg = seg[:m_lawan.start()]
        else:
            m_lawan = _POLA_BJ_BARIS_PLAYER.search(seg, pos=max(1, m_lbl.end() - m_lbl.start()))
            if m_lawan:
                seg = seg[:m_lawan.start()]

        m_tot = _POLA_BJ_TOTAL_EKSPLISIT.search(seg)
        if m_tot:
            val = int(m_tot.group(1) or m_tot.group(2) or m_tot.group(3))
            if 2 <= val <= 30:
                return val
        if not any(sym in seg for sym in ('♠', '♥', '♦', '♣')):
            m_plain = _POLA_BJ_ANGKA_SETELAH_LABEL.search(seg)
            if m_plain:
                val = int(m_plain.group(1))
                if 2 <= val <= 30:
                    return val
    return None

# --- Pola Menang / Kalah Umum ---
_POLA_MENANG_UMUM = re.compile(
    r'(?:\b(?:kamu|anda|player|you)\s+(?:menang|win|won)\b'
    r'|(?:hasil|result|status)\s*[:=\-]?\s*(?:menang|win|won|jackpot)\b'
    r'|(?:🎉|🏆|✅)\s*(?:kamu\s+|anda\s+|you\s+)?(?:menang|win|won|jackpot)\b'
    r'|(?<![0-9A-Za-z:@])\+(?:rp\.?[ \t]*|🪙[ \t]*|💰[ \t]*|\$[ \t]*)?(?!62\d{7,}\b)[1-9][0-9.,]{0,11}\b(?!\s*(?:xp|exp|lvl|level|hp|mp|atk|def|detik|dtk|menit|mnt|jam|hari|s\b|%|x\b|orang|tertutup)))',
    re.IGNORECASE,
)
_POLA_KALAH_UMUM = re.compile(
    r'(?:\b(?:kamu|anda|player|you)\s+(?:kalah|lose|lost|rungkad|zonk|bust(?:ed)?)\b'
    r'|(?:hasil|result|status)\s*[:=\-]?\s*(?:kalah|lose|lost|zonk|rungkad)\b'
    r'|(?:💀|❌|💥)\s*(?:kamu\s+|anda\s+|you\s+)?(?:kalah|lose|lost|zonk|rungkad|bust(?:ed)?)\b'
    r'|\b(?:tidak\s+ada\s+(?:yang\s+)?menang|semua\s+(?:pemain\s+)?kalah|no\s+winners?)\b'
    r'|(?:^|\n)[ \t]*-(?:rp\.?[ \t]*|\$[ \t]*)?[1-9][0-9.,]{0,11}\b(?=[ \t]*(?:kredit|koin|coin|chips?|•|\||$|\n)))',
    re.IGNORECASE,
)

# --- Pola Game Umum (Dadu / Coinflip / Gacha) ---
_POLA_DADU = re.compile(
    r'(?:(?:dadu|dice|🎲)[^\n]{0,30}\b([1-6])\b|\b([1-6])\b[^\n]{0,15}(?:dadu|dice|🎲))',
    re.IGNORECASE,
)
_POLA_COINFLIP = re.compile(
    r'(?:coin|koin|flip|lempar)[^\n]{0,40}\b(heads?|tails?|angka|gambar|depan|belakang)\b',
    re.IGNORECASE,
)
_POLA_GACHA_RARITY = re.compile(
    r'\b(UR|SSR|SR|LR|MYTHIC|LEGENDARY|EPIC|RARE|UNCOMMON|COMMON)\b',
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Primitif Matematika & Statistik (Pure Python stdlib)
# ---------------------------------------------------------------------------
def _gamma_p_series(a, x):
    """Regularized lower incomplete gamma P(a, x) via deret pangkat (akurat untuk x < a + 1)."""
    if x <= 0.0:
        return 0.0
    gln = math.lgamma(a)
    ap = a
    term = 1.0 / a
    total = term
    for _ in range(300):
        ap += 1.0
        term *= x / ap
        total += term
        if abs(term) < abs(total) * 1e-12:
            break
    val = total * math.exp(-x + a * math.log(x) - gln)
    return max(0.0, min(1.0, val))


def _gamma_q_cf(a, x):
    """Regularized upper incomplete gamma Q(a, x) via continued fraction Lentz (akurat untuk x >= a + 1)."""
    gln = math.lgamma(a)
    fpmin = 1e-30
    b = x + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / b if abs(b) >= fpmin else 1.0 / fpmin
    h = d
    for i in range(1, 300):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < fpmin:
            d = fpmin
        c = b + an / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-12:
            break
    val = math.exp(-x + a * math.log(x) - gln) * h
    return max(0.0, min(1.0, val))


def chi2_p_value(stat, df):
    """Hitung p-value uji Chi-Square (upper tail) murni dengan stdlib Python."""
    try:
        chi2 = float(stat)
        dof = int(df)
    except (TypeError, ValueError):
        return 1.0
    if dof <= 0 or chi2 <= 0.0:
        return 1.0
    a = dof / 2.0
    x = chi2 / 2.0
    if x < a + 1.0:
        return max(0.0, min(1.0, 1.0 - _gamma_p_series(a, x)))
    return _gamma_q_cf(a, x)


def binomial_z_p_value(k, n, p0):
    """Uji Z binomial dua arah untuk proporsi k/n terhadap probabilitas teoretis p0."""
    if n <= 0 or p0 <= 0.0 or p0 >= 1.0:
        return 0.0, 1.0
    mean = n * p0
    sd = math.sqrt(n * p0 * (1.0 - p0))
    if sd <= 0.0:
        return 0.0, 1.0
    z = (k - mean) / sd
    p_val = math.erfc(abs(z) / math.sqrt(2.0))
    return z, max(0.0, min(1.0, p_val))


def kompilasi_regex_aman(pola):
    """Kompilasi regex dari pengguna/AI dengan perlindungan anti-ReDoS."""
    s = str(pola or '').strip()
    if not s:
        return None
    if len(s) > 200:
        raise ValueError('Pola regex terlalu panjang (maksimal 200 karakter).')
    if _POLA_REDOS_BERBAHAYA.search(s):
        raise ValueError('Pola regex mengandung konstruksi berisiko (quantifier bersarang / lookbehind / backreference).')
    try:
        return re.compile(s, re.IGNORECASE)
    except re.error as e:
        raise ValueError(f'Pola regex tidak valid: {e}') from e


def hitung_streak(urutan):
    """Hitung streak terpanjang per kategori, streak terbesar keseluruhan, dan streak terakhir."""
    if not urutan:
        return {
            'per_nilai': {},
            'terpanjang': ('', 0),
            'terkini': ('', 0),
        }
    maks_per = {}
    cur_val = urutan[0]
    cur_len = 1
    for val in urutan[1:]:
        if val == cur_val:
            cur_len += 1
        else:
            if cur_len > maks_per.get(cur_val, 0):
                maks_per[cur_val] = cur_len
            cur_val = val
            cur_len = 1
    if cur_len > maks_per.get(cur_val, 0):
        maks_per[cur_val] = cur_len

    terpanjang = max(maks_per.items(), key=lambda kv: kv[1])
    return {
        'per_nilai': maks_per,
        'terpanjang': terpanjang,
        'terkini': (cur_val, cur_len),
    }


def hitung_transisi_markov(urutan, maks_state=6):
    """Hitung matriks transisi orde-1 (setelah X, seberapa sering muncul Y berikutnya)."""
    if len(urutan) < 2:
        return {'transisi': {}, 'ulang': 0, 'ubah': 0}
    hitung_nilai = Counter(urutan)
    state_top = {k for k, _ in hitung_nilai.most_common(maks_state)}
    mat = defaultdict(Counter)
    ulang = 0
    ubah = 0
    for a, b in zip(urutan, urutan[1:]):
        if a == b:
            ulang += 1
        else:
            ubah += 1
        if a in state_top and b in state_top:
            mat[a][b] += 1
    return {
        'transisi': {k: dict(v.most_common(maks_state)) for k, v in mat.items()},
        'ulang': ulang,
        'ubah': ubah,
    }


def _verdict_uji(p_val, n, min_n=30):
    if n < min_n:
        return f'Sampel masih kecil (n={n} < {min_n}), belum cukup kuat untuk kesimpulan statistik.'
    if p_val < 0.01:
        return f'SIGNIFIKAN menyimpang dari teori (p={p_val:.4f} < 0.01) — indikasi kuat bias/aturan khusus bot.'
    if p_val < 0.05:
        return f'Menyimpang ringan (p={p_val:.4f} < 0.05) — pantau dengan sampel lebih banyak.'
    return f'Wajar / konsisten dengan RNG adil (p={p_val:.4f} >= 0.05).'


def _normalisasi_warna_token(tok):
    low = str(tok or '').strip().lower()
    if low in ('🔴', '🟥', 'merah', 'red'):
        return 'Merah'
    if low in ('⚫', '⬛', 'hitam', 'black'):
        return 'Hitam'
    if low in ('🟢', '🟩', 'hijau', 'green'):
        return 'Hijau'
    return ''


def _warna_dari_angka_roulette(num_str):
    if num_str in ('0', '00'):
        return 'Hijau'
    try:
        n = int(num_str)
    except ValueError:
        return ''
    if n == 0:
        return 'Hijau'
    if n in ROULETTE_RED:
        return 'Merah'
    if n in ROULETTE_BLACK:
        return 'Hitam'
    return ''


def _format_baris_markov(markov_res, maks_tampil=4):
    baris = []
    tot_trans = markov_res['ulang'] + markov_res['ubah']
    if tot_trans > 0:
        p_ulang = markov_res['ulang'] / tot_trans * 100.0
        p_ubah = markov_res['ubah'] / tot_trans * 100.0
        baris.append(
            f'- Pola beruntun: mengulang hasil sama {markov_res["ulang"]}x ({p_ulang:.1f}%), '
            f'berubah {markov_res["ubah"]}x ({p_ubah:.1f}%)'
        )
    for state, nxt_map in list(markov_res['transisi'].items())[:maks_tampil]:
        tot_s = sum(nxt_map.values())
        if tot_s <= 0:
            continue
        rincian = ', '.join(
            f'{k} {v}x ({v / tot_s * 100:.1f}%)'
            for k, v in list(nxt_map.items())[:4]
        )
        baris.append(f'- Setelah {state} (n={tot_s}): {rincian}')
    return baris


# ---------------------------------------------------------------------------
# 1. Operasi Arsip Chat Umum (`arsip_chat`)
# ---------------------------------------------------------------------------
def format_daftar_chat(db, limit=30):
    """Format daftar seluruh chat/grup di arsip SQLite."""
    daftar = db.daftar_chat_tersimpan(limit=limit)
    total_all = db.total_pesan_tersimpan()
    batas_per = db.batas_arsip_per_chat()
    label_batas = 'tanpa batas' if batas_per == 0 else f'{batas_per:,} pesan/chat'
    if not daftar:
        return f'Belum ada arsip chat tersimpan di SQLite (kapasitas aktif: {label_batas}).'
    baris = [
        f'Arsip Chat Tersimpan ({len(daftar)} chat, total {total_all:,} pesan | kapasitas: {label_batas}):'
    ]
    for idx, item in enumerate(daftar, start=1):
        nama = (item.get('chat_name') or '').strip()
        label = f'{nama} ({item["chat_id"]})' if nama else item['chat_id']
        jenis = 'Grup' if item.get('is_group') else 'DM'
        t_awal = str(item.get('pertama_ts') or '')[:10]
        t_akhir = str(item.get('terakhir_ts') or '')[:10]
        baris.append(
            f'{idx}. [{jenis}] {label} — {int(item["total_pesan"]):,} pesan ({t_awal} s.d. {t_akhir})'
        )
    return '\n'.join(baris)


def ringkas_statistik_arsip(db, chat_id, chat_name='', pengirim='', dari_ts='', sampai_ts='', batas=50000):
    """Ringkasan aktivitas arsip chat: total pesan, rentang waktu, top pengirim, jam ramai, & prefix command."""
    pesan = db.ambil_pesan_arsip(
        chat_id,
        pengirim=pengirim,
        dari_ts=dari_ts,
        sampai_ts=sampai_ts,
        batas=batas,
        urut='asc',
    )
    label_chat = f'{chat_name} ({chat_id})' if chat_name else chat_id
    if not pesan:
        return f'Tidak ada pesan arsip ditemukan pada {label_chat} dengan filter tersebut.'

    total = len(pesan)
    awal_ts = str(pesan[0].get('ts') or '')[:16]
    akhir_ts = str(pesan[-1].get('ts') or '')[:16]
    hitung_pengirim = Counter()
    hitung_hari = Counter()
    hitung_jam = Counter()
    hitung_cmd = Counter()

    for m in pesan:
        nama = (m.get('sender_name') or 'Anggota').strip()
        hitung_pengirim[nama] += 1
        ts = str(m.get('ts') or '')
        if len(ts) >= 10:
            hitung_hari[ts[:10]] += 1
        if len(ts) >= 13 and ts[11:13].isdigit():
            hitung_jam[ts[11:13]] += 1
        teks = (m.get('text') or '').strip()
        mc = _POLA_COMMAND_USER.match(teks)
        if mc:
            hitung_cmd[mc.group(0).strip().lower()] += 1

    baris = [
        f'Statistik Arsip Chat: {label_chat}',
        f'- Pesan dianalisis: {total:,} (rentang {awal_ts} s.d. {akhir_ts})',
        f'- Jumlah pengirim unik: {len(hitung_pengirim)} | Jumlah hari aktif: {len(hitung_hari)}',
        '',
        'Top Pengirim:',
    ]
    for nama, jml in hitung_pengirim.most_common(12):
        baris.append(f'- {nama}: {jml:,} pesan ({jml / total * 100:.1f}%)')

    if hitung_jam:
        top_jam = ', '.join(f'{j}:00 ({c:,})' for j, c in hitung_jam.most_common(5))
        baris.append(f'\nJam Paling Ramai (WIB): {top_jam}')
    if hitung_hari:
        top_hari = ', '.join(f'{h} ({c:,})' for h, c in hitung_hari.most_common(5))
        baris.append(f'Hari Paling Ramai: {top_hari}')
    if hitung_cmd:
        top_cmd = ', '.join(f'{c} ({n:,})' for c, n in hitung_cmd.most_common(8))
        baris.append(f'Perintah/Prefix Terbanyak: {top_cmd}')

    return '\n'.join(baris)


def cari_sampel_arsip(
    db,
    chat_id,
    chat_name='',
    kata_kunci='',
    regex='',
    pengirim='',
    dari_ts='',
    sampai_ts='',
    batas_sampel=15,
    batas_scan=50000,
):
    """Cari & tampilkan sampel pesan mentah dari arsip (sangat berguna untuk melihat format output bot teman)."""
    pola_re = kompilasi_regex_aman(regex) if regex else None
    maks_sampel = max(1, min(30, int(batas_sampel or 15)))
    pesan = db.ambil_pesan_arsip(
        chat_id,
        pengirim=pengirim,
        kata_kunci=kata_kunci,
        dari_ts=dari_ts,
        sampai_ts=sampai_ts,
        batas=batas_scan,
        urut='asc',
    )
    label_chat = f'{chat_name} ({chat_id})' if chat_name else chat_id
    if not pesan:
        return f'Tidak ada pesan cocok pada {label_chat} (filter kata_kunci="{kata_kunci}", pengirim="{pengirim}").'

    cocok = [m for m in pesan if pola_re.search(m.get('text') or '')] if pola_re else pesan
    if not cocok:
        return f'Dipindai {len(pesan):,} pesan pada {label_chat}, tetapi 0 pesan cocok dengan regex `{regex}`.'

    sampel = cocok[-maks_sampel:]
    baris = [
        f'Hasil Pencarian Arsip: {label_chat}',
        f'- Total cocok: {len(cocok):,} pesan (dipindai {len(pesan):,} pesan). Menampilkan {len(sampel)} pesan terbaru:',
    ]
    for m in sampel:
        ts_ringkas = str(m.get('ts') or '')[:16].replace('T', ' ')
        peng = (m.get('sender_name') or 'Anggota').strip()
        isi = str(m.get('text') or '').strip().replace('\r', '')
        if len(isi) > 360:
            isi = isi[:360] + '...'
        baris.append(f'[{ts_ringkas}] {peng}: {isi}')
    return '\n'.join(baris)


def hitung_pola_arsip(
    db,
    chat_id,
    chat_name='',
    kata_kunci='',
    extract_regex='',
    pengirim='',
    dari_ts='',
    sampai_ts='',
    batas_scan=50000,
):
    """Hitung frekuensi eksak, streak, transisi Markov, & uji Chi-Square dari arsip chat (untuk format bot apa pun)."""
    pola_re = kompilasi_regex_aman(extract_regex) if extract_regex else None
    if not pola_re and not str(kata_kunci or '').strip():
        raise ValueError('Isi minimal `extract_regex` atau `kata_kunci` untuk aksi hitung_pola.')

    pesan = db.ambil_pesan_arsip(
        chat_id,
        pengirim=pengirim,
        kata_kunci=kata_kunci,
        dari_ts=dari_ts,
        sampai_ts=sampai_ts,
        batas=batas_scan,
        urut='asc',
    )
    label_chat = f'{chat_name} ({chat_id})' if chat_name else chat_id
    if not pesan:
        return f'Tidak ada pesan ditemukan pada {label_chat} untuk filter tersebut.'

    if pola_re:
        urutan = []
        per_pengirim = Counter()
        for m in pesan:
            teks = m.get('text') or ''
            match = pola_re.search(teks)
            if not match:
                continue
            nilai = match.group(1) if match.lastindex and match.lastindex >= 1 else match.group(0)
            nilai_bersih = ' '.join(str(nilai or '').strip().split())[:60]
            if not nilai_bersih:
                continue
            urutan.append(nilai_bersih)
            per_pengirim[(m.get('sender_name') or 'Anggota').strip()] += 1

        n = len(urutan)
        if n == 0:
            return f'Dipindai {len(pesan):,} pesan pada {label_chat}, tetapi 0 kecocokan untuk regex `{extract_regex}`.'

        dist = Counter(urutan)
        streak = hitung_streak(urutan)
        markov = hitung_transisi_markov(urutan, maks_state=6)

        baris = [
            f'Analisis Pola Ekstraksi Eksak: {label_chat}',
            f'- Pesan dipindai: {len(pesan):,} | Total kecocokan: {n:,} | Nilai unik: {len(dist)}',
            f'- Regex: `{extract_regex}`',
            '',
            'Distribusi Nilai (Terbanyak):',
        ]
        for k, v in dist.most_common(25):
            baris.append(f'- {k}: {v:,} ({v / n * 100:.2f}%)')

        baris.append('')
        baris.append(
            f'Streak Terpanjang: {streak["terpanjang"][0]} ({streak["terpanjang"][1]}x beruntun) | '
            f'Streak Terkini: {streak["terkini"][0]} ({streak["terkini"][1]}x)'
        )
        baris.extend(_format_baris_markov(markov, maks_tampil=4))

        k_unik = len(dist)
        if 2 <= k_unik <= 40:
            exp = n / k_unik
            chi2 = sum(((v - exp) ** 2) / exp for v in dist.values())
            p_val = chi2_p_value(chi2, k_unik - 1)
            baris.append(
                f'\nUji Keseragaman Chi-Square (df={k_unik - 1}): chi2={chi2:.2f}, p={p_val:.4f} -> '
                f'{_verdict_uji(p_val, n, min_n=max(20, k_unik * 5))}'
            )

        if per_pengirim:
            top_p = ', '.join(f'{k} ({v:,})' for k, v in per_pengirim.most_common(5))
            baris.append(f'Sumber Pengirim Cocok: {top_p}')
        return '\n'.join(baris)

    # Mode kata_kunci saja (tanpa extract_regex)
    n = len(pesan)
    per_pengirim = Counter((m.get('sender_name') or 'Anggota').strip() for m in pesan)
    per_hari = Counter(str(m.get('ts') or '')[:10] for m in pesan if len(str(m.get('ts') or '')) >= 10)
    baris = [
        f'Penghitungan Kata Kunci Eksak: {label_chat}',
        f'- Kata kunci: "{kata_kunci}" | Total pesan cocok: {n:,}',
        f'- Rentang waktu: {str(pesan[0].get("ts") or "")[:16]} s.d. {str(pesan[-1].get("ts") or "")[:16]}',
        '- Top pengirim cocok: ' + ', '.join(f'{k} ({v:,})' for k, v in per_pengirim.most_common(8)),
    ]
    if per_hari:
        baris.append('- Top tanggal ramai: ' + ', '.join(f'{k} ({v:,})' for k, v in per_hari.most_common(5)))
    return '\n'.join(baris)


# ---------------------------------------------------------------------------
# 2. Parser & Analyzer Game Khusus (`analisis_game`: Roulette, Blackjack, Umum)
# ---------------------------------------------------------------------------
def deteksi_lobby_roulette(teks):
    """Deteksi apakah pesan bot teman adalah konfirmasi bet / lobby menunggu /spin (BUKAN hasil akhir spin)."""
    s = _bersihkan_format_wa(teks or '').strip()
    if not s:
        return False
    if _POLA_COMMAND_USER.match(s) and '\n' not in s and len(s) < 90:
        return False
    if _POLA_PESAN_NON_HASIL.search(s):
        return False
    if _POLA_HASIL_ROULETTE_TEGAS.search(s):
        return False
    if _POLA_TOGEL_LOBBY.search(s):
        return False
    return bool(_POLA_ROULETTE_LOBBY.search(s))


def deteksi_lobby_togel(teks):
    """Deteksi apakah pesan bot teman adalah lobby Togel menunggu /undi (mis. 'Togel dibuka! Diundi dalam 60 detik')."""
    s = _bersihkan_format_wa(teks or '').strip()
    if not s:
        return False
    if _POLA_COMMAND_USER.match(s) and '\n' not in s and len(s) < 90:
        return False
    if _POLA_PESAN_NON_HASIL.search(s):
        return False
    if re.search(r'\bkeluar\s*:\s*\d', s, re.IGNORECASE):
        return False
    return bool(_POLA_TOGEL_LOBBY.search(s))


def _ekstrak_ronde_roulette(teks, custom_re=None):
    """Parse satu pesan hasil roulette menjadi dict {'angka': str|None, 'warna': str, 'menang': bool|None}."""
    s_raw = str(teks or '').strip()
    if not s_raw:
        return None
    s = _bersihkan_format_wa(s_raw).strip()

    if custom_re is not None:
        mc = custom_re.search(s_raw) or custom_re.search(s)
        if not mc:
            return None
        val = _bersihkan_format_wa(mc.group(1) if mc.lastindex and mc.lastindex >= 1 else mc.group(0)).strip()
        warna = _normalisasi_warna_token(val)
        angka = None
        if not warna and re.fullmatch(r'(?:00|[1-2]?\d|3[0-6])', val):
            angka = val
            warna = _warna_dari_angka_roulette(val)
        if not warna and angka is None:
            return None
        return {'angka': angka, 'warna': warna, 'menang': _deteksi_menang_kalah_umum(s)}

    # Abaikan pesan perintah singkat dari player seperti "/roulette merah 500"
    if _POLA_COMMAND_USER.match(s) and '\n' not in s and len(s) < 90:
        if not re.search(r'(?:hasil|result|landed|jatuh|keluar|menang|kalah|win|lose|🔴|⚫|🟢)', s, re.IGNORECASE):
            return None

    # Abaikan pesan leaderboard / bantuan / menu serta pesan konfirmasi bet / lobby menunggu /spin atau /undi!
    if _POLA_PESAN_NON_HASIL.search(s):
        return None
    if (_POLA_ROULETTE_LOBBY.search(s) or _POLA_TOGEL_LOBBY.search(s)) and not _POLA_HASIL_ROULETTE_TEGAS.search(s):
        return None

    if not _POLA_KONTEKS_ROULETTE.search(s):
        return None
    if _POLA_NON_ROULETTE.search(s) and not re.search(r'\b(?:roulette|rolet)\b', s, re.IGNORECASE):
        return None

    angka = None
    warna = ''

    # 1. Pola paling tegas: label hasil + angka 0..36 / 00
    m1 = _POLA_HASIL_ROULETTE_ANGKA.search(s)
    if m1:
        angka = m1.group(1)
        warna = _warna_dari_angka_roulette(angka)

    # 2. Pola emoji warna berdampingan langsung dengan angka 0..36 / 00 (termasuk `🔴 *30 MERAH*` Sunday!)
    if angka is None:
        m2 = _POLA_EMOJI_ANGKA_ROULETTE.search(s)
        if m2:
            sebelum_m2 = s[max(0, m2.start() - 24): m2.start()]
            if not _POLA_PREFIX_TARUHAN.search(sebelum_m2):
                if m2.group(2) is not None:
                    angka = m2.group(2)
                    warna = _normalisasi_warna_token(m2.group(1)) or _warna_dari_angka_roulette(angka)
                else:
                    angka = m2.group(3)
                    warna = _normalisasi_warna_token(m2.group(4)) or _warna_dari_angka_roulette(angka)

    # 3. Pola kata warna berdampingan dengan angka (cegah ketukar bet "merah 15" pada chat non-hasil)
    if angka is None and re.search(r'(?:roulette|rolet|hasil|result|spin|putaran|bola|ball|landed|jatuh|keluar|menang|kalah|win|lose)', s, re.IGNORECASE):
        for m3 in _POLA_WARNA_ANGKA_ROULETTE.finditer(s):
            sebelum = s[max(0, m3.start() - 24): m3.start()]
            if _POLA_PREFIX_TARUHAN.search(sebelum):
                continue
            cand_num = m3.group(2) if m3.group(2) is not None else m3.group(3)
            cand_col = m3.group(1) if m3.group(1) is not None else m3.group(4)
            col_norm = _normalisasi_warna_token(cand_col)
            col_num = _warna_dari_angka_roulette(cand_num)
            if col_norm and col_num == col_norm:
                angka = cand_num
                warna = col_norm
                break

    # 4. Bot roulette tanpa angka (hanya mengumumkan warna hasil — wajib ada konteks hasil tegas agar 🟢 status tidak jadi Hijau!)
    if not warna:
        m4 = _POLA_HASIL_ROULETTE_WARNA.search(s)
        if m4:
            warna = _normalisasi_warna_token(m4.group(1))
        elif (
            re.search(r'(?:roulette|rolet|roda|bola)', s, re.IGNORECASE)
            and re.search(r'(?:hasil|result|keluar|berhenti|landed|jatuh|menang|kalah|win|lose)', s, re.IGNORECASE)
        ):
            emojis = set()
            if '🔴' in s or '🟥' in s:
                emojis.add('Merah')
            if '⚫' in s or '⬛' in s:
                emojis.add('Hitam')
            if '🟢' in s or '🟩' in s:
                emojis.add('Hijau')
            if len(emojis) == 1:
                warna = next(iter(emojis))

    if not warna:
        return None

    return {'angka': angka, 'warna': warna, 'menang': _deteksi_menang_kalah_umum(s)}


def _deteksi_menang_kalah_umum(teks):
    ada_m = bool(_POLA_MENANG_UMUM.search(teks))
    ada_k = bool(_POLA_KALAH_UMUM.search(teks))
    if ada_m and not ada_k:
        return True
    if ada_k and not ada_m:
        return False
    return None


def _ekstrak_ronde_blackjack(teks, custom_re=None):
    """Parse satu pesan hasil akhir ronde Blackjack menjadi dict hasil + skor + pemain."""
    s_raw = str(teks or '').strip()
    if not s_raw:
        return None
    s = _bersihkan_format_wa(s_raw).strip()
    if _POLA_COMMAND_USER.match(s) and '\n' not in s and len(s) < 80:
        return None
    if _POLA_PESAN_NON_HASIL.search(s):
        return None
    if _POLA_BJ_TENGAH_RONDE.search(s):
        return None

    skor_p = _ekstrak_skor_bj(s, _POLA_BJ_BARIS_PLAYER)
    skor_d = _ekstrak_skor_bj(s, _POLA_BJ_BARIS_DEALER)

    if custom_re is not None:
        mc = custom_re.search(s_raw) or custom_re.search(s)
        if not mc:
            return None
        tok = _bersihkan_format_wa(mc.group(1) if mc.lastindex and mc.lastindex >= 1 else mc.group(0)).strip().lower()
        if 'blackjack' in tok or tok == 'bj':
            hasil = 'blackjack'
        elif any(k in tok for k in ('menang', 'win', 'won')):
            hasil = 'menang'
        elif any(k in tok for k in ('kalah', 'lose', 'lost', 'bust')):
            hasil = 'kalah'
        elif any(k in tok for k in ('seri', 'draw', 'push', 'tie', 'imbang', 'impas')):
            hasil = 'seri'
        else:
            return None
    else:
        tangan_lines = [b.strip() for b in s.splitlines() if re.match(r'^tangan\s*[12]\s*:', b.strip(), re.IGNORECASE)]
        is_split_result = len(tangan_lines) >= 2 and (
            skor_d is not None
            or bool(re.search(r'(?:dealer|kredit|saldo|bust|menang|kalah|impas|seri)', s, re.IGNORECASE))
        )
        if not _POLA_KONTEKS_BJ.search(s) and not is_split_result:
            return None

        if is_split_result:
            # Hasil akhir ronde /split Sunday (Tangan 1 + Tangan 2 + Dealer):
            # Prioritaskan header sebelum Tangan 1 atau baris net kredit (+0 / +N / -N), fallback hitung jumlah menang vs kalah
            idx_t1 = s.lower().find('tangan 1')
            header_sp = s[:idx_t1] if idx_t1 > 0 else ''
            m_net = re.search(r'(?:^|\n)\s*([+\-])\s*([0-9][0-9.,]*)\s*(?:kredit|koin|coin|chips?)?', s, re.IGNORECASE)
            if _POLA_BJ_SERI.search(header_sp):
                hasil = 'seri'
            elif _POLA_BJ_MENANG.search(header_sp) and not _POLA_BJ_KALAH.search(header_sp):
                hasil = 'menang'
            elif _POLA_BJ_KALAH.search(header_sp) and not _POLA_BJ_MENANG.search(header_sp):
                hasil = 'kalah'
            elif m_net:
                net_d = re.sub(r'\D', '', m_net.group(2))
                net_val = int(net_d) if net_d else 0
                if net_val == 0:
                    hasil = 'seri'
                elif m_net.group(1) == '+':
                    hasil = 'menang'
                else:
                    hasil = 'kalah'
            else:
                n_w_sp = sum(1 for tl in tangan_lines if re.search(r'(?:✅|🎉|🏆|\bmenang\b|\bwin\b|\bblackjack\b)', tl, re.IGNORECASE))
                n_l_sp = sum(1 for tl in tangan_lines if re.search(r'(?:💥|❌|💀|\bbust\b|\bkalah\b|\blose\b)', tl, re.IGNORECASE))
                if n_w_sp > n_l_sp:
                    hasil = 'menang'
                elif n_l_sp > n_w_sp:
                    hasil = 'kalah'
                else:
                    hasil = 'seri'
            if skor_p is None:
                m_tp1 = _POLA_BJ_TOTAL_EKSPLISIT.search(tangan_lines[0])
                if m_tp1:
                    skor_p = int(m_tp1.group(1) or m_tp1.group(2) or m_tp1.group(3))
        elif _POLA_BJ_DEALER_BJ.search(s):
            hasil = 'kalah'
        elif _POLA_BJ_NATURAL.search(s) and not _POLA_BJ_KALAH.search(s):
            hasil = 'blackjack'
        elif _POLA_BJ_SERI.search(s):
            hasil = 'seri'
        elif _POLA_BJ_MENANG.search(s) and not _POLA_BJ_KALAH.search(s):
            hasil = 'menang'
        elif _POLA_BJ_KALAH.search(s) and not _POLA_BJ_MENANG.search(s):
            hasil = 'kalah'
        elif skor_p is not None and skor_d is not None:
            # Format Sunday MYSTERIES dengan skor lengkap Player & Dealer (tanpa kartu tertutup!)
            if skor_p > 21:
                hasil = 'kalah'
            elif skor_d > 21:
                hasil = 'menang'
            elif skor_p > skor_d:
                hasil = 'menang'
            elif skor_p < skor_d:
                hasil = 'kalah'
            else:
                hasil = 'seri'
        else:
            return None

    player_bust = bool(
        (skor_p is not None and skor_p > 21)
        or (hasil == 'kalah' and _POLA_BJ_PLAYER_BUST.search(s))
    )
    dealer_bust = bool(
        (skor_d is not None and skor_d > 21)
        or (hasil != 'kalah' and _POLA_BJ_DEALER_BUST.search(s))
    )

    pemain = ''
    m_usr = _POLA_PEMAIN_DALAM_PESAN.search(s)
    if m_usr:
        pemain = (m_usr.group(1) or m_usr.group(2) or '').lstrip('@').strip()

    return {
        'hasil': hasil,
        'player_bust': player_bust,
        'dealer_bust': dealer_bust,
        'skor_player': skor_p,
        'skor_dealer': skor_d,
        'pemain': pemain,
    }


def _pesan_diagnostik_kosong(game, label_chat, pesan):
    top_peng = Counter((m.get('sender_name') or 'Anggota').strip() for m in pesan).most_common(6)
    daftar_p = ', '.join(f'{k} ({v:,})' for k, v in top_peng) if top_peng else '(tidak ada)'
    return (
        f'Tidak ditemukan ronde *{game}* yang cocok dari {len(pesan):,} pesan yang dipindai pada {label_chat}.\n'
        f'- Top pengirim di chat ini: {daftar_p}\n'
        f'- Tips: jalankan `/game cari bot="<nama_bot_teman>"` untuk melihat format teks mentah bot tersebut, '
        f'lalu jalankan ulang dengan `/game stats {game} regex="..."` atau `/game pola regex="..."`.'
    )


def _analisis_roulette(pesan, label_chat, custom_re=None):
    ronde = []
    for m in pesan:
        rec = _ekstrak_ronde_roulette(m.get('text') or '', custom_re=custom_re)
        if rec:
            rec['ts'] = m.get('ts') or ''
            rec['sender_name'] = m.get('sender_name') or ''
            ronde.append(rec)

    if not ronde:
        return _pesan_diagnostik_kosong('roulette', label_chat, pesan)

    n = len(ronde)
    urutan_warna = [r['warna'] for r in ronde]
    dist_warna = Counter(urutan_warna)
    berangka = [r['angka'] for r in ronde if r['angka'] is not None]
    n_angka = len(berangka)
    ada_00 = any(a == '00' for a in berangka)
    total_slot = 38 if ada_00 else 37
    nama_roda = 'American Roulette (38 slot: 0, 00, 1-36)' if ada_00 else 'European Roulette (37 slot: 0-36)'

    p_merah_t = 18.0 / total_slot
    p_hitam_t = 18.0 / total_slot
    p_hijau_t = (2.0 if ada_00 else 1.0) / total_slot

    exp_w = {
        'Merah': n * p_merah_t,
        'Hitam': n * p_hitam_t,
        'Hijau': n * p_hijau_t,
    }
    chi2_w = sum(((dist_warna.get(k, 0) - exp_w[k]) ** 2) / exp_w[k] for k in ('Merah', 'Hitam', 'Hijau') if exp_w[k] > 0)
    p_w = chi2_p_value(chi2_w, 2)

    streak_w = hitung_streak(urutan_warna)
    markov_w = hitung_transisi_markov(urutan_warna, maks_state=3)

    t_awal = str(ronde[0]['ts'])[:16]
    t_akhir = str(ronde[-1]['ts'])[:16]
    baris = [
        f'Analisis Statistik Roulette: {label_chat}',
        f'- Pesan dipindai: {len(pesan):,} | Ronde valid: {n:,} (berangka: {n_angka:,}, warna saja: {n - n_angka:,})',
        f'- Rentang: {t_awal} s.d. {t_akhir} | Acuan: {nama_roda}',
        '',
        'Distribusi Warna (Aktual vs Teori):',
        f'- Merah: {dist_warna["Merah"]:,} ({dist_warna["Merah"] / n * 100:.2f}% | teori {p_merah_t * 100:.2f}%)',
        f'- Hitam: {dist_warna["Hitam"]:,} ({dist_warna["Hitam"] / n * 100:.2f}% | teori {p_hitam_t * 100:.2f}%)',
        f'- Hijau (0/00): {dist_warna["Hijau"]:,} ({dist_warna["Hijau"] / n * 100:.2f}% | teori {p_hijau_t * 100:.2f}%)',
        f'- Uji Chi-Square Warna (df=2): chi2={chi2_w:.2f}, p={p_w:.4f} -> {_verdict_uji(p_w, n, min_n=30)}',
        '',
        'Streak Warna:',
        f'- Rekor beruntun: Merah {streak_w["per_nilai"].get("Merah", 0)}x | '
        f'Hitam {streak_w["per_nilai"].get("Hitam", 0)}x | Hijau {streak_w["per_nilai"].get("Hijau", 0)}x',
        f'- Streak aktif terakhir: {streak_w["terkini"][0]} ({streak_w["terkini"][1]}x)',
    ]
    baris.extend(_format_baris_markov(markov_w, maks_tampil=3))

    if n_angka > 0:
        dist_angka = Counter(berangka)
        non_nol = [int(a) for a in berangka if a not in ('0', '00')]
        n_nz = len(non_nol)
        baris.append('')
        baris.append(f'Statistik Angka (n={n_angka:,}):')
        if n_nz > 0:
            ganjil = sum(1 for x in non_nol if x % 2 == 1)
            genap = n_nz - ganjil
            _, p_gg = binomial_z_p_value(ganjil, n_nz, 0.5)
            rendah = sum(1 for x in non_nol if 1 <= x <= 18)
            tinggi = n_nz - rendah
            _, p_rt = binomial_z_p_value(rendah, n_nz, 0.5)
            d1 = sum(1 for x in non_nol if 1 <= x <= 12)
            d2 = sum(1 for x in non_nol if 13 <= x <= 24)
            d3 = sum(1 for x in non_nol if 25 <= x <= 36)
            chi2_d = sum(((c - n_nz / 3.0) ** 2) / (n_nz / 3.0) for c in (d1, d2, d3))
            p_d = chi2_p_value(chi2_d, 2)
            baris.append(
                f'- Ganjil: {ganjil:,} ({ganjil / n_nz * 100:.1f}%) vs Genap: {genap:,} ({genap / n_nz * 100:.1f}%) [p={p_gg:.4f}]'
            )
            baris.append(
                f'- Rendah 1-18: {rendah:,} ({rendah / n_nz * 100:.1f}%) vs Tinggi 19-36: {tinggi:,} ({tinggi / n_nz * 100:.1f}%) [p={p_rt:.4f}]'
            )
            baris.append(
                f'- Dozen: 1-12={d1:,} ({d1 / n_nz * 100:.1f}%), 13-24={d2:,} ({d2 / n_nz * 100:.1f}%), '
                f'25-36={d3:,} ({d3 / n_nz * 100:.1f}%) [chi2={chi2_d:.2f}, p={p_d:.4f}]'
            )

        semua_slot = (['00'] if ada_00 else []) + [str(i) for i in range(37)]
        hot = dist_angka.most_common(5)
        cold = sorted(((s_num, dist_angka.get(s_num, 0)) for s_num in semua_slot), key=lambda kv: (kv[1], kv[0]))[:5]
        baris.append('- Angka Hot (tersering): ' + ', '.join(f'{k} ({v}x)' for k, v in hot))
        baris.append('- Angka Cold (terjarang): ' + ', '.join(f'{k} ({v}x)' for k, v in cold))

        if n_angka >= 50:
            exp_slot = n_angka / float(total_slot)
            chi2_num = sum(((dist_angka.get(s_num, 0) - exp_slot) ** 2) / exp_slot for s_num in semua_slot)
            p_num = chi2_p_value(chi2_num, total_slot - 1)
            catatan_exp = ' (catatan: idealnya >= 185 spin berangka agar tiap angka ekspektasi >= 5)' if n_angka < 185 else ''
            baris.append(
                f'- Uji Keseragaman Semua Angka (df={total_slot - 1}): chi2={chi2_num:.2f}, p={p_num:.4f} -> '
                f'{_verdict_uji(p_num, n_angka, min_n=100)}{catatan_exp}'
            )

    ada_wl = [r['menang'] for r in ronde if r['menang'] is not None]
    if ada_wl:
        m_cnt = sum(1 for x in ada_wl if x)
        k_cnt = len(ada_wl) - m_cnt
        baris.append(f'\nStatus Taruhan Terdeteksi (n={len(ada_wl):,}): Menang {m_cnt:,} ({m_cnt / len(ada_wl) * 100:.1f}%) | Kalah {k_cnt:,} ({k_cnt / len(ada_wl) * 100:.1f}%)')

    baris.append(
        '\nCatatan Statistik: Jika uji p >= 0.05 (RNG independen), streak masa lalu tidak mengubah peluang putaran berikutnya; '
        'jika p < 0.05 secara konsisten di sampel besar, ada indikasi kuat bobot/bug pada RNG bot.'
    )
    return '\n'.join(baris)


def _analisis_blackjack(pesan, label_chat, custom_re=None):
    ronde = []
    for m in pesan:
        rec = _ekstrak_ronde_blackjack(m.get('text') or '', custom_re=custom_re)
        if rec:
            rec['ts'] = m.get('ts') or ''
            ronde.append(rec)

    if not ronde:
        return _pesan_diagnostik_kosong('blackjack', label_chat, pesan)

    n = len(ronde)
    n_bj = sum(1 for r in ronde if r['hasil'] == 'blackjack')
    n_menang = sum(1 for r in ronde if r['hasil'] in ('menang', 'blackjack'))
    n_kalah = sum(1 for r in ronde if r['hasil'] == 'kalah')
    n_seri = sum(1 for r in ronde if r['hasil'] == 'seri')
    n_pbust = sum(1 for r in ronde if r['player_bust'])
    n_dbust = sum(1 for r in ronde if r['dealer_bust'])

    n_decided = n_menang + n_kalah
    wr_decided = (n_menang / n_decided * 100.0) if n_decided > 0 else 0.0
    z_teori, p_teori = binomial_z_p_value(n_menang, n_decided, 0.463) if n_decided > 0 else (0.0, 1.0)
    _, p_50 = binomial_z_p_value(n_menang, n_decided, 0.5) if n_decided > 0 else (0.0, 1.0)

    urutan_hasil = ['Menang' if r['hasil'] in ('menang', 'blackjack') else ('Kalah' if r['hasil'] == 'kalah' else 'Seri') for r in ronde]
    streak = hitung_streak(urutan_hasil)
    markov = hitung_transisi_markov(urutan_hasil, maks_state=3)

    t_awal = str(ronde[0]['ts'])[:16]
    t_akhir = str(ronde[-1]['ts'])[:16]
    baris = [
        f'Analisis Statistik Blackjack: {label_chat}',
        f'- Pesan dipindai: {len(pesan):,} | Ronde selesai terdeteksi: {n:,} ({t_awal} s.d. {t_akhir})',
        '',
        'Distribusi Hasil (Aktual vs Acuan Blackjack Standar):',
        f'- Menang total: {n_menang:,} ({n_menang / n * 100:.2f}% | acuan ~42.2%) — termasuk Natural Blackjack: {n_bj:,} ({n_bj / n * 100:.2f}% | acuan ~4.75%)',
        f'- Kalah total: {n_kalah:,} ({n_kalah / n * 100:.2f}% | acuan ~49.1%)',
        f'- Seri / Push: {n_seri:,} ({n_seri / n * 100:.2f}% | acuan ~8.5%)',
        f'- Win Rate (tanpa Seri, n={n_decided:,}): {wr_decided:.2f}% (acuan basic strategy ~46.3%)',
        f'- Uji Binomial Win Rate vs 46.3%: z={z_teori:+.2f}, p={p_teori:.4f} -> {_verdict_uji(p_teori, n_decided, min_n=30)}',
        f'- Uji Binomial Win Rate vs 50.0%: p={p_50:.4f}',
    ]

    if n_pbust > 0 or n_dbust > 0:
        baris.append(
            f'- Bust terdeteksi: Player Bust {n_pbust:,} ({n_pbust / n * 100:.1f}%) | '
            f'Dealer Bust {n_dbust:,} ({n_dbust / n * 100:.1f}%, acuan ~28.2%)'
        )

    baris.extend([
        '',
        'Streak & Transisi:',
        f'- Rekor beruntun: Menang {streak["per_nilai"].get("Menang", 0)}x | '
        f'Kalah {streak["per_nilai"].get("Kalah", 0)}x | Seri {streak["per_nilai"].get("Seri", 0)}x',
        f'- Streak aktif terakhir: {streak["terkini"][0]} ({streak["terkini"][1]}x)',
    ])
    baris.extend(_format_baris_markov(markov, maks_tampil=3))

    skor_p_list = [r['skor_player'] for r in ronde if r['skor_player'] is not None]
    skor_d_list = [r['skor_dealer'] for r in ronde if r['skor_dealer'] is not None]
    if skor_p_list or skor_d_list:
        baris.append('')
        baris.append('Statistik Skor Kartu:')
        if skor_p_list:
            baris.append(f'- Rata-rata skor Player (n={len(skor_p_list):,}): {sum(skor_p_list) / len(skor_p_list):.2f}')
        if skor_d_list:
            dist_d = Counter('Bust (>21)' if x > 21 else str(x) for x in skor_d_list)
            top_d = ', '.join(f'{k}={v}x ({v / len(skor_d_list) * 100:.1f}%)' for k, v in dist_d.most_common(6))
            baris.append(f'- Rata-rata skor Dealer (n={len(skor_d_list):,}): {sum(skor_d_list) / len(skor_d_list):.2f} | Distribusi: {top_d}')

    per_pemain = defaultdict(lambda: [0, 0, 0])  # [menang, kalah, seri]
    for r in ronde:
        nm = r.get('pemain') or ''
        if not nm:
            continue
        if r['hasil'] in ('menang', 'blackjack'):
            per_pemain[nm][0] += 1
        elif r['hasil'] == 'kalah':
            per_pemain[nm][1] += 1
        else:
            per_pemain[nm][2] += 1
    if per_pemain:
        baris.append('')
        baris.append('Performa per Pemain (Terbanyak):')
        urutan_p = sorted(per_pemain.items(), key=lambda kv: -(kv[1][0] + kv[1][1] + kv[1][2]))[:10]
        for nm, (w, l, d) in urutan_p:
            tot_p = w + l + d
            wr_p = (w / (w + l) * 100.0) if (w + l) > 0 else 0.0
            baris.append(f'- {nm}: {tot_p:,} ronde (W:{w} / L:{l} / D:{d} | WR {wr_p:.1f}%)')

    return '\n'.join(baris)


def _analisis_game_umum(pesan, label_chat, custom_re=None):
    if custom_re is not None:
        urutan = []
        for m in pesan:
            mc = custom_re.search(m.get('text') or '')
            if not mc:
                continue
            val = (mc.group(1) if mc.lastindex and mc.lastindex >= 1 else mc.group(0)).strip()
            if val:
                urutan.append(val[:60])
        if not urutan:
            return _pesan_diagnostik_kosong('umum (custom_regex)', label_chat, pesan)
        n = len(urutan)
        dist = Counter(urutan)
        streak = hitung_streak(urutan)
        markov = hitung_transisi_markov(urutan, maks_state=6)
        baris = [
            f'Analisis Game Kustom: {label_chat}',
            f'- Pesan dipindai: {len(pesan):,} | Hasil terekstrak: {n:,} | Kategori unik: {len(dist)}',
        ]
        for k, v in dist.most_common(20):
            baris.append(f'- {k}: {v:,} ({v / n * 100:.2f}%)')
        baris.append(f'Streak terpanjang: {streak["terpanjang"][0]} ({streak["terpanjang"][1]}x) | Terkini: {streak["terkini"][0]} ({streak["terkini"][1]}x)')
        baris.extend(_format_baris_markov(markov, maks_tampil=4))
        if 2 <= len(dist) <= 40:
            exp = n / len(dist)
            chi2 = sum(((v - exp) ** 2) / exp for v in dist.values())
            p_v = chi2_p_value(chi2, len(dist) - 1)
            baris.append(f'Uji Chi-Square Keseragaman (df={len(dist) - 1}): chi2={chi2:.2f}, p={p_v:.4f} -> {_verdict_uji(p_v, n, min_n=25)}')
        return '\n'.join(baris)

    # Auto-deteksi dadu, coinflip, gacha, dan menang/kalah umum
    dadu = []
    koin = []
    gacha = []
    wl = []
    for m in pesan:
        t = m.get('text') or ''
        md = _POLA_DADU.search(t)
        if md:
            dadu.append(md.group(1) or md.group(2))
        mk = _POLA_COINFLIP.search(t)
        if mk:
            tok = mk.group(1).lower()
            koin.append('Heads/Angka' if tok in ('head', 'heads', 'angka', 'depan') else 'Tails/Gambar')
        mg = _POLA_GACHA_RARITY.search(t)
        if mg:
            gacha.append(mg.group(1).upper())
        res_wl = _deteksi_menang_kalah_umum(t)
        if res_wl is not None:
            wl.append('Menang' if res_wl else 'Kalah')

    if not (dadu or koin or gacha or wl):
        return _pesan_diagnostik_kosong('umum (dadu/coinflip/gacha/slot)', label_chat, pesan)

    baris = [f'Analisis Statistik Game Peluang Umum: {label_chat} (dipindai {len(pesan):,} pesan)']
    if dadu:
        c_d = Counter(dadu)
        n_d = len(dadu)
        exp_d = n_d / 6.0
        chi2_d = sum(((c_d.get(str(i), 0) - exp_d) ** 2) / exp_d for i in range(1, 7))
        p_d = chi2_p_value(chi2_d, 5)
        rinci = ', '.join(f'{i}={c_d.get(str(i), 0)} ({c_d.get(str(i), 0) / n_d * 100:.1f}%)' for i in range(1, 7))
        baris.append(f'\nDadu (n={n_d:,}): {rinci}')
        baris.append(f'- Chi-Square (df=5): chi2={chi2_d:.2f}, p={p_d:.4f} -> {_verdict_uji(p_d, n_d, min_n=30)}')
    if koin:
        c_k = Counter(koin)
        n_k = len(koin)
        h = c_k.get('Heads/Angka', 0)
        _, p_k = binomial_z_p_value(h, n_k, 0.5)
        baris.append(
            f'\nCoinflip (n={n_k:,}): Heads/Angka={h:,} ({h / n_k * 100:.1f}%), '
            f'Tails/Gambar={n_k - h:,} ({(n_k - h) / n_k * 100:.1f}%) [p={p_k:.4f}]'
        )
    if gacha:
        c_g = Counter(gacha)
        n_g = len(gacha)
        rinci_g = ', '.join(f'{k}={v:,} ({v / n_g * 100:.2f}%)' for k, v in c_g.most_common(10))
        baris.append(f'\nGacha / Rarity (n={n_g:,}): {rinci_g}')
    if wl:
        c_w = Counter(wl)
        n_w = len(wl)
        st_w = hitung_streak(wl)
        baris.append(
            f'\nMenang/Kalah Umum (n={n_w:,}): Menang={c_w["Menang"]:,} ({c_w["Menang"] / n_w * 100:.1f}%), '
            f'Kalah={c_w["Kalah"]:,} ({c_w["Kalah"] / n_w * 100:.1f}%) | '
            f'Streak maks: Menang {st_w["per_nilai"].get("Menang", 0)}x, Kalah {st_w["per_nilai"].get("Kalah", 0)}x'
        )
    return '\n'.join(baris)


def analisis_game_arsip(
    db,
    chat_id,
    *,
    game='roulette',
    chat_name='',
    pengirim='',
    dari_ts='',
    sampai_ts='',
    batas_ronde=50000,
    custom_regex='',
):
    """Entry point utama tool `analisis_game` untuk Roulette, Blackjack, Togel/Tebak Angka, dan game umum."""
    jenis = str(game or 'roulette').strip().lower()
    if jenis in ('tebak', 'tebakangka', 'tg', 'angka', 'lotre', 'lottery'):
        jenis = 'togel'
    if jenis not in ('roulette', 'blackjack', 'togel', 'umum'):
        raise ValueError(f'Jenis game tidak dikenal: {jenis}. Pilih roulette, blackjack, togel, atau umum.')

    custom_re = kompilasi_regex_aman(custom_regex) if custom_regex else None
    batas = max(10, min(100000, int(batas_ronde or 50000)))
    pesan = db.ambil_pesan_arsip(
        chat_id,
        pengirim=pengirim,
        dari_ts=dari_ts,
        sampai_ts=sampai_ts,
        batas=batas,
        urut='asc',
    )
    label_chat = f'{chat_name} ({chat_id})' if chat_name else chat_id
    if not pesan:
        return f'Belum ada arsip pesan pada {label_chat} untuk dianalisis.'

    if jenis == 'roulette':
        return _analisis_roulette(pesan, label_chat, custom_re=custom_re)
    if jenis == 'blackjack':
        return _analisis_blackjack(pesan, label_chat, custom_re=custom_re)
    if jenis == 'togel':
        from game_engine.togel_engine import analisis_togel
        return analisis_togel(pesan, label_chat, custom_re=custom_re)
    return _analisis_game_umum(pesan, label_chat, custom_re=custom_re)
