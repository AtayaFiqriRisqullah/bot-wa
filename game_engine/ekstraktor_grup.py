"""Ekstraktor Otomatis Informasi Game Grup (100% lokal, pure Python stdlib).

Mengekstrak secara otomatis dari arsip chat grup SQLite:
1. Deteksi otomatis nama bot game teman (`deteksi_bot_game_dari_pesan`) & prefix command (`/`, `.`, `!`).
2. Ekstraksi saldo/koin terakhir tiap pemain dan bot kita (`ekstrak_saldo_teks`).
3. Ekstraksi siapa yang menang/kalah, delta koin (+/-), win streak, big win, & leaderboard pemain
   — mendukung baik bot yang menulis `Player: @Nama` maupun bot yang hanya membalas `"Kamu menang!"`
   melalui korelasi otomatis ke perintah pemain sebelumnya.
"""
from collections import Counter, defaultdict
from datetime import datetime
import re

from game_engine.ai_parser import (
    ai_parser_tersedia,
    ekstrak_intel_batch_ai,
    info_provider_ai,
    kalibrasi_profil_grup_ai,
)
from game_engine.statistik_chat import (
    _POLA_PESAN_NON_HASIL,
    _bersihkan_format_wa,
    _deteksi_menang_kalah_umum,
    _ekstrak_ronde_blackjack,
    _ekstrak_ronde_roulette,
    deteksi_lobby_roulette,
    deteksi_lobby_togel,
    kompilasi_regex_aman,
)
from game_engine.togel_engine import _ekstrak_ronde_togel

# ---------------------------------------------------------------------------
# Regex Ekstraksi Saldo, Delta Koin, Perintah Pemain, & Atribusi Pemain
# ---------------------------------------------------------------------------
_POLA_ANGKA_KOIN = r'([0-9]{1,3}(?:[.,][0-9]{3})+(?:[.,][0-9]{1,2})?|[0-9]+(?:[.,][0-9]{1,2})?)(?:[ \t]*(rb|ribu|k|jt|juta|m|b)\b)?'
_BUKAN_UNIT_DELTA = r'(?!\s*(?::\d|%|x\b|kali|ronde|round|detik|dtk|menit|mnt|jam|hari|s\b|sec|orang|pemain|player|d\b))'

_MODIF_SALDO = (
    r'(?:[ \t]+(?:kamu|anda|mu|sekarang|saat[ \t]+ini|tersisa|sisa|'
    r'akhir|baru|terbaru|utama|now|left|remaining|current)){0,3}'
)

_POLA_SALDO_LABEL = re.compile(
    r'(?:\b(?:sisa[ \t]+(?:saldo|koin|coins?|uang|chips?|balance|dompet)|'
    r'saldo|'
    r'balance|'
    r'(?:total[ \t]+|sisa[ \t]+)?(?:koin|coins?|uang|money|chips?|credit|kredit|dompet|wallet|cash))'
    + _MODIF_SALDO
    + r'(?:[ \t]*[:=][ \t]*|[ \t]+-[ \t]+|[ \t]+)(?:rp\.?[ \t]*|\$[ \t]*|🪙[ \t]*|💰[ \t]*|💵[ \t]*)?'
    r'|\bsisa[ \t]*[:=][ \t]*(?:rp\.?[ \t]*|\$[ \t]*|🪙[ \t]*|💰[ \t]*|💵[ \t]*))'
    + _POLA_ANGKA_KOIN,
    re.IGNORECASE,
)

_POLA_SALDO_EMOJI = re.compile(
    r'(?:^|[\n|•·])\s*(?:💰|🪙|💵|💳)\s*(?:rp\.?\s*|\$\s*)?' + _POLA_ANGKA_KOIN + r'(?!\s*%)',
    re.IGNORECASE,
)

# Hanya cocokkan tanda +/- yang benar-benar menempel pada angka/mata uang (bukan bullet `- 50.000` atau pemisah `@Nama - 50.000`)
_POLA_DELTA_BERTANDA = re.compile(
    r'(?<![0-9A-Za-z:@])([+\-])(?:rp\.?[ \t]*|\$[ \t]*|🪙[ \t]*|💰[ \t]*)?' + _POLA_ANGKA_KOIN
    + _BUKAN_UNIT_DELTA,
    re.IGNORECASE,
)

_POLA_DELTA_MENANG = re.compile(
    r'\b(?:menang|win|won|hadiah|reward|profit|untung|mendapat(?:kan)?|dapat|jackpot)\b'
    r'[^\n]{0,22}?(?:rp\.?[ \t]*|\$[ \t]*|\+[ \t]*)?' + _POLA_ANGKA_KOIN + _BUKAN_UNIT_DELTA,
    re.IGNORECASE,
)

_POLA_DELTA_KALAH = re.compile(
    r'\b(?:kalah|lose|lost|rugi|kehilangan|potong|minus)\b'
    r'[^\n]{0,22}?(?:rp\.?[ \t]*|\$[ \t]*|-[ \t]*)?' + _POLA_ANGKA_KOIN + _BUKAN_UNIT_DELTA,
    re.IGNORECASE,
)

_POLA_BARIS_IKLAN_POOL = re.compile(
    r'\b(?:jackpot\s+pool|maksimal\s+hadiah|hadiah\s+(?:hingga|utama|maks)|up\s+to|min(?:imal)?\s+bet|max(?:imal)?\s+bet|contoh)\b',
    re.IGNORECASE,
)

_POLA_NON_GAME_WIN = re.compile(
    r'\b(?:daily|harian|bonus\s+login|absen|check[\s-]?in|work|kerja|gaji|transfer|kirim\s+koin|'
    r'giveaway|donasi|sedekah|top\s*up|topup|claim|klaim\s+bonus|registrasi|daftar\s+akun|'
    r'level\s*up|naik\s+level|quest|misi|achievement|shop|toko|membeli|terjual|mancing|fishing|'
    r'mining|tambang|berburu|hunting|rob|rampok|mencuri|steal|bank|deposit|withdraw)\b',
    re.IGNORECASE,
)

_POLA_CMD_GAME_USER = re.compile(
    r'^\s*([/.!#])(roulette|rolet|rl|spin|putar|bj|blackjack|hit|stand|double|dbl|'
    r'togel|tg|tebak(?:angka)?|guess(?:num(?:ber)?)?|lotre|lottery|undi|draw|'
    r'slot|slots|mines?|plinko|top|leaderboard|lb|'
    r'saldo|bal|balance|uang|koin|coins?|dompet|wallet|profil|profile|me|cek\s*saldo|'
    r'dadu|dice|coinflip|cf|flip|judi|bet|claim|daily|work|kerja|tf|transfer|give)\b(.*)$',
    re.IGNORECASE,
)

_POLA_LABEL_PEMAIN = re.compile(
    r'(?:^|[\n|•·])\s*(?:player|pemain|user|pengguna|nama|akun|target)\s*[:=\-]\s*@?([^\n|•·]{2,45})',
    re.IGNORECASE,
)

_POLA_MENTION_INLINE = re.compile(
    r'(?:^|[\s(\[*_])@([0-9A-Za-z_.-]{1,35})(?=$|[\s,.:;!?)\]*_])'
)

_POLA_PROMPT_BJ = re.compile(
    r'(?:\b(?:blackjack|bj)\b[^\n]{0,80}(?:hit|stand|double|kartu)|'
    r'kartu\s*(?:kamu|anda|player)[^\n]{0,60}dealer|'
    r'dealer\s*:\s*[^\n]{0,40}\+\s*1\s*tertutup|'
    r'/hit\s*[•·|/]\s*/stand)',
    re.IGNORECASE | re.DOTALL,
)

_POLA_KONTEKS_GAME_UMUM = re.compile(
    r'\b(?:roulette|rolet|blackjack|togel|tebak\s*angka|slot|slots|mines?|plinko|'
    r'dadu|dice|coinflip|jackpot|taruhan|bet|koin|coin|chips?|kredit|credit|saldo|balance|win|lose|menang|kalah)\b',
    re.IGNORECASE,
)

# Header & baris `/top` (mis. "🏆 *Paling tajir di grup ini*" dari bot Sunday)
_POLA_HEADER_TOP_SALDO = re.compile(
    r'(?:paling\s+tajir|top\s+(?:saldo|koin|kredit|tajir|kaya|member|pemain|player)|leaderboard\s*(?:saldo|koin|kredit|grup)?)',
    re.IGNORECASE,
)
_POLA_BARIS_TOP_SALDO = re.compile(
    r'^\s*(?:🥇|🥈|🥉|🏅|👑|\d{1,2}[.)])\s*'
    r'@?([^:\n|•]{1,42}?)\s*[:=\-]\s*'
    r'(?:rp\.?\s*|\$\s*|🪙\s*|💰\s*)?' + _POLA_ANGKA_KOIN + r'(?:\s*(?:kredit|koin|coins?|chips?))?\s*$',
    re.IGNORECASE,
)

# Baris pemain gaya bot Sunday: `@Ataya: hitam ❌` atau `@K: hitam ❌` diikuti baris berikutnya `   -5.700  •  Saldo: *0*`
_POLA_BARIS_AT_SUNDAY = re.compile(
    r'^\s*@([^\n:]{1,40}?)\s*:\s*(.*)$'
)

# Detektor game tambahan bot Sunday (Slot, Mines, Plinko)
_POLA_GAME_SLOT = re.compile(
    r'(?:\b(?:slots?|slot\s*machine|mesin\s*slot|jackpot\s*slot)\b|'
    r'(?:🍒|🍋|🍊|🍇|🍉|🔔|💎|7️⃣|🍀|⭐)\s*(?:\||│|┃|\s)\s*(?:🍒|🍋|🍊|🍇|🍉|🔔|💎|7️⃣|🍀|⭐))',
    re.IGNORECASE,
)
_POLA_GAME_MINES = re.compile(
    r'(?:\b(?:mines?|ranjau|kena\s*bom|bom\s*meledak|cash\s*out|cashout)\b|'
    r'💣[^\n]{0,40}(?:💎|💥|⬜|🟦|🟩|saldo|kredit|x\d))',
    re.IGNORECASE,
)
_POLA_GAME_PLINKO = re.compile(
    r'(?:\bplinko\b|(?:⚪|🟡|🔴)\s*[^\n]{0,30}\d+(?:[.,]\d+)?x[^\n]{0,20}(?:plinko|jatuh|mendarat))',
    re.IGNORECASE,
)
_POLA_MINES_AKTIF = re.compile(
    r'(?:/buka\b|/cashout\b|pilih\s+(?:kotak|tile|ubin)\s+berikutnya)',
    re.IGNORECASE,
)


def _bersihkan_badge_nama(nama):
    """Buang emoji badge kosmetik di belakang nama (mis. 'upal 🎩' -> 'upal', 'K 🔥' / 'K 📘' -> 'K')."""
    s = _bersihkan_format_wa(nama or '').strip().lstrip('@').strip(' ,.:;!?()[]')
    if not s:
        return ''
    # Hapus trailing emoji / pictograph / variation selector / ZWJ beserta spasi pemisahnya
    s_bersih = re.sub(
        r'[\s\u200d\ufe0e\ufe0f\u20e3\U00010000-\U0010ffff\u2600-\u27bf\u2300-\u23ff\u2b00-\u2bff]+$',
        '',
        s,
    ).strip()
    return s_bersih or s


def parse_nominal_koin(angka_str, sufiks=''):
    """Parse angka fleksibel ('12.500', '25,000.00', '12.5k', '25rb', '1.5jt') menjadi int >= 0 atau None."""
    s = str(angka_str or '').strip()
    if not s:
        return None
    suf = str(sufiks or '').strip().lower()
    faktor = 1
    if suf in ('rb', 'ribu', 'k'):
        faktor = 1000
    elif suf in ('jt', 'juta', 'm'):
        faktor = 1_000_000
    elif suf == 'b':
        faktor = 1_000_000_000

    try:
        if faktor > 1:
            norm = s.replace(',', '.')
            # Jika ada banyak titik seperti "1.000.000", jadikan integer biasa
            if norm.count('.') > 1:
                val = int(re.sub(r'[^\d]', '', norm)) * faktor
            else:
                val = int(round(float(norm) * faktor))
        else:
            # Hapus sen 2 digit di belakang (mis. 12.500,00 atau 12,500.00)
            if re.search(r'[.,]\d{2}$', s) and (s.count('.') + s.count(',')) >= 2:
                s = re.sub(r'[.,]\d{2}$', '', s)
            elif re.fullmatch(r'\d+[.,]00', s):
                s = s[:-3]
            digit = re.sub(r'[^\d]', '', s)
            if not digit:
                return None
            val = int(digit)
    except ValueError:
        return None
    if val < 0 or val > 10_000_000_000_000:
        return None
    return val


