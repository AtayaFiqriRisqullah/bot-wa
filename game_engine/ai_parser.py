"""Parser JSON & Auto-Kalibrator AI Ringan Multi-Provider untuk Game Grup.

Desain Hybrid Hemat Kuota:
- Hanya dipanggil saat:
  1. `/gm scan` (auto-kalibrasi 1x dari sampel chat grup -> simpan aturan ke SQLite),
  2. Fallback live Auto-Play bila pesan bot game teman gagal dibaca regex lokal,
  3. Fallback ekstraksi saldo/pemenang bila regex lokal tidak menemukan kecocokan.
- Mendukung multi-provider dengan failover otomatis + circuit breaker cooldown per model:
  Groq (openai/gpt-oss-20b, qwen/qwen3.8-27b, openai/gpt-oss-120b) ->
  Gemini (gemini-3.1-flash-lite, gemini-3.5-flash-lite) ->
  OpenRouter (:free) -> Custom OpenAI-compatible (opsional).
- Jika semua API key kosong -> kembalikan None tanpa crash (100% aman jalan offline).
"""
import json
import re
import threading
import time

try:
    import requests
except ImportError:
    requests = None

import config
from game_engine.statistik_chat import kompilasi_regex_aman

_lock_cb = threading.RLock()
_cooldown_sampai = {}  # key "provider:model" -> monotonic timestamp


def _pecah_daftar(raw, default_list):
    items = [s.strip() for s in str(raw or '').split(',') if s.strip()]
    return items if items else list(default_list)


def _cooldown_detik():
    menit = int(getattr(config, 'AI_COOLDOWN_MENIT', 30) or 30)
    return max(60, min(7200, menit * 60))


def _sedang_cooldown(kunci, sekarang_mono=None):
    kini = time.monotonic() if sekarang_mono is None else float(sekarang_mono)
    with _lock_cb:
        exp = _cooldown_sampai.get(kunci, 0.0)
        if exp > kini:
            return True
        if kunci in _cooldown_sampai:
            del _cooldown_sampai[kunci]
        return False


def _tandai_cooldown(kunci, sekarang_mono=None):
    kini = time.monotonic() if sekarang_mono is None else float(sekarang_mono)
    with _lock_cb:
        _cooldown_sampai[kunci] = kini + _cooldown_detik()


def reset_cooldown_ai():
    """Reset seluruh status circuit breaker (berguna untuk pengujian)."""
    with _lock_cb:
        _cooldown_sampai.clear()


def daftar_target_ai():
    """Susun urutan (provider, model, api_key, base_url) sesuai API key yang terisi di .env."""
    urutan = _pecah_daftar(
        getattr(config, 'AI_PROVIDERS', ''),
        ['groq', 'gemini', 'openrouter', 'custom'],
    )
    hasil = []
    for prov in urutan:
        p = prov.lower()
        if p == 'groq':
            key = (getattr(config, 'GROQ_API_KEY', '') or '').strip()
            if not key:
                continue
            models = _pecah_daftar(
                getattr(config, 'GROQ_MODELS', ''),
                ['openai/gpt-oss-20b', 'qwen/qwen3.8-27b', 'openai/gpt-oss-120b'],
            )
            for m in models:
                hasil.append(('groq', m, key, 'https://api.groq.com/openai/v1/chat/completions'))
        elif p == 'gemini':
            key = (getattr(config, 'GEMINI_API_KEY', '') or '').strip()
            if not key:
                continue
            models = _pecah_daftar(
                getattr(config, 'GEMINI_MODELS', ''),
                ['gemini-3.1-flash-lite', 'gemini-3.5-flash-lite'],
            )
            for m in models:
                m_clean = m.lstrip('/').removeprefix('models/').strip('/')
                if m_clean:
                    hasil.append(('gemini', m_clean, key, ''))
        elif p == 'openrouter':
            key = (getattr(config, 'OPENROUTER_API_KEY', '') or '').strip()
            if not key:
                continue
            models = _pecah_daftar(
                getattr(config, 'OPENROUTER_MODELS', ''),
                ['openrouter/free'],
            )
            for m in models:
                hasil.append(('openrouter', m, key, 'https://openrouter.ai/api/v1/chat/completions'))
        elif p == 'custom':
            key = (getattr(config, 'AI_CUSTOM_API_KEY', '') or '').strip()
            url = (getattr(config, 'AI_CUSTOM_BASE_URL', '') or '').strip().rstrip('/')
            models = _pecah_daftar(getattr(config, 'AI_CUSTOM_MODEL', ''), [])
            if url and models:
                endpoint = url if url.endswith('/chat/completions') else f'{url}/chat/completions'
                for m in models:
                    hasil.append(('custom', m, key, endpoint))
    return hasil


