import asyncio
import hmac
from typing import Any

import requests
from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

import config
from media_hub import hub_media
from otak import (
    pengingat_berkala,
    proses_media,
    proses_pesan_lengkap,
    ringkasan_konteks_lokal_owner,
)

app = FastAPI(title='Bot WA Keuangan & Produktivitas')


class PesanMasuk(BaseModel):
    teks: str
    pengirim: str = 'default'
    mode_dm_ask: bool = False
    is_owner: bool = True
    is_group: bool = False


class MediaMasuk(BaseModel):
    jenis: str              # 'gambar' atau 'audio'
    mime_type: str = ''
    data_base64: str
    caption: str = ''
    pengirim: str = 'default'


class AskRecordBody(BaseModel):
    chat_id: str
    msg_id: str
    sender_jid: str = ''
    sender_name: str = ''
    phone: str = ''
    text: str = ''
    chat_name: str = ''
    ts: str = ''


class AskRecordBatchBody(BaseModel):
    chat_id: str
    chat_name: str = ''
    is_group: bool = True
    messages: list[dict[str, Any]] = []


class AskSyncParticipantsBody(BaseModel):
    chat_id: str
    participants: list[dict[str, Any]] = []


class AskQueryBody(BaseModel):
    chat_id: str
    msg_id: str = ''
    is_group: bool = False
    sender_jid: str = ''
    sender_name: str = ''
    is_owner: bool = False
    prompt_text: str = ''
    reply_context: str = ''
    inbox_files: list[dict[str, Any]] = []
    participants: list[dict[str, Any]] = []


class AskToggleBody(BaseModel):
    chat_id: str
    enabled: bool
    is_global: bool = False


class AskTrackAiBody(BaseModel):
    chat_id: str
    wa_msg_id: str
    wa_msg_key: dict[str, Any]
    prompt_msg_id: str = ''
    reply_text: str = ''


class AskClearLookupBody(BaseModel):
    chat_id: str
    jumlah: int = 1
    target_wa_msg_id: str = ''


class AskMarkClearedBody(BaseModel):
    ids: list[int] = []


class AskApproveBody(BaseModel):
    code: str
    setuju: bool = True


class AskPersonaBody(BaseModel):
    aksi: str = 'get'
    teks: str = ''


def _timeout_ask_proxy():
    return max(30, int(getattr(config, 'ASK_TIMEOUT_DETIK', 75) or 75) + 15)


def _eksekusi_slash_lokal(command, pengirim='default', is_owner=True):
    """Eksekutor in-process untuk tool domain terstruktur milik AI (khusus Owner)."""
    if not is_owner:
        raise PermissionError('Eksekusi command slash melalui AI hanya diizinkan untuk Owner.')
    cmd = str(command or '').strip()
    if not cmd.startswith('/'):
        raise ValueError('Perintah harus diawali "/".')
    return proses_pesan_lengkap(
        cmd,
        pengirim=pengirim,
        izinkan_fallback_ai_chat=False,
        is_owner=True,
    )


