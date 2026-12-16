"""Adapter REST ringan (OpenAI-compatible) untuk provider fallback gratis (Groq & OpenRouter :free).

Zero dependensi tambahan (murni `requests` standar) sehingga sangat ramah untuk Termux/Android maupun VPS kecil.
Menerjemahkan payload & tool calling Gemini <-> OpenAI-compatible secara transparan agar seluruh
tool domain bot-wa tetap berfungsi saat Gemini terkena 429/503/timeout.
"""
import json
import os

try:
    import requests
except ImportError:
    requests = None

GROQ_DEFAULT_BASE_URL = 'https://api.groq.com/openai/v1/chat/completions'
GROQ_DEFAULT_MODELS = (
    'llama-3.3-70b-versatile',
    'llama-3.1-8b-instant',
)

OPENROUTER_DEFAULT_BASE_URL = 'https://openrouter.ai/api/v1/chat/completions'
OPENROUTER_DEFAULT_MODELS = (
    'openrouter/free',
    'meta-llama/llama-3.3-70b-instruct:free',
)

_STATUS_SEMENTARA_PROVIDER = (408, 429, 500, 502, 503, 504)


class ProviderFallbackGagal(Exception):
    """Kesalahan pemanggilan provider REST fallback (Groq / OpenRouter)."""

    def __init__(self, pesan, *, status_code=None, sementara=False, permanen=False, timeout=False):
        super().__init__(pesan)
        self.status_code = status_code
        self.sementara = sementara
        self.permanen = permanen
        self.timeout = timeout


def _parse_daftar_model(raw, bawaan):
    teks = str(raw or '').strip()
    if not teks:
        return tuple(bawaan)
    hasil = []
    for item in teks.split(','):
        m = item.strip()
        if m and m not in hasil:
            hasil.append(m)
    return tuple(hasil) if hasil else tuple(bawaan)


def daftar_provider_cadangan(env=None):
    """Kembalikan daftar konfigurasi provider cadangan yang memiliki API key terisi.

    Jika API key suatu provider kosong, provider dilewati otomatis tanpa error/crash.
    """
    sumber = os.environ if env is None else env
    urutan_raw = str(sumber.get('ASK_FALLBACK_PROVIDERS') or 'groq,openrouter').strip().lower()
    urutan = [p.strip() for p in urutan_raw.split(',') if p.strip()]
    if not urutan:
        urutan = ['groq', 'openrouter']

    hasil = []
    sudah = set()
    for nama in urutan:
        if nama in sudah:
            continue
        if nama == 'groq':
            key = str(sumber.get('ASK_GROQ_API_KEY') or sumber.get('GROQ_API_KEY') or '').strip()
            if not key:
                continue
            sudah.add('groq')
            hasil.append({
                'name': 'groq',
                'api_key': key,
                'base_url': str(sumber.get('ASK_GROQ_BASE_URL') or GROQ_DEFAULT_BASE_URL).strip(),
                'models': _parse_daftar_model(sumber.get('ASK_GROQ_MODELS'), GROQ_DEFAULT_MODELS),
                'extra_headers': {},
            })
        elif nama == 'openrouter':
            key = str(sumber.get('ASK_OPENROUTER_API_KEY') or sumber.get('OPENROUTER_API_KEY') or '').strip()
            if not key:
                continue
            sudah.add('openrouter')
            hasil.append({
                'name': 'openrouter',
                'api_key': key,
                'base_url': str(sumber.get('ASK_OPENROUTER_BASE_URL') or OPENROUTER_DEFAULT_BASE_URL).strip(),
                'models': _parse_daftar_model(sumber.get('ASK_OPENROUTER_MODELS'), OPENROUTER_DEFAULT_MODELS),
                'extra_headers': {
                    'HTTP-Referer': str(sumber.get('ASK_OPENROUTER_REFERER') or 'https://github.com/AtayaFiqriRisqullah/bot-wa').strip(),
                    'X-Title': str(sumber.get('ASK_OPENROUTER_TITLE') or 'Bot-WA Assistant').strip(),
                },
            })
    return hasil


def kumpulkan_kunci_cadangan(env=None):
    """Kumpulkan seluruh API key cadangan aktif untuk proteksi sanitasi output rahasia."""
    return [p['api_key'] for p in daftar_provider_cadangan(env=env) if p.get('api_key')]


def _normalisasi_schema_openai(schema):
    """Pastikan skema parameter tool selalu valid untuk OpenAI/Groq/OpenRouter (termasuk properties wajib)."""
    if not isinstance(schema, dict):
        return {'type': 'object', 'properties': {}}
    salinan = dict(schema)
    tipe = str(salinan.get('type') or 'object').lower()
    salinan['type'] = tipe
    if tipe == 'object':
        props = salinan.get('properties')
        if not isinstance(props, dict):
            salinan['properties'] = {}
        else:
            salinan['properties'] = {
                k: (_normalisasi_schema_openai(v) if isinstance(v, dict) else v)
                for k, v in props.items()
            }
    elif tipe == 'array' and isinstance(salinan.get('items'), dict):
        salinan['items'] = _normalisasi_schema_openai(salinan['items'])
    return salinan