def ekstrak_saldo_teks(teks):
    """Ekstrak sisa saldo/koin pemain dari pesan balasan bot game (mendukung Rp/$/emoji/rb/k/jt)."""
    s = _bersihkan_format_wa(teks or '').strip()
    if not s:
        return None

    # Cek per baris agar baris "Taruhan / Bet", "Tabungan", atau "+500" tidak ketukar dengan saldo aktif
    kandidat = []
    kandidat_total = []
    for baris in s.splitlines():
        b = baris.strip()
        if not b:
            continue
        if re.search(r'\b(?:tabungan|simpanan|brankas|vault)\b', b, re.IGNORECASE) and not re.search(r'\b(?:saldo|dompet|wallet)\b', b, re.IGNORECASE):
            continue
        for m in _POLA_SALDO_LABEL.finditer(b):
            sebelum = b[max(0, m.start() - 12): m.start()].lower()
            if re.search(r'\b(?:min|max|bet|taruhan|butuh|kurang|minimal|tabungan|simpanan)\s*$', sebelum):
                continue
            val = parse_nominal_koin(m.group(1), m.group(2))
            if val is not None:
                if re.match(r'^total\b', m.group(0).strip(), re.IGNORECASE):
                    kandidat_total.append(val)
                else:
                    kandidat.append(val)
    if kandidat:
        return kandidat[-1]
    if kandidat_total:
        return kandidat_total[-1]

    # Fallback emoji saldo (💰 / 🪙 / 💵) bila barisnya bukan pengumuman taruhan/hadiah/tabungan
    for baris in s.splitlines():
        b = baris.strip()
        if not b or re.search(r'\b(?:bet|taruhan|menang|kalah|win|lose|hadiah|profit|rugi|tabungan|simpanan)\b', b, re.IGNORECASE):
            continue
        if re.search(r'[+\-]\s*\d', b):
            continue
        m_em = _POLA_SALDO_EMOJI.search(b)
        if m_em:
            val = parse_nominal_koin(m_em.group(1), m_em.group(2))
            if val is not None:
                return val
    return None


def ekstrak_delta_koin(teks, outcome=None):
    """Ekstrak perubahan koin (+/-) dari teks hasil ronde game (mendukung format Sunday `-5.700 • Saldo: 0`, anti-nomor-HP & anti-iklan)."""
    s = _bersihkan_format_wa(teks or '').strip()
    if not s:
        return None
    if outcome == 'seri':
        return 0

    baris_valid = []
    for baris in s.splitlines():
        b = baris.strip()
        if not b:
            continue
        if _POLA_BARIS_IKLAN_POOL.search(b):
            continue
        baris_valid.append(b)
    if not baris_valid:
        return None

    # 1. Cari angka bertanda eksplisit (+500 / -200 / -5.700 • Saldo: 0 / -500 kredit) di baris non-saldo
    for b in baris_valid:
        for m in _POLA_DELTA_BERTANDA.finditer(b):
            tanda = m.group(1)
            raw_num = m.group(2)
            suf = m.group(3)
            # Tolak nomor HP (+628...) atau angka terlalu panjang (>10 digit tanpa sufiks)
            digits_raw = re.sub(r'\D', '', raw_num)
            if tanda == '+' and not suf and digits_raw.startswith('62') and len(digits_raw) >= 9:
                continue
            if not suf and len(digits_raw) >= 11:
                continue
            sebelum = b[max(0, m.start() - 18): m.start()].lower()
            if re.search(r'\b(?:saldo|balance|sisa|utc|gmt|wib|hp|wa|telp|nomor)\s*[:=]?\s*$', sebelum):
                continue
            # Izinkan minus di awal baris jika outcome=='kalah' ATAU ada konteks kredit/saldo/koin/bullet tengah (format bot Sunday)
            if tanda == '-' and m.start() == 0:
                setelah = b[m.end(): m.end() + 3]
                if re.match(r'^\s*[).:]', setelah):
                    continue
                ada_konteks_delta = bool(re.search(
                    r'(?:\b(?:kalah|lose|lost|rugi|potong|minus|kredit|credit|koin|coin|chips?|saldo|balance)\b|[•·|])',
                    b,
                    re.IGNORECASE,
                ))
                if outcome != 'kalah' and not ada_konteks_delta:
                    continue
            val = parse_nominal_koin(raw_num, suf)
            if val is not None and val > 0:
                if outcome in ('menang', 'blackjack') and tanda == '-':
                    continue
                if outcome == 'kalah' and tanda == '+':
                    continue
                return val if tanda == '+' else -val

    # 2. Cari angka setelah kata kunci menang / kalah pada baris yang bukan iklan pool
    s_bersih = '\n'.join(baris_valid)
    if outcome in ('menang', 'blackjack', None):
        m_w = _POLA_DELTA_MENANG.search(s_bersih)
        if m_w:
            val = parse_nominal_koin(m_w.group(1), m_w.group(2))
            if val is not None and val > 0:
                return val
    if outcome in ('kalah', None):
        m_l = _POLA_DELTA_KALAH.search(s_bersih)
        if m_l:
            val = parse_nominal_koin(m_l.group(1), m_l.group(2))
            if val is not None and val > 0:
                return -val
    return None


def _ts_ke_detik(ts_str):
    if not ts_str:
        return None
    try:
        s = str(ts_str).strip()
        if s.endswith('Z'):
            s = s[:-1] + '+00:00'
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def _normalisasi_digit(teks):
    d = re.sub(r'\D', '', str(teks or ''))
    if d.startswith('0') and len(d) >= 9:
        d = '62' + d[1:]
    return d


def _deteksi_game_tambahan_sunday(teks):
    """Deteksi pesan hasil game Slot, Mines, atau Plinko (termasuk format bot Sunday / MYSTERIES)."""
    s = _bersihkan_format_wa(teks or '').strip()
    if not s:
        return ''
    if _POLA_GAME_PLINKO.search(s):
        return 'Plinko'
    if _POLA_GAME_MINES.search(s) and not _POLA_MINES_AKTIF.search(s):
        return 'Mines'
    if _POLA_GAME_SLOT.search(s):
        return 'Slot'
    return ''


def _ekstrak_saldo_dari_top(teks, peta_id=None, *, bot_phone='', bot_lid='', bot_sender_low='', dipicu_cmd_top=False):
    """Ekstrak daftar (pemain, saldo) dari pesan `/top` (wajib header `Paling tajir` atau dipicu command `/top`)."""
    s = _bersihkan_format_wa(teks or '').strip()
    if not s or '\n' not in s:
        return []
    is_sunday_top = bool(re.search(r'paling\s+tajir', s, re.IGNORECASE))
    if not is_sunday_top and not (dipicu_cmd_top and _POLA_HEADER_TOP_SALDO.search(s)):
        return []

    entri = []
    for baris in s.splitlines():
        b = baris.strip()
        if not b:
            continue
        m = _POLA_BARIS_TOP_SALDO.match(b)
        if not m:
            continue
        nama_raw = _bersihkan_badge_nama(m.group(1))
        val = parse_nominal_koin(m.group(2), m.group(3) or '')
        if not nama_raw or val is None:
            continue
        nm = _resolusi_nama_pemain(nama_raw, peta_id or {}, bot_phone=bot_phone, bot_lid=bot_lid)
        if not nm or (bot_sender_low and bot_sender_low in nm.lower()):
            continue
        entri.append({'pemain': nm, 'saldo': int(val)})

    if len(entri) >= 2 or (len(entri) == 1 and is_sunday_top):
        return entri
    return []


def deteksi_bot_game_dari_pesan(pesan):
    """Deteksi otomatis nama pengirim bot game teman (mengecualikan pemain yang mengirim command game)."""
    skor = Counter()
    r_cnt = Counter()
    bj_cnt = Counter()
    tg_cnt = Counter()
    sal_cnt = Counter()
    jid_terakhir = {}
    pengirim_cmd_player = set()

    for m in pesan or ():
        nama = str(m.get('sender_name') or '').strip()
        teks = str(m.get('text') or '').strip()
        if not nama or nama.lower() == 'botkita' or not teks:
            continue
        if _POLA_CMD_GAME_USER.match(teks) and '\n' not in teks and len(teks) < 120:
            pengirim_cmd_player.add(nama.lower())

    for m in pesan or ():
        nama = str(m.get('sender_name') or '').strip()
        if not nama or nama.lower() == 'botkita':
            continue
        teks = str(m.get('text') or '').strip()
        if not teks:
            continue
        if _POLA_CMD_GAME_USER.match(teks) and '\n' not in teks and len(teks) < 120:
            continue

        pts = 0
        if _ekstrak_saldo_dari_top(teks):
            pts += 3
            sal_cnt[nama] += 1
        elif _ekstrak_ronde_roulette(teks) is not None:
            pts += 4
            r_cnt[nama] += 1
        elif _ekstrak_ronde_blackjack(teks) is not None:
            pts += 4
            bj_cnt[nama] += 1
        elif _ekstrak_ronde_togel(teks) is not None:
            pts += 4
            tg_cnt[nama] += 1
        elif deteksi_lobby_roulette(teks):
            pts += 3
            r_cnt[nama] += 1
        elif deteksi_lobby_togel(teks):
            pts += 3
            tg_cnt[nama] += 1
        elif _POLA_PROMPT_BJ.search(teks):
            pts += 2
            bj_cnt[nama] += 1
        elif _deteksi_game_tambahan_sunday(teks):
            pts += 3

        if ekstrak_saldo_teks(teks) is not None and _POLA_KONTEKS_GAME_UMUM.search(teks) and not _POLA_PESAN_NON_HASIL.search(teks):
            pts += 2
            sal_cnt[nama] += 1

        if pts > 0:
            # Pemain manusia yang mengirim /roulette atau /bj sendiri bukan bot game
            if nama.lower() in pengirim_cmd_player:
                continue
            skor[nama] += pts
            if m.get('sender_jid'):
                jid_terakhir[nama] = m['sender_jid']

    if not skor:
        return {
            'sender_name': '',
            'sender_jid': '',
            'jumlah_roulette': 0,
            'jumlah_bj': 0,
            'jumlah_togel': 0,
            'jumlah_saldo': 0,
            'skor': 0,
            'kandidat': [],
        }

    teratas = skor.most_common(5)
    utama, nilai_utama = teratas[0]
    if nilai_utama < 2:
        utama = ''
    return {
        'sender_name': utama,
        'sender_jid': jid_terakhir.get(utama, ''),
        'jumlah_roulette': r_cnt.get(utama, 0),
        'jumlah_bj': bj_cnt.get(utama, 0),
        'jumlah_togel': tg_cnt.get(utama, 0),
        'jumlah_saldo': sal_cnt.get(utama, 0),
        'skor': nilai_utama,
        'kandidat': [
            {
                'nama': nm,
                'skor': sc,
                'roulette': r_cnt.get(nm, 0),
                'bj': bj_cnt.get(nm, 0),
                'togel': tg_cnt.get(nm, 0),
                'saldo': sal_cnt.get(nm, 0),
            }
            for nm, sc in teratas
        ],
    }