def _panggil_ask_worker(path, body, timeout=60):
    target = (getattr(config, 'ASK_WORKER_URL', 'local') or 'local').strip().rstrip('/')
    if target.lower() == 'local':
        from ask_worker import server as ask_srv
        ask_srv.set_slash_executor(_eksekusi_slash_lokal)
        ask_srv.set_context_provider(ringkasan_konteks_lokal_owner)

        if path == '/record':
            return ask_srv.record_message(ask_srv.RecordMessageBody(**body))
        if path == '/record_batch':
            return ask_srv.record_message_batch(ask_srv.RecordBatchBody(**body))
        if path == '/sync_participants':
            return ask_srv.sync_participants(ask_srv.SyncParticipantsBody(**body))
        if path == '/query':
            return ask_srv.query_ask(ask_srv.QueryAskBody(**body))
        if path == '/toggle':
            return ask_srv.toggle_ask(ask_srv.ToggleAskBody(**body))
        if path == '/track_ai':
            return ask_srv.track_ai(ask_srv.TrackAiBody(**body))
        if path == '/clear_lookup':
            return ask_srv.clear_lookup(ask_srv.ClearLookupBody(**body))
        if path == '/mark_cleared':
            return ask_srv.mark_cleared(ask_srv.MarkClearedBody(**body))
        if path == '/approve':
            return ask_srv.approve_request(ask_srv.ApproveBody(**body))
        if path == '/persona':
            return ask_srv.manage_persona(ask_srv.PersonaBody(**body))
        if path == '/game/control':
            return ask_srv.game_control(ask_srv.GameControlBody(**body))
        if path == '/game/event':
            return ask_srv.game_event(ask_srv.GameEventBody(**body))
        if path == '/game/poll':
            return ask_srv.game_poll()
        if path == '/game/sent':
            return ask_srv.game_sent(ask_srv.GameSentBody(**body))
        raise HTTPException(status_code=404, detail=f'Endpoint worker tidak dikenal: {path}')

    headers = {}
    token = getattr(config, 'ASK_INTERNAL_TOKEN', '') or ''
    if token:
        headers['X-Ask-Token'] = token
    try:
        resp = requests.post(f'{target}{path}', json=body, headers=headers, timeout=timeout)
    except requests.exceptions.Timeout as e:
        if path == '/query':
            return {
                'status': 'timeout',
                'teks': '⏱️ Worker /ask melewati batas waktu tunggu. Coba kirim ulang sebentar lagi.',
                'outbox_files': [],
                'participants': [],
            }
        if path == '/approve':
            return {
                'ok': False,
                'aksi': 'timeout',
                'pesan': '⏱️ Worker /ask melewati batas waktu tunggu. Silakan ulangi /setuju sebentar lagi.',
            }
        raise HTTPException(status_code=504, detail='Worker /ask timeout') from e
    except requests.exceptions.RequestException as e:
        if path == '/query':
            return {
                'status': 'error',
                'teks': '⚠️ Layanan worker /ask sedang tidak dapat dihubungi. Coba lagi sebentar.',
                'outbox_files': [],
                'participants': [],
            }
        if path == '/approve':
            return {
                'ok': False,
                'aksi': 'error',
                'pesan': f'⚠️ Layanan worker /ask sedang tidak dapat dihubungi ({type(e).__name__}).',
            }
        raise HTTPException(status_code=503, detail=f'Worker /ask tidak dapat dihubungi ({type(e).__name__})') from e
    if resp.status_code >= 400:
        raise HTTPException(status_code=resp.status_code, detail=resp.text[:200])
    return resp.json()


@app.get('/health')
def health():
    return {'ok': True}


@app.get('/internal/context')
def internal_context(x_ask_token: str = Header(default='')):
    """Bridge read-only terotentikasi untuk mengambil snapshot konteks lokal Owner (DM pribadi saja)."""
    expected = (getattr(config, 'ASK_INTERNAL_TOKEN', '') or '').strip()
    if expected and not hmac.compare_digest((x_ask_token or '').encode('utf-8'), expected.encode('utf-8')):
        raise HTTPException(status_code=401, detail='Token worker /ask tidak valid')
    return {'konteks': ringkasan_konteks_lokal_owner()}


@app.post('/internal/slash')
def internal_slash(pesan: PesanMasuk, x_ask_token: str = Header(default='')):
    """Bridge internal terotentikasi agar worker /ask terisolasi (VPS) bisa mengeksekusi fungsi Owner."""
    expected = (getattr(config, 'ASK_INTERNAL_TOKEN', '') or '').strip()
    if expected and not hmac.compare_digest((x_ask_token or '').encode('utf-8'), expected.encode('utf-8')):
        raise HTTPException(status_code=401, detail='Token worker /ask tidak valid')
    if not pesan.is_owner:
        raise HTTPException(status_code=403, detail='Eksekusi fungsi melalui AI hanya untuk Owner.')
    cmd = (pesan.teks or '').strip()
    if not cmd.startswith('/') or '\n' in cmd or '\r' in cmd:
        raise HTTPException(status_code=400, detail='Perintah internal harus satu baris dan diawali "/".')
    if pesan.is_group:
        from ask_worker.bot_tools import PERINTAH_AMAN_GRUP
        token_cmd = cmd.split(None, 1)[0].split('@', 1)[0].lower()
        if token_cmd not in PERINTAH_AMAN_GRUP:
            raise HTTPException(status_code=403, detail='Fungsi privat Owner hanya boleh dijalankan dari DM pribadi.')
    hasil = _eksekusi_slash_lokal(cmd, pengirim=pesan.pengirim, is_owner=True)
    return {
        'balasan': hasil['teks'],
        'gambar_base64': hasil.get('gambar_base64'),
        'caption': hasil.get('caption'),
    }


