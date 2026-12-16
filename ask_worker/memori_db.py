"""Penyimpanan memori grup, peserta mention, jejak pesan AI, dan antrean approval di SQLite."""
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

WIB = timezone(timedelta(hours=7))

_STOPWORDS_RAG = frozenset({
    # Indonesia umum
    'yang', 'dan', 'atau', 'dari', 'untuk', 'buat', 'dengan', 'sama', 'pada', 'dalam',
    'ini', 'itu', 'situ', 'sini', 'ada', 'tidak', 'nggak', 'enggak', 'gak', 'bukan',
    'udah', 'sudah', 'belum', 'bisa', 'mau', 'ingin', 'akan', 'lagi', 'masih', 'jadi',
    'kalau', 'kalo', 'bila', 'jika', 'tapi', 'tetapi', 'namun', 'karena', 'karna', 'sebab',
    'biar', 'agar', 'supaya', 'dong', 'sih', 'nih', 'deh', 'kok', 'kan', 'aja', 'saja',
    'lah', 'yah', 'nah', 'pun', 'juga', 'pula', 'sangat', 'banget', 'sekali', 'lebih',
    'paling', 'cuma', 'hanya', 'harus', 'perlu', 'boleh', 'mungkin', 'kayak', 'seperti',
    'aku', 'saya', 'gue', 'gua', 'kamu', 'anda', 'kau', 'kita', 'kami', 'dia', 'mereka',
    'nya', 'ku', 'mu', 'apa', 'siapa', 'kapan', 'dimana', 'mana', 'gimana', 'bagaimana',
    'kenapa', 'mengapa', 'berapa', 'tolong', 'bantu', 'coba', 'kasih', 'beri', 'tanya',
    'halo', 'hai', 'hey', 'pagi', 'siang', 'sore', 'malam', 'oke', 'okay', 'siap', 'baik',
    'makasih', 'terima', 'kasih', 'thanks', 'thank', 'tes', 'test', 'cek', 'dong', 'tadi',
    'barusan', 'kemarin', 'besok', 'lusa', 'hari', 'sekarang', 'nanti', 'dulu', 'terus',
    'menurutmu', 'menurut', 'kira', 'bang', 'kak', 'bro', 'min', 'bot', 'yah', 'hmm',
    # Inggris umum
    'the', 'and', 'for', 'with', 'from', 'that', 'this', 'these', 'those', 'are', 'was',
    'were', 'have', 'has', 'had', 'not', 'but', 'you', 'your', 'our', 'their', 'his', 'her',
    'what', 'when', 'where', 'which', 'who', 'why', 'how', 'can', 'could', 'would', 'should',
    'will', 'just', 'very', 'please', 'thanks', 'hello', 'hey', 'about', 'into', 'out',
})
_TOKEN_RAG_RE = re.compile(r'[0-9a-zA-Z_]{3,}')


def ekstrak_kata_kunci_rag(teks, maks_token=8):
    """Ekstrak kata kunci bermakna yang ringan (tanpa ML/embedding) untuk pencarian FTS5."""
    s = str(teks or '').lower()
    if not s.strip():
        return []
    kandidat = []
    sudah = set()
    for tok in _TOKEN_RAG_RE.findall(s):
        if tok in _STOPWORDS_RAG or tok.isdigit():
            continue
        if tok not in sudah:
            sudah.add(tok)
            kandidat.append(tok)
    # Prioritaskan kata lebih spesifik (panjang >= 4) sambil mempertahankan urutan kemunculan
    kandidat.sort(key=lambda t: (-len(t),))
    return kandidat[:maks_token]


def sekarang_wib():
    return datetime.now(WIB)