def deteksi_prefix_game(pesan):
    """Deteksi otomatis prefix command game (/, ., !, #), perintah Roulette/Spin/BJ/Togel/Undi, & cek saldo."""
    cnt_prefix = Counter()
    cnt_rl = Counter()
    cnt_spin = Counter()
    cnt_bj = Counter()
    cnt_togel = Counter()
    cnt_undi = Counter()
    cnt_saldo = Counter()

    pesan_list = list(pesan or ())
    for idx, m in enumerate(pesan_list):
        teks = str(m.get('text') or '').strip()
        if not teks:
            continue
        # Deteksi hint perintah dari teks lobby bot (mis. "/spin buat langsung", "/undi buat langsung")
        if '\n' in teks:
            tb = _bersihkan_format_wa(teks)
            if re.search(r'[/.!#]spin\b', tb, re.IGNORECASE) and re.search(r'roulette|diputar', tb, re.IGNORECASE):
                cnt_spin['spin'] += 1
            if re.search(r'[/.!#]undi\b', tb, re.IGNORECASE) and re.search(r'togel|diundi', tb, re.IGNORECASE):
                cnt_undi['undi'] += 1
            if re.search(r'[/.!#]saldo\b', tb, re.IGNORECASE) and re.search(r'kredit|wallet|cek\s+saldo', tb, re.IGNORECASE):
                cnt_saldo['saldo'] += 1
            continue
        if len(teks) > 120:
            continue
        mc = _POLA_CMD_GAME_USER.match(teks)
        if not mc:
            continue
        pref = mc.group(1)
        cmd = mc.group(2).lower().replace(' ', '')
        if cmd in ('roulette', 'rolet', 'rl'):
            cnt_prefix[pref] += 1
            cnt_rl[cmd] += 1
        elif cmd in ('spin', 'putar'):
            cnt_prefix[pref] += 1
            cnt_spin[cmd] += 1
        elif cmd in ('bj', 'blackjack'):
            cnt_prefix[pref] += 1
            cnt_bj[cmd] += 1
        elif cmd in ('hit', 'stand', 'double', 'dbl', 'split'):
            cnt_prefix[pref] += 1
        elif cmd in ('togel', 'tg', 'tebak', 'tebakangka', 'guess', 'guessnum', 'guessnumber', 'lotre', 'lottery'):
            cnt_prefix[pref] += 1
            cnt_togel[cmd] += 1
        elif cmd in ('undi', 'draw'):
            cnt_prefix[pref] += 1
            cnt_undi[cmd] += 1
        elif cmd in ('slot', 'slots', 'mine', 'mines', 'buka', 'tower', 'naik', 'cashout', 'bounty', 'plinko'):
            cnt_prefix[pref] += 1
        elif cmd == 'saldo':
            cnt_saldo['saldo'] += 1
        elif cmd in ('bal', 'balance', 'koin', 'coins', 'dompet', 'wallet', 'ceksaldo'):
            # Hanya hitung alias non-saldo jika memang dibalas bot dengan info saldo/koin (mencegah typo / perintah tak dikenal)
            dibalas_saldo = False
            for m_next in pesan_list[idx + 1:idx + 3]:
                tx_n = str(m_next.get('text') or '')
                if re.search(r'(?:saldo|balance|kredit|koin|coin|wallet|💰|🪙)', tx_n, re.IGNORECASE) and re.search(r'\d', tx_n):
                    dibalas_saldo = True
                    break
            if dibalas_saldo:
                cnt_saldo[cmd] += 1

    prefix = cnt_prefix.most_common(1)[0][0] if cnt_prefix else '/'
    cmd_rl = cnt_rl.most_common(1)[0][0] if cnt_rl else 'roulette'
    cmd_spin = cnt_spin.most_common(1)[0][0] if cnt_spin else 'spin'
    cmd_bj = cnt_bj.most_common(1)[0][0] if cnt_bj else 'bj'
    cmd_togel = cnt_togel.most_common(1)[0][0] if cnt_togel else 'togel'
    cmd_undi = cnt_undi.most_common(1)[0][0] if cnt_undi else 'undi'
    if cnt_saldo.get('saldo', 0) > 0:
        top_cmd, top_n = cnt_saldo.most_common(1)[0]
        cmd_saldo = top_cmd if (top_cmd != 'saldo' and top_n >= cnt_saldo['saldo'] * 3) else 'saldo'
    else:
        cmd_saldo = cnt_saldo.most_common(1)[0][0] if cnt_saldo else ''
    return {
        'prefix': prefix,
        'cmd_roulette': cmd_rl,
        'cmd_spin': cmd_spin,
        'cmd_bj': cmd_bj,
        'cmd_togel': cmd_togel,
        'cmd_undi': cmd_undi,
        'cmd_saldo': cmd_saldo,
        'sampel': sum(cnt_prefix.values()),
    }


def _resolusi_nama_pemain(kandidat, peta_id, bot_phone='', bot_lid=''):
    raw = _bersihkan_badge_nama(kandidat)
    if not raw:
        return ''
    if raw.lower() == 'botkita':
        return 'BotKita'

    # Cek apakah token cocok dengan nomor/LID bot kita
    digits = _normalisasi_digit(raw)
    bot_p = _normalisasi_digit(bot_phone)
    bot_l = str(bot_lid or '').strip().split('@')[0].split(':')[0]
    if (bot_p and digits and digits == bot_p) or (bot_l and raw == bot_l):
        return 'BotKita'

    # Cocokkan dengan peta identitas chat (phone / lid / jid / nama polos -> nama asli)
    for kunci in (raw, raw.lower(), digits):
        if kunci and kunci in peta_id:
            return _bersihkan_badge_nama(peta_id[kunci]) or peta_id[kunci]
    return raw[:36]


def _atribusi_pemain(
    teks,
    peta_id,
    perintah_terbaru,
    ts_sec,
    *,
    jenis_cocok=(),
    bot_phone='',
    bot_lid='',
    bot_sender_low='',
    izinkan_fallback_umum=False,
):
    """Identifikasi nama pemain pemilik hasil/saldo tanpa membocorkan pemain non-taruhan (/saldo, /daily)."""
    s = _bersihkan_format_wa(teks or '').strip()

    # 1. Label eksplisit (Player: @Budi, Pemain: Andi, User: @628...)
    m_lbl = _POLA_LABEL_PEMAIN.search(s)
    if m_lbl:
        cand = m_lbl.group(1).strip().split('(')[0].strip()
        if cand and cand.lower() not in ('dealer', 'bandar', 'bot', 'kamu', 'anda', 'you'):
            nm = _resolusi_nama_pemain(cand, peta_id, bot_phone=bot_phone, bot_lid=bot_lid)
            if nm and (not bot_sender_low or bot_sender_low not in nm.lower()):
                return nm

    # 2. Inline @mention tunggal di dalam teks bot (jika ada >1 mention berbeda, biar parser multiplayer yang tangani)
    mentions_unik = []
    for m_at in _POLA_MENTION_INLINE.finditer(s):
        tok = m_at.group(1).strip()
        if not tok or tok.lower() in ('all', 'everyone', 'here', 'bot'):
            continue
        nm = _resolusi_nama_pemain(tok, peta_id, bot_phone=bot_phone, bot_lid=bot_lid)
        if nm and (not bot_sender_low or bot_sender_low not in nm.lower()):
            if nm not in mentions_unik:
                mentions_unik.append(nm)
    if len(mentions_unik) == 1:
        return mentions_unik[0]

    # 3. Korelasi ketat dengan perintah pemain terakhir yang JENISNYA COCOK (dalam 120 detik sebelumnya)
    if perintah_terbaru:
        for entri in reversed(perintah_terbaru):
            t_cmd, nm_cmd, jenis_cmd = entri['ts_sec'], entri['pemain'], entri['jenis']
            if ts_sec is not None and t_cmd is not None:
                selisih = ts_sec - t_cmd
                if selisih < -5 or selisih > 120:
                    continue
            if jenis_cocok and jenis_cmd not in jenis_cocok:
                continue
            return nm_cmd

        # Fallback singkat HANYA jika diminta (khusus cek saldo, BUKAN untuk menang/kalah taruhan!)
        if izinkan_fallback_umum:
            for entri in reversed(perintah_terbaru):
                t_cmd, nm_cmd = entri['ts_sec'], entri['pemain']
                if ts_sec is not None and t_cmd is not None:
                    selisih = ts_sec - t_cmd
                    if selisih < -5 or selisih > 45:
                        continue
                return nm_cmd

    return ''


def _ekstrak_blok_pemain_sunday(teks, peta_id=None, *, bot_phone='', bot_lid='', bot_sender_low=''):
    """Ekstrak blok 2-baris per-pemain gaya bot Sunday (`@Ataya: hitam ❌` + `   -5.700  •  Saldo: *0*`).

    Bekerja untuk 1 pemain maupun banyak pemain dalam satu pesan (Roulette, Togel, Slot, Mines, Plinko).
    """
    s = _bersihkan_format_wa(teks or '').strip()
    if not s or '\n' not in s:
        return []

    baris_list = [ln.strip() for ln in s.splitlines() if ln.strip()]
    entri = []
    i = 0
    while i < len(baris_list):
        b = baris_list[i]
        m_at = _POLA_BARIS_AT_SUNDAY.match(b)
        if not m_at:
            i += 1
            continue
        tok = m_at.group(1).strip()
        isi_1 = m_at.group(2).strip()
        if tok.lower() in ('all', 'everyone', 'here', 'bot', 'dealer', 'bandar'):
            i += 1
            continue
        # Abaikan baris kartu Blackjack (`@Ataya: Q♣ 3♥ J♥ (23)`) karena akan diparse oleh parser BJ khusus
        if re.search(r'[♠♥♦♣♤♡♢♧]', isi_1):
            i += 1
            continue
        nm = _resolusi_nama_pemain(tok, peta_id or {}, bot_phone=bot_phone, bot_lid=bot_lid)
        if not nm or (bot_sender_low and bot_sender_low in nm.lower()):
            i += 1
            continue

        baris_gabung = isi_1
        langkah = 1
        # Cek apakah baris berikutnya adalah detail delta/saldo milik pemain ini (tidak diawali @ / Dealer:)
        if i + 1 < len(baris_list):
            nxt = baris_list[i + 1]
            if (
                not _POLA_BARIS_AT_SUNDAY.match(nxt)
                and not re.match(r'^(?:dealer|bandar)\s*:', nxt, re.IGNORECASE)
                and (re.search(r'(?:^|\s)[+\-]\d', nxt) or re.search(r'\bsaldo\b', nxt, re.IGNORECASE))
            ):
                baris_gabung = f'{isi_1}\n{nxt}'
                langkah = 2

        delta_b = ekstrak_delta_koin(baris_gabung, outcome=None)
        saldo_b = ekstrak_saldo_teks(baris_gabung)

        out_b = ''
        if delta_b is not None:
            out_b = 'menang' if delta_b > 0 else ('kalah' if delta_b < 0 else 'seri')
        else:
            ada_w = bool(re.search(r'(?:\b(?:menang|win|won|jackpot|profit|untung)\b|✅|🏆|🎉)', isi_1, re.IGNORECASE))
            ada_l = bool(re.search(r'(?:\b(?:kalah|lose|lost|rugi|hangus|zonk|bust)\b|❌|💀)', isi_1, re.IGNORECASE))
            ada_d = bool(re.search(r'\b(?:seri|draw|push|tie)\b', isi_1, re.IGNORECASE))
            if ada_w and not ada_l:
                out_b = 'menang'
            elif ada_l and not ada_w:
                out_b = 'kalah'
            elif ada_d:
                out_b = 'seri'

        if out_b or saldo_b is not None or delta_b is not None:
            entri.append({
                'pemain': nm,
                'outcome': out_b,
                'delta': delta_b,
                'saldo': saldo_b,
            })
        i += langkah

    return entri


_POLA_NAMA_BARIS_MP = re.compile(
    r'^(?:[•·\-*>]\s*|\d+[.)]\s*|(?:✅|❌|🏆|🎉|💀|🔴|⚫|🟢|🃏|🎯|👤)\s*){0,2}'
    r'([A-Za-z0-9_.-][A-Za-z0-9_ .\-]{0,30}?)'
    r'(?=\s*(?:[:=\-|(]|\b(?:menang|win|won|kalah|lose|lost|seri|draw|push|jackpot|zonk|bust)\b|[+\-]\s*(?:rp\.?\s*|\$\s*)?\d))',
    re.IGNORECASE,
)


