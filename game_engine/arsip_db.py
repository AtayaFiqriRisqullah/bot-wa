"""Penyimpanan arsip puluhan ribu pesan WhatsApp & metadata grup di SQLite (dengan indeks FTS5)."""
import hashlib
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

WIB = timezone(timedelta(hours=7))
MAKS_ARSIP_DEFAULT = 50000

_POLA_BARIS_EXPORT_WA = re.compile(
    r'^(?:\u200e|\ufeff)?\[?(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}),?\s+'
    r'(\d{1,2}[:.]\d{2}(?:[:.]\d{2})?(?:\s*[AaPp]\.?[Mm]\.?)?)\]?\s*(?:-|–)?\s*'
    r'([^:\n]{1,80}):\s(.*)$'
)


def _baca_maks_arsip_env(override=None):
    raw = (
        override
        if override is not None
        else (os.environ.get('MAX_HISTORY_PER_CHAT') or os.environ.get('ASK_MAX_HISTORY_PER_CHAT') or MAKS_ARSIP_DEFAULT)
    )
    try:
        val = int(str(raw).strip())
    except (TypeError, ValueError):
        return MAKS_ARSIP_DEFAULT
    if val <= 0:
        return 0  # 0 = tanpa batas pruning otomatis
    return max(500, min(500000, val))