def konversi_payload_gemini_ke_openai(payload, model, *, izinkan_tools=True, izinkan_gambar=True):
    """Konversi payload Gemini `generateContent` menjadi payload OpenAI `/chat/completions`."""
    messages = []

    sys_inst = payload.get('system_instruction') or {}
    sys_parts = sys_inst.get('parts') or []
    sys_teks = '\n\n'.join(
        str(p.get('text') or '').strip()
        for p in sys_parts
        if isinstance(p, dict) and p.get('text')
    ).strip()
    if sys_teks:
        messages.append({'role': 'system', 'content': sys_teks})

    call_counter = 0
    antrean_call_ids = []  # [(call_id, fn_name), ...]

    for item in (payload.get('contents') or []):
        role = str(item.get('role') or 'user').lower()
        parts = item.get('parts') or []

        if role == 'model':
            teks_bagian = []
            tool_calls = []
            for p in parts:
                if not isinstance(p, dict):
                    continue
                if p.get('text') and not p.get('thought'):
                    teks_bagian.append(str(p['text']))
                elif p.get('functionCall'):
                    fc = p['functionCall']
                    fn_name = str(fc.get('name') or '')
                    fn_args = fc.get('args') or {}
                    call_counter += 1
                    cid = f'call_{call_counter}'
                    antrean_call_ids.append((cid, fn_name))
                    tool_calls.append({
                        'id': cid,
                        'type': 'function',
                        'function': {
                            'name': fn_name,
                            'arguments': json.dumps(fn_args, ensure_ascii=False),
                        },
                    })
            teks_gab = '\n'.join(t for t in teks_bagian if t.strip()).strip()
            msg_asst = {'role': 'assistant', 'content': teks_gab if teks_gab else (None if tool_calls else '')}
            if tool_calls:
                msg_asst['tool_calls'] = tool_calls
            messages.append(msg_asst)
            continue

        # role == 'user': bisa berupa functionResponse (balasan tool) atau pesan pengguna biasa
        fn_resps = [p['functionResponse'] for p in parts if isinstance(p, dict) and p.get('functionResponse')]
        if fn_resps:
            for fr in fn_resps:
                fn_name = str(fr.get('name') or '')
                resp_obj = fr.get('response')
                cid = None
                for i, (cand_id, cand_name) in enumerate(antrean_call_ids):
                    if cand_name == fn_name:
                        cid = cand_id
                        antrean_call_ids.pop(i)
                        break
                if cid is None and antrean_call_ids:
                    cid, _ = antrean_call_ids.pop(0)
                if cid is None:
                    call_counter += 1
                    cid = f'call_{call_counter}'
                messages.append({
                    'role': 'tool',
                    'tool_call_id': cid,
                    'name': fn_name,
                    'content': json.dumps(resp_obj if resp_obj is not None else {}, ensure_ascii=False),
                })
            continue

        teks_list = []
        konten_multi = []
        ada_gambar = False
        for p in parts:
            if not isinstance(p, dict):
                continue
            if p.get('text'):
                t = str(p['text'])
                teks_list.append(t)
                konten_multi.append({'type': 'text', 'text': t})
            elif p.get('inline_data'):
                inl = p['inline_data']
                mime = str(inl.get('mime_type') or 'application/octet-stream').split(';')[0].strip().lower()
                b64 = str(inl.get('data') or '').strip()
                if izinkan_gambar and mime.startswith('image/') and b64:
                    ada_gambar = True
                    konten_multi.append({
                        'type': 'image_url',
                        'image_url': {'url': f'data:{mime};base64,{b64}'},
                    })
                else:
                    catatan = (
                        f'[Lampiran {mime} tidak dapat dibaca langsung pada model fallback ini; '
                        'sampaikan dengan jujur jika perlu lampiran diproses ulang saat Gemini pulih.]'
                    )
                    teks_list.append(catatan)
                    konten_multi.append({'type': 'text', 'text': catatan})

        if ada_gambar:
            messages.append({'role': 'user', 'content': konten_multi})
        else:
            messages.append({'role': 'user', 'content': '\n\n'.join(teks_list) if teks_list else '(kosong)'})

    body = {
        'model': model,
        'messages': messages,
    }

    if izinkan_tools and payload.get('tools'):
        tools_oa = []
        for tgroup in payload['tools']:
            if not isinstance(tgroup, dict):
                continue
            for decl in (tgroup.get('function_declarations') or []):
                nama = str(decl.get('name') or '').strip()
                if not nama:
                    continue
                tools_oa.append({
                    'type': 'function',
                    'function': {
                        'name': nama,
                        'description': str(decl.get('description') or ''),
                        'parameters': _normalisasi_schema_openai(decl.get('parameters')),
                    },
                })
        if tools_oa:
            body['tools'] = tools_oa
            body['tool_choice'] = 'auto'

    return body


