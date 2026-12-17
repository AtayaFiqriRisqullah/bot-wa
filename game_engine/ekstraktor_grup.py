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
    _bersihkan_format_wa,
    _deteksi_menang_kalah_umum,
    _ekstrak_ronde_blackjack,
    _ekstrak_ronde_roulette,
    kompilasi_regex_aman,
)

# ---------------------------------------------------------------------------
# Regex Ekstraksi Saldo, Delta Koin, Perintah Pemain, & Atribusi Pemain
# ---------------------------------------------------------------------------
_POLA_ANGKA_KOIN = r'([0-9]{1,3}(?:[.,][0-9]{3})+(?:[.,][0-9]{1,2})?|[0-9]+(?:[.,][0-9]{1,2})?)(?:[ \t]*(rb|ribu|k|jt|juta|m|b)\b)?'

_MODIF_SALDO = (
    r'(?:[ \t]+(?:kamu|anda|mu|sekarang|saat[ \t]+ini|tersisa|sisa|'
    r'akhir|baru|terbaru|utama|now|left|remaining|current)){0,3}'
)

_POLA_SALDO_LABEL = re.compile(
    r'(?:\b(?:sisa[ \t]+(?:saldo|koin|coins?|uang|chips?|balance|dompet)|'
    r'saldo|'
    r'balance|'
    r'(?:total[ \t]+|sisa[ \t]+)?(?:koin|coins?|uang|money|chips?|credit|dompet|wallet|cash))'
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

_POLA_DELTA_BERTANDA = re.compile(
    r'(?<![0-9A-Za-z:])([+\-])\s*(?:rp\.?\s*|\$\s*|🪙\s*|💰\s*)?' + _POLA_ANGKA_KOIN
    + r'(?!\s*(?::\d|%|x\b|detik|dtk|menit|mnt|jam|hari|s\b))',
    re.IGNORECASE,
)

_POLA_DELTA_MENANG = re.compile(
    r'\b(?:menang|win|won|hadiah|reward|profit|untung|mendapat(?:kan)?|dapat|jackpot)\b'
    r'[^\n]{0,22}?(?:rp\.?\s*|\$\s*|\+\s*)?' + _POLA_ANGKA_KOIN,
    re.IGNORECASE,
)

_POLA_DELTA_KALAH = re.compile(
    r'\b(?:kalah|lose|lost|rugi|kehilangan|potong|minus)\b'
    r'[^\n]{0,22}?(?:rp\.?\s*|\$\s*|-\s*)?' + _POLA_ANGKA_KOIN,
    re.IGNORECASE,
)

_POLA_CMD_GAME_USER = re.compile(
    r'^\s*([/.!#])(roulette|rolet|rl|bj|blackjack|hit|stand|double|dbl|'
    r'saldo|bal|balance|uang|koin|coins?|dompet|wallet|profil|profile|me|cek\s*saldo|'
    r'slot|slots|dadu|dice|coinflip|cf|flip|judi|bet|claim|daily|work|kerja)\b(.*)$',
    re.IGNORECASE,
)

_POLA_PREFIX_GAME = re.compile(
    r'^\s*([/.!#])(roulette|rolet|rl|bj|blackjack|hit|stand|double)\b',
    re.IGNORECASE,
)

_POLA_LABEL_PEMAIN = re.compile(
    r'(?:^|[\n|•·])\s*(?:player|pemain|user|pengguna|nama|akun|target)\s*[:=\-]\s*@?([^\n|•·]{2,45})',
    re.IGNORECASE,
)

_POLA_MENTION_INLINE = re.compile(
    r'(?:^|[\s(\[*_])@([0-9A-Za-z_.-]{2,35})(?=$|[\s,.:;!?)\]*_])'
)

_POLA_PROMPT_BJ = re.compile(
    r'(?:\b(?:blackjack|bj)\b[^\n]{0,80}(?:hit|stand|double|kartu)|kartu\s*(?:kamu|anda|player)[^\n]{0,60}dealer)',
    re.IGNORECASE | re.DOTALL,
)

_POLA_KONTEKS_GAME_UMUM = re.compile(
    r'\b(?:roulette|rolet|blackjack|slot|slots|dadu|dice|coinflip|jackpot|taruhan|bet|koin|coin|chips?|saldo|balance|win|lose|menang|kalah)\b',
    re.IGNORECASE,
)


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

    # Cek per baris agar baris "Taruhan / Bet" atau "+500" tidak ketukar dengan saldo
    kandidat = []
    for baris in s.splitlines():
        b = baris.strip()
        if not b:
            continue
        for m in _POLA_SALDO_LABEL.finditer(b):
            sebelum = b[max(0, m.start() - 12): m.start()].lower()
            if re.search(r'\b(?:min|max|bet|taruhan|butuh|kurang|minimal)\s*$', sebelum):
                continue
            val = parse_nominal_koin(m.group(1), m.group(2))
            if val is not None:
                kandidat.append(val)
    if kandidat:
        return kandidat[-1]

    # Fallback emoji saldo (💰 / 🪙 / 💵) bila barisnya bukan pengumuman taruhan/hadiah
    for baris in s.splitlines():
        b = baris.strip()
        if not b or re.search(r'\b(?:bet|taruhan|menang|kalah|win|lose|hadiah|profit|rugi)\b', b, re.IGNORECASE):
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
    """Ekstrak perubahan koin (+/-) dari teks hasil ronde game. Kembalikan int bertanda atau None."""
    s = _bersihkan_format_wa(teks or '').strip()
    if not s:
        return None
    if outcome == 'seri':
        return 0

    # 1. Cari angka bertanda eksplisit (+500 / -200) di baris non-saldo
    for baris in s.splitlines():
        b = baris.strip()
        if not b:
            continue
        for m in _POLA_DELTA_BERTANDA.finditer(b):
            sebelum = b[max(0, m.start() - 18): m.start()].lower()
            if re.search(r'\b(?:saldo|balance|sisa|utc|gmt|wib)\s*[:=]?\s*$', sebelum):
                continue
            val = parse_nominal_koin(m.group(2), m.group(3))
            if val is not None and val > 0:
                return val if m.group(1) == '+' else -val

    # 2. Cari angka setelah kata kunci menang / kalah
    if outcome in ('menang', 'blackjack', None):
        m_w = _POLA_DELTA_MENANG.search(s)
        if m_w:
            val = parse_nominal_koin(m_w.group(1), m_w.group(2))
            if val is not None and val > 0:
                return val
    if outcome in ('kalah', None):
        m_l = _POLA_DELTA_KALAH.search(s)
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


def deteksi_bot_game_dari_pesan(pesan):
    """Deteksi otomatis nama pengirim bot game teman dari daftar pesan arsip."""
    skor = Counter()
    r_cnt = Counter()
    bj_cnt = Counter()
    sal_cnt = Counter()
    jid_terakhir = {}

    for m in pesan or ():
        nama = str(m.get('sender_name') or '').strip()
        if not nama or nama.lower() == 'botkita':
            continue
        teks = str(m.get('text') or '').strip()
        if not teks:
            continue
        if _POLA_CMD_GAME_USER.match(teks) and '\n' not in teks and len(teks) < 80:
            continue

        pts = 0
        if _ekstrak_ronde_roulette(teks) is not None:
            pts += 4
            r_cnt[nama] += 1
        elif _ekstrak_ronde_blackjack(teks) is not None:
            pts += 4
            bj_cnt[nama] += 1
        elif _POLA_PROMPT_BJ.search(teks):
            pts += 2
            bj_cnt[nama] += 1

        if ekstrak_saldo_teks(teks) is not None and _POLA_KONTEKS_GAME_UMUM.search(teks):
            pts += 2
            sal_cnt[nama] += 1

        if pts > 0:
            skor[nama] += pts
            if m.get('sender_jid'):
                jid_terakhir[nama] = m['sender_jid']

    if not skor:
        return {
            'sender_name': '',
            'sender_jid': '',
            'jumlah_roulette': 0,
            'jumlah_bj': 0,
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
        'jumlah_saldo': sal_cnt.get(utama, 0),
        'skor': nilai_utama,
        'kandidat': [
            {
                'nama': nm,
                'skor': sc,
                'roulette': r_cnt.get(nm, 0),
                'bj': bj_cnt.get(nm, 0),
                'saldo': sal_cnt.get(nm, 0),
            }
            for nm, sc in teratas
        ],
    }


def deteksi_prefix_game(pesan):
    """Deteksi otomatis prefix command game (/, ., !, #), perintah Roulette/BJ, & perintah cek saldo."""
    cnt_prefix = Counter()
    cnt_rl = Counter()
    cnt_bj = Counter()
    cnt_saldo = Counter()

    for m in pesan or ():
        teks = str(m.get('text') or '').strip()
        if not teks or '\n' in teks or len(teks) > 100:
            continue
        mc = _POLA_CMD_GAME_USER.match(teks)
        if not mc:
            continue
        pref = mc.group(1)
        cmd = mc.group(2).lower().replace(' ', '')
        if cmd in ('roulette', 'rolet', 'rl'):
            cnt_prefix[pref] += 1
            cnt_rl[cmd] += 1
        elif cmd in ('bj', 'blackjack'):
            cnt_prefix[pref] += 1
            cnt_bj[cmd] += 1
        elif cmd in ('hit', 'stand', 'double'):
            cnt_prefix[pref] += 1
        elif cmd in ('saldo', 'bal', 'balance', 'uang', 'koin', 'coins', 'dompet', 'wallet', 'profil', 'profile', 'me'):
            cnt_saldo[cmd] += 1

    prefix = cnt_prefix.most_common(1)[0][0] if cnt_prefix else '/'
    cmd_rl = cnt_rl.most_common(1)[0][0] if cnt_rl else 'roulette'
    cmd_bj = cnt_bj.most_common(1)[0][0] if cnt_bj else 'bj'
    cmd_saldo = cnt_saldo.most_common(1)[0][0] if cnt_saldo else ''
    return {
        'prefix': prefix,
        'cmd_roulette': cmd_rl,
        'cmd_bj': cmd_bj,
        'cmd_saldo': cmd_saldo,
        'sampel': sum(cnt_prefix.values()),
    }


def _resolusi_nama_pemain(kandidat, peta_id, bot_phone='', bot_lid=''):
    raw = str(kandidat or '').strip().lstrip('@').strip(' ,.:;!?()[]')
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

    # Cocokkan dengan peta identitas chat (phone / lid / jid -> nama asli)
    for kunci in (raw, raw.lower(), digits):
        if kunci and kunci in peta_id:
            return peta_id[kunci]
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
):
    """Identifikasi nama pemain pemilik hasil/saldo dari teks bot atau korelasi perintah sebelumnya."""
    s = _bersihkan_format_wa(teks or '').strip()

    # 1. Label eksplisit (Player: @Budi, Pemain: Andi, User: @628...)
    m_lbl = _POLA_LABEL_PEMAIN.search(s)
    if m_lbl:
        cand = m_lbl.group(1).strip().split('(')[0].strip()
        if cand and cand.lower() not in ('dealer', 'bandar', 'bot', 'kamu', 'anda', 'you'):
            nm = _resolusi_nama_pemain(cand, peta_id, bot_phone=bot_phone, bot_lid=bot_lid)
            if nm and (not bot_sender_low or bot_sender_low not in nm.lower()):
                return nm

    # 2. Inline @mention di dalam teks bot
    for m_at in _POLA_MENTION_INLINE.finditer(s):
        tok = m_at.group(1).strip()
        if not tok or tok.lower() in ('all', 'everyone', 'here', 'bot'):
            continue
        nm = _resolusi_nama_pemain(tok, peta_id, bot_phone=bot_phone, bot_lid=bot_lid)
        if nm and (not bot_sender_low or bot_sender_low not in nm.lower()):
            return nm

    # 3. Korelasi dengan perintah pemain terakhir dalam 180 detik sebelumnya
    if perintah_terbaru:
        for entri in reversed(perintah_terbaru):
            t_cmd, nm_cmd, jenis_cmd = entri['ts_sec'], entri['pemain'], entri['jenis']
            if ts_sec is not None and t_cmd is not None:
                selisih = ts_sec - t_cmd
                if selisih < -5 or selisih > 180:
                    continue
            if jenis_cocok and jenis_cmd not in jenis_cocok:
                continue
            return nm_cmd
        # Fallback: perintah game/saldo apa saja dalam 60 detik terakhir
        for entri in reversed(perintah_terbaru):
            t_cmd, nm_cmd = entri['ts_sec'], entri['pemain']
            if ts_sec is not None and t_cmd is not None:
                selisih = ts_sec - t_cmd
                if selisih < -5 or selisih > 60:
                    continue
            return nm_cmd

    return ''