def _ekstrak_baris_multiplayer(teks, peta_id, *, nama_dikenal=None, bot_phone='', bot_lid='', bot_sender_low=''):
    """Ekstrak hasil per-pemain dari pesan multiplayer (mendukung blok 2-baris Sunday, @mention, maupun nama polos member)."""
    blok_sunday = _ekstrak_blok_pemain_sunday(
        teks,
        peta_id,
        bot_phone=bot_phone,
        bot_lid=bot_lid,
        bot_sender_low=bot_sender_low,
    )
    if len({x['pemain'] for x in blok_sunday}) >= 2:
        return blok_sunday

    s = _bersihkan_format_wa(teks or '').strip()
    if not s or '\n' not in s:
        return []

    peta_nama_low = {}
    for v in (peta_id or {}).values():
        vs = _bersihkan_badge_nama(v)
        if vs and len(vs) >= 1:
            peta_nama_low[vs.lower()] = vs
    for v in (nama_dikenal or ()):
        vs = _bersihkan_badge_nama(v)
        if vs and len(vs) >= 1:
            peta_nama_low[vs.lower()] = vs

    entri = []
    pemain_terlihat = set()
    for baris in s.splitlines():
        b = baris.strip()
        if not b or _POLA_BARIS_IKLAN_POOL.search(b):
            continue

        nm = ''
        m_at = _POLA_MENTION_INLINE.search(b)
        if m_at:
            tok = m_at.group(1).strip()
            if tok and tok.lower() not in ('all', 'everyone', 'here', 'bot'):
                nm = _resolusi_nama_pemain(tok, peta_id, bot_phone=bot_phone, bot_lid=bot_lid)
        elif peta_nama_low:
            m_nm = _POLA_NAMA_BARIS_MP.match(b)
            if m_nm:
                kand = _bersihkan_badge_nama(m_nm.group(1))
                if kand.lower() in peta_nama_low:
                    nm = peta_nama_low[kand.lower()]

        if not nm or (bot_sender_low and bot_sender_low in nm.lower()):
            continue

        # Cek apakah baris ini punya sinyal menang/kalah/seri atau delta eksplisit
        b_low = b.lower()
        ada_w = bool(re.search(r'(?:\b(?:menang|win|won|jackpot|profit|untung)\b|✅|🏆|🎉|\+(?:rp\.?\s*|\$\s*)?(?!62\d{7,}\b)[1-9]\d*)', b_low))
        ada_l = bool(re.search(r'(?:\b(?:kalah|lose|lost|rugi|hangus|zonk|bust)\b|❌|💀)', b_low))
        ada_d = bool(re.search(r'\b(?:seri|draw|push|tie)\b', b_low))
        out_b = ''
        if ada_w and not ada_l:
            out_b = 'menang'
        elif ada_l and not ada_w:
            out_b = 'kalah'
        elif ada_d:
            out_b = 'seri'

        delta_b = ekstrak_delta_koin(b, outcome=out_b or None)
        if not out_b and delta_b is not None:
            out_b = 'menang' if delta_b > 0 else 'kalah'
        saldo_b = ekstrak_saldo_teks(b)

        if out_b or saldo_b is not None:
            pemain_terlihat.add(nm)
            entri.append({
                'pemain': nm,
                'outcome': out_b,
                'delta': delta_b,
                'saldo': saldo_b,
            })

    # Hanya aktifkan mode multiplayer jika benar-benar ditemukan >= 2 pemain berbeda di pesan ini
    if len(pemain_terlihat) >= 2:
        return entri
    return []