def konversi_respons_openai_ke_gemini(data):
    """Normalisasi respons OpenAI `/chat/completions` menjadi struktur `candidates` milik Gemini."""
    choices = data.get('choices') or []
    if not choices or not isinstance(choices[0], dict):
        raise ProviderFallbackGagal('Respons provider cadangan kosong (tanpa choices).')
    msg = choices[0].get('message') or {}
    parts = []

    konten = msg.get('content')
    if isinstance(konten, str) and konten.strip():
        parts.append({'text': konten})
    elif isinstance(konten, list):
        pot = []
        for blok in konten:
            if isinstance(blok, dict) and blok.get('type') == 'text' and blok.get('text'):
                pot.append(str(blok['text']))
        if pot:
            parts.append({'text': ''.join(pot)})

    for tc in (msg.get('tool_calls') or []):
        if not isinstance(tc, dict):
            continue
        fn = tc.get('function') or {}
        nama = str(fn.get('name') or '').strip()
        if not nama:
            continue
        raw_args = fn.get('arguments')
        if isinstance(raw_args, dict):
            args_obj = raw_args
        elif isinstance(raw_args, str) and raw_args.strip():
            try:
                parsed = json.loads(raw_args)
                args_obj = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                args_obj = {}
        else:
            args_obj = {}
        parts.append({'functionCall': {'name': nama, 'args': args_obj}})

    if not parts:
        raise ProviderFallbackGagal('Respons provider cadangan tidak berisi teks maupun tool call.')
    return {'candidates': [{'content': {'role': 'model', 'parts': parts}}]}


def panggil_openai_compatible(provider_cfg, model, payload, *, timeout=30.0):
    """Kirim permintaan ke Groq / OpenRouter dan kembalikan dict respons berformat Gemini.

    Jika model gratis tertentu menolak `tools` atau `image_url` (HTTP 400/404), otomatis mencoba ulang
    sekali tanpa fitur yang ditolak agar balasan teks tetap berjalan mulus.
    """
    if requests is None:
        raise ProviderFallbackGagal('Library requests belum terpasang.', permanen=True)

    nama_prov = provider_cfg['name']
    url = provider_cfg['base_url']
    headers = {
        'Authorization': f'Bearer {provider_cfg["api_key"]}',
        'Content-Type': 'application/json',
    }
    headers.update(provider_cfg.get('extra_headers') or {})

    izinkan_tools = bool(payload.get('tools'))
    izinkan_gambar = True

    for percobaan in range(2):
        body = konversi_payload_gemini_ke_openai(
            payload,
            model,
            izinkan_tools=izinkan_tools,
            izinkan_gambar=izinkan_gambar,
        )
        try:
            resp = requests.post(url, headers=headers, json=body, timeout=max(5.0, float(timeout)))
        except requests.exceptions.Timeout as e:
            raise ProviderFallbackGagal(
                f'{nama_prov}:{model} melewati batas waktu tunggu.',
                sementara=True,
                timeout=True,
            ) from e
        except requests.exceptions.RequestException as e:
            raise ProviderFallbackGagal(
                f'{nama_prov}:{model} gagal jaringan ({type(e).__name__}).',
                sementara=True,
            ) from e

        if resp.status_code == 200:
            try:
                return konversi_respons_openai_ke_gemini(resp.json())
            except ValueError as e:
                raise ProviderFallbackGagal(f'Respons {nama_prov}:{model} bukan JSON valid.', sementara=True) from e

        isi_err = (resp.text or '')[:300]
        low_err = isi_err.lower()

        # Retry sekali bila model gratis tertentu menolak parameter tools atau vision
        if percobaan == 0 and resp.status_code in (400, 404, 422):
            diubah = False
            if izinkan_tools and any(k in low_err for k in ('tool', 'function', 'tool_choice', 'tool use')):
                izinkan_tools = False
                diubah = True
            if izinkan_gambar and any(k in low_err for k in ('image', 'vision', 'multimodal')):
                izinkan_gambar = False
                diubah = True
            if diubah:
                print(f'[ask] {nama_prov}:{model} tidak mendukung tools/vision, coba ulang mode teks murni')
                continue

        if resp.status_code in _STATUS_SEMENTARA_PROVIDER:
            raise ProviderFallbackGagal(
                f'{nama_prov}:{model} sibuk/error ({resp.status_code}).',
                status_code=resp.status_code,
                sementara=True,
            )
        raise ProviderFallbackGagal(
            f'{nama_prov}:{model} error {resp.status_code}: {isi_err[:140]}',
            status_code=resp.status_code,
            permanen=resp.status_code in (401, 402, 403, 404),
        )

    raise ProviderFallbackGagal(f'{nama_prov}:{model} gagal dipanggil.', sementara=True)