def ekstrak_intel_grup(
    db,
    chat_id,
    *,
    bot_sender='',
    bot_phone='',
    bot_lid='',
    batas=20000,
    izinkan_ai_fallback=True,
):
    """Ekstrak seluruh informasi game grup: bot terdeteksi, prefix, saldo pemain, leaderboard, & pemenang terakhir."""
    pesan = db.ambil_pesan_arsip(chat_id, batas=batas, urut='asc')
    peta_id = db.ambil_peta_identitas_chat(chat_id) if hasattr(db, 'ambil_peta_identitas_chat') else {}
    pref = db.baca_pref_game(chat_id) if hasattr(db, 'baca_pref_game') else {}

    # Perkaya peta identitas dari pesan yang dibaca
    for m in pesan:
        sn = str(m.get('sender_name') or '').strip()
        sj = str(m.get('sender_jid') or '').strip()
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
    prefix_info = deteksi_prefix_game(pesan)
    if pref.get('prefix'):
        prefix_info['prefix'] = pref['prefix']
    if pref.get('cmd_roulette'):
        prefix_info['cmd_roulette'] = pref['cmd_roulette']
    if pref.get('cmd_bj'):
        prefix_info['cmd_bj'] = pref['cmd_bj']
    if pref.get('cmd_saldo'):
        prefix_info['cmd_saldo'] = pref['cmd_saldo']

    custom_re_rl = None
    custom_re_bj = None
    custom_re_saldo = None
    for k_r, attr in (('regex_roulette', 'rl'), ('regex_bj', 'bj'), ('regex_saldo', 'saldo')):
        p_raw = str(pref.get(k_r) or '').strip()
        if p_raw:
            try:
                cre = kompilasi_regex_aman(p_raw)
                if attr == 'rl':
                    custom_re_rl = cre
                elif attr == 'bj':
                    custom_re_bj = cre
                else:
                    custom_re_saldo = cre
            except ValueError:
                pass

    bot_p_norm = _normalisasi_digit(bot_phone)
    bot_l_norm = str(bot_lid or '').strip().split('@')[0].split(':')[0]

    saldo_per_pemain = {}
    saldo_bot_kita = None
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
            'terakhir_ts': '',
        }
    )
    riwayat = []
    big_wins = []
    perintah_terbaru = []
    tot_rl = 0
    tot_bj = 0
    tot_lain = 0

    for m in pesan:
        teks = str(m.get('text') or '').strip()
        if not teks:
            continue
        sn = str(m.get('sender_name') or '').strip()
        sj = str(m.get('sender_jid') or '').strip()
        ts = str(m.get('ts') or '')
        ts_sec = _ts_ke_detik(ts)

        # Catat perintah game / cek saldo yang dikirim pemain atau BotKita untuk korelasi
        mc = _POLA_CMD_GAME_USER.match(teks)
        if mc and '\n' not in teks and len(teks) < 110:
            cmd_w = mc.group(2).lower().replace(' ', '')
            if cmd_w in ('roulette', 'rolet', 'rl'):
                jenis_c = 'roulette'
            elif cmd_w in ('bj', 'blackjack', 'hit', 'stand', 'double', 'dbl'):
                jenis_c = 'blackjack'
            elif cmd_w in ('saldo', 'bal', 'balance', 'uang', 'koin', 'coin', 'coins', 'dompet', 'wallet', 'profil', 'profile', 'me', 'ceksaldo'):
                jenis_c = 'saldo'
            else:
                jenis_c = 'umum'

            # Tentukan apakah pengirim perintah ini adalah BotKita
            sj_base = sj.split('@')[0].split(':')[0]
            sj_dig = _normalisasi_digit(sj_base)
            is_kita = (
                sn.lower() == 'botkita'
                or (bot_p_norm and sj_dig == bot_p_norm)
                or (bot_l_norm and sj_base == bot_l_norm)
            )
            nm_pelaku = 'BotKita' if is_kita else (sn or sj_base or 'Pemain')
            perintah_terbaru.append({'ts_sec': ts_sec, 'pemain': nm_pelaku, 'jenis': jenis_c})
            del perintah_terbaru[:-10]
            continue

        # Filter pesan dari bot game (jika bot terdeteksi/ditentukan)
        if bot_low:
            kand_sender = f'{sn} {sj}'.lower()
            if bot_low not in kand_sender:
                continue

        # Cek hasil Roulette, Blackjack, atau info Saldo/Game Umum (standar + custom regex hasil kalibrasi)
        rec_rl = _ekstrak_ronde_roulette(teks)
        if rec_rl is None and custom_re_rl is not None:
            rec_rl = _ekstrak_ronde_roulette(teks, custom_re=custom_re_rl)
        rec_bj = None if rec_rl is not None else _ekstrak_ronde_blackjack(teks)
        if rec_rl is None and rec_bj is None and custom_re_bj is not None:
            rec_bj = _ekstrak_ronde_blackjack(teks, custom_re=custom_re_bj)
        saldo_val = ekstrak_saldo_teks(teks)
        if saldo_val is None and custom_re_saldo is not None:
            ms_c = custom_re_saldo.search(teks)
            if ms_c:
                grp = ms_c.group(1) if ms_c.lastindex and ms_c.lastindex >= 1 else ms_c.group(0)
                saldo_val = parse_nominal_koin(grp)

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
                perintah_terbaru,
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
                    perintah_terbaru,
                    ts_sec,
                    jenis_cocok=('blackjack',),
                    bot_phone=bot_phone,
                    bot_lid=bot_lid,
                    bot_sender_low=bot_low,
                )
        else:
            # Bukan Roulette/BJ: cek apakah pesan saldo atau hasil game lain dari bot game
            if saldo_val is not None and _POLA_KONTEKS_GAME_UMUM.search(teks):
                pemain_eks = _atribusi_pemain(
                    teks,
                    peta_id,
                    perintah_terbaru,
                    ts_sec,
                    jenis_cocok=('saldo', 'roulette', 'blackjack', 'umum'),
                    bot_phone=bot_phone,
                    bot_lid=bot_lid,
                    bot_sender_low=bot_low,
                )
            wl_umum = _deteksi_menang_kalah_umum(_bersihkan_format_wa(teks))
            delta_cek = ekstrak_delta_koin(teks, outcome='menang' if wl_umum is True else ('kalah' if wl_umum is False else None))
            if wl_umum is not None and delta_cek is not None and _POLA_KONTEKS_GAME_UMUM.search(teks):
                tot_lain += 1
                game_jenis = 'Game'
                outcome = 'menang' if wl_umum else 'kalah'
                if not pemain_eks:
                    pemain_eks = _atribusi_pemain(
                        teks,
                        peta_id,
                        perintah_terbaru,
                        ts_sec,
                        jenis_cocok=('umum', 'roulette', 'blackjack'),
                        bot_phone=bot_phone,
                        bot_lid=bot_lid,
                        bot_sender_low=bot_low,
                    )

        # Simpan pembaruan saldo terbaru jika ditemukan
        if saldo_val is not None:
            kunci_saldo = pemain_eks or 'Tidak diketahui'
            entri_s = {'saldo': int(saldo_val), 'ts': ts, 'sumber': game_jenis or 'Cek Saldo'}
            saldo_per_pemain[kunci_saldo] = entri_s
            if kunci_saldo == 'BotKita':
                saldo_bot_kita = entri_s

        # Catat statistik pemenang/kalah & riwayat
        if game_jenis and outcome:
            delta = ekstrak_delta_koin(teks, outcome=outcome)
            nm_p = pemain_eks or 'Pemain'
            st = pemain_stats[nm_p]
            st['ronde'] += 1
            st['terakhir_ts'] = ts
            if outcome in ('menang', 'blackjack'):
                st['menang'] += 1
                if outcome == 'blackjack':
                    st['blackjack'] += 1
                st['streak_aktif'] += 1
                if st['streak_aktif'] > st['max_win_streak']:
                    st['max_win_streak'] = st['streak_aktif']
            elif outcome == 'kalah':
                st['kalah'] += 1
                st['streak_aktif'] = 0
            else:
                st['seri'] += 1
            if delta is not None:
                st['net_koin'] += int(delta)
                if delta > 0:
                    big_wins.append({
                        'ts': ts,
                        'pemain': nm_p,
                        'game': game_jenis,
                        'delta': int(delta),
                        'detail': detail,
                    })

            riwayat.append({
                'ts': ts,
                'game': game_jenis,
                'pemain': nm_p,
                'hasil': outcome,
                'detail': detail,
                'delta': delta,
                'saldo': saldo_val,
            })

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
                entri_s = {'saldo': int(item['saldo']), 'ts': str(pesan[-1].get('ts') or ''), 'sumber': f'AI ({sumber_ai})'}
                saldo_per_pemain[nm_s] = entri_s
                if nm_s == 'BotKita':
                    saldo_bot_kita = entri_s
            for ev in ai_res.get('hasil_terakhir') or []:
                nm_p = _resolusi_nama_pemain(ev['pemain'], peta_id, bot_phone=bot_phone, bot_lid=bot_lid) or ev['pemain']
                hs = ev['hasil']
                st = pemain_stats[nm_p]
                st['ronde'] += 1
                if hs in ('menang', 'blackjack'):
                    st['menang'] += 1
                    if hs == 'blackjack':
                        st['blackjack'] += 1
                    st['streak_aktif'] += 1
                    st['max_win_streak'] = max(st['max_win_streak'], st['streak_aktif'])
                elif hs == 'kalah':
                    st['kalah'] += 1
                    st['streak_aktif'] = 0
                else:
                    st['seri'] += 1
                if ev.get('delta') is not None:
                    st['net_koin'] += int(ev['delta'])
                riwayat.append({
                    'ts': str(pesan[-1].get('ts') or ''),
                    'game': ev.get('game') or 'Game',
                    'pemain': nm_p,
                    'hasil': hs,
                    'detail': ev.get('detail') or '',
                    'delta': ev.get('delta'),
                    'saldo': saldo_per_pemain.get(nm_p, {}).get('saldo'),
                })

    # Susun leaderboard terurut (terbanyak menang, lalu net koin, lalu total ronde)
    leaderboard = []
    for nm, st in pemain_stats.items():
        decided = st['menang'] + st['kalah']
        wr = (st['menang'] / decided * 100.0) if decided > 0 else 0.0
        sal_p = saldo_per_pemain.get(nm, {}).get('saldo')
        leaderboard.append({
            'nama': nm,
            **st,
            'wr': wr,
            'saldo': sal_p,
        })
    leaderboard.sort(key=lambda x: (-x['menang'], -x['net_koin'], -x['ronde'], x['nama'].lower()))

    big_wins.sort(key=lambda x: (-x['delta'], x['ts']))

    return {
        'total_pesan': len(pesan),
        'bot_terdeteksi': bot_efektif,
        'bot_info': bot_info,
        'prefix_info': prefix_info,
        'pref': pref,
        'saldo_per_pemain': saldo_per_pemain,
        'saldo_bot_kita': saldo_bot_kita,
        'leaderboard': leaderboard,
        'riwayat_terbaru': riwayat[-20:],
        'kemenangan_terbesar': big_wins[:5],
        'total_ronde_roulette': tot_rl,
        'total_ronde_bj': tot_bj,
        'total_ronde_lain': tot_lain,
        'sumber_ai': sumber_ai,
    }