def ekstrak_intel_grup(
    db,
    chat_id,
    *,
    bot_sender='',
    bot_phone='',
    bot_lid='',
    batas=50000,
    izinkan_ai_fallback=True,
):
    """Ekstrak seluruh informasi game grup: bot terdeteksi, prefix, saldo terakhir, rekor saldo (ATH), & pemenang."""
    pesan = db.ambil_pesan_arsip(chat_id, batas=batas, urut='asc')
    peta_id = db.ambil_peta_identitas_chat(chat_id) if hasattr(db, 'ambil_peta_identitas_chat') else {}
    pref = db.baca_pref_game(chat_id) if hasattr(db, 'baca_pref_game') else {}

    nama_member_dikenal = set(_bersihkan_badge_nama(v) for v in peta_id.values() if _bersihkan_badge_nama(v))
    # Perkaya peta identitas dari pesan yang dibaca
    for m in pesan:
        sn = _bersihkan_badge_nama(m.get('sender_name') or '')
        sj = str(m.get('sender_jid') or '').strip()
        if sn:
            nama_member_dikenal.add(sn)
        if sn and sj:
            base = sj.split('@')[0].split(':')[0]
            dig = _normalisasi_digit(base)
            if base and base not in peta_id:
                peta_id[base] = sn
            if dig and dig not in peta_id:
                peta_id[dig] = sn

    bot_info = deteksi_bot_game_dari_pesan(pesan)
    bot_efektif = str(bot_sender or '').strip() or str(pref.get('bot_sender') or '').strip() or bot_info['sender_name']
    bot_low = bot_efektif.lower()
    if bot_efektif:
        nama_member_dikenal.discard(bot_efektif)
        nama_member_dikenal.discard(_bersihkan_badge_nama(bot_efektif))
    prefix_info = deteksi_prefix_game(pesan)
    _pref_allow = {
        'prefix': {'/', '.', '!', '#'},
        'cmd_roulette': {'roulette', 'rolet', 'rl'},
        'cmd_spin': {'spin', 'putar'},
        'cmd_bj': {'bj', 'blackjack'},
        'cmd_togel': {'togel', 'tg', 'tebak', 'tebakangka', 'lotre', 'lottery'},
        'cmd_undi': {'undi', 'draw'},
        'cmd_saldo': {'saldo', 'bal', 'balance', 'koin', 'coins', 'dompet', 'wallet', 'ceksaldo'},
    }
    for k_pref, allow_s in _pref_allow.items():
        val_p = str(pref.get(k_pref) or '').strip()
        val_c = val_p if k_pref == 'prefix' else val_p.lstrip('/.!#').lower()
        if not val_c or val_c not in allow_s:
            continue
        if k_pref == 'cmd_saldo' and prefix_info.get('cmd_saldo') == 'saldo' and val_c in ('bal', 'balance'):
            continue
        prefix_info[k_pref] = val_c

    # Peta kanonik huruf-kecil -> nama tampil agar 'Ataya' & 'ataya' atau 'K 🔥' & 'K 📘' selalu menyatu
    peta_kanonik = {}
    for nm_m in sorted(nama_member_dikenal):
        low_m = nm_m.lower()
        if low_m and low_m not in peta_kanonik:
            peta_kanonik[low_m] = nm_m

    def _kanonik_nama(nm_raw):
        nm_b = _bersihkan_badge_nama(nm_raw)
        if not nm_b:
            return ''
        if nm_b.lower() == 'botkita':
            return 'BotKita'
        low = nm_b.lower()
        if low in peta_kanonik:
            return peta_kanonik[low]
        peta_kanonik[low] = nm_b
        return nm_b

    custom_re_rl = None
    custom_re_bj = None
    custom_re_tg = None
    custom_re_saldo = None
    for k_r, attr in (('regex_roulette', 'rl'), ('regex_bj', 'bj'), ('regex_togel', 'tg'), ('regex_saldo', 'saldo')):
        p_raw = str(pref.get(k_r) or '').strip()
        if p_raw:
            try:
                cre = kompilasi_regex_aman(p_raw)
                if attr == 'rl':
                    custom_re_rl = cre
                elif attr == 'bj':
                    custom_re_bj = cre
                elif attr == 'tg':
                    custom_re_tg = cre
                else:
                    custom_re_saldo = cre
            except ValueError:
                pass

    bot_p_norm = _normalisasi_digit(bot_phone)
    bot_l_norm = str(bot_lid or '').strip().split('@')[0].split(':')[0]

    # Cek apakah grup ini memiliki data `/top` (mis. "🏆 *Paling tajir di grup ini*" atau balasan setelah `/top`):
    # Bila ada, saldo & rekor ATH member diambil KHUSUS dari `/top` agar 100% akurat & konsisten!
    ada_data_top = False
    _last_top_pre_ts = None
    _ada_cmd_top_pre = False
    for m_cek in pesan:
        tx_cek = str(m_cek.get('text') or '').strip()
        if not tx_cek:
            continue
        ts_cek_sec = _ts_ke_detik(str(m_cek.get('ts') or ''))
        mc_pre = _POLA_CMD_GAME_USER.match(tx_cek)
        if mc_pre and '\n' not in tx_cek and len(tx_cek) < 60:
            if mc_pre.group(2).lower() in ('top', 'leaderboard', 'lb'):
                _last_top_pre_ts = ts_cek_sec
                _ada_cmd_top_pre = True
            continue
        if '\n' not in tx_cek:
            continue
        if bot_low:
            ks_cek = f'{m_cek.get("sender_name") or ""} {m_cek.get("sender_jid") or ""}'.lower()
            if bot_low not in ks_cek:
                continue
        dipicu_pre = _ada_cmd_top_pre and (
            ts_cek_sec is None or _last_top_pre_ts is None or (-5 <= (ts_cek_sec - _last_top_pre_ts) <= 30)
        )
        if _ekstrak_saldo_dari_top(
            tx_cek,
            peta_id,
            bot_phone=bot_phone,
            bot_lid=bot_lid,
            bot_sender_low=bot_low,
            dipicu_cmd_top=dipicu_pre,
        ):
            ada_data_top = True
            break

    saldo_per_pemain = {}
    rekor_saldo_per_pemain = {}  # All-Time High (ATH) saldo tertinggi sepanjang arsip per member
    saldo_bot_kita = None
    saldo_bot_kita_cadangan = None

    def _catat_saldo_pemain(nm_s, val_s, ts_str, sumber_str, *, dari_top=False):
        nonlocal saldo_bot_kita, saldo_bot_kita_cadangan
        nm_k = _kanonik_nama(nm_s)
        if not nm_k or val_s is None:
            return
        v_int = max(0, int(val_s))
        entri_s = {'saldo': v_int, 'ts': ts_str, 'sumber': sumber_str}
        if ada_data_top and not dari_top:
            # Mode ketat khusus `/top`: jangan campur saldo dari baris non-/top ke daftar member/ATH!
            # Simpan hanya sebagai cadangan internal untuk Auto-Play bila BotKita tidak masuk 10 besar /top.
            if nm_k == 'BotKita':
                saldo_bot_kita_cadangan = entri_s
            return
        saldo_per_pemain[nm_k] = entri_s
        if nm_k == 'BotKita':
            saldo_bot_kita = entri_s
        prev_ath = rekor_saldo_per_pemain.get(nm_k)
        if prev_ath is None or v_int > prev_ath['saldo']:
            rekor_saldo_per_pemain[nm_k] = {'saldo': v_int, 'ts': ts_str, 'sumber': sumber_str}

    pemain_stats = defaultdict(
        lambda: {
            'ronde': 0,
            'menang': 0,
            'kalah': 0,
            'seri': 0,
            'blackjack': 0,
            'net_koin': 0,
            'streak_aktif': 0,
            'max_win_streak': 0,
            'lose_streak_aktif': 0,
            'max_lose_streak': 0,
            'terakhir_ts': '',
        }
    )
    riwayat = []
    big_wins = []
    perintah_taruhan = []  # KHUSUS perintah taruhan (roulette/bj/togel/slot/mines/plinko/dadu/cf/bet)
    perintah_saldo = []    # KHUSUS perintah cek saldo (/saldo, /bal, /profil, /me)
    tot_rl = 0
    tot_bj = 0
    tot_togel = 0
    tot_slot = 0
    tot_mines = 0
    tot_plinko = 0
    tot_lain = 0

    _NAMA_PLACEHOLDER = frozenset({'pemain', 'player', 'user', 'pengguna', 'anggota', 'unknown', 'anon', 'anonim', 'bot'})

    def _catat_hasil_pemain(nm_p, game_jenis, outcome, detail, delta, saldo_v, ts_str):
        nm_k = _kanonik_nama(nm_p)
        if not nm_k or nm_k.lower() in _NAMA_PLACEHOLDER or not game_jenis or not outcome:
            return
        st = pemain_stats[nm_k]
        st['ronde'] += 1
        st['terakhir_ts'] = ts_str
        if outcome in ('menang', 'blackjack'):
            st['menang'] += 1
            if outcome == 'blackjack':
                st['blackjack'] += 1
            st['streak_aktif'] += 1
            st['lose_streak_aktif'] = 0
            if st['streak_aktif'] > st['max_win_streak']:
                st['max_win_streak'] = st['streak_aktif']
        elif outcome == 'kalah':
            st['kalah'] += 1
            st['streak_aktif'] = 0
            st['lose_streak_aktif'] += 1
            if st['lose_streak_aktif'] > st['max_lose_streak']:
                st['max_lose_streak'] = st['lose_streak_aktif']
        else:
            st['seri'] += 1
        if delta is not None:
            st['net_koin'] += int(delta)
            if delta > 0:
                big_wins.append({
                    'ts': ts_str,
                    'pemain': nm_k,
                    'game': game_jenis,
                    'delta': int(delta),
                    'detail': detail,
                })
        riwayat.append({
            'ts': ts_str,
            'game': game_jenis,
            'pemain': nm_k,
            'hasil': outcome,
            'detail': detail,
            'delta': delta,
            'saldo': saldo_v,
        })

    last_cmd_top_ts = None
    ada_cmd_top = False

    for m in pesan:
        teks = str(m.get('text') or '').strip()
        if not teks:
            continue
        sn = str(m.get('sender_name') or '').strip()
        sj = str(m.get('sender_jid') or '').strip()
        ts = str(m.get('ts') or '')
        ts_sec = _ts_ke_detik(ts)

        # Catat perintah game vs cek saldo secara TERPISAH agar non-pemain tidak pernah ketularan menang!
        mc = _POLA_CMD_GAME_USER.match(teks)
        if mc and '\n' not in teks and len(teks) < 120:
            cmd_w = mc.group(2).lower().replace(' ', '')
            sj_base = sj.split('@')[0].split(':')[0]
            sj_dig = _normalisasi_digit(sj_base)
            is_kita = (
                sn.lower() == 'botkita'
                or (bot_p_norm and sj_dig == bot_p_norm)
                or (bot_l_norm and sj_base == bot_l_norm)
            )
            nm_pelaku = 'BotKita' if is_kita else (_kanonik_nama(sn) or sj_base)

            if cmd_w in ('top', 'leaderboard', 'lb'):
                last_cmd_top_ts = ts_sec
                ada_cmd_top = True
            elif not nm_pelaku or nm_pelaku.lower() in _NAMA_PLACEHOLDER:
                continue
            elif cmd_w in ('roulette', 'rolet', 'rl'):
                perintah_taruhan.append({'ts_sec': ts_sec, 'pemain': nm_pelaku, 'jenis': 'roulette'})
                del perintah_taruhan[:-12]
            elif cmd_w in ('bj', 'blackjack', 'hit', 'stand', 'double', 'dbl'):
                perintah_taruhan.append({'ts_sec': ts_sec, 'pemain': nm_pelaku, 'jenis': 'blackjack'})
                del perintah_taruhan[:-12]
            elif cmd_w in ('togel', 'tg', 'tebak', 'tebakangka', 'guess', 'guessnum', 'guessnumber', 'lotre', 'lottery'):
                perintah_taruhan.append({'ts_sec': ts_sec, 'pemain': nm_pelaku, 'jenis': 'togel'})
                del perintah_taruhan[:-12]
            elif cmd_w in ('slot', 'slots'):
                perintah_taruhan.append({'ts_sec': ts_sec, 'pemain': nm_pelaku, 'jenis': 'slot'})
                del perintah_taruhan[:-12]
            elif cmd_w in ('mine', 'mines'):
                perintah_taruhan.append({'ts_sec': ts_sec, 'pemain': nm_pelaku, 'jenis': 'mines'})
                del perintah_taruhan[:-12]
            elif cmd_w == 'plinko':
                perintah_taruhan.append({'ts_sec': ts_sec, 'pemain': nm_pelaku, 'jenis': 'plinko'})
                del perintah_taruhan[:-12]
            elif cmd_w in ('dadu', 'dice', 'coinflip', 'cf', 'flip', 'judi', 'bet'):
                perintah_taruhan.append({'ts_sec': ts_sec, 'pemain': nm_pelaku, 'jenis': 'umum'})
                del perintah_taruhan[:-12]
            elif cmd_w in ('saldo', 'bal', 'balance', 'uang', 'koin', 'coin', 'coins', 'dompet', 'wallet', 'profil', 'profile', 'me', 'ceksaldo'):
                perintah_saldo.append({'ts_sec': ts_sec, 'pemain': nm_pelaku, 'jenis': 'saldo'})
                del perintah_saldo[:-10]
            # Perintah /spin, /undi, /top, /daily, /work, /claim, /transfer sengaja TIDAK masuk perintah_taruhan!
            continue

        # Filter ketat pesan dari bot game (jika bot terdeteksi/ditentukan)
        if bot_low:
            kand_sender = f'{sn} {sj}'.lower()
            if bot_low not in kand_sender:
                continue

        # 1. Ekstrak saldo & rekor ATH dari `/top` SEBELUM filter `_POLA_PESAN_NON_HASIL`!
        dipicu_top = ada_cmd_top and (
            ts_sec is None or last_cmd_top_ts is None or (-5 <= (ts_sec - last_cmd_top_ts) <= 30)
        )
        entri_top = _ekstrak_saldo_dari_top(
            teks,
            peta_id,
            bot_phone=bot_phone,
            bot_lid=bot_lid,
            bot_sender_low=bot_low,
            dipicu_cmd_top=dipicu_top,
        )
        if entri_top:
            for item_top in entri_top:
                _catat_saldo_pemain(item_top['pemain'], item_top['saldo'], ts, '/top', dari_top=True)
            continue

        # 2. Abaikan pesan leaderboard lain / bantuan / menu / lobby menunggu /spin atau /undi agar tidak jadi profit hantu!
        if _POLA_PESAN_NON_HASIL.search(teks) or deteksi_lobby_roulette(teks) or deteksi_lobby_togel(teks):
            continue

        # 3. Cek hasil Roulette, Blackjack, Togel, atau game tambahan Sunday (Slot, Mines, Plinko)
        rec_rl = _ekstrak_ronde_roulette(teks)
        if rec_rl is None and custom_re_rl is not None:
            rec_rl = _ekstrak_ronde_roulette(teks, custom_re=custom_re_rl)
        rec_bj = None if rec_rl is not None else _ekstrak_ronde_blackjack(teks)
        if rec_rl is None and rec_bj is None and custom_re_bj is not None:
            rec_bj = _ekstrak_ronde_blackjack(teks, custom_re=custom_re_bj)
        rec_tg = None if (rec_rl is not None or rec_bj is not None) else _ekstrak_ronde_togel(teks)
        if rec_rl is None and rec_bj is None and rec_tg is None and custom_re_tg is not None:
            rec_tg = _ekstrak_ronde_togel(teks, custom_re=custom_re_tg)
        game_tambahan = ''
        if rec_rl is None and rec_bj is None and rec_tg is None:
            game_tambahan = _deteksi_game_tambahan_sunday(teks)

        saldo_val = ekstrak_saldo_teks(teks)
        if saldo_val is None and custom_re_saldo is not None:
            ms_c = custom_re_saldo.search(teks)
            if ms_c:
                grp = ms_c.group(1) if ms_c.lastindex and ms_c.lastindex >= 1 else ms_c.group(0)
                saldo_val = parse_nominal_koin(grp)

        # 4. Tangani blok 2-baris gaya bot Sunday (`@Ataya: ...` + `   ±delta • Saldo: *X*`) untuk 1 maupun banyak pemain!
        blok_sunday = _ekstrak_blok_pemain_sunday(
            teks,
            peta_id,
            bot_phone=bot_phone,
            bot_lid=bot_lid,
            bot_sender_low=bot_low,
        )
        if blok_sunday and (rec_rl is not None or rec_tg is not None or bool(game_tambahan)):
            if rec_rl is not None:
                tot_rl += 1
                g_sb = 'Roulette'
                em = '🟢' if rec_rl['warna'] == 'Hijau' else ('🔴' if rec_rl['warna'] == 'Merah' else '⚫')
                det_sb = f'{em} {rec_rl["angka"]}' if rec_rl.get('angka') is not None else f'{em} {rec_rl["warna"]}'
            elif rec_tg is not None:
                tot_togel += 1
                g_sb = 'Togel'
                det_sb = f'🎯 {rec_tg["angka_str"]}'
            else:
                g_sb = game_tambahan
                if g_sb == 'Slot':
                    tot_slot += 1
                elif g_sb == 'Mines':
                    tot_mines += 1
                else:
                    tot_plinko += 1
                det_sb = ''
            for item_sb in blok_sunday:
                if item_sb['saldo'] is not None:
                    _catat_saldo_pemain(item_sb['pemain'], item_sb['saldo'], ts, g_sb)
                if item_sb['outcome']:
                    _catat_hasil_pemain(
                        item_sb['pemain'],
                        g_sb,
                        item_sb['outcome'],
                        det_sb,
                        item_sb['delta'],
                        item_sb['saldo'],
                        ts,
                    )
            continue

        # 5. Tangani hasil MULTIPLAYER generik (banyak baris pemain di 1 pesan) secara terpisah per pemain!
        baris_mp = _ekstrak_baris_multiplayer(
            teks,
            peta_id,
            nama_dikenal=nama_member_dikenal,
            bot_phone=bot_phone,
            bot_lid=bot_lid,
            bot_sender_low=bot_low,
        )
        if baris_mp and (rec_rl is not None or rec_tg is not None or rec_bj is not None or bool(game_tambahan)):
            if rec_rl is not None:
                tot_rl += 1
                g_mp = 'Roulette'
                em = '🟢' if rec_rl['warna'] == 'Hijau' else ('🔴' if rec_rl['warna'] == 'Merah' else '⚫')
                det_mp = f'{em} {rec_rl["angka"]}' if rec_rl.get('angka') is not None else f'{em} {rec_rl["warna"]}'
            elif rec_tg is not None:
                tot_togel += 1
                g_mp = 'Togel'
                det_mp = f'🎯 {rec_tg["angka_str"]}'
            elif rec_bj is not None:
                tot_bj += 1
                g_mp = 'Blackjack'
                det_mp = ''
            else:
                g_mp = game_tambahan
                if g_mp == 'Slot':
                    tot_slot += 1
                elif g_mp == 'Mines':
                    tot_mines += 1
                else:
                    tot_plinko += 1
                det_mp = ''
            for item_mp in baris_mp:
                if item_mp['saldo'] is not None:
                    _catat_saldo_pemain(item_mp['pemain'], item_mp['saldo'], ts, g_mp)
                if item_mp['outcome']:
                    _catat_hasil_pemain(
                        item_mp['pemain'],
                        g_mp,
                        item_mp['outcome'],
                        det_mp,
                        item_mp['delta'],
                        item_mp['saldo'],
                        ts,
                    )
            continue

        game_jenis = ''
        outcome = ''
        detail = ''
        pemain_eks = ''

        if rec_rl is not None:
            tot_rl += 1
            game_jenis = 'Roulette'
            if rec_rl.get('menang') is True:
                outcome = 'menang'
            elif rec_rl.get('menang') is False:
                outcome = 'kalah'
            em = '🟢' if rec_rl['warna'] == 'Hijau' else ('🔴' if rec_rl['warna'] == 'Merah' else '⚫')
            detail = f'{em} {rec_rl["angka"]}' if rec_rl.get('angka') is not None else f'{em} {rec_rl["warna"]}'
            pemain_eks = _atribusi_pemain(
                teks,
                peta_id,
                perintah_taruhan,
                ts_sec,
                jenis_cocok=('roulette',),
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                bot_sender_low=bot_low,
            )
        elif rec_bj is not None:
            tot_bj += 1
            game_jenis = 'Blackjack'
            outcome = rec_bj['hasil']
            if rec_bj.get('skor_player') is not None and rec_bj.get('skor_dealer') is not None:
                detail = f'{rec_bj["skor_player"]} vs {rec_bj["skor_dealer"]}'
            elif rec_bj.get('dealer_bust'):
                detail = 'Dealer Bust'
            elif rec_bj.get('player_bust'):
                detail = 'Bust'
            if rec_bj.get('pemain'):
                pemain_eks = _resolusi_nama_pemain(rec_bj['pemain'], peta_id, bot_phone=bot_phone, bot_lid=bot_lid)
            if not pemain_eks:
                pemain_eks = _atribusi_pemain(
                    teks,
                    peta_id,
                    perintah_taruhan,
                    ts_sec,
                    jenis_cocok=('blackjack',),
                    bot_phone=bot_phone,
                    bot_lid=bot_lid,
                    bot_sender_low=bot_low,
                )
        elif rec_tg is not None:
            tot_togel += 1
            game_jenis = 'Togel'
            if rec_tg.get('menang') is True:
                outcome = 'menang'
            elif rec_tg.get('menang') is False:
                outcome = 'kalah'
            detail = f'🎯 {rec_tg["angka_str"]}'
            pemain_eks = _atribusi_pemain(
                teks,
                peta_id,
                perintah_taruhan,
                ts_sec,
                jenis_cocok=('togel',),
                bot_phone=bot_phone,
                bot_lid=bot_lid,
                bot_sender_low=bot_low,
            )
        elif game_tambahan:
            delta_t = ekstrak_delta_koin(teks, outcome=None)
            wl_t = _deteksi_menang_kalah_umum(_bersihkan_format_wa(teks))
            out_t = ''
            if delta_t is not None:
                out_t = 'menang' if delta_t > 0 else ('kalah' if delta_t < 0 else 'seri')
            elif wl_t is not None:
                out_t = 'menang' if wl_t else 'kalah'
            if out_t:
                pemain_eks = _atribusi_pemain(
                    teks,
                    peta_id,
                    perintah_taruhan,
                    ts_sec,
                    jenis_cocok=(game_tambahan.lower(), 'umum'),
                    bot_phone=bot_phone,
                    bot_lid=bot_lid,
                    bot_sender_low=bot_low,
                )
                if pemain_eks:
                    game_jenis = game_tambahan
                    outcome = out_t
                    if game_tambahan == 'Slot':
                        tot_slot += 1
                    elif game_tambahan == 'Mines':
                        tot_mines += 1
                    else:
                        tot_plinko += 1
        else:
            # Bukan Roulette/BJ/Togel/Slot/Mines/Plinko: hanya proses pesan saldo/game umum jika pengirim adalah bot game!
            if not bot_low:
                continue
            if saldo_val is not None and _POLA_KONTEKS_GAME_UMUM.search(teks):
                gabung_cmd = sorted(
                    perintah_saldo + perintah_taruhan,
                    key=lambda e: (e['ts_sec'] if e.get('ts_sec') is not None else -1.0),
                )
                pemain_eks = _atribusi_pemain(
                    teks,
                    peta_id,
                    gabung_cmd,
                    ts_sec,
                    jenis_cocok=('saldo',),
                    bot_phone=bot_phone,
                    bot_lid=bot_lid,
                    bot_sender_low=bot_low,
                    izinkan_fallback_umum=True,
                )
            if not _POLA_NON_GAME_WIN.search(teks):
                wl_umum = _deteksi_menang_kalah_umum(_bersihkan_format_wa(teks))
                delta_cek = ekstrak_delta_koin(teks, outcome='menang' if wl_umum is True else ('kalah' if wl_umum is False else None))
                if wl_umum is not None and delta_cek is not None and _POLA_KONTEKS_GAME_UMUM.search(teks):
                    pemain_tar = _atribusi_pemain(
                        teks,
                        peta_id,
                        perintah_taruhan,
                        ts_sec,
                        jenis_cocok=('umum', 'slot', 'mines', 'plinko', 'roulette', 'blackjack', 'togel'),
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                        bot_sender_low=bot_low,
                    )
                    if pemain_tar:
                        tot_lain += 1
                        game_jenis = 'Game'
                        outcome = 'menang' if wl_umum else 'kalah'
                        pemain_eks = pemain_tar

        # Simpan pembaruan saldo terbaru & rekor tertinggi (ATH) jika pemain teridentifikasi jelas
        if saldo_val is not None and pemain_eks:
            _catat_saldo_pemain(pemain_eks, saldo_val, ts, game_jenis or 'Cek Saldo')

        # Catat statistik pemenang/kalah & riwayat HANYA jika pemain asli teridentifikasi (jangan pernah buat pemain palsu "Pemain"!)
        if game_jenis and outcome and pemain_eks:
            delta = ekstrak_delta_koin(teks, outcome=outcome)
            _catat_hasil_pemain(pemain_eks, game_jenis, outcome, detail, delta, saldo_val, ts)

    if saldo_bot_kita is None and saldo_bot_kita_cadangan is not None:
        saldo_bot_kita = saldo_bot_kita_cadangan

    # Fallback AI ringan HANYA jika regex lokal 0 hasil sama sekali namun ada chat & AI key aktif
    sumber_ai = ''
    if izinkan_ai_fallback and pesan and not saldo_per_pemain and not riwayat and ai_parser_tersedia():
        ai_res = ekstrak_intel_batch_ai(pesan[-35:])
        if ai_res:
            sumber_ai = ai_res.get('ai_provider') or 'ai'
            if not bot_efektif and ai_res.get('bot_sender'):
                bot_efektif = ai_res['bot_sender']
            for item in ai_res.get('saldo_pemain') or []:
                nm_s = _resolusi_nama_pemain(item['nama'], peta_id, bot_phone=bot_phone, bot_lid=bot_lid) or item['nama']
                _catat_saldo_pemain(nm_s, item['saldo'], str(pesan[-1].get('ts') or ''), f'AI ({sumber_ai})')
            for ev in ai_res.get('hasil_terakhir') or []:
                nm_p = _resolusi_nama_pemain(ev['pemain'], peta_id, bot_phone=bot_phone, bot_lid=bot_lid) or ev['pemain']
                _catat_hasil_pemain(
                    nm_p,
                    ev.get('game') or 'Game',
                    ev['hasil'],
                    ev.get('detail') or '',
                    ev.get('delta'),
                    saldo_per_pemain.get(_kanonik_nama(nm_p), {}).get('saldo'),
                    str(pesan[-1].get('ts') or ''),
                )

    # Susun leaderboard pemenang terurut (terbanyak menang, lalu net koin, lalu total ronde)
    leaderboard = []
    for nm, st in pemain_stats.items():
        decided = st['menang'] + st['kalah']
        wr = (st['menang'] / decided * 100.0) if decided > 0 else 0.0
        sal_p = saldo_per_pemain.get(nm, {}).get('saldo')
        rekor_p = rekor_saldo_per_pemain.get(nm, {}).get('saldo')
        leaderboard.append({
            'nama': nm,
            **st,
            'wr': wr,
            'saldo': sal_p,
            'rekor_saldo': rekor_p,
        })
    leaderboard.sort(key=lambda x: (-x['menang'], -x['net_koin'], -x['ronde'], x['nama'].lower()))

    # Susun Top Winrate (WR) Tertinggi: prioritaskan pemain dengan >= 5 ronde penentuan (menang+kalah)
    # agar pemain yang baru main 1x menang (100%) tidak mendominasi pemain aktif; fallback >= 1 ronde jika belum ada.
    kandidat_wr_5 = [p for p in leaderboard if (p['menang'] + p['kalah']) >= 5]
    if kandidat_wr_5:
        min_ronde_wr = 5
        top_wr = list(kandidat_wr_5)
    else:
        min_ronde_wr = 1
        top_wr = [p for p in leaderboard if (p['menang'] + p['kalah']) >= 1]
    top_wr.sort(key=lambda x: (-x['wr'], -x['menang'], -(x['menang'] + x['kalah']), -x['net_koin'], x['nama'].lower()))

    # Susun Rekor Win Streak, Rekor Lose Streak, & Streak Saat Ini (Aktif)
    top_win_streak = [p for p in leaderboard if p.get('max_win_streak', 0) >= 1]
    top_win_streak.sort(key=lambda x: (-x['max_win_streak'], -x['streak_aktif'], -x['menang'], x['nama'].lower()))

    top_lose_streak = [p for p in leaderboard if p.get('max_lose_streak', 0) >= 1]
    top_lose_streak.sort(key=lambda x: (-x['max_lose_streak'], -x['lose_streak_aktif'], -x['kalah'], x['nama'].lower()))

    streak_aktif_teratas = [
        p for p in leaderboard if p.get('streak_aktif', 0) >= 2 or p.get('lose_streak_aktif', 0) >= 2
    ]
    if not streak_aktif_teratas:
        streak_aktif_teratas = [
            p for p in leaderboard if p.get('streak_aktif', 0) >= 1 or p.get('lose_streak_aktif', 0) >= 1
        ]
    streak_aktif_teratas.sort(
        key=lambda x: (-max(x.get('streak_aktif', 0), x.get('lose_streak_aktif', 0)), -x.get('streak_aktif', 0), x['nama'].lower())
    )

    # Susun Top Rekor Saldo Tertinggi (All-Time High) semua member di grup
    top_rekor_saldo = []
    for nm, ath in rekor_saldo_per_pemain.items():
        kini_info = saldo_per_pemain.get(nm) or ath
        top_rekor_saldo.append({
            'nama': nm,
            'rekor_saldo': int(ath['saldo']),
            'rekor_ts': ath.get('ts') or '',
            'rekor_sumber': ath.get('sumber') or 'Cek Saldo',
            'saldo_terakhir': int(kini_info['saldo']),
            'terakhir_ts': kini_info.get('ts') or '',
        })
    top_rekor_saldo.sort(key=lambda x: (-x['rekor_saldo'], -x['saldo_terakhir'], x['nama'].lower()))

    big_wins.sort(key=lambda x: (-x['delta'], x['ts']))

    return {
        'total_pesan': len(pesan),
        'bot_terdeteksi': bot_efektif,
        'bot_info': bot_info,
        'prefix_info': prefix_info,
        'pref': pref,
        'sumber_saldo_mode': 'top' if ada_data_top else 'umum',
        'saldo_per_pemain': saldo_per_pemain,
        'rekor_saldo_per_pemain': rekor_saldo_per_pemain,
        'top_rekor_saldo': top_rekor_saldo,
        'saldo_bot_kita': saldo_bot_kita,
        'leaderboard': leaderboard,
        'top_wr': top_wr,
        'min_ronde_wr': min_ronde_wr,
        'top_win_streak': top_win_streak,
        'top_lose_streak': top_lose_streak,
        'streak_aktif_teratas': streak_aktif_teratas,
        'riwayat_terbaru': riwayat[-20:],
        'kemenangan_terbesar': big_wins[:5],
        'total_ronde_roulette': tot_rl,
        'total_ronde_bj': tot_bj,
        'total_ronde_togel': tot_togel,
        'total_ronde_slot': tot_slot,
        'total_ronde_mines': tot_mines,
        'total_ronde_plinko': tot_plinko,
        'total_ronde_lain': tot_lain,
        'sumber_ai': sumber_ai,
    }


