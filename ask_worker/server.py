"""Server FastAPI terisolasi untuk layanan /ask Gemini AI (user OS terpisah: botask)."""
import hmac
import os
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

try:
    from dotenv import load_dotenv
    _data_dir = os.environ.get('ASK_DATA_DIR') or os.path.dirname(os.path.abspath(__file__))
    load_dotenv(os.path.join(_data_dir, '.env'))
except ImportError:
    pass

from ask_worker.gemini_ask import AskEngine

app = FastAPI(title='Bot-WA Ask Worker Terisolasi')

_ENGINE = None
_SLASH_EXECUTOR = None
_CONTEXT_PROVIDER = None


def get_engine():
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = AskEngine(slash_executor=_SLASH_EXECUTOR, context_provider=_CONTEXT_PROVIDER)
    else:
        if _SLASH_EXECUTOR is not None and _ENGINE.slash_executor is None:
            _ENGINE.set_slash_executor(_SLASH_EXECUTOR)
        if _CONTEXT_PROVIDER is not None and _ENGINE.context_provider is None:
            _ENGINE.set_context_provider(_CONTEXT_PROVIDER)
    return _ENGINE


def set_engine(engine):
    """Override instance AskEngine (khusus untuk pengujian otomatis)."""
    global _ENGINE
    _ENGINE = engine
    if _ENGINE is not None:
        if _SLASH_EXECUTOR is not None and _ENGINE.slash_executor is None:
            _ENGINE.set_slash_executor(_SLASH_EXECUTOR)
        if _CONTEXT_PROVIDER is not None and _ENGINE.context_provider is None:
            _ENGINE.set_context_provider(_CONTEXT_PROVIDER)


def set_slash_executor(fn):
    """Pasang eksekutor command slash lokal pada AskEngine aktif."""
    global _SLASH_EXECUTOR
    _SLASH_EXECUTOR = fn
    if _ENGINE is not None:
        _ENGINE.set_slash_executor(fn)


def set_context_provider(fn):
    """Pasang penyedia konteks lokal read-only Owner untuk DM pribadi (mode lokal / pengujian)."""
    global _CONTEXT_PROVIDER
    _CONTEXT_PROVIDER = fn
    if _ENGINE is not None:
        _ENGINE.set_context_provider(fn)


def _verifikasi_token(x_ask_token: str = Header(default='')):
    expected = (os.environ.get('ASK_INTERNAL_TOKEN') or '').strip()
    if not expected:
        return
    if not hmac.compare_digest((x_ask_token or '').encode('utf-8'), expected.encode('utf-8')):
        raise HTTPException(status_code=401, detail='Token worker /ask tidak valid')


class RecordMessageBody(BaseModel):
    chat_id: str
    msg_id: str
    sender_jid: str = ''
    sender_name: str = ''
    phone: str = ''
    text: str = ''
    chat_name: str = ''
    ts: str = ''


class RecordBatchBody(BaseModel):
    chat_id: str
    chat_name: str = ''
    is_group: bool = True
    messages: list[dict[str, Any]] = []


class SyncParticipantsBody(BaseModel):
    chat_id: str
    participants: list[dict[str, Any]] = []


class QueryAskBody(BaseModel):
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


class ToggleAskBody(BaseModel):
    chat_id: str
    enabled: bool
    is_global: bool = False


class TrackAiBody(BaseModel):
    chat_id: str
    wa_msg_id: str
    wa_msg_key: dict[str, Any]
    prompt_msg_id: str = ''
    reply_text: str = ''


class ClearLookupBody(BaseModel):
    chat_id: str
    jumlah: int = 1
    target_wa_msg_id: str = ''


class MarkClearedBody(BaseModel):
    ids: list[int] = []


class ApproveBody(BaseModel):
    code: str
    setuju: bool = True


class PersonaBody(BaseModel):
    aksi: str = 'get'  # get | set | reset
    teks: str = ''


@app.get('/health')
def health():
    eng = get_engine()
    return {
        'ok': True,
        'model': eng._model_utama(),
        'deep_models': list(eng._daftar_deep_models()),
        'fallback_aktif': eng._fallback_aktif(),
        'fallback_providers': [p['name'] for p in eng._provider_cadangan()],
        'thinking_level': eng._thinking_level(),
        'timeout_detik': int(eng._timeout_total()),
        'rag_engine': 'fts5' if getattr(eng.db, 'fts5_aktif', False) else 'keyword_fallback',
        'max_history_per_chat': eng.db.batas_arsip_per_chat(),
        'total_archived_messages': eng.db.total_pesan_tersimpan(),
        'active_game_groups': eng.game_agent.grup_aktif(),
        'cooldown_models': eng.cooldown_model.status(),
        'circuit': eng.sirkuit.status(),
    }


@app.post('/record', dependencies=[Depends(_verifikasi_token)])
def record_message(body: RecordMessageBody):
    eng = get_engine()
    belum = eng.rekam_pesan_grup(
        body.chat_id,
        body.msg_id,
        body.sender_jid,
        body.sender_name,
        body.text,
        phone=body.phone,
        chat_name=body.chat_name,
        ts=body.ts,
    )
    return {'ok': True, 'unsummarized': belum}


@app.post('/record_batch', dependencies=[Depends(_verifikasi_token)])
def record_message_batch(body: RecordBatchBody):
    eng = get_engine()
    res = eng.rekam_pesan_batch(
        body.chat_id,
        body.messages,
        chat_name=body.chat_name,
        is_group=body.is_group,
    )
    return {'ok': True, **res}