def _parse_ts_export_wa(tgl_str, jam_str):
    """Konversi tanggal/jam export WhatsApp menjadi ISO-8601 WIB (terurut kronologis di SQLite)."""
    tgl_norm = re.sub(r'[.-]', '/', str(tgl_str or '').strip())
    bag_t = tgl_norm.split('/')
    jam_raw = str(jam_str or '').strip().replace('.', ':')
    ampm = ''
    m_ap = re.search(r'\s*([AaPp]):?([Mm]):?$', jam_raw)
    if m_ap:
        ampm = (m_ap.group(1) + m_ap.group(2)).lower()
        jam_raw = jam_raw[:m_ap.start()].strip()
    bag_j = jam_raw.split(':')
    try:
        a, b, thn = int(bag_t[0]), int(bag_t[1]), int(bag_t[2])
        if thn < 100:
            thn += 2000
        # Default Indonesia: DD/MM/YY; otomatis balik jika nilai kedua > 12 (format US MM/DD/YY)
        if b > 12 and a <= 12:
            bln, hr = a, b
        else:
            hr, bln = a, b
        jam = int(bag_j[0])
        mnt = int(bag_j[1]) if len(bag_j) > 1 else 0
        dtk = int(bag_j[2]) if len(bag_j) > 2 else 0
        if ampm == 'pm' and jam < 12:
            jam += 12
        elif ampm == 'am' and jam == 12:
            jam = 0
        dt = datetime(thn, bln, hr, jam, mnt, dtk, tzinfo=WIB)
        return dt.isoformat(timespec='seconds')
    except (ValueError, IndexError):
        return sekarang_wib().isoformat(timespec='seconds')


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
    """Wrapper SQLite thread-safe untuk seluruh state backend /ask (+ arsip puluhan ribu chat & RAG FTS5)."""

    def __init__(self, db_path, max_history_per_chat=None):
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self.max_history_override = max_history_per_chat
        self.fts5_aktif = False
        self._init_schema()

    def batas_arsip_per_chat(self):
        return _baca_maks_arsip_env(self.max_history_override)

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=20.0, check_same_thread=False)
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
                CREATE INDEX IF NOT EXISTS idx_gm_chat_id ON group_messages(chat_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_gm_chat_ts ON group_messages(chat_id, ts);
                CREATE INDEX IF NOT EXISTS idx_gm_chat_sender ON group_messages(chat_id, sender_name, id DESC);

                CREATE TABLE IF NOT EXISTS chat_metadata (
                    chat_id TEXT PRIMARY KEY,
                    chat_name TEXT NOT NULL DEFAULT '',
                    is_group INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );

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

                CREATE TABLE IF NOT EXISTS game_group_prefs (
                    chat_id TEXT PRIMARY KEY,
                    config_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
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
    # Memori pesan grup, metadata chat, & arsip massal
    # ------------------------------------------------------------------
    def simpan_metadata_chat(self, chat_id, chat_name='', is_group=None):
        """Simpan nama ramah grup/chat agar mudah dicari saat analisis lintas chat."""
        cid = str(chat_id or '').strip()
        if not cid:
            return
        nama = str(chat_name or '').strip()[:120]
        grup_flag = (1 if cid.endswith('@g.us') else 0) if is_group is None else (1 if is_group else 0)
        kini = sekarang_wib().isoformat(timespec='seconds')
        with self._lock, self._connect() as conn:
            conn.execute(
                '''
                INSERT INTO chat_metadata (chat_id, chat_name, is_group, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    chat_name=CASE WHEN excluded.chat_name != '' THEN excluded.chat_name ELSE chat_metadata.chat_name END,
                    is_group=excluded.is_group,
                    updated_at=excluded.updated_at
                ''',
                (cid, nama, grup_flag, kini),
            )

    def rekam_pesan(self, chat_id, msg_id, sender_jid, sender_name, text, phone='', chat_name='', ts=''):
        """Simpan pesan chat & perbarui direktori peserta untuk mention @Nama."""
        kini = str(ts or '').strip() or sekarang_wib().isoformat(timespec='seconds')
        nama = (sender_name or '').strip()
        isi = (text or '').strip()
        nama_chat = (chat_name or '').strip()[:120]
        with self._lock, self._connect() as conn:
            if nama_chat:
                conn.execute(
                    '''
                    INSERT INTO chat_metadata (chat_id, chat_name, is_group, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(chat_id) DO UPDATE SET
                        chat_name=excluded.chat_name,
                        updated_at=excluded.updated_at
                    ''',
                    (chat_id, nama_chat, 1 if str(chat_id).endswith('@g.us') else 0, kini),
                )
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
            if belum > 0 and belum % 500 == 0:
                self._pangkas_lama_conn(conn, chat_id)
        return int(belum)

    def _pangkas_lama_conn(self, conn, chat_id):
        """Pangkas pesan terlama per chat di luar batas arsip (O(log N) seek + chunk delete <=800 ID)."""
        batas = self.batas_arsip_per_chat()
        if batas <= 0:
            return 0
        row_batas = conn.execute(
            'SELECT id FROM group_messages WHERE chat_id=? ORDER BY id DESC LIMIT 1 OFFSET ?',
            (chat_id, batas - 1),
        ).fetchone()
        if row_batas is None:
            return 0
        cutoff_id = int(row_batas['id'])
        lama_rows = conn.execute(
            'SELECT id FROM group_messages WHERE chat_id=? AND id < ? ORDER BY id ASC',
            (chat_id, cutoff_id),
        ).fetchall()
        if not lama_rows:
            return 0
        ids_hapus = [int(r['id']) for r in lama_rows]
        for i in range(0, len(ids_hapus), 800):
            chunk = ids_hapus[i:i + 800]
            q = ','.join('?' for _ in chunk)
            conn.execute(f'DELETE FROM group_messages WHERE id IN ({q})', chunk)
            if self.fts5_aktif:
                try:
                    conn.execute(f'DELETE FROM group_messages_fts WHERE rowid IN ({q})', chunk)
                except sqlite3.OperationalError:
                    pass
        return len(ids_hapus)

    def rekam_pesan_batch(self, chat_id, daftar_pesan, chat_name='', is_group=None, tandai_tersummarize=True):
        """Impor massal ratusan hingga puluhan ribu pesan dalam 1 transaksi SQLite (cepat & ramah Termux)."""
        cid = str(chat_id or '').strip()
        if not cid or not daftar_pesan:
            return {'inserted': 0, 'skipped': 0, 'total_chat': 0}

        kini = sekarang_wib().isoformat(timespec='seconds')
        nama_chat = str(chat_name or '').strip()[:120]
        grup_flag = (1 if cid.endswith('@g.us') else 0) if is_group is None else (1 if is_group else 0)
        sum_flag = 1 if tandai_tersummarize else 0
        inserted = 0
        skipped = 0

        with self._lock, self._connect() as conn:
            conn.execute(
                '''
                INSERT INTO chat_metadata (chat_id, chat_name, is_group, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    chat_name=CASE WHEN excluded.chat_name != '' THEN excluded.chat_name ELSE chat_metadata.chat_name END,
                    is_group=excluded.is_group,
                    updated_at=excluded.updated_at
                ''',
                (cid, nama_chat, grup_flag, kini),
            )
            fts_baru = []
            for idx, item in enumerate(daftar_pesan):
                if not isinstance(item, dict):
                    skipped += 1
                    continue
                isi = str(item.get('text') or '').strip()
                if not isi:
                    skipped += 1
                    continue
                sender_name = str(item.get('sender_name') or 'Anggota').strip()[:100] or 'Anggota'
                sender_jid = str(item.get('sender_jid') or '').strip()[:120]
                ts_val = str(item.get('ts') or '').strip() or kini
                mid = str(item.get('msg_id') or '').strip()
                if not mid:
                    h = hashlib.sha1(f'{cid}|{ts_val}|{sender_name}|{isi[:300]}|{idx}'.encode('utf-8')).hexdigest()[:16]
                    mid = f'batch_{h}'
                cur = conn.execute(
                    '''
                    INSERT OR IGNORE INTO group_messages
                        (chat_id, msg_id, sender_jid, sender_name, text, ts, summarized)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ''',
                    (cid, mid, sender_jid, sender_name, isi[:4000], ts_val, sum_flag),
                )
                if cur.rowcount and cur.rowcount > 0:
                    inserted += 1
                    if self.fts5_aktif:
                        fts_baru.append((int(cur.lastrowid), isi[:4000], sender_name, cid))
                else:
                    skipped += 1

            if self.fts5_aktif and fts_baru:
                try:
                    conn.executemany(
                        'INSERT OR REPLACE INTO group_messages_fts (rowid, text, sender_name, chat_id) VALUES (?, ?, ?, ?)',
                        fts_baru,
                    )
                except sqlite3.OperationalError:
                    pass

            self._pangkas_lama_conn(conn, cid)
            total_chat = conn.execute(
                'SELECT COUNT(*) FROM group_messages WHERE chat_id=?',
                (cid,),
            ).fetchone()[0]

        return {'inserted': inserted, 'skipped': skipped, 'total_chat': int(total_chat)}

    def impor_export_wa_txt(self, file_path, chat_id, chat_name=''):
        """Baca file Export Chat WhatsApp (.txt) secara streaming per-chunk dan simpan ke SQLite (idempoten)."""
        if not file_path or not os.path.isfile(file_path):
            raise FileNotFoundError('File export WhatsApp tidak ditemukan.')

        penghitung = {}
        chunk = []
        total_parsed = 0
        total_inserted = 0
        total_skipped = 0
        total_chat = 0
        entri_aktif = None

        def _tutup_entri(entri):
            nonlocal total_parsed
            if entri is None:
                return
            kunci_h = f'{entri["ts"]}|{entri["sender_name"]}|{entri["text"][:250]}'
            urut_ke = penghitung.get(kunci_h, 0) + 1
            penghitung[kunci_h] = urut_ke
            digest = hashlib.sha1(f'{kunci_h}|#{urut_ke}'.encode('utf-8')).hexdigest()[:20]
            entri['msg_id'] = f'waexp_{digest}'
            chunk.append(entri)
            total_parsed += 1

        def _flush_chunk():
            nonlocal total_inserted, total_skipped, total_chat
            if not chunk:
                return
            res = self.rekam_pesan_batch(
                chat_id,
                chunk,
                chat_name=chat_name,
                is_group=True,
                tandai_tersummarize=True,
            )
            total_inserted += res['inserted']
            total_skipped += res['skipped']
            total_chat = res['total_chat']
            chunk.clear()

        with open(file_path, 'r', encoding='utf-8', errors='replace') as f:
            for baris_raw in f:
                baris = baris_raw.rstrip('\r\n')
                m = _POLA_BARIS_EXPORT_WA.match(baris)
                if m:
                    if entri_aktif is not None:
                        _tutup_entri(entri_aktif)
                        if len(chunk) >= 5000:
                            _flush_chunk()
                    tgl_s, jam_s, pengirim, isi = m.group(1), m.group(2), m.group(3).strip(), m.group(4).strip()
                    ts_iso = _parse_ts_export_wa(tgl_s, jam_s)
                    entri_aktif = {
                        'ts': ts_iso,
                        'sender_name': pengirim,
                        'sender_jid': '',
                        'text': isi,
                    }
                elif entri_aktif is not None:
                    # Lanjutan pesan multi-baris (sangat umum pada output bot roulette/blackjack!)
                    if len(entri_aktif['text']) < 3900:
                        entri_aktif['text'] = (entri_aktif['text'] + '\n' + baris).strip()
        if entri_aktif is not None:
            _tutup_entri(entri_aktif)

        if total_parsed == 0:
            raise ValueError('Format baris Export Chat WhatsApp (.txt) tidak ditemukan pada file tersebut.')

        _flush_chunk()
        return {
            'parsed': total_parsed,
            'inserted': total_inserted,
            'skipped': total_skipped,
            'total_chat': int(total_chat),
        }

    def total_pesan_tersimpan(self):
        """Total seluruh pesan arsip di memori SQLite."""
        with self._lock, self._connect() as conn:
            row = conn.execute('SELECT COUNT(*) FROM group_messages').fetchone()
        return int(row[0]) if row else 0

    def daftar_chat_tersimpan(self, limit=30):
        """Daftar seluruh chat/grup yang tersimpan di arsip SQLite beserta jumlah pesan & rentang tanggal."""
        maks = max(1, min(100, int(limit or 30)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                '''
                SELECT
                    gm.chat_id,
                    COALESCE(cm.chat_name, '') AS chat_name,
                    COALESCE(cm.is_group, CASE WHEN gm.chat_id LIKE '%@g.us' THEN 1 ELSE 0 END) AS is_group,
                    COUNT(*) AS total_pesan,
                    MIN(gm.ts) AS pertama_ts,
                    MAX(gm.ts) AS terakhir_ts
                FROM group_messages gm
                LEFT JOIN chat_metadata cm ON cm.chat_id = gm.chat_id
                GROUP BY gm.chat_id
                ORDER BY total_pesan DESC, terakhir_ts DESC
                LIMIT ?
                ''',
                (maks,),
            ).fetchall()
        return [dict(r) for r in rows]

    def resolusi_chat_id(self, target):
        """Cocokkan target chat (JID penuh, potongan JID, atau nama grup/arsip) ke (chat_id, chat_name)."""
        q = str(target or '').strip()
        if not q:
            return None, ''
        q_low = q.lower()
        semua = self.daftar_chat_tersimpan(limit=100)
        # 1. Cocok persis chat_id
        for item in semua:
            if item['chat_id'].lower() == q_low:
                return item['chat_id'], item.get('chat_name') or ''
        # 2. Cocok persis chat_name
        for item in semua:
            nama = (item.get('chat_name') or '').strip()
            if nama and nama.lower() == q_low:
                return item['chat_id'], nama
        # 3. Cocok substring pada chat_name atau chat_id (prioritas chat dgn pesan terbanyak)
        for item in semua:
            nama = (item.get('chat_name') or '').strip()
            if (nama and q_low in nama.lower()) or (q_low in item['chat_id'].lower()):
                return item['chat_id'], nama
        return None, ''

    def ambil_pesan_arsip(
        self,
        chat_id,
        *,
        pengirim='',
        kata_kunci='',
        dari_ts='',
        sampai_ts='',
        batas=50000,
        urut='asc',
    ):
        """Ambil hingga puluhan ribu pesan arsip secara terfilter (mendukung FTS5 + fallback LIKE untuk emoji/simbol)."""
        cid = str(chat_id or '').strip()
        if not cid:
            return []
        maks = max(1, min(200000, int(batas or 50000)))
        urut_akhir = 'DESC' if str(urut or 'asc').strip().lower() == 'desc' else 'ASC'

        p_filter = str(pengirim or '').strip().lower()
        kw_filter = str(kata_kunci or '').strip()
        t_dari = str(dari_ts or '').strip()
        t_sampai = str(sampai_ts or '').strip()
        if len(t_dari) == 10 and re.fullmatch(r'\d{4}-\d{2}-\d{2}', t_dari):
            t_dari = f'{t_dari}T00:00:00'
        if len(t_sampai) == 10 and re.fullmatch(r'\d{4}-\d{2}-\d{2}', t_sampai):
            t_sampai = f'{t_sampai}T23:59:59'

        # Gunakan FTS5 bila kata_kunci murni kata alfanumerik (cepat di 50k+ baris);
        # untuk emoji/simbol (🔴, ⚫, /roulette) gunakan SQL LIKE agar tidak terhapus oleh tokenizer unicode61.
        pakai_fts = False
        fts_expr = ''
        if kw_filter and self.fts5_aktif and re.fullmatch(r'[0-9A-Za-z_\s-]+', kw_filter):
            toks = [t for t in re.findall(r'[0-9A-Za-z_]{2,}', kw_filter)]
            if toks:
                fts_expr = ' AND '.join(f'"{t}"*' for t in toks[:6])
                pakai_fts = True

        def _jalani_query(gunakan_fts):
            kondisi = ['gm.chat_id = ?']
            params = [cid]
            from_sql = 'FROM group_messages gm'
            if gunakan_fts and fts_expr:
                from_sql = 'FROM group_messages_fts f JOIN group_messages gm ON gm.id = f.rowid'
                kondisi.insert(0, 'group_messages_fts MATCH ?')
                params.insert(0, fts_expr)
            elif kw_filter:
                kondisi.append('LOWER(gm.text) LIKE ?')
                params.append(f'%{kw_filter.lower()}%')

            if p_filter:
                kondisi.append('(LOWER(gm.sender_name) LIKE ? OR LOWER(gm.sender_jid) LIKE ?)')
                params.extend([f'%{p_filter}%', f'%{p_filter}%'])
            if t_dari:
                kondisi.append('gm.ts >= ?')
                params.append(t_dari)
            if t_sampai:
                kondisi.append('gm.ts <= ?')
                params.append(t_sampai)

            where_sql = ' AND '.join(kondisi)
            params.append(maks)
            sql = (
                f'SELECT * FROM ('
                f'  SELECT gm.id, gm.msg_id, gm.sender_jid, gm.sender_name, gm.text, gm.ts '
                f'  {from_sql} '
                f'  WHERE {where_sql} '
                f'  ORDER BY gm.id DESC LIMIT ?'
                f') sub ORDER BY sub.id {urut_akhir}'
            )
            with self._lock, self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

        if pakai_fts:
            try:
                hasil_fts = _jalani_query(True)
                if hasil_fts:
                    return hasil_fts
            except sqlite3.OperationalError:
                pass
        return _jalani_query(False)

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
            # Pangkas pesan terlama di luar batas arsip (default 50.000/chat; 0 = tanpa batas)
            self._pangkas_lama_conn(conn, chat_id)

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

    # ------------------------------------------------------------------
    # Preferensi game per grup & peta identitas peserta (auto-atribusi)
    # ------------------------------------------------------------------
    def baca_pref_game(self, chat_id):
        cid = str(chat_id or '').strip()
        if not cid:
            return {}
        with self._lock, self._connect() as conn:
            row = conn.execute(
                'SELECT config_json FROM game_group_prefs WHERE chat_id=?',
                (cid,),
            ).fetchone()
        if not row:
            return {}
        try:
            data = json.loads(row['config_json'] or '{}')
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def simpan_pref_game(self, chat_id, data):
        cid = str(chat_id or '').strip()
        if not cid:
            return
        kini = sekarang_wib().isoformat(timespec='seconds')
        raw = json.dumps(data if isinstance(data, dict) else {}, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                '''
                INSERT INTO game_group_prefs (chat_id, config_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    config_json=excluded.config_json,
                    updated_at=excluded.updated_at
                ''',
                (cid, raw, kini),
            )

    def ambil_peta_identitas_chat(self, chat_id):
        """Peta cepat nomor/LID/JID -> nama tampilan peserta pada grup ini untuk resolusi @mention."""
        cid = str(chat_id or '').strip()
        if not cid:
            return {}
        peta = {}
        with self._lock, self._connect() as conn:
            rows_p = conn.execute(
                'SELECT jid, phone, display_name, push_name FROM participants WHERE chat_id=?',
                (cid,),
            ).fetchall()
            for r in rows_p:
                nama = (r['display_name'] or r['push_name'] or '').strip()
                if not nama:
                    continue
                jid_base = str(r['jid'] or '').split('@')[0].split(':')[0]
                phone = re.sub(r'\D', '', str(r['phone'] or ''))
                if jid_base:
                    peta[jid_base] = nama
                if phone:
                    peta[phone] = nama
        return peta