def _fmt_waktu_singkat(ts):
    s = str(ts or '')
    if len(s) >= 16:
        return s[5:16].replace('T', ' ')
    return s or '-'


def format_saldo_grup(intel, label_chat, filter_nama=''):
    """Format laporan `/gm saldo [nama]` (saldo terakhir + rekor tertinggi per member)."""
    semua = intel.get('saldo_per_pemain') or {}
    rekor_map = intel.get('rekor_saldo_per_pemain') or {}
    if not semua:
        bot_nm = intel.get('bot_terdeteksi') or '(belum terdeteksi)'
        return (
            f'💰 *Info Saldo Grup: {label_chat}*\n'
            f'Belum ada angka saldo/koin yang terekam dari {intel.get("total_pesan", 0):,} pesan (bot: {bot_nm}).\n'
            f'_Tips: ketik `/top` (atau `/saldo`) di grup agar bot mencatat saldo seluruh member secara otomatis._'
        )

    q = str(filter_nama or '').strip().lower()
    items = list(semua.items())
    if q:
        items = [(k, v) for k, v in items if q in k.lower()]
        if not items:
            return f'ℹ️ Tidak ditemukan data saldo untuk pemain "{filter_nama}" di {label_chat}.'

    items.sort(key=lambda kv: (kv[0] != 'BotKita', -kv[1]['saldo']))
    mode_s = ' · Sumber: khusus `/top`' if intel.get('sumber_saldo_mode') == 'top' else ''
    baris = [
        f'💰 *Saldo Terakhir Pemain — {label_chat}*',
        f'_Bot game terdeteksi: {intel.get("bot_terdeteksi") or "otomatis"} · {intel.get("total_pesan", 0):,} pesan dipindai{mode_s}_',
        '',
    ]
    for nm, info in items[:15]:
        ikon = '🤖 ' if nm == 'BotKita' else '• '
        ath = rekor_map.get(nm)
        ath_s = f' · Rekor: *{ath["saldo"]:,}*' if (ath and ath['saldo'] > info['saldo']) else ''
        baris.append(f'{ikon}*{nm}*: {info["saldo"]:,}{ath_s} _({_fmt_waktu_singkat(info["ts"])} · {info["sumber"]})_')
    baris.append('')
    baris.append('_Lihat papan puncak sepanjang masa: ketik `/gm rekor`_')
    return '\n'.join(baris)