@app.post('/proses')
def proses(pesan: PesanMasuk):
    # Memasukkan teks dari Node.js ke otak botmu.
    # Saat mode AI-First (ASK_AKTIF=True), teks bebas yang tidak dikenali jangan pernah membalas
    # "Pesan tidak dikenali" (termasuk bila masih ada proses node lama yang ikut memanggil /proses).
    ask_aktif = bool(getattr(config, 'ASK_AKTIF', False))
    teks_bersih = (pesan.teks or '').strip()
    boleh_fallback_ask = bool(ask_aktif and (pesan.mode_dm_ask or (pesan.is_owner and not teks_bersih.startswith('/'))))
    hasil = proses_pesan_lengkap(
        pesan.teks,
        pengirim=pesan.pengirim,
        izinkan_fallback_ai_chat=boleh_fallback_ask,
        is_owner=pesan.is_owner,
    )
    if ask_aktif and not pesan.mode_dm_ask and hasil.get('teruskan_ke_ask'):
        print(
            f'[api_lokal][WARN] /proses menerima teks bebas dari klien lama (pengirim={pesan.pengirim}) '
            'saat ASK_AKTIF=True; balasan legacy ditekan. Cek proses node/bot-baileys lama yang masih aktif.'
        )
    return {
        'balasan': hasil['teks'],
        'gambar_base64': hasil.get('gambar_base64'),
        'caption': hasil.get('caption'),
        'teruskan_ke_ask': bool(hasil.get('teruskan_ke_ask', False)),
    }


@app.post('/proses_media')
def proses_media_endpoint(media: MediaMasuk):
    # Memproses foto struk (gambar) atau voice note (audio) dari Node.js
    hasil = proses_media(
        media.jenis,
        media.mime_type,
        media.data_base64,
        caption=media.caption,
        pengirim=media.pengirim,
    )
    return {
        'balasan': hasil['teks'],
        'gambar_base64': hasil.get('gambar_base64'),
        'caption': hasil.get('caption'),
    }


@app.get('/pengingat')
def pengingat():
    # Dipanggil berkala oleh bot-baileys (tiap menit) untuk mengirim pengingat proaktif
    return {'pesan': pengingat_berkala()}


@app.post('/ask/record')
def ask_record(body: AskRecordBody):
    return _panggil_ask_worker('/record', body.model_dump(), timeout=15)


@app.post('/ask/record_batch')
def ask_record_batch(body: AskRecordBatchBody):
    return _panggil_ask_worker('/record_batch', body.model_dump(), timeout=30)


@app.post('/ask/sync_participants')
def ask_sync_participants(body: AskSyncParticipantsBody):
    return _panggil_ask_worker('/sync_participants', body.model_dump(), timeout=15)


@app.post('/ask/query')
def ask_query(body: AskQueryBody):
    return _panggil_ask_worker('/query', body.model_dump(), timeout=_timeout_ask_proxy())


@app.post('/ask/toggle')
def ask_toggle(body: AskToggleBody):
    return _panggil_ask_worker('/toggle', body.model_dump(), timeout=15)


@app.post('/ask/track_ai')
def ask_track_ai(body: AskTrackAiBody):
    return _panggil_ask_worker('/track_ai', body.model_dump(), timeout=15)


@app.post('/ask/clear_lookup')
def ask_clear_lookup(body: AskClearLookupBody):
    return _panggil_ask_worker('/clear_lookup', body.model_dump(), timeout=15)


@app.post('/ask/mark_cleared')
def ask_mark_cleared(body: AskMarkClearedBody):
    return _panggil_ask_worker('/mark_cleared', body.model_dump(), timeout=15)