def _fmt_waktu_singkat(ts):
    s = str(ts or '')
    if len(s) >= 16:
        return s[5:16].replace('T', ' ')
    return s or '-'


def format_saldo_grup(intel, label_chat, filter_nama=''):
    """Format laporan `/game saldo [nama]` dari ekstraksi chat grup."""
    semua = intel.get('saldo_per_pemain') or {}
    if not semua:
        bot_nm = intel.get('bot_terdeteksi') or '(belum terdeteksi)'
        return (
            f'💰 *Info Saldo Grup: {label_chat}*\n'
            f'Belum ada angka saldo/koin yang terekam dari {intel.get("total_pesan", 0):,} pesan (bot: {bot_nm}).\n'
            f'_Tips: ketik perintah cek saldo milik bot game teman di grup (mis. `/saldo` atau `/bal`), '
            f'bot ini akan otomatis mencatat saldonya secara senyap._'
        )

    q = str(filter_nama or '').strip().lower()
    items = list(semua.items())
    if q:
        items = [(k, v) for k, v in items if q in k.lower()]
        if not items:
            return f'ℹ️ Tidak ditemukan data saldo untuk pemain "{filter_nama}" di {label_chat}.'

    items.sort(key=lambda kv: (kv[0] != 'BotKita', -kv[1]['saldo']))
    baris = [
        f'💰 *Saldo Terakhir Pemain — {label_chat}*',
        f'_Bot game terdeteksi: {intel.get("bot_terdeteksi") or "otomatis"} · {intel.get("total_pesan", 0):,} pesan dipindai_',
        '',
    ]
    for nm, info in items[:15]:
        ikon = '🤖 ' if nm == 'BotKita' else '• '
        baris.append(f'{ikon}*{nm}*: {info["saldo"]:,} _({_fmt_waktu_singkat(info["ts"])} · {info["sumber"]})_')
    return '\n'.join(baris)