def format_rekor_saldo_grup(intel, label_chat, limit=15, filter_nama=''):
    """Format laporan `/gm rekor [n|nama]` — Top Rekor Saldo Tertinggi (ATH) semua member grup."""
    daftar = list(intel.get('top_rekor_saldo') or [])
    if not daftar:
        bot_nm = intel.get('bot_terdeteksi') or '(belum terdeteksi)'
        return (
            f'👑 *Top Rekor Saldo Tertinggi (ATH) — {label_chat}*\n'
            f'Belum ada catatan saldo member dari {intel.get("total_pesan", 0):,} pesan (bot: {bot_nm}).\n'
            f'_Tips: jalankan `/top` di grup untuk merekam papan saldo member._'
        )

    q = str(filter_nama or '').strip().lower()
    if q:
        daftar = [x for x in daftar if q in x['nama'].lower()]
        if not daftar:
            return f'ℹ️ Tidak ditemukan rekor saldo untuk pemain "{filter_nama}" di {label_chat}.'

    n_tampil = max(1, min(30, int(limit or 15)))
    medali = {1: '🥇', 2: '🥈', 3: '🥉'}
    mode_s = ' · Sumber: khusus `/top`' if intel.get('sumber_saldo_mode') == 'top' else ''
    baris = [
        f'👑 *Top Rekor Saldo Tertinggi (ATH) — {label_chat}*',
        f'_Sepanjang arsip ({intel.get("total_pesan", 0):,} pesan · {len(daftar)} member tercatat · Bot: {intel.get("bot_terdeteksi") or "otomatis"}{mode_s})_',
        '',
    ]
    for idx, item in enumerate(daftar[:n_tampil], 1):
        prefix_rank = medali.get(idx, f'{idx}.')
        nm = item['nama']
        ath = item['rekor_saldo']
        kini = item['saldo_terakhir']
        status_kini = '🔥 _ATH aktif_' if (kini == ath and ath > 0) else f'Kini: {kini:,}'
        baris.append(
            f'{prefix_rank} *{nm}* — *{ath:,}* _({_fmt_waktu_singkat(item["rekor_ts"])} · {item["rekor_sumber"]})_ | {status_kini}'
        )
    return '\n'.join(baris)


def format_wr_grup(intel, label_chat, limit=15, filter_nama='', min_ronde=None):
    """Format laporan `/gm wr [n|nama]` — Top Winrate (WR) Tertinggi member grup."""
    lb = list(intel.get('leaderboard') or [])
    q = str(filter_nama or '').strip().lower()
    if min_ronde is not None:
        min_r = max(1, int(min_ronde))
        daftar = [p for p in lb if (p['menang'] + p['kalah']) >= min_r]
        daftar.sort(key=lambda x: (-x['wr'], -x['menang'], -(x['menang'] + x['kalah']), -x['net_koin'], x['nama'].lower()))
    elif q:
        # Saat mencari nama spesifik, tampilkan meski baru main < 5 ronde
        min_r = 1
        daftar = [p for p in lb if (p['menang'] + p['kalah']) >= 1 and q in p['nama'].lower()]
        daftar.sort(key=lambda x: (-x['wr'], -x['menang'], -(x['menang'] + x['kalah']), -x['net_koin'], x['nama'].lower()))
    else:
        min_r = int(intel.get('min_ronde_wr') or 1)
        daftar = list(intel.get('top_wr') or [])

    if q and min_ronde is not None:
        daftar = [p for p in daftar if q in p['nama'].lower()]

    if not daftar:
        if q:
            return f'ℹ️ Tidak ditemukan data Winrate untuk pemain "{filter_nama}" di {label_chat}.'
        return (
            f'🎯 *Top Winrate (WR) Tertinggi — {label_chat}*\n'
            f'Belum ada catatan ronde menang/kalah yang memenuhi syarat (min {min_r} ronde) '
            f'dari {intel.get("total_pesan", 0):,} pesan.'
        )

    n_tampil = max(1, min(30, int(limit or 15)))
    medali = {1: '🥇', 2: '🥈', 3: '🥉'}
    syarat_s = f' · Syarat min {min_r} ronde' if min_r > 1 else ''
    baris = [
        f'🎯 *Top Winrate (WR) Tertinggi — {label_chat}*',
        f'_Ronde terdeteksi: {_ringkas_hitungan_ronde(intel)}{syarat_s}_',
        '',
    ]
    for idx, p in enumerate(daftar[:n_tampil], 1):
        rk = medali.get(idx, f'{idx}.')
        net_s = f' | Net {p["net_koin"]:+,}' if p['net_koin'] != 0 else ''
        st_s = f' | Best 🔥{p["max_win_streak"]}x' if p.get('max_win_streak', 0) >= 2 else ''
        baris.append(
            f'{rk} *{p["nama"]}* — *{p["wr"]:.1f}%* (W:{p["menang"]} L:{p["kalah"]}'
            + (f' D:{p["seri"]}' if p['seri'] else '')
            + f'{net_s}{st_s})'
        )
    if min_r > 1 and not q:
        baris.append('')
        baris.append('_Ingin lihat semua termasuk yang <5 ronde? Ketik `/gm wr min=1`_')
    return '\n'.join(baris)


def _label_streak_aktif(p):
    ws = int(p.get('streak_aktif') or 0)
    ls = int(p.get('lose_streak_aktif') or 0)
    if ws >= 1:
        return f'🔥 W:{ws}x'
    if ls >= 1:
        return f'💀 L:{ls}x'
    return 'netral'


def format_streak_grup(intel, label_chat, limit=10, filter_nama=''):
    """Format laporan `/gm streak [n|nama]` — Rekor Win Streak, Rekor Lose Streak, & Streak Saat Ini."""
    lb = list(intel.get('leaderboard') or [])
    if not lb:
        return (
            f'🔥 *Rekor & Streak Saat Ini — {label_chat}*\n'
            f'Belum ada catatan ronde menang/kalah dari {intel.get("total_pesan", 0):,} pesan.'
        )

    q = str(filter_nama or '').strip().lower()
    if q:
        cocok = [p for p in lb if q in p['nama'].lower()]
        if not cocok:
            return f'ℹ️ Tidak ditemukan data streak untuk pemain "{filter_nama}" di {label_chat}.'
        baris = [f'🔥 *Rekor & Streak Pemain — {label_chat}*']
        for p in cocok[:10]:
            baris.append(
                f'• *{p["nama"]}* — Saat ini: *{_label_streak_aktif(p)}* | '
                f'Rekor Win: *🔥{p.get("max_win_streak", 0)}x* · Rekor Lose: *💀{p.get("max_lose_streak", 0)}x* '
                f'_(W:{p["menang"]} L:{p["kalah"]})_'
            )
        return '\n'.join(baris)

    n_tampil = max(1, min(20, int(limit or 10)))
    medali = {1: '🥇', 2: '🥈', 3: '🥉'}
    baris = [
        f'🔥 *Rekor Win/Lose Streak & Streak Saat Ini — {label_chat}*',
        f'_Ronde terdeteksi: {_ringkas_hitungan_ronde(intel)}_',
    ]

    aktif = intel.get('streak_aktif_teratas') or []
    if aktif:
        baris.append('')
        baris.append('⚡ *Streak Saat Ini (Aktif):*')
        for p in aktif[:min(8, n_tampil)]:
            ws = int(p.get('streak_aktif') or 0)
            ls = int(p.get('lose_streak_aktif') or 0)
            if ws >= 1:
                tag_a = f'🔥 *Win Streak {ws}x*'
            else:
                tag_a = f'💀 *Lose Streak {ls}x*'
            baris.append(
                f'• *{p["nama"]}* — {tag_a} _(Rekor W:{p.get("max_win_streak", 0)}x · L:{p.get("max_lose_streak", 0)}x)_'
            )

    top_ws = intel.get('top_win_streak') or []
    if top_ws:
        baris.append('')
        baris.append('🔥 *Rekor Win Streak Terpanjang:*')
        for idx, p in enumerate(top_ws[:n_tampil], 1):
            rk = medali.get(idx, f'{idx}.')
            baris.append(
                f'{rk} *{p["nama"]}* — *{p["max_win_streak"]}x* menang beruntun '
                f'_(Saat ini: {_label_streak_aktif(p)} · W:{p["menang"]} L:{p["kalah"]})_'
            )

    top_ls = intel.get('top_lose_streak') or []
    if top_ls:
        baris.append('')
        baris.append('💀 *Rekor Lose Streak Terpanjang:*')
        for idx, p in enumerate(top_ls[:n_tampil], 1):
            rk = medali.get(idx, f'{idx}.')
            baris.append(
                f'{rk} *{p["nama"]}* — *{p["max_lose_streak"]}x* kalah beruntun '
                f'_(Saat ini: {_label_streak_aktif(p)} · W:{p["menang"]} L:{p["kalah"]})_'
            )

    return '\n'.join(baris)


def _ringkas_hitungan_ronde(intel):
    bag = [
        f'Roulette {intel.get("total_ronde_roulette", 0):,}',
        f'BJ {intel.get("total_ronde_bj", 0):,}',
    ]
    if intel.get('total_ronde_togel'):
        bag.append(f'Togel {intel["total_ronde_togel"]:,}')
    if intel.get('total_ronde_slot'):
        bag.append(f'Slot {intel["total_ronde_slot"]:,}')
    if intel.get('total_ronde_mines'):
        bag.append(f'Mines {intel["total_ronde_mines"]:,}')
    if intel.get('total_ronde_plinko'):
        bag.append(f'Plinko {intel["total_ronde_plinko"]:,}')
    if intel.get('total_ronde_lain'):
        bag.append(f'Lainnya {intel["total_ronde_lain"]:,}')
    return ' · '.join(bag)


def format_pemenang_grup(intel, label_chat, limit=10):
    """Format laporan `/gm menang [n]` (leaderboard pemenang + WR tertinggi + rekor streak + hasil terbaru + big win)."""
    lb = intel.get('leaderboard') or []
    riw = intel.get('riwayat_terbaru') or []
    if not lb and not riw:
        return (
            f'🏆 *Pemenang & Leaderboard — {label_chat}*\n'
            f'Belum ada hasil menang/kalah yang terekam dari {intel.get("total_pesan", 0):,} pesan.'
        )

    baris = [
        f'🏆 *Pemenang & Leaderboard — {label_chat}*',
        f'_Ronde terdeteksi: {_ringkas_hitungan_ronde(intel)}_',
    ]
    if lb:
        baris.append('')
        baris.append('*Top Pemain:*')
        for idx, p in enumerate(lb[:8], 1):
            net_s = f' | Net {p["net_koin"]:+,}' if p['net_koin'] != 0 else ''
            sal_s = f' | Saldo {p["saldo"]:,}' if p['saldo'] is not None else ''
            if p.get('streak_aktif', 0) >= 2:
                st_s = f' | 🔥{p["streak_aktif"]}x'
            elif p.get('lose_streak_aktif', 0) >= 2:
                st_s = f' | 💀{p["lose_streak_aktif"]}x'
            else:
                st_s = ''
            baris.append(
                f'{idx}. *{p["nama"]}* — W:{p["menang"]} L:{p["kalah"]}'
                + (f' D:{p["seri"]}' if p['seri'] else '')
                + f' (WR {p["wr"]:.1f}%{net_s}{sal_s}{st_s})'
            )

    top_wr = intel.get('top_wr') or []
    if top_wr:
        min_r = int(intel.get('min_ronde_wr') or 1)
        min_lbl = f' *(min {min_r} ronde)*' if min_r > 1 else ''
        medali = {1: '🥇', 2: '🥈', 3: '🥉'}
        baris.append('')
        baris.append(f'🎯 *WR Tertinggi{min_lbl}:*')
        for idx, p in enumerate(top_wr[:5], 1):
            rk = medali.get(idx, f'{idx}.')
            net_s = f' | Net {p["net_koin"]:+,}' if p['net_koin'] != 0 else ''
            baris.append(f'{rk} *{p["nama"]}* — *{p["wr"]:.1f}%* (W:{p["menang"]} L:{p["kalah"]}{net_s})')

    top_ws = intel.get('top_win_streak') or []
    top_ls = intel.get('top_lose_streak') or []
    if top_ws or top_ls:
        baris.append('')
        baris.append('🔥 *Rekor Streak:*')
        if top_ws:
            w0 = top_ws[0]
            baris.append(f'• Win Streak Terpanjang: *{w0["nama"]}* ({w0["max_win_streak"]}x · kini {_label_streak_aktif(w0)})')
        if top_ls:
            l0 = top_ls[0]
            baris.append(f'• Lose Streak Terpanjang: *{l0["nama"]}* ({l0["max_lose_streak"]}x · kini {_label_streak_aktif(l0)})')

    bw = intel.get('kemenangan_terbesar') or []
    if bw:
        baris.append('')
        baris.append('*Kemenangan Terbesar:*')
        for w in bw[:3]:
            det = f' ({w["detail"]})' if w.get('detail') else ''
            baris.append(f'• *{w["pemain"]}* +{w["delta"]:,} [{w["game"]}{det}] _({_fmt_waktu_singkat(w["ts"])})_')

    if riw:
        n_tampil = max(1, min(20, int(limit or 10)))
        baris.append('')
        baris.append(f'*{min(n_tampil, len(riw))} Hasil Terakhir:*')
        for ev in reversed(riw[-n_tampil:]):
            ikon = '✅' if ev['hasil'] in ('menang', 'blackjack') else ('❌' if ev['hasil'] == 'kalah' else '➖')
            label_h = 'BJ!' if ev['hasil'] == 'blackjack' else ev['hasil'].capitalize()
            det = f' {ev["detail"]}' if ev.get('detail') else ''
            dl = f' {ev["delta"]:+,}' if ev.get('delta') is not None else ''
            sl = f' · Saldo {ev["saldo"]:,}' if ev.get('saldo') is not None else ''
            baris.append(f'{ikon} [{_fmt_waktu_singkat(ev["ts"])}] *{ev["pemain"]}* — {ev["game"]}{det}: {label_h}{dl}{sl}')

    return '\n'.join(baris)


