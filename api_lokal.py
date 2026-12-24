import asyncio
import base64
import binascii
import os
import re
import tempfile
import threading
from typing import Any

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

import config
from game_engine import GameAutoManager, MemoriDB, jalankan_perintah_game_lokal
from game_engine.ai_parser import info_provider_ai
from media_hub import hub_media
from otak import pengingat_berkala, proses_pesan_lengkap

app = FastAPI(title='Bot WA Auto-Play Game & Asisten Lokal')

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_MAKS_IMPOR_TXT_BYTE = 25 * 1024 * 1024  # 25 MB

_game_lock = threading.Lock()
_game_db: MemoriDB | None = None
_game_mgr: GameAutoManager | None = None


def _resolve_game_db_path() -> str:
    """Tentukan lokasi database SQLite arsip game dengan kompatibilitas arsip lama."""
    custom = (getattr(config, 'GAME_DB_PATH', '') or '').strip()
    if custom:
        return custom
    legacy = os.path.join(_BASE_DIR, 'ask_worker', 'memori.db')
    if os.path.isfile(legacy):
        return legacy
    return os.path.join(_BASE_DIR, 'data', 'arsip_game.db')


def get_game_engine() -> tuple[MemoriDB, GameAutoManager]:
    """Ambil singleton (MemoriDB, GameAutoManager) 100% lokal."""
    global _game_db, _game_mgr
    with _game_lock:
        if _game_db is None:
            db_path = _resolve_game_db_path()
            parent = os.path.dirname(os.path.abspath(db_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            _game_db = MemoriDB(db_path)
        if _game_mgr is None:
            _game_mgr = GameAutoManager(_game_db)
        return _game_db, _game_mgr


def set_game_engine(db: MemoriDB | None, mgr: GameAutoManager | None = None) -> None:
    """Override singleton game engine (berguna untuk pengujian unit)."""
    global _game_db, _game_mgr
    with _game_lock:
        _game_db = db
        _game_mgr = mgr if mgr is not None else (GameAutoManager(db) if db is not None else None)


class PesanMasuk(BaseModel):
    teks: str
    pengirim: str = 'default'
    is_owner: bool = True
    is_group: bool = False


class GameRecordBody(BaseModel):
    chat_id: str
    msg_id: str = ''
    sender_jid: str = ''
    sender_name: str = ''
    phone: str = ''
    text: str = ''
    chat_name: str = ''
    ts: str = ''
    mentioned_jids: list[str] = []
    bot_phone: str = ''
    bot_lid: str = ''


class GameRecordBatchBody(BaseModel):
    chat_id: str
    chat_name: str = ''
    is_group: bool = True
    messages: list[dict[str, Any]] = []


class GameSyncParticipantsBody(BaseModel):
    chat_id: str
    participants: list[dict[str, Any]] = []


class GameImportTxtBody(BaseModel):
    filename: str = 'export.txt'
    data_base64: str = ''
    nama_arsip: str = ''
    is_owner: bool = False


class GameControlBody(BaseModel):
    chat_id: str
    is_group: bool = False
    is_owner: bool = False
    teks: str = ''
    bot_phone: str = ''
    bot_lid: str = ''
    sender_name: str = ''


class GameEventBody(BaseModel):
    chat_id: str
    msg_id: str = ''
    sender_jid: str = ''
    sender_name: str = ''
    sender_phone: str = ''
    text: str = ''
    quoted_stanza_id: str = ''
    quoted_participant: str = ''
    mentioned_jids: list[str] = []
    bot_phone: str = ''
    bot_lid: str = ''
    remote_jid_alt: str = ''
    msg_key: dict[str, Any] | None = None


class GameSentBody(BaseModel):
    chat_id: str
    wa_msg_id: str = ''
    text: str = ''
    bot_jid: str = ''
    bot_phone: str = ''
    ts: str = ''


@app.get('/health')
def health():
    db, mgr = get_game_engine()
    return {
        'ok': True,
        'mode': 'command_and_game_hybrid',
        'rag_engine': 'sqlite_fts5' if db.fts5_aktif else 'like_fallback',
        'ai_parser': info_provider_ai(),
        'max_history_per_chat': db.batas_arsip_per_chat(),
        'total_archived_messages': db.total_pesan_tersimpan(),
        'active_game_groups': mgr.grup_aktif(),
    }


@app.post('/proses')
def proses(pesan: PesanMasuk):
    """Jalankan seluruh perintah klasik (keuangan, cuaca, jadwal, catatan, gmail, musik)."""
    hasil = proses_pesan_lengkap(
        pesan.teks,
        pengirim=pesan.pengirim,
        is_owner=pesan.is_owner,
    )
    return {
        'balasan': hasil['teks'],
        'gambar_base64': hasil.get('gambar_base64'),
        'caption': hasil.get('caption'),
        'dikenal': bool(hasil.get('dikenal', True)),
    }


@app.get('/pengingat')
def pengingat():
    """Dipanggil berkala oleh bot-baileys (tiap menit) untuk mengirim pengingat proaktif."""
    return {'pesan': pengingat_berkala()}


# ---------------------------------------------------------------------------
# Engine Arsip Chat (50.000+ pesan), Intel Grup, & Auto-Play Game (Roulette & BJ)
# ---------------------------------------------------------------------------

@app.post('/game/record')
def game_record(body: GameRecordBody):
    db, mgr = get_game_engine()
    if body.chat_id and body.text:
        db.rekam_pesan(
            body.chat_id,
            body.msg_id,
            body.sender_jid,
            body.sender_name,
            body.text,
            phone=body.phone,
            chat_name=body.chat_name,
            ts=body.ts,
        )
        if mgr.ada_bounty_aktif():
            notif = mgr.cek_pengumuman_bounty_eksternal(
                chat_id=body.chat_id,
                chat_name=body.chat_name,
                sender_jid=body.sender_jid,
                sender_name=body.sender_name,
                sender_phone=body.phone,
                text=body.text,
                mentioned_jids=body.mentioned_jids,
                bot_phone=body.bot_phone,
                bot_lid=body.bot_lid,
            )
            if notif:
                return {'ok': True, **notif}
    return {'ok': True}


@app.post('/game/record_batch')
def game_record_batch(body: GameRecordBatchBody):
    db, _ = get_game_engine()
    if not body.chat_id or not body.messages:
        return {'ok': True, 'inserted': 0, 'skipped': 0, 'total_chat': 0}
    res = db.rekam_pesan_batch(
        body.chat_id,
        body.messages,
        chat_name=body.chat_name,
        is_group=body.is_group,
        tandai_tersummarize=True,
    )
    return {'ok': True, **res}


@app.post('/game/sync_participants')
def game_sync_participants(body: GameSyncParticipantsBody):
    db, _ = get_game_engine()
    if body.chat_id and body.participants:
        db.sinkron_peserta(body.chat_id, body.participants)
    return {'ok': True}


@app.post('/game/impor_txt')
def game_impor_txt(body: GameImportTxtBody):
    """Impor file Export Chat WhatsApp (.txt) hingga 25 MB langsung ke arsip SQLite lokal."""
    if not body.is_owner:
        raise HTTPException(status_code=403, detail='Impor arsip chat hanya untuk Owner.')
    if not body.data_base64:
        return {'ok': False, 'teks': '⚠️ File `.txt` kosong atau tidak terbaca.'}

    try:
        raw_bytes = base64.b64decode(body.data_base64, validate=True)
    except (binascii.Error, ValueError):
        return {'ok': False, 'teks': '⚠️ Gagal mendekode lampiran `.txt`.'}

    if not raw_bytes:
        return {'ok': False, 'teks': '⚠️ File `.txt` kosong.'}
    if len(raw_bytes) > _MAKS_IMPOR_TXT_BYTE:
        return {'ok': False, 'teks': '⚠️ Ukuran file terlalu besar (maksimal 25 MB).'}

    nama_asli = os.path.basename((body.filename or 'export.txt').strip()) or 'export.txt'
    stem = os.path.splitext(nama_asli)[0]
    stem_bersih = re.sub(
        r'^(?:whatsapp\s+chat\s+with|chat\s+whatsapp\s+dengan)\s+',
        '',
        stem,
        flags=re.IGNORECASE,
    ).strip()
    label_arsip = (body.nama_arsip or '').strip() or stem_bersih or 'Arsip WA'

    db, _ = get_game_engine()
    target_cid = ''
    target_name = label_arsip
    label_low = label_arsip.lower()
    for item in db.daftar_chat_tersimpan(limit=100):
        cid_i = str(item.get('chat_id') or '')
        nm_i = str(item.get('chat_name') or '').strip()
        if cid_i.lower() == label_low or (nm_i and nm_i.lower() == label_low):
            target_cid = cid_i
            target_name = nm_i or label_arsip
            break

    if not target_cid:
        slug = re.sub(r'[^a-z0-9]+', '_', label_low).strip('_')[:48] or 'arsip_wa'
        target_cid = f'import:{slug}'

    tmp_path = ''
    try:
        with tempfile.NamedTemporaryFile(mode='wb', suffix='.txt', delete=False) as tf:
            tf.write(raw_bytes)
            tmp_path = tf.name
        res = db.impor_export_wa_txt(tmp_path, target_cid, chat_name=target_name)
    except ValueError as e:
        return {'ok': False, 'teks': f'⚠️ {e}'}
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    return {
        'ok': True,
        'chat_id': target_cid,
        'chat_name': target_name,
        **res,
        'teks': (
            f'✅ *Impor Export Chat WA Selesai!*\n'
            f'• Arsip: *{target_name}* (`{target_cid}`)\n'
            f'• Terbaca: {res["parsed"]:,} pesan\n'
            f'• Baru masuk: {res["inserted"]:,} · Duplikat dilewati: {res["skipped"]:,}\n'
            f'• Total arsip grup ini: {res["total_chat"]:,} pesan\n\n'
            f'Lanjut analisis cepat:\n'
            f'• `/gm pilih {target_name}`\n'
            f'• `/gm scan` · `/gm info` · `/gm menang` · `/gm stats rl`'
        ),
    }


@app.post('/game/control')
def game_control(body: GameControlBody):
    if not body.is_owner:
        raise HTTPException(status_code=403, detail='Kontrol /gm & /stopgame khusus untuk Owner.')
    db, mgr = get_game_engine()
    return jalankan_perintah_game_lokal(
        mgr,
        db,
        body.teks,
        chat_id=body.chat_id,
        is_group=body.is_group,
        bot_phone=body.bot_phone,
        bot_lid=body.bot_lid,
        sender_name=body.sender_name,
    )


@app.post('/game/event')
def game_event(body: GameEventBody):
    _, mgr = get_game_engine()
    return mgr.proses_event_grup(
        chat_id=body.chat_id,
        msg_id=body.msg_id,
        sender_jid=body.sender_jid,
        sender_name=body.sender_name,
        sender_phone=body.sender_phone,
        text=body.text,
        quoted_stanza_id=body.quoted_stanza_id,
        quoted_participant=body.quoted_participant,
        mentioned_jids=body.mentioned_jids,
        bot_phone=body.bot_phone,
        bot_lid=body.bot_lid,
        remote_jid_alt=body.remote_jid_alt,
        msg_key=body.msg_key,
    )


@app.post('/game/poll')
def game_poll():
    _, mgr = get_game_engine()
    return mgr.poll_aksi()


@app.post('/game/sent')
def game_sent(body: GameSentBody):
    db, mgr = get_game_engine()
    mgr.catat_command_terkirim(body.chat_id, body.wa_msg_id)
    if body.chat_id and body.text:
        db.rekam_pesan(
            body.chat_id,
            body.wa_msg_id,
            body.bot_jid or 'bot:kita',
            'BotKita',
            body.text,
            phone=body.bot_phone,
            ts=body.ts,
        )
    return {'ok': True}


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