@app.post('/sync_participants', dependencies=[Depends(_verifikasi_token)])
def sync_participants(body: SyncParticipantsBody):
    eng = get_engine()
    eng.db.sinkron_peserta(body.chat_id, body.participants)
    return {'ok': True}


@app.post('/query', dependencies=[Depends(_verifikasi_token)])
def query_ask(body: QueryAskBody):
    eng = get_engine()
    res = eng.jawab_ask(
        chat_id=body.chat_id,
        is_group=body.is_group,
        sender_jid=body.sender_jid,
        sender_name=body.sender_name,
        is_owner=body.is_owner,
        prompt_text=body.prompt_text,
        reply_context=body.reply_context,
        inbox_files=body.inbox_files,
        participants=body.participants,
        msg_id=body.msg_id,
    )
    res['participants'] = eng.db.ambil_peserta(body.chat_id) if body.is_group else []
    return res


@app.post('/toggle', dependencies=[Depends(_verifikasi_token)])
def toggle_ask(body: ToggleAskBody):
    eng = get_engine()
    target = '__global__' if body.is_global else body.chat_id
    eng.db.set_ask_enabled(target, body.enabled)
    label = 'seluruh chat' if body.is_global else 'grup/chat ini'
    status = 'AKTIF ✅' if body.enabled else 'NONAKTIF ⏸️'
    return {'ok': True, 'teks': f'🤖 /ask untuk {label} sekarang {status}.'}


@app.post('/track_ai', dependencies=[Depends(_verifikasi_token)])
def track_ai(body: TrackAiBody):
    eng = get_engine()
    row_id = eng.db.catat_pesan_ai(
        body.chat_id,
        body.wa_msg_id,
        body.wa_msg_key,
        prompt_msg_id=body.prompt_msg_id,
        reply_text=body.reply_text,
    )
    return {'ok': True, 'id': row_id}


@app.post('/clear_lookup', dependencies=[Depends(_verifikasi_token)])
def clear_lookup(body: ClearLookupBody):
    eng = get_engine()
    items = eng.db.ambil_pesan_ai_untuk_hapus(
        body.chat_id,
        jumlah=body.jumlah,
        target_wa_msg_id=body.target_wa_msg_id,
    )
    return {'ok': True, 'items': items}


@app.post('/mark_cleared', dependencies=[Depends(_verifikasi_token)])
def mark_cleared(body: MarkClearedBody):
    eng = get_engine()
    eng.db.tandai_ai_dihapus(body.ids)
    return {'ok': True}


@app.post('/approve', dependencies=[Depends(_verifikasi_token)])
def approve_request(body: ApproveBody):
    eng = get_engine()
    res = eng.proses_approval(body.code, setuju=body.setuju)
    if res.get('chat_id') and str(res['chat_id']).endswith('@g.us'):
        res['participants'] = eng.db.ambil_peserta(res['chat_id'])
    return res


@app.post('/persona', dependencies=[Depends(_verifikasi_token)])
def manage_persona(body: PersonaBody):
    eng = get_engine()
    aksi = (body.aksi or 'get').strip().lower()
    if aksi == 'set':
        try:
            isi = eng.tulis_persona(body.teks)
        except ValueError as e:
            return {'ok': False, 'teks': f'⚠️ {e}'}
        return {'ok': True, 'teks': f'✅ Personality /ask diperbarui:\n\n{isi}'}
    if aksi == 'reset':
        isi = eng.reset_persona()
        return {'ok': True, 'teks': f'🔄 Personality /ask dikembalikan ke bawaan:\n\n{isi}'}
    return {'ok': True, 'teks': f'🎭 Personality /ask saat ini:\n\n{eng.baca_persona()}'}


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


@app.post('/game/control', dependencies=[Depends(_verifikasi_token)])
def game_control(body: GameControlBody):
    if not body.is_owner:
        raise HTTPException(status_code=403, detail='Perintah /game hanya diizinkan untuk Owner.')
    from ask_worker.game_agent import jalankan_perintah_game_lokal
    eng = get_engine()
    return jalankan_perintah_game_lokal(
        eng.game_agent,
        eng.db,
        body.teks,
        chat_id=body.chat_id,
        is_group=body.is_group,
    )


@app.post('/game/event', dependencies=[Depends(_verifikasi_token)])
def game_event(body: GameEventBody):
    eng = get_engine()
    return eng.game_agent.proses_event_grup(
        chat_id=body.chat_id,
        msg_id=body.msg_id,
        sender_jid=body.sender_jid,
        sender_name=body.sender_name,
        sender_phone=body.sender_phone,
        text=body.text,
        quoted_stanza_id=body.quoted_stanza_id,
        mentioned_jids=body.mentioned_jids,
        bot_phone=body.bot_phone,
        bot_lid=body.bot_lid,
        msg_key=body.msg_key,
    )


@app.post('/game/poll', dependencies=[Depends(_verifikasi_token)])
def game_poll():
    eng = get_engine()
    return eng.game_agent.poll_aksi()


@app.post('/game/sent', dependencies=[Depends(_verifikasi_token)])
def game_sent(body: GameSentBody):
    eng = get_engine()
    eng.game_agent.catat_command_terkirim(body.chat_id, body.wa_msg_id)
    return {'ok': True}