@app.post('/ask/approve')
def ask_approve(body: AskApproveBody):
    return _panggil_ask_worker('/approve', body.model_dump(), timeout=_timeout_ask_proxy())


@app.post('/ask/persona')
def ask_persona(body: AskPersonaBody):
    return _panggil_ask_worker('/persona', body.model_dump(), timeout=15)


class GameControlBody(BaseModel):
    chat_id: str
    is_group: bool = False
    is_owner: bool = False
    teks: str = ''


class GameEventBody(BaseModel):
    chat_id: str
    msg_id: str = ''
    sender_jid: str = ''
    sender_name: str = ''
    sender_phone: str = ''
    text: str = ''
    quoted_stanza_id: str = ''
    mentioned_jids: list[str] = []
    bot_phone: str = ''
    bot_lid: str = ''
    msg_key: dict[str, Any] | None = None


class GameSentBody(BaseModel):
    chat_id: str
    wa_msg_id: str = ''


@app.post('/game/control')
def game_control(body: GameControlBody):
    return _panggil_ask_worker('/game/control', body.model_dump(), timeout=15)


@app.post('/game/event')
def game_event(body: GameEventBody):
    return _panggil_ask_worker('/game/event', body.model_dump(), timeout=15)


@app.post('/game/poll')
def game_poll():
    return _panggil_ask_worker('/game/poll', {}, timeout=15)


@app.post('/game/sent')
def game_sent(body: GameSentBody):
    return _panggil_ask_worker('/game/sent', body.model_dump(), timeout=10)


# ---------------------------------------------------------------------------
# Bridge Kontrol Lagu Windows PC (Morgana Companion -> VPS)
# ---------------------------------------------------------------------------

class MediaResultBody(BaseModel):
    id: str
    ok: bool = True
    message: str = ''
    now_playing: str = ''


def _cek_token_media(x_media_token: str):
    if not hub_media.verifikasi_token(x_media_token):
        raise HTTPException(status_code=401, detail='Token Media Bridge tidak valid')


@app.get('/media/status')
def media_status(x_media_token: str = Header(default='')):
    _cek_token_media(x_media_token)
    return hub_media.status_ringkas()


@app.get('/media/poll')
def media_poll(wait: float = 25.0, device: str = 'Windows PC', x_media_token: str = Header(default='')):
    _cek_token_media(x_media_token)
    cmd = hub_media.ambil_perintah_berikutnya(wait_detik=wait, device_name=device)
    return {'cmd': cmd}


@app.post('/media/result')
def media_result(body: MediaResultBody, x_media_token: str = Header(default='')):
    _cek_token_media(x_media_token)
    diterima = hub_media.terima_hasil(body.id, body.ok, message=body.message, now_playing=body.now_playing)
    return {'ok': diterima}


@app.websocket('/ws/media')
async def ws_media(websocket: WebSocket):
    token = websocket.headers.get('x-media-token') or websocket.query_params.get('token') or ''
    if not hub_media.verifikasi_token(token):
        await websocket.close(code=4401)
        return
    device = websocket.query_params.get('device') or 'Windows PC'
    await websocket.accept()
    hub_media.catat_koneksi_mulai(device_name=device, via_ws=True)
    stop_ev = asyncio.Event()

    async def pengirim():
        while not stop_ev.is_set():
            cmd = await asyncio.to_thread(hub_media.ambil_perintah_berikutnya, 1.0, device)
            if cmd is not None:
                await websocket.send_json({'type': 'cmd', 'cmd': cmd})

    task_kirim = asyncio.create_task(pengirim())
    try:
        while True:
            data = await websocket.receive_json()
            if isinstance(data, dict) and data.get('type') == 'result' and data.get('id'):
                hub_media.terima_hasil(
                    data['id'],
                    bool(data.get('ok', True)),
                    message=str(data.get('message') or ''),
                    now_playing=str(data.get('now_playing') or ''),
                )
            elif isinstance(data, dict) and data.get('type') == 'ping':
                await websocket.send_json({'type': 'pong'})
    except WebSocketDisconnect:
        pass
    finally:
        stop_ev.set()
        task_kirim.cancel()
        hub_media.catat_koneksi_selesai(via_ws=True)