class MemoriDB:
    """Wrapper SQLite thread-safe untuk seluruh state backend /ask (+ RAG FTS5 ringan)."""

    def __init__(self, db_path):
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self.fts5_aktif = False
        self._init_schema()

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=NORMAL')
        return conn

    def _init_schema(self):
        with self._lock, self._connect() as conn:
            conn.executescript(
                '''
                CREATE TABLE IF NOT EXISTS group_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT NOT NULL,
                    msg_id TEXT NOT NULL,
                    sender_jid TEXT NOT NULL,
                    sender_name TEXT NOT NULL,
                    text TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    summarized INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(chat_id, msg_id)
                );
                CREATE INDEX IF NOT EXISTS idx_gm_chat_sum ON group_messages(chat_id, summarized, id);

                CREATE TABLE IF NOT EXISTS group_summaries (
                    chat_id TEXT PRIMARY KEY,
                    summary_text TEXT NOT NULL DEFAULT '',
                    last_msg_rowid INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS participants (
                    chat_id TEXT NOT NULL,
                    jid TEXT NOT NULL,
                    phone TEXT NOT NULL DEFAULT '',
                    display_name TEXT NOT NULL DEFAULT '',
                    push_name TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (chat_id, jid)
                );

                CREATE TABLE IF NOT EXISTS ai_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT NOT NULL,
                    wa_msg_id TEXT NOT NULL,
                    wa_msg_key_json TEXT NOT NULL,
                    prompt_msg_id TEXT NOT NULL DEFAULT '',
                    reply_text TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    deleted INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_ai_chat_del ON ai_messages(chat_id, deleted, id);

                CREATE TABLE IF NOT EXISTS chat_settings (
                    chat_id TEXT PRIMARY KEY,
                    ask_enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_approvals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL UNIQUE,
                    requester_jid TEXT NOT NULL,
                    requester_name TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    is_group INTEGER NOT NULL DEFAULT 0,
                    prompt_text TEXT NOT NULL,
                    reply_context TEXT NOT NULL DEFAULT '',
                    inbox_files_json TEXT NOT NULL DEFAULT '[]',
                    output_format TEXT NOT NULL DEFAULT 'pdf',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                '''
            )
            # Inisialisasi index FTS5 ringan (tanpa ML/embedding); fallback otomatis jika SQLite tanpa FTS5
            try:
                conn.execute(
                    '''
                    CREATE VIRTUAL TABLE IF NOT EXISTS group_messages_fts USING fts5(
                        text,
                        sender_name,
                        chat_id UNINDEXED,
                        tokenize='unicode61'
                    )
                    '''
                )
                self.fts5_aktif = True
                # Backfill otomatis sekali jalan jika memori.db sudah punya pesan lama
                jml_gm = conn.execute('SELECT COUNT(*) FROM group_messages').fetchone()[0]
                jml_fts = conn.execute('SELECT COUNT(*) FROM group_messages_fts').fetchone()[0]
                if jml_gm > 0 and jml_fts < jml_gm:
                    conn.execute(
                        '''
                        INSERT OR IGNORE INTO group_messages_fts (rowid, text, sender_name, chat_id)
                        SELECT id, text, sender_name, chat_id
                        FROM group_messages
                        WHERE id NOT IN (SELECT rowid FROM group_messages_fts)
                        '''
                    )
            except sqlite3.OperationalError:
                self.fts5_aktif = False

    # ------------------------------------------------------------------
    # Memori pesan grup & peserta
    # ------------------------------------------------------------------
    def rekam_pesan(self, chat_id, msg_id, sender_jid, sender_name, text, phone=''):
        """Simpan pesan grup & perbarui direktori peserta untuk mention @Nama."""
        kini = sekarang_wib().isoformat(timespec='seconds')
        nama = (sender_name or '').strip()
        isi = (text or '').strip()
        with self._lock, self._connect() as conn:
            if sender_jid:
                existing = conn.execute(
                    'SELECT display_name, push_name, phone FROM participants WHERE chat_id=? AND jid=?',
                    (chat_id, sender_jid),
                ).fetchone()
                disp = (existing['display_name'] if existing else '') or nama
                push = nama or (existing['push_name'] if existing else '')
                ph = (phone or '').strip() or (existing['phone'] if existing else '')
                conn.execute(
                    '''
                    INSERT INTO participants (chat_id, jid, phone, display_name, push_name, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(chat_id, jid) DO UPDATE SET
                        phone=CASE WHEN excluded.phone != '' THEN excluded.phone ELSE participants.phone END,
                        display_name=CASE WHEN participants.display_name != '' THEN participants.display_name ELSE excluded.display_name END,
                        push_name=CASE WHEN excluded.push_name != '' THEN excluded.push_name ELSE participants.push_name END,
                        updated_at=excluded.updated_at
                    ''',
                    (chat_id, sender_jid, ph, disp, push, kini),
                )
            if isi and msg_id:
                cur = conn.execute(
                    '''
                    INSERT OR IGNORE INTO group_messages
                        (chat_id, msg_id, sender_jid, sender_name, text, ts, summarized)
                    VALUES (?, ?, ?, ?, ?, ?, 0)
                    ''',
                    (chat_id, msg_id, sender_jid or '', nama or 'Anggota', isi[:4000], kini),
                )
                if self.fts5_aktif and cur.rowcount and cur.rowcount > 0:
                    try:
                        conn.execute(
                            'INSERT OR REPLACE INTO group_messages_fts (rowid, text, sender_name, chat_id) VALUES (?, ?, ?, ?)',
                            (int(cur.lastrowid), isi[:4000], nama or 'Anggota', chat_id),
                        )
                    except sqlite3.OperationalError:
                        pass
            belum = conn.execute(
                'SELECT COUNT(*) FROM group_messages WHERE chat_id=? AND summarized=0',
                (chat_id,),
            ).fetchone()[0]
        return int(belum)

    def sinkron_peserta(self, chat_id, daftar_peserta):
        """Perbarui daftar peserta grup dari metadata WhatsApp."""
        kini = sekarang_wib().isoformat(timespec='seconds')
        with self._lock, self._connect() as conn:
            for p in daftar_peserta or ():
                jid = str(p.get('jid') or '').strip()
                if not jid:
                    continue
                phone = str(p.get('phone') or '').strip()
                disp = str(p.get('display_name') or '').strip()
                push = str(p.get('push_name') or '').strip()
                conn.execute(
                    '''
                    INSERT INTO participants (chat_id, jid, phone, display_name, push_name, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(chat_id, jid) DO UPDATE SET
                        phone=CASE WHEN excluded.phone != '' THEN excluded.phone ELSE participants.phone END,
                        display_name=CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE participants.display_name END,
                        push_name=CASE WHEN excluded.push_name != '' THEN excluded.push_name ELSE participants.push_name END,
                        updated_at=excluded.updated_at
                    ''',
                    (chat_id, jid, phone, disp, push, kini),
                )

    def ambil_peserta(self, chat_id):
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                'SELECT jid, phone, display_name, push_name FROM participants WHERE chat_id=? ORDER BY updated_at DESC',
                (chat_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def ambil_konteks_chat(self, chat_id, batas_terakhir=12):
        with self._lock, self._connect() as conn:
            row_sum = conn.execute(
                'SELECT summary_text, last_msg_rowid, updated_at FROM group_summaries WHERE chat_id=?',
                (chat_id,),
            ).fetchone()
            rows_recent = conn.execute(
                '''
                SELECT id, sender_jid, sender_name, text, ts, summarized
                FROM group_messages
                WHERE chat_id=?
                ORDER BY id DESC LIMIT ?
                ''',
                (chat_id, max(1, int(batas_terakhir))),
            ).fetchall()
            belum_count = conn.execute(
                'SELECT COUNT(*) FROM group_messages WHERE chat_id=? AND summarized=0',
                (chat_id,),
            ).fetchone()[0]
        return {
            'summary': row_sum['summary_text'] if row_sum else '',
            'recent': list(reversed([dict(r) for r in rows_recent])),
            'unsummarized_count': int(belum_count),
        }

    def cari_memori_relevan(self, chat_id, query, exclude_ids=(), limit=5):
        """Cari pesan historis relevan untuk RAG ringan (SQLite FTS5 BM25, fallback keyword Python)."""
        maks = max(0, min(15, int(limit or 0)))
        if maks <= 0:
            return []
        tokens = ekstrak_kata_kunci_rag(query)
        if not tokens:
            return []
        kecuali = {int(x) for x in (exclude_ids or ()) if x is not None}

        if self.fts5_aktif:
            ekspresi = ' OR '.join(f'"{t}"*' for t in tokens)
            ambil_n = maks + len(kecuali) + 5
            try:
                with self._lock, self._connect() as conn:
                    rows = conn.execute(
                        '''
                        SELECT gm.id, gm.sender_jid, gm.sender_name, gm.text, gm.ts
                        FROM group_messages_fts f
                        JOIN group_messages gm ON gm.id = f.rowid
                        WHERE group_messages_fts MATCH ? AND gm.chat_id = ?
                        ORDER BY bm25(group_messages_fts) ASC, gm.id DESC
                        LIMIT ?
                        ''',
                        (ekspresi, chat_id, ambil_n),
                    ).fetchall()
                terpilih = [dict(r) for r in rows if int(r['id']) not in kecuali][:maks]
                terpilih.sort(key=lambda r: int(r['id']))
                return terpilih
            except sqlite3.OperationalError:
                pass

        # Fallback super ringan jika build SQLite tanpa FTS5
        with self._lock, self._connect() as conn:
            kandidat = conn.execute(
                '''
                SELECT id, sender_jid, sender_name, text, ts
                FROM group_messages
                WHERE chat_id=?
                ORDER BY id DESC LIMIT 300
                ''',
                (chat_id,),
            ).fetchall()
        bernilai = []
        for r in kandidat:
            rid = int(r['id'])
            if rid in kecuali:
                continue
            low = (r['text'] or '').lower()
            skor = sum(1 for t in tokens if t in low)
            if skor > 0:
                bernilai.append((skor, rid, dict(r)))
        bernilai.sort(key=lambda item: (-item[0], -item[1]))
        terpilih = [item[2] for item in bernilai[:maks]]
        terpilih.sort(key=lambda r: int(r['id']))
        return terpilih

    def ambil_pesan_belum_diringkas(self, chat_id, sisakan_terakhir=15, batas=80):
        """Ambil pesan lama yang belum diringkas (selalu sisakan N pesan terbaru tetap utuh)."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                '''
                SELECT id, sender_name, text, ts
                FROM group_messages
                WHERE chat_id=? AND summarized=0
                ORDER BY id ASC
                ''',
                (chat_id,),
            ).fetchall()
        if len(rows) <= sisakan_terakhir:
            return []
        target = rows[: max(0, len(rows) - sisakan_terakhir)][:batas]
        return [dict(r) for r in target]

    def simpan_ringkasan(self, chat_id, summary_text, sampai_id):
        kini = sekarang_wib().isoformat(timespec='seconds')
        with self._lock, self._connect() as conn:
            conn.execute(
                '''
                INSERT INTO group_summaries (chat_id, summary_text, last_msg_rowid, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    summary_text=excluded.summary_text,
                    last_msg_rowid=excluded.last_msg_rowid,
                    updated_at=excluded.updated_at
                ''',
                (chat_id, summary_text, int(sampai_id), kini),
            )
            conn.execute(
                'UPDATE group_messages SET summarized=1 WHERE chat_id=? AND id<=? AND summarized=0',
                (chat_id, int(sampai_id)),
            )
            # Jaga ukuran DB tetap ringkas di VPS/Termux 24 jam: buang pesan tersummarize yang sangat lama (>1000/chat)
            lama_rows = conn.execute(
                '''
                SELECT id FROM group_messages
                WHERE chat_id=? AND summarized=1
                  AND id NOT IN (
                      SELECT id FROM group_messages WHERE chat_id=? ORDER BY id DESC LIMIT 1000
                  )
                ''',
                (chat_id, chat_id),
            ).fetchall()
            if lama_rows:
                ids_hapus = [int(r['id']) for r in lama_rows]
                q = ','.join('?' for _ in ids_hapus)
                conn.execute(f'DELETE FROM group_messages WHERE id IN ({q})', ids_hapus)
                if self.fts5_aktif:
                    try:
                        conn.execute(f'DELETE FROM group_messages_fts WHERE rowid IN ({q})', ids_hapus)
                    except sqlite3.OperationalError:
                        pass

    # ------------------------------------------------------------------
    # Pengaturan /ask on|off per-chat & global
    # ------------------------------------------------------------------
    def set_ask_enabled(self, chat_id, enabled):
        kini = sekarang_wib().isoformat(timespec='seconds')
        with self._lock, self._connect() as conn:
            conn.execute(
                '''
                INSERT INTO chat_settings (chat_id, ask_enabled, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    ask_enabled=excluded.ask_enabled,
                    updated_at=excluded.updated_at
                ''',
                (chat_id, 1 if enabled else 0, kini),
            )

    def is_ask_enabled(self, chat_id):
        with self._lock, self._connect() as conn:
            row_global = conn.execute(
                'SELECT ask_enabled FROM chat_settings WHERE chat_id=?',
                ('__global__',),
            ).fetchone()
            if row_global is not None and int(row_global['ask_enabled']) == 0:
                return False
            row_chat = conn.execute(
                'SELECT ask_enabled FROM chat_settings WHERE chat_id=?',
                (chat_id,),
            ).fetchone()
            if row_chat is not None:
                return int(row_chat['ask_enabled']) == 1
        return True

    # ------------------------------------------------------------------
    # Jejak pesan AI untuk /clear [n]
    # ------------------------------------------------------------------
    def catat_pesan_ai(self, chat_id, wa_msg_id, wa_msg_key, prompt_msg_id='', reply_text=''):
        kini = sekarang_wib().isoformat(timespec='seconds')
        key_json = json.dumps(wa_msg_key or {}, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                '''
                INSERT INTO ai_messages (chat_id, wa_msg_id, wa_msg_key_json, prompt_msg_id, reply_text, created_at, deleted)
                VALUES (?, ?, ?, ?, ?, ?, 0)
                ''',
                (chat_id, str(wa_msg_id or ''), key_json, str(prompt_msg_id or ''), (reply_text or '')[:1000], kini),
            )
            return cur.lastrowid

    def ambil_pesan_ai_untuk_hapus(self, chat_id, jumlah=1, target_wa_msg_id=''):
        limit = max(1, min(20, int(jumlah or 1)))
        with self._lock, self._connect() as conn:
            if target_wa_msg_id:
                anchor = conn.execute(
                    'SELECT id FROM ai_messages WHERE chat_id=? AND wa_msg_id=? AND deleted=0 ORDER BY id DESC LIMIT 1',
                    (chat_id, target_wa_msg_id),
                ).fetchone()
                if anchor is not None:
                    rows = conn.execute(
                        '''
                        SELECT id, wa_msg_id, wa_msg_key_json
                        FROM ai_messages
                        WHERE chat_id=? AND deleted=0 AND id<=?
                        ORDER BY id DESC LIMIT ?
                        ''',
                        (chat_id, int(anchor['id']), limit),
                    ).fetchall()
                    return [
                        {'id': r['id'], 'wa_msg_id': r['wa_msg_id'], 'key': json.loads(r['wa_msg_key_json'])}
                        for r in rows
                    ]
            rows = conn.execute(
                '''
                SELECT id, wa_msg_id, wa_msg_key_json
                FROM ai_messages
                WHERE chat_id=? AND deleted=0
                ORDER BY id DESC LIMIT ?
                ''',
                (chat_id, limit),
            ).fetchall()
        return [
            {'id': r['id'], 'wa_msg_id': r['wa_msg_id'], 'key': json.loads(r['wa_msg_key_json'])}
            for r in rows
        ]

    def tandai_ai_dihapus(self, id_list):
        if not id_list:
            return
        with self._lock, self._connect() as conn:
            q = ','.join('?' for _ in id_list)
            conn.execute(f'UPDATE ai_messages SET deleted=1 WHERE id IN ({q})', [int(x) for x in id_list])

    # ------------------------------------------------------------------
    # Antrean persetujuan owner (permintaan output non-teks dari non-owner)
    # ------------------------------------------------------------------
    def buat_approval(self, requester_jid, requester_name, chat_id, is_group,
                      prompt_text, reply_context='', inbox_files=None, output_format='pdf',
                      masa_berlaku_menit=30):
        kini = sekarang_wib()
        exp = kini + timedelta(minutes=masa_berlaku_menit)
        inbox_json = json.dumps(inbox_files or [], ensure_ascii=False)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                '''
                INSERT INTO pending_approvals
                    (code, requester_jid, requester_name, chat_id, is_group, prompt_text,
                     reply_context, inbox_files_json, output_format, status, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                ''',
                (
                    f'TEMP-{kini.timestamp()}',
                    requester_jid,
                    requester_name or requester_jid,
                    chat_id,
                    1 if is_group else 0,
                    prompt_text,
                    reply_context or '',
                    inbox_json,
                    output_format or 'pdf',
                    kini.isoformat(timespec='seconds'),
                    exp.isoformat(timespec='seconds'),
                ),
            )
            row_id = int(cur.lastrowid)
            code = f'A{row_id}'
            conn.execute('UPDATE pending_approvals SET code=? WHERE id=?', (code, row_id))
        return code

    def ambil_approval(self, code):
        kunci = str(code or '').strip().lstrip('#').upper()
        if kunci.isdigit():
            kunci = 'A' + kunci
        with self._lock, self._connect() as conn:
            row = conn.execute(
                'SELECT * FROM pending_approvals WHERE UPPER(code)=?',
                (kunci,),
            ).fetchone()
        if row is None:
            return None
        d = dict(row)
        d['inbox_files'] = json.loads(d.get('inbox_files_json') or '[]')
        return d

    def ubah_status_approval(self, code, status_baru):
        kunci = str(code or '').strip().lstrip('#').upper()
        if kunci.isdigit():
            kunci = 'A' + kunci
        with self._lock, self._connect() as conn:
            conn.execute(
                'UPDATE pending_approvals SET status=? WHERE UPPER(code)=?',
                (status_baru, kunci),
            )