def format_pemenang_grup(intel, label_chat, limit=10):
    """Format laporan `/game menang [n]` (leaderboard pemenang + hasil terbaru + big win)."""
    lb = intel.get('leaderboard') or []
    riw = intel.get('riwayat_terbaru') or []
    if not lb and not riw:
        return (
            f'🏆 *Pemenang & Leaderboard — {label_chat}*\n'
            f'Belum ada hasil menang/kalah yang terekam dari {intel.get("total_pesan", 0):,} pesan.'
        )

    baris = [
        f'🏆 *Pemenang & Leaderboard — {label_chat}*',
        f'_Ronde terdeteksi: Roulette {intel["total_ronde_roulette"]:,} · Blackjack {intel["total_ronde_bj"]:,}'
        + (f' · Lainnya {intel["total_ronde_lain"]:,}' if intel['total_ronde_lain'] else '')
        + '_',
    ]
    if lb:
        baris.append('')
        baris.append('*Top Pemain:*')
        for idx, p in enumerate(lb[:8], 1):
            net_s = f' | Net {p["net_koin"]:+,}' if p['net_koin'] != 0 else ''
            sal_s = f' | Saldo {p["saldo"]:,}' if p['saldo'] is not None else ''
            st_s = f' | 🔥{p["streak_aktif"]}x' if p['streak_aktif'] >= 2 else ''
            baris.append(
                f'{idx}. *{p["nama"]}* — W:{p["menang"]} L:{p["kalah"]}'
                + (f' D:{p["seri"]}' if p['seri'] else '')
                + f' (WR {p["wr"]:.1f}%{net_s}{sal_s}{st_s})'
            )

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
    """Format ringkasan lengkap `/game info` (bot terdeteksi, saldo, top pemenang, & 5 hasil terbaru)."""
    bot_nm = intel.get('bot_terdeteksi') or '(belum terdeteksi)'
    pref = intel.get('prefix_info', {})
    pref_str = f'`{pref.get("prefix", "/")}{pref.get("cmd_roulette", "roulette")}` & `{pref.get("prefix", "/")}{pref.get("cmd_bj", "bj")}`'

    baris = [
        f'📡 *Info Game Grup — {label_chat}*',
        f'• Pesan arsip: {intel.get("total_pesan", 0):,} | Roulette: {intel["total_ronde_roulette"]:,} · BJ: {intel["total_ronde_bj"]:,}',
        f'• Bot game terdeteksi: *{bot_nm}* | Format perintah: {pref_str}',
    ]

    sb = intel.get('saldo_bot_kita')
    if sb:
        baris.append(f'• 🤖 Saldo Bot Kita: *{sb["saldo"]:,}* _({_fmt_waktu_singkat(sb["ts"])})_')

    semua_sal = intel.get('saldo_per_pemain') or {}
    if semua_sal:
        top_sal = sorted(semua_sal.items(), key=lambda kv: (kv[0] != 'BotKita', -kv[1]['saldo']))[:5]
        baris.append('')
        baris.append('💰 *Saldo Terakhir Terlihat:*')
        for nm, info in top_sal:
            baris.append(f'• {nm}: *{info["saldo"]:,}* _({_fmt_waktu_singkat(info["ts"])})_')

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
        baris.append('_Siap main otomatis? Ketik `/gm rl` atau `/gm bj` (cukup 2 kata!)._')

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
        pref_baru['cmd_bj'] = pref_lok['cmd_bj']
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
            for k in ('bot_sender', 'prefix', 'cmd_roulette', 'cmd_bj', 'cmd_hit', 'cmd_stand', 'cmd_double', 'cmd_saldo'):
                if ai_info.get(k):
                    pref_baru[k] = ai_info[k]
            if ai_info.get('reply_to_bot'):
                pref_baru['reply_to_bot'] = True
            for k_r in ('regex_roulette', 'regex_bj', 'regex_saldo'):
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
        f'`{pref_c}{pref_baru.get("cmd_bj", "bj")}`, `{pref_c}{pref_baru.get("cmd_hit", "hit")}`, '
        f'`{pref_c}{pref_baru.get("cmd_stand", "stand")}`, `{pref_c}{pref_baru.get("cmd_double", "double")}`',
        f'• Perintah cek saldo: `{pref_c}{pref_baru["cmd_saldo"]}`' if pref_baru.get('cmd_saldo') else '• Perintah cek saldo: _(belum terlihat di chat)_',
    ]
    if ai_info:
        baris.append(f'• AI Kalibrator: `{ai_info["ai_provider"]}` ✅')
        if ai_info.get('catatan'):
            baris.append(f'• Catatan AI: _{ai_info["catatan"]}_')
        re_aktif = [k for k in ('regex_roulette', 'regex_bj', 'regex_saldo') if pref_baru.get(k)]
        if re_aktif:
            baris.append(f'• Pola kustom tersimpan: {", ".join(re_aktif)}')
    else:
        baris.append(f'• AI Parser: _{info_provider_ai()}_')
    baris.append('')
    baris.append('Profil grup sudah tersimpan otomatis! Lanjut ketik `/gm info`, `/gm saldo`, `/gm rl`, atau `/gm bj`.')
    return {'ok': True, 'pref': pref_baru, 'teks': '\n'.join(baris)}