def format_info_grup(intel, label_chat):
    """Format ringkasan lengkap `/gm info` (bot terdeteksi, saldo, rekor ATH, WR tertinggi, rekor/streak aktif, top pemenang, & 5 hasil terbaru)."""
    bot_nm = intel.get('bot_terdeteksi') or '(belum terdeteksi)'
    pref = intel.get('prefix_info', {})
    p_sym = pref.get('prefix', '/')
    pref_str = f'`{p_sym}{pref.get("cmd_roulette", "roulette")}`, `{p_sym}{pref.get("cmd_spin", "spin")}`, `{p_sym}{pref.get("cmd_bj", "bj")}`'
    if intel.get('total_ronde_togel') or pref.get('cmd_togel') not in ('', 'togel'):
        pref_str += f', `{p_sym}{pref.get("cmd_togel", "togel")}`, `{p_sym}{pref.get("cmd_undi", "undi")}`'

    ronde_str = _ringkas_hitungan_ronde(intel)
    baris = [
        f'📡 *Info Game Grup — {label_chat}*',
        f'• Pesan arsip: {intel.get("total_pesan", 0):,} | {ronde_str}',
        f'• Bot game terdeteksi: *{bot_nm}* | Format perintah: {pref_str}',
    ]

    sb = intel.get('saldo_bot_kita')
    if sb:
        baris.append(f'• 🤖 Saldo Bot Kita: *{sb["saldo"]:,}* _({_fmt_waktu_singkat(sb["ts"])})_')

    semua_sal = intel.get('saldo_per_pemain') or {}
    if semua_sal:
        top_sal = sorted(semua_sal.items(), key=lambda kv: (kv[0] != 'BotKita', -kv[1]['saldo']))[:5]
        sumber_lbl = ' *(via /top)*' if intel.get('sumber_saldo_mode') == 'top' else ''
        baris.append('')
        baris.append(f'💰 *Saldo Terakhir Terlihat{sumber_lbl}:*')
        for nm, info in top_sal:
            baris.append(f'• {nm}: *{info["saldo"]:,}* _({_fmt_waktu_singkat(info["ts"])})_')

    top_ath = intel.get('top_rekor_saldo') or []
    if top_ath:
        medali = {1: '🥇', 2: '🥈', 3: '🥉'}
        baris.append('')
        baris.append('👑 *Top Rekor Saldo (ATH):*')
        for idx, item in enumerate(top_ath[:5], 1):
            rk = medali.get(idx, f'{idx}.')
            baris.append(f'{rk} *{item["nama"]}*: *{item["rekor_saldo"]:,}* _({_fmt_waktu_singkat(item["rekor_ts"])})_')

    top_wr = intel.get('top_wr') or []
    if top_wr:
        min_r = int(intel.get('min_ronde_wr') or 1)
        min_lbl = f' *(min {min_r} ronde)*' if min_r > 1 else ''
        medali = {1: '🥇', 2: '🥈', 3: '🥉'}
        baris.append('')
        baris.append(f'🎯 *WR Tertinggi{min_lbl}:*')
        for idx, p in enumerate(top_wr[:3], 1):
            rk = medali.get(idx, f'{idx}.')
            net_s = f' ({p["net_koin"]:+,})' if p['net_koin'] != 0 else ''
            baris.append(f'{rk} *{p["nama"]}*: *{p["wr"]:.1f}%* — W:{p["menang"]} L:{p["kalah"]}{net_s}')

    top_ws = intel.get('top_win_streak') or []
    top_ls = intel.get('top_lose_streak') or []
    aktif_st = intel.get('streak_aktif_teratas') or []
    if top_ws or top_ls or aktif_st:
        baris.append('')
        baris.append('🔥 *Rekor & Streak Saat Ini:*')
        if top_ws:
            w0 = top_ws[0]
            baris.append(f'• Rekor Win Streak: *{w0["nama"]}* (*{w0["max_win_streak"]}x*)')
        if top_ls:
            l0 = top_ls[0]
            baris.append(f'• Rekor Lose Streak: *{l0["nama"]}* (*{l0["max_lose_streak"]}x*)')
        if aktif_st:
            ringkas_a = ', '.join(f'*{p["nama"]}* ({_label_streak_aktif(p)})' for p in aktif_st[:3])
            baris.append(f'• Saat ini: {ringkas_a}')

    lb = intel.get('leaderboard') or []
    if lb:
        baris.append('')
        baris.append('🏆 *Top Pemenang:*')
        for idx, p in enumerate(lb[:5], 1):
            net_s = f' ({p["net_koin"]:+,})' if p['net_koin'] != 0 else ''
            baris.append(f'{idx}. *{p["nama"]}* — W:{p["menang"]} L:{p["kalah"]} ({p["wr"]:.1f}%){net_s}')

    riw = intel.get('riwayat_terbaru') or []
    if riw:
        baris.append('')
        baris.append('🕒 *5 Hasil Terakhir:*')
        for ev in reversed(riw[-5:]):
            ikon = '✅' if ev['hasil'] in ('menang', 'blackjack') else ('❌' if ev['hasil'] == 'kalah' else '➖')
            det = f' {ev["detail"]}' if ev.get('detail') else ''
            dl = f' {ev["delta"]:+,}' if ev.get('delta') is not None else ''
            baris.append(f'{ikon} *{ev["pemain"]}* — {ev["game"]}{det}{dl}')

    if not semua_sal and not lb and not riw:
        baris.append('')
        baris.append('_Belum ada ronde game atau info saldo yang terekam di grup ini._')
    else:
        baris.append('')
        baris.append('_Ketik `/gm streak` (win/lose streak) · `/gm wr` (WR tertinggi) · `/gm rekor` (ATH) · `/gm rl` / `/gm frenzy` / `/gm bj`._')

    return '\n'.join(baris)


def kalibrasi_grup(db, chat_id, chat_name=''):
    """Jalankan `/gm scan`: deteksi lokal + auto-kalibrasi AI (jika API key tersedia) & simpan profil ke SQLite."""
    pesan = db.ambil_pesan_arsip(chat_id, batas=2000, urut='asc')
    label = f'{chat_name} ({chat_id})' if chat_name else chat_id
    if not pesan:
        return {
            'ok': False,
            'teks': (
                f'⚠️ Belum ada pesan terekam untuk *{label}*.\n'
                'Mainkan 1–2 ronde di grup (atau kirim file `.txt` Export Chat WA ke DM), lalu jalankan `/gm scan` lagi.'
            ),
        }

    bot_lok = deteksi_bot_game_dari_pesan(pesan)
    pref_lok = deteksi_prefix_game(pesan)
    pref_lama = db.baca_pref_game(chat_id) if hasattr(db, 'baca_pref_game') else {}
    pref_baru = dict(pref_lama)

    if bot_lok['sender_name']:
        pref_baru['bot_sender'] = bot_lok['sender_name']
    if pref_lok['sampel'] > 0:
        pref_baru['prefix'] = pref_lok['prefix']
        pref_baru['cmd_roulette'] = pref_lok['cmd_roulette']
        pref_baru['cmd_spin'] = pref_lok['cmd_spin']
        pref_baru['cmd_bj'] = pref_lok['cmd_bj']
        if pref_lok.get('cmd_togel'):
            pref_baru['cmd_togel'] = pref_lok['cmd_togel']
        if pref_lok.get('cmd_undi'):
            pref_baru['cmd_undi'] = pref_lok['cmd_undi']
    if pref_lok.get('cmd_saldo'):
        pref_baru['cmd_saldo'] = pref_lok['cmd_saldo']

    # Pilih sampel representatif untuk kalibrasi AI:
    # selalu sertakan perintah game + 1–2 pesan balasan tepat setelahnya (meski 1 baris / format unik!)
    jendela = pesan[-200:]
    idx_terpilih = set()
    for idx, m in enumerate(jendela):
        tx = str(m.get('text') or '').strip()
        if not tx:
            continue
        if _POLA_CMD_GAME_USER.match(tx):
            idx_terpilih.add(idx)
            if idx + 1 < len(jendela):
                idx_terpilih.add(idx + 1)
            if idx + 2 < len(jendela):
                idx_terpilih.add(idx + 2)
        elif _POLA_KONTEKS_GAME_UMUM.search(tx) or '\n' in tx:
            idx_terpilih.add(idx)
    sampel_ai = [jendela[i] for i in sorted(idx_terpilih)][-30:]
    if not sampel_ai:
        sampel_ai = jendela[-25:]

    ai_info = None
    if ai_parser_tersedia():
        ai_info = kalibrasi_profil_grup_ai(sampel_ai)
        if ai_info:
            for k in ('bot_sender', 'prefix', 'cmd_roulette', 'cmd_spin', 'cmd_bj', 'cmd_hit', 'cmd_stand', 'cmd_double', 'cmd_togel', 'cmd_undi', 'cmd_saldo'):
                if ai_info.get(k):
                    pref_baru[k] = ai_info[k]
            if ai_info.get('reply_to_bot'):
                pref_baru['reply_to_bot'] = True
            for k_r in ('regex_roulette', 'regex_bj', 'regex_togel', 'regex_saldo'):
                if ai_info.get(k_r):
                    pref_baru[k_r] = ai_info[k_r]

    if hasattr(db, 'simpan_pref_game'):
        db.simpan_pref_game(chat_id, pref_baru)

    pref_c = pref_baru.get('prefix') or '/'
    baris = [
        f'🔍 *Kalibrasi Grup Selesai — {label}*',
        f'• Pesan dipindai: {len(pesan):,}',
        f'• Bot game: *{pref_baru.get("bot_sender") or "(belum terdeteksi)"}*',
        f'• Format perintah: `{pref_c}{pref_baru.get("cmd_roulette", "roulette")}`, '
        f'`{pref_c}{pref_baru.get("cmd_spin", "spin")}`, '
        f'`{pref_c}{pref_baru.get("cmd_bj", "bj")}`, `{pref_c}{pref_baru.get("cmd_hit", "hit")}`, '
        f'`{pref_c}{pref_baru.get("cmd_stand", "stand")}`, `{pref_c}{pref_baru.get("cmd_double", "double")}`, '
        f'`{pref_c}{pref_baru.get("cmd_togel", "togel")}`, `{pref_c}{pref_baru.get("cmd_undi", "undi")}`',
        f'• Perintah cek saldo: `{pref_c}{pref_baru["cmd_saldo"]}`' if pref_baru.get('cmd_saldo') else '• Perintah cek saldo: _(pakai `/top` untuk rekam saldo grup)_',
    ]
    if ai_info:
        baris.append(f'• AI Kalibrator: `{ai_info["ai_provider"]}` ✅')
        if ai_info.get('catatan'):
            baris.append(f'• Catatan AI: _{ai_info["catatan"]}_')
        re_aktif = [k for k in ('regex_roulette', 'regex_bj', 'regex_togel', 'regex_saldo') if pref_baru.get(k)]
        if re_aktif:
            baris.append(f'• Pola kustom tersimpan: {", ".join(re_aktif)}')
    else:
        baris.append(f'• AI Parser: _{info_provider_ai()}_')
    baris.append('')
    baris.append('Profil grup sudah tersimpan otomatis! Lanjut ketik `/gm info`, `/gm rl`, `/gm frenzy`, `/gm bj`, atau `/gm togel frenzy`.')
    return {'ok': True, 'pref': pref_baru, 'teks': '\n'.join(baris)}