def ai_parser_tersedia():
    """True jika minimal 1 provider AI terkonfigurasi dan `requests` tersedia."""
    return bool(requests is not None and daftar_target_ai())


def info_provider_ai():
    """Ringkasan singkat provider AI aktif untuk ditampilkan pada status / `/gm scan`."""
    target = daftar_target_ai()
    if not target:
        return 'nonaktif (isi GROQ_API_KEY / GEMINI_API_KEY / OPENROUTER_API_KEY di .env untuk auto-kalibrasi & fallback)'
    unik = []
    for prov, mdl, _, _ in target:
        label = f'{prov}:{mdl}'
        if label not in unik:
            unik.append(label)
    return ' -> '.join(unik[:5])


def _ekstrak_json_teks(teks):
    """Ekstrak objek JSON pertama dari output LLM (tahan markdown code fence)."""
    s = str(teks or '').strip()
    if not s:
        return None
    s = re.sub(r'^```(?:json)?\s*', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\s*```$', '', s)
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    m = re.search(r'\{[\s\S]*\}', s)
    if m:
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    return None


def _panggil_openai_compat(endpoint, api_key, model, system_prompt, user_prompt, timeout=12, extra_headers=None):
    headers = {'Content-Type': 'application/json'}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    if extra_headers:
        headers.update(extra_headers)
    payload = {
        'model': model,
        'temperature': 0.0,
        'max_tokens': 500,
        'response_format': {'type': 'json_object'},
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_prompt},
        ],
    }
    resp = requests.post(endpoint, headers=headers, json=payload, timeout=timeout)
    if resp.status_code in (400, 422):
        # Sebagian model gratis tidak mendukung response_format json_object -> coba ulang tanpa field itu
        payload.pop('response_format', None)
        resp = requests.post(endpoint, headers=headers, json=payload, timeout=timeout)
    if resp.status_code in (404, 429, 500, 502, 503, 504):
        return None, resp.status_code
    if resp.status_code >= 400:
        return None, resp.status_code
    data = resp.json()
    choices = data.get('choices') or []
    if not choices:
        return None, 200
    msg = choices[0].get('message') or {}
    konten = msg.get('content') or ''
    return _ekstrak_json_teks(konten), 200


def _panggil_gemini_json(api_key, model, system_prompt, user_prompt, timeout=12):
    url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
    payload = {
        'systemInstruction': {'parts': [{'text': system_prompt}]},
        'contents': [{'role': 'user', 'parts': [{'text': user_prompt}]}],
        'generationConfig': {
            'temperature': 0.0,
            'maxOutputTokens': 500,
            'responseMimeType': 'application/json',
        },
    }
    resp = requests.post(url, params={'key': api_key}, json=payload, timeout=timeout)
    if resp.status_code in (404, 429, 500, 502, 503, 504):
        return None, resp.status_code
    if resp.status_code >= 400:
        return None, resp.status_code
    data = resp.json()
    cands = data.get('candidates') or []
    if not cands:
        return None, 200
    parts = (cands[0].get('content') or {}).get('parts') or []
    teks = '\n'.join(
        str(p.get('text') or '')
        for p in parts
        if isinstance(p, dict) and not p.get('thought') and p.get('text')
    )
    return _ekstrak_json_teks(teks), 200


def panggil_ai_json(system_prompt, user_prompt, timeout=10):
    """Panggil provider AI pertama yang siap (dengan circuit breaker cooldown & failover otomatis)."""
    if requests is None:
        return None
    targets = daftar_target_ai()
    if not targets:
        return None

    for prov, model, api_key, endpoint in targets:
        kunci = f'{prov}:{model}'
        if _sedang_cooldown(kunci):
            continue
        try:
            if prov == 'gemini':
                hasil, code = _panggil_gemini_json(api_key, model, system_prompt, user_prompt, timeout=timeout)
            else:
                extra = {'HTTP-Referer': 'https://github.com/AtayaFiqriRisqullah/bot-wa', 'X-Title': 'BotWA-GameParser'} if prov == 'openrouter' else None
                hasil, code = _panggil_openai_compat(
                    endpoint,
                    api_key,
                    model,
                    system_prompt,
                    user_prompt,
                    timeout=timeout,
                    extra_headers=extra,
                )
            if hasil is not None:
                return {'data': hasil, 'provider': prov, 'model': model}
            if code in (404, 429, 500, 502, 503, 504):
                _tandai_cooldown(kunci)
        except Exception:
            _tandai_cooldown(kunci)
    return None


# ---------------------------------------------------------------------------
# 1. Auto-Kalibrasi Format Bot Game Grup (`/gm scan`)
# ---------------------------------------------------------------------------
_SYS_KALIBRASI = (
    'Kamu adalah analis format bot game WhatsApp (Roulette, Blackjack, Togel/Tebak Angka, dan sistem koin/saldo). '
    'Diberikan sampel chat grup WhatsApp, kenali bot game teman dan format pesannya. '
    'Jawab HANYA JSON valid dengan skema persis berikut:\n'
    '{\n'
    '  "bot_sender": "nama pengirim bot game persis seperti di sampel (kosong jika tidak ada)",\n'
    '  "prefix": "/" atau "." atau "!",\n'
    '  "cmd_roulette": "roulette",\n'
    '  "cmd_spin": "spin",\n'
    '  "cmd_bj": "bj",\n'
    '  "cmd_hit": "hit",\n'
    '  "cmd_stand": "stand",\n'
    '  "cmd_double": "double",\n'
    '  "cmd_togel": "togel atau tebak (kosong jika tidak ada)",\n'
    '  "cmd_saldo": "perintah cek saldo bot game (mis. saldo/bal/koin/uang, kosong jika tidak terlihat)",\n'
    '  "reply_to_bot": false,\n'
    '  "regex_roulette": "regex Python opsional dengan 1 capture group untuk angka 0-36 atau warna Merah/Hitam/Hijau/Red/Black/Green (kosong jika format standar)",\n'
    '  "regex_bj": "regex Python opsional dengan 1 capture group untuk hasil menang/kalah/seri/blackjack (kosong jika format standar)",\n'
    '  "regex_togel": "regex Python opsional dengan 1 capture group untuk angka keluaran togel/tebak angka (kosong jika format standar)",\n'
    '  "regex_saldo": "regex Python opsional dengan 1 capture group untuk angka saldo (kosong jika format standar)",\n'
    '  "catatan": "penjelasan singkat 1 kalimat"\n'
    '}\n'
    'Jangan membuat regex yang berisiko catastrophic backtracking (seperti (a+)+).'
)


def _validasi_regex_opsional(pola_raw, sampel_teks):
    """Validasi regex buatan AI agar aman (anti-ReDoS) dan benar-benar cocok pada sampel."""
    pola = str(pola_raw or '').strip()
    if not pola or len(pola) > 180:
        return ''
    try:
        cre = kompilasi_regex_aman(pola)
    except ValueError:
        return ''
    if not sampel_teks:
        return pola
    for t in sampel_teks:
        if cre.search(t):
            return pola
    return ''


def kalibrasi_profil_grup_ai(pesan_sampel, timeout=14):
    """Analisis sampel chat grup dengan AI ringan untuk membentuk profil format bot game."""
    if not pesan_sampel or not ai_parser_tersedia():
        return None
    potongan = []
    teks_list = []
    for m in pesan_sampel[-30:]:
        sn = str(m.get('sender_name') or 'Anggota')[:32]
        tx = str(m.get('text') or '').strip().replace('\r', '')
        if not tx:
            continue
        teks_list.append(tx)
        potongan.append(f'[{str(m.get("ts") or "")[:16]}] {sn}: {tx[:260]}')
    if not potongan:
        return None

    user_p = 'Sampel pesan grup WhatsApp:\n' + '\n---\n'.join(potongan)
    res = panggil_ai_json(_SYS_KALIBRASI, user_p, timeout=timeout)
    if not res:
        return None
    d = res['data']

    pref = str(d.get('prefix') or '/').strip()
    if pref not in ('/', '.', '!', '#'):
        pref = '/'

    def _clean_cmd(k, default, allowed=None):
        v = re.sub(r'[^a-zA-Z0-9_-]', '', str(d.get(k) or '').strip().lstrip('/.!#').lower())
        if not v:
            return default
        if allowed is not None and v not in allowed:
            return default
        return v

    profil = {
        'bot_sender': str(d.get('bot_sender') or '').strip()[:60],
        'prefix': pref,
        'cmd_roulette': _clean_cmd('cmd_roulette', 'roulette', {'roulette', 'rolet', 'rl'}),
        'cmd_spin': _clean_cmd('cmd_spin', 'spin', {'spin', 'putar'}),
        'cmd_bj': _clean_cmd('cmd_bj', 'bj', {'bj', 'blackjack'}),
        'cmd_hit': _clean_cmd('cmd_hit', 'hit', {'hit'}),
        'cmd_stand': _clean_cmd('cmd_stand', 'stand', {'stand'}),
        'cmd_double': _clean_cmd('cmd_double', 'double', {'double', 'dbl'}),
        'cmd_togel': _clean_cmd('cmd_togel', '', {'togel', 'tg', 'tebak', 'tebakangka', 'lotre', 'lottery'}),
        'cmd_saldo': _clean_cmd('cmd_saldo', '', {'saldo', 'bal', 'balance', 'koin', 'coins', 'dompet', 'wallet', 'ceksaldo'}),
        'reply_to_bot': bool(d.get('reply_to_bot', False)),
        'regex_roulette': _validasi_regex_opsional(d.get('regex_roulette'), teks_list),
        'regex_bj': _validasi_regex_opsional(d.get('regex_bj'), teks_list),
        'regex_togel': _validasi_regex_opsional(d.get('regex_togel'), teks_list),
        'regex_saldo': _validasi_regex_opsional(d.get('regex_saldo'), teks_list),
        'catatan': str(d.get('catatan') or '').strip()[:200],
        'ai_provider': f'{res["provider"]}:{res["model"]}',
    }
    return profil


# ---------------------------------------------------------------------------
# 2. Fallback Live Auto-Play Event Parser (< 1 detik saat regex lokal gagal)
# ---------------------------------------------------------------------------
_SYS_EVENT_LIVE = (
    'Kamu parser event live bot game WhatsApp (Roulette, Blackjack, Togel/Tebak Angka, & Saldo). '
    'Ekstrak data faktual dari 1 pesan bot menjadi JSON SAJA:\n'
    '{\n'
    '  "event_type": "roulette_lobby" | "roulette_result" | "bj_hand" | "bj_result" | "togel_result" | "balance" | "cooldown" | "insufficient_balance" | "other",\n'
    '  "player": "nama/nomor pemain jika disebut, atau kosong",\n'
    '  "saldo": integer sisa saldo terbaru atau null,\n'
    '  "delta_koin": integer perubahan koin (+ menang / - kalah) atau null,\n'
    '  "roulette_number": string "0"-"36" atau "00" atau null,\n'
    '  "roulette_color": "Merah" | "Hitam" | "Hijau" | null,\n'
    '  "togel_number": string angka keluaran togel/tebak angka ("7", "07", "4829") atau null,\n'
    '  "outcome": "menang" | "kalah" | "seri" | "blackjack" | null,\n'
    '  "player_total": integer 4-21 jika bj_hand atau null,\n'
    '  "is_soft": boolean (true jika player punya As bernilai 11 di bj_hand),\n'
    '  "num_cards": integer jumlah kartu player (default 2),\n'
    '  "dealer_upcard": integer 2-11 (As=11, J/Q/K=10) jika bj_hand atau null,\n'
    '  "cooldown_seconds": integer detik tunggu jika cooldown atau null\n'
    '}\n'
    'Aturan ketat: bedakan roulette_lobby (taruhan diterima / menunggu /spin) dari roulette_result (hasil akhir roda); jangan menebak angka jika tidak ada di pesan.'
)


def _int_aman(val, lo=None, hi=None):
    if val is None or isinstance(val, bool):
        return None
    try:
        n = int(round(float(str(val).replace(',', '').strip())))
    except (ValueError, TypeError):
        return None
    if lo is not None and n < lo:
        return None
    if hi is not None and n > hi:
        return None
    return n


def parse_event_game_ai(teks, game_aktif='', timeout=8):
    """Parse 1 pesan live bot teman via AI saat regex lokal tidak mengenali formatnya."""
    isi = str(teks or '').strip()
    if not isi or len(isi) < 4 or not ai_parser_tersedia():
        return None
    user_p = f'Game aktif saat ini: {game_aktif or "umum"}\nPesan bot teman:\n{isi[:1200]}'
    res = panggil_ai_json(_SYS_EVENT_LIVE, user_p, timeout=timeout)
    if not res:
        return None
    d = res['data']
    etype = str(d.get('event_type') or 'other').strip().lower()
    if etype not in (
        'roulette_lobby', 'roulette_result', 'bj_hand', 'bj_result',
        'togel_result', 'balance', 'cooldown', 'insufficient_balance', 'other',
    ):
        return None

    r_num = d.get('roulette_number')
    r_num_s = str(r_num).strip() if r_num is not None else None
    if r_num_s is not None and not re.fullmatch(r'(?:00|[1-2]?\d|3[0-6])', r_num_s):
        r_num_s = None

    t_num = d.get('togel_number')
    t_num_s = str(t_num).strip() if t_num is not None else None
    if t_num_s is not None and not re.fullmatch(r'\d{1,4}', t_num_s):
        t_num_s = None

    r_col_raw = str(d.get('roulette_color') or '').strip().lower()
    peta_col = {'merah': 'Merah', 'red': 'Merah', 'hitam': 'Hitam', 'black': 'Hitam', 'hijau': 'Hijau', 'green': 'Hijau'}
    r_col = peta_col.get(r_col_raw)

    out_raw = str(d.get('outcome') or '').strip().lower()
    peta_out = {
        'menang': 'menang', 'win': 'menang', 'won': 'menang',
        'kalah': 'kalah', 'lose': 'kalah', 'lost': 'kalah',
        'seri': 'seri', 'draw': 'seri', 'push': 'seri', 'tie': 'seri',
        'blackjack': 'blackjack', 'bj': 'blackjack',
    }
    outcome = peta_out.get(out_raw)

    return {
        'event_type': etype,
        'player': str(d.get('player') or '').strip()[:40],
        'saldo': _int_aman(d.get('saldo'), lo=0, hi=10**13),
        'delta_koin': _int_aman(d.get('delta_koin'), lo=-10**12, hi=10**12),
        'roulette_number': r_num_s,
        'roulette_color': r_col,
        'togel_number': t_num_s,
        'outcome': outcome,
        'player_total': _int_aman(d.get('player_total'), lo=4, hi=21),
        'is_soft': bool(d.get('is_soft', False)),
        'num_cards': _int_aman(d.get('num_cards'), lo=2, hi=12) or 2,
        'dealer_upcard': _int_aman(d.get('dealer_upcard'), lo=2, hi=11),
        'cooldown_seconds': _int_aman(d.get('cooldown_seconds'), lo=1, hi=300),
        'ai_provider': f'{res["provider"]}:{res["model"]}',
    }


# ---------------------------------------------------------------------------
# 3. Fallback Ekstraksi Saldo & Pemenang Batch (hanya jika regex lokal 0 hasil)
# ---------------------------------------------------------------------------
_SYS_INTEL_BATCH = (
    'Ekstrak informasi saldo pemain dan siapa yang menang/kalah dari potongan chat grup game WhatsApp berikut. '
    'Jawab HANYA JSON valid:\n'
    '{\n'
    '  "bot_sender": "nama bot game jika terlihat",\n'
    '  "saldo_pemain": [{"nama": "Budi", "saldo": 12500}],\n'
    '  "hasil_terakhir": [{"pemain": "Budi", "game": "Roulette|Blackjack|Game", "hasil": "menang|kalah|seri|blackjack", "delta": 500, "detail": "Merah 17"}]\n'
    '}\n'
    'Hanya masukkan fakta yang benar-benar tertulis di chat. Jika kosong, isi array [].'
)


def ekstrak_intel_batch_ai(pesan_list, timeout=12):
    """Fallback AI untuk `/gm info`, `/gm saldo`, `/gm menang` bila format bot sangat non-standar."""
    if not pesan_list or not ai_parser_tersedia():
        return None
    potongan = []
    for m in pesan_list[-35:]:
        sn = str(m.get('sender_name') or 'Anggota')[:32]
        tx = str(m.get('text') or '').strip().replace('\r', '')
        if tx:
            potongan.append(f'[{str(m.get("ts") or "")[:16]}] {sn}: {tx[:240]}')
    if not potongan:
        return None
    res = panggil_ai_json(_SYS_INTEL_BATCH, '\n---\n'.join(potongan), timeout=timeout)
    if not res:
        return None
    d = res['data']
    saldos = []
    for item in d.get('saldo_pemain') or []:
        if not isinstance(item, dict):
            continue
        nm = str(item.get('nama') or '').strip()[:40]
        sv = _int_aman(item.get('saldo'), lo=0, hi=10**13)
        if nm and sv is not None:
            saldos.append({'nama': nm, 'saldo': sv})
    hasils = []
    for item in d.get('hasil_terakhir') or []:
        if not isinstance(item, dict):
            continue
        nm = str(item.get('pemain') or '').strip()[:40]
        hs = str(item.get('hasil') or '').strip().lower()
        if nm and hs in ('menang', 'kalah', 'seri', 'blackjack'):
            hasils.append({
                'pemain': nm,
                'game': str(item.get('game') or 'Game').strip()[:20],
                'hasil': hs,
                'delta': _int_aman(item.get('delta'), lo=-10**12, hi=10**12),
                'detail': str(item.get('detail') or '').strip()[:40],
            })
    return {
        'bot_sender': str(d.get('bot_sender') or '').strip()[:60],
        'saldo_pemain': saldos,
        'hasil_terakhir': hasils,
        'ai_provider': f'{res["provider"]}:{res["model"]}',
    }
