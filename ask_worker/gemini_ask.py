"""Engine Gemini AI terisolasi untuk perintah /ask dan @tag.

Fitur:
- Personality dinamis dari persona_ask.md (atau persona_default.md).
- Memori grup SQLite + ringkasan otomatis berkala.
- Tool calling: web_search (Gemini Google Search grounding), fetch_url (anti-SSRF),
  dan create_outbox_file (PDF, PNG/JPG, DOCX, XLSX, TXT/CSV/JSON).
- Dual-layer Owner Approval Gate: non-owner yang meminta output non-teks (PDF/gambar/file)
  harus disetujui owner via DM (/setuju <kode>) sebelum file dibuat & dikirim.
"""
import base64
import json
import os
import re
import time
import urllib.parse
from datetime import datetime

try:
    import requests
except ImportError:
    requests = None

from ask_worker.memori_db import MemoriDB, sekarang_wib
from ask_worker.outbox_gen import MAKS_FILE_OUTBOX, MIME_MAP, sanitasi_nama_file, tulis_file_outbox
from ask_worker.web_tools import cari_web_ddg, fetch_url

GEMINI_ENDPOINT = 'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
# Default /ask memakai Gemini 4 Neon dengan fallback otomatis ke Gemini 4 Hydrogen & Flash
GEMINI_DEFAULT_ASK_MODEL = 'gemini-4-neon'
GEMINI_FALLBACK_CADANGAN = (
    'gemini-4-neon',
    'gemini-4-hydrogen',
    'gemini-3.8-flash',
    'gemini-3.6-flash',
    'gemini-3.5-flash-lite',
    'gemini-3.1-flash-lite',
    'gemini-2.5-flash-lite',
)
_STATUS_SEMENTARA = (429, 500, 502, 503, 504)

MAKS_INBOX_BYTE = 15 * 1024 * 1024  # 15 MB
MAKS_FILE_INBOX = 3
MAKS_URL_AUTO = 2
MAKS_LOOP_TOOL = 4
RETENSI_FILE_JAM = 24

_POLA_MINTA_FILE_RE = re.compile(
    r'\b(buat(?:kan)?|bikin(?:kan)?|make|create|jadikan|ubah\s+jadi|export|ekspor|konversi|convert|'
    r'generate|cetak|render|tulis(?:kan)?\s+(?:ke|dalam|jadi)|kirim(?:kan)?(?:\s+sebagai)?)\b'
    r'[^\n]{0,80}\b(pdf|docx|doc|word|xlsx|xls|excel|spreadsheet|png|jpg|jpeg|gambar|image|'
    r'poster|infografis|csv|json|file|dokumen|berkas)\b',
    re.IGNORECASE,
)
_URL_RE = re.compile(r'https?://[^\s<>"\'\])]+', re.IGNORECASE)


class AskAIGagal(Exception):
    """Panggilan Gemini /ask gagal."""


def _deteksi_niat_output_nonteks(prompt_text):
    teks = (prompt_text or '').strip()
    if not teks:
        return None
    m = _POLA_MINTA_FILE_RE.search(teks)
    if not m:
        return None
    target = m.group(2).lower()
    peta = {
        'word': 'docx', 'doc': 'docx', 'excel': 'xlsx', 'xls': 'xlsx', 'spreadsheet': 'xlsx',
        'gambar': 'png', 'image': 'png', 'poster': 'png', 'infografis': 'png', 'jpeg': 'jpg',
        'dokumen': 'pdf', 'berkas': 'pdf', 'file': 'pdf',
    }
    return peta.get(target, target)


def _prune_old_files(root_dir, max_age_hours=RETENSI_FILE_JAM):
    if not root_dir or not os.path.isdir(root_dir):
        return
    batas = time.time() - max(1, int(max_age_hours)) * 3600
    for dirpath, dirnames, filenames in os.walk(root_dir, topdown=False):
        for fn in filenames:
            fp = os.path.join(dirpath, fn)
            try:
                if os.path.getmtime(fp) < batas:
                    os.unlink(fp)
            except OSError:
                pass
        for dn in dirnames:
            dp = os.path.join(dirpath, dn)
            try:
                if not os.listdir(dp) and os.path.getmtime(dp) < batas:
                    os.rmdir(dp)
            except OSError:
                pass


class AskEngine:
    """Layanan terisolasi Gemini /ask beserta memori SQLite, inbox, outbox, dan approval."""

    def __init__(self, data_dir=None, api_key=None, model=None):
        dasar = os.path.abspath(data_dir or os.environ.get('ASK_DATA_DIR') or os.path.dirname(__file__))
        self.data_dir = dasar
        self.inbox_dir = os.path.join(dasar, 'inbox')
        self.outbox_dir = os.path.join(dasar, 'outbox')
        self.persona_file = os.path.join(dasar, 'persona_ask.md')
        self.persona_default_file = os.path.join(os.path.dirname(__file__), 'persona_default.md')
        os.makedirs(self.inbox_dir, exist_ok=True)
        os.makedirs(self.outbox_dir, exist_ok=True)
        self.db = MemoriDB(os.path.join(dasar, 'memori.db'))
        self.api_key_override = api_key
        self.model_override = model
        self._model_cache = {}
        self._pastikan_persona_ada()

    def _api_key(self):
        if self.api_key_override is not None:
            return str(self.api_key_override).strip()
        return (os.environ.get('ASK_GEMINI_API_KEY') or os.environ.get('GEMINI_API_KEY') or '').strip()

    def _model_utama(self):
        raw = self.model_override if self.model_override is not None else os.environ.get('ASK_GEMINI_MODEL') or ''
        bersih = str(raw).strip().lstrip('/').removeprefix('models/').strip('/')
        return bersih or GEMINI_DEFAULT_ASK_MODEL

    def _kandidat_model(self):
        utama = self._model_utama()
        awal = self._model_cache.get(utama, utama)
        urutan = [awal]
        for cad in (utama,) + GEMINI_FALLBACK_CADANGAN:
            if cad not in urutan:
                urutan.append(cad)
        return utama, urutan

    def _pastikan_persona_ada(self):
        if os.path.isfile(self.persona_file):
            return
        isi = ''
        if os.path.isfile(self.persona_default_file):
            with open(self.persona_default_file, encoding='utf-8') as f:
                isi = f.read()
        if not isi.strip():
            isi = 'Kamu adalah asisten AI yang ramah, cerdas, dan jujur dalam Bahasa Indonesia.\n'
        tmp = self.persona_file + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(isi)
        os.replace(tmp, self.persona_file)

    def baca_persona(self):
        self._pastikan_persona_ada()
        with open(self.persona_file, encoding='utf-8') as f:
            return f.read().strip()

    def tulis_persona(self, teks_baru):
        bersih = (teks_baru or '').strip()
        if not bersih:
            raise ValueError('Teks personality tidak boleh kosong.')
        tmp = self.persona_file + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(bersih[:4000] + '\n')
        os.replace(tmp, self.persona_file)
        return self.baca_persona()

    def reset_persona(self):
        if os.path.isfile(self.persona_default_file):
            with open(self.persona_default_file, encoding='utf-8') as f:
                isi = f.read()
        else:
            isi = 'Kamu adalah asisten AI yang ramah, cerdas, dan jujur dalam Bahasa Indonesia.\n'
        return self.tulis_persona(isi)

    # ------------------------------------------------------------------
    # Panggilan Gemini HTTP (REST v1beta)
    # ------------------------------------------------------------------
    def _panggil_gemini_raw(self, payload, timeout=60):
        if requests is None:
            raise AskAIGagal('Library requests belum terpasang.')
        kunci = self._api_key()
        if not kunci:
            raise AskAIGagal('GEMINI_API_KEY untuk /ask belum dikonfigurasi.')

        utama, kandidat = self._kandidat_model()
        batas_waktu = time.monotonic() + timeout
        resp = None
        galat_net = None
        utama_404 = False

        # Coba seluruh kandidat model; jika semua sibuk (503/429) dan waktu masih cukup, ulangi 2 model teratas setelah jeda singkat
        daftar_percobaan = list(kandidat)
        for ronde in range(2):
            urutan = daftar_percobaan if ronde == 0 else daftar_percobaan[:2]
            if ronde == 1:
                if (batas_waktu - time.monotonic()) < 8:
                    break
                time.sleep(1.5)

            kena_sementara = False
            for idx, model in enumerate(urutan):
                sisa = batas_waktu - time.monotonic()
                if idx > 0 and sisa < 4:
                    break
                masih_ada = idx < len(urutan) - 1
                timeout_req = min(sisa, max(12, timeout / 3)) if masih_ada else max(8, sisa)
                url = GEMINI_ENDPOINT.format(model=model)
                try:
                    resp = requests.post(
                        url,
                        headers={'x-goog-api-key': kunci},
                        json=payload,
                        timeout=max(5, timeout_req),
                    )
                    galat_net = None
                except requests.exceptions.RequestException as e:
                    galat_net = e
                    kena_sementara = True
                    if masih_ada:
                        print(f'[ask] Model {model} gagal jaringan ({type(e).__name__}), mencoba {urutan[idx + 1]}')
                        continue
                    break

                if resp.status_code == 200:
                    if utama_404 and model != utama:
                        self._model_cache[utama] = model
                    try:
                        return resp.json()
                    except ValueError as e:
                        raise AskAIGagal('Respons Gemini bukan JSON valid.') from e

                if resp.status_code == 404 and masih_ada:
                    if ronde == 0 and idx == 0:
                        utama_404 = True
                    print(f'[ask] Model {model} tidak tersedia (404), mencoba {urutan[idx + 1]}')
                    continue

                if resp.status_code in _STATUS_SEMENTARA:
                    kena_sementara = True
                    if masih_ada:
                        print(f'[ask] Model {model} sibuk/error ({resp.status_code}), mencoba {urutan[idx + 1]}')
                        continue
                    break

                # Jika model berbayar (mis. gemini-4-neon) ditolak pada kunci free tier -> fallback ke model gratis
                if resp.status_code in (400, 403) and masih_ada:
                    isi_err = (resp.text or '').lower()
                    if any(k in isi_err for k in ('free tier', 'billing', 'quota', 'not supported', 'not found', 'permission')):
                        if ronde == 0 and idx == 0:
                            utama_404 = True
                        print(f'[ask] Model {model} tidak tersedia untuk tier akun ({resp.status_code}), mencoba {urutan[idx + 1]}')
                        continue
                break

            if not kena_sementara:
                break

        if resp is None:
            raise AskAIGagal(f'Gagal menghubungi Gemini API ({type(galat_net).__name__})')
        if resp.status_code in (429, 503):
            raise AskAIGagal(
                f'Server Gemini sedang sibuk ({resp.status_code}) pada semua model cadangan. '
                'Tunggu beberapa detik lalu kirim ulang.'
            )
        try:
            msg = resp.json().get('error', {}).get('message', '')
        except ValueError:
            msg = resp.text[:160]
        raise AskAIGagal(f'Gemini API error {resp.status_code}: {msg}')

    def _panggil_web_search(self, query):
        """Jalankan pencarian web via Gemini Google Search grounding, fallback ke DuckDuckGo HTML."""
        payload = {
            'contents': [{'role': 'user', 'parts': [{'text': (
                f'Cari informasi terbaru dan faktual tentang: {query}\n'
                'Berikan ringkasan fakta terpenting beserta sumber/domainnya dalam Bahasa Indonesia.'
            )}]}],
            'tools': [{'google_search': {}}],
        }
        try:
            data = self._panggil_gemini_raw(payload, timeout=35)
            cand = (data.get('candidates') or [{}])[0]
            parts = (cand.get('content') or {}).get('parts') or []
            teks = ''.join(p.get('text', '') for p in parts if not p.get('thought')).strip()
            meta = cand.get('groundingMetadata') or {}
            chunks = meta.get('groundingChunks') or []
            sumber = []
            for c in chunks[:5]:
                web = c.get('web') or {}
                uri = web.get('uri') or ''
                title = web.get('title') or uri
                if uri:
                    sumber.append(f'- {title}: {uri}')
            if sumber:
                teks += '\n\nSumber:\n' + '\n'.join(sumber)
            if teks:
                return teks
        except AskAIGagal as e:
            print(f'[ask] Google Search grounding gagal ({e}), beralih ke DuckDuckGo')
        return cari_web_ddg(query)

    # ------------------------------------------------------------------
    # Memori Grup & Ringkasan Otomatis
    # ------------------------------------------------------------------
    def ringkas_jika_perlu(self, chat_id, ambang=50, sisakan=15):
        """Ringkas pesan grup yang menumpuk menjadi memori jangka panjang di SQLite."""
        antrean = self.db.ambil_pesan_belum_diringkas(chat_id, sisakan_terakhir=sisakan, batas=80)
        if not antrean or len(antrean) < max(1, ambang - sisakan):
            return False
        if not self._api_key():
            return False

        konteks_lama = self.db.ambil_konteks_chat(chat_id, batas_terakhir=1).get('summary') or ''
        log_teks = '\n'.join(
            f'[{r["ts"][11:16]}] {r["sender_name"]}: {r["text"][:300]}'
            for r in antrean
        )
        prompt = (
            'Ringkas percakapan grup WhatsApp berikut secara padat (maksimal 12 poin, Bahasa Indonesia).\n'
            'Pertahankan topik penting, keputusan, jadwal/acara, nama anggota, dan fakta yang sering disebut.\n\n'
            f'Ringkasan memori sebelumnya:\n{konteks_lama or "(belum ada)"}\n\n'
            f'Pesan baru:\n{log_teks}'
        )
        try:
            data = self._panggil_gemini_raw(
                {'contents': [{'role': 'user', 'parts': [{'text': prompt}]}]},
                timeout=35,
            )
            parts = (((data.get('candidates') or [{}])[0].get('content') or {}).get('parts')) or []
            ringkasan_baru = ''.join(p.get('text', '') for p in parts if not p.get('thought')).strip()
        except AskAIGagal:
            return False

        if ringkasan_baru:
            self.db.simpan_ringkasan(chat_id, ringkasan_baru[:2500], antrean[-1]['id'])
            return True
        return False

    def rekam_pesan_grup(self, chat_id, msg_id, sender_jid, sender_name, text, phone=''):
        belum = self.db.rekam_pesan(chat_id, msg_id, sender_jid, sender_name, text, phone=phone)
        if belum >= 50:
            # Ringkas batch besar secara otomatis saat pesan menumpuk
            self.ringkas_jika_perlu(chat_id, ambang=50, sisakan=15)
        return belum

    # ------------------------------------------------------------------
    # Inbox files
    # ------------------------------------------------------------------
    def _simpan_inbox_files(self, chat_id, req_id, inbox_files):
        if not inbox_files:
            return [], []
        _prune_old_files(self.inbox_dir)
        chat_aman = re.sub(r'[^a-zA-Z0-9_-]+', '_', str(chat_id or 'chat'))[:40]
        dir_chat = os.path.join(self.inbox_dir, chat_aman)
        os.makedirs(dir_chat, exist_ok=True)

        parts_gemini = []
        meta_disimpan = []
        for idx, f in enumerate(list(inbox_files)[:MAKS_FILE_INBOX]):
            nama_asli = str(f.get('filename') or f'lampiran_{idx + 1}.bin')
            mime = str(f.get('mime_type') or 'application/octet-stream').split(';')[0].strip().lower()
            b64 = str(f.get('data_base64') or '').strip()
            if not b64:
                continue
            try:
                raw = base64.b64decode(b64)
            except Exception:
                continue
            if not raw or len(raw) > MAKS_INBOX_BYTE:
                continue

            nama_aman = re.sub(r'[^a-zA-Z0-9._-]+', '_', os.path.basename(nama_asli)).strip('._') or f'file_{idx + 1}'
            path_out = os.path.join(dir_chat, f'{req_id}_{nama_aman[:60]}')
            with open(path_out, 'wb') as out_f:
                out_f.write(raw)

            meta_disimpan.append({
                'filename': nama_aman,
                'mime_type': mime,
                'size': len(raw),
                'path': path_out,
            })

            ext = os.path.splitext(nama_aman)[1].lower()
            if mime.startswith(('text/', 'application/json', 'application/csv')) or ext in ('.txt', '.md', '.csv', '.json', '.py', '.js', '.log'):
                teks_file = raw.decode('utf-8', errors='replace')[:12000]
                parts_gemini.append({'text': f'[File Inbox: {nama_aman} ({mime})]\n{teks_file}'})
            elif mime.startswith(('image/', 'audio/', 'video/')) or mime == 'application/pdf':
                parts_gemini.append({'text': f'[Lampiran Inbox: {nama_aman} ({mime})]'})
                parts_gemini.append({'inline_data': {'mime_type': mime, 'data': b64}})
            else:
                parts_gemini.append({'text': f'[Lampiran Inbox biner: {nama_aman} ({mime}, {len(raw)} byte)]'})

        return parts_gemini, meta_disimpan

    # ------------------------------------------------------------------
    # Eksekusi /ask + Tool Calling + Gerbang Persetujuan Owner
    # ------------------------------------------------------------------
    def _deklarasi_tools(self):
        return [{
            'function_declarations': [
                {
                    'name': 'web_search',
                    'description': 'Cari informasi terkini di internet menggunakan Google Search.',
                    'parameters': {
                        'type': 'object',
                        'properties': {
                            'query': {'type': 'string', 'description': 'Kata kunci pencarian dalam bahasa yang relevan.'},
                        },
                        'required': ['query'],
                    },
                },
                {
                    'name': 'fetch_url',
                    'description': 'Ambil dan baca isi teks dari sebuah URL web publik (http/https).',
                    'parameters': {
                        'type': 'object',
                        'properties': {
                            'url': {'type': 'string', 'description': 'URL lengkap dimulai dengan http:// atau https://'},
                        },
                        'required': ['url'],
                    },
                },
                {
                    'name': 'create_outbox_file',
                    'description': (
                        'Buat file output untuk dikirim ke chat pengguna (mendukung .pdf, .png, .jpg, '
                        '.docx, .xlsx, .csv, .txt, .json, .md).'
                    ),
                    'parameters': {
                        'type': 'object',
                        'properties': {
                            'filename': {'type': 'string', 'description': 'Nama file beserta ekstensi, misal laporan.pdf'},
                            'title': {'type': 'string', 'description': 'Judul dokumen/gambar'},
                            'content': {'type': 'string', 'description': 'Isi lengkap dokumen/data/tabel (untuk xlsx pisahkan kolom dengan koma/tab per baris).'},
                            'caption': {'type': 'string', 'description': 'Keterangan singkat saat file dikirim ke WhatsApp.'},
                        },
                        'required': ['filename', 'content'],
                    },
                },
            ]
        }]

    def _bangun_system_prompt(self, chat_id, is_group):
        persona = self.baca_persona()
        peserta = self.db.ambil_peserta(chat_id) if is_group else []
        konteks = self.db.ambil_konteks_chat(chat_id, batas_terakhir=25)
        bagian = [
            f'Waktu saat ini (WIB): {sekarang_wib().strftime("%Y-%m-%d %H:%M")}',
            '=== PERSONALITY & ATURAN GAYA ===\n' + persona,
        ]
        if is_group and peserta:
            daftar_nama = []
            for p in peserta[:40]:
                nama = p.get('display_name') or p.get('push_name') or p.get('phone') or ''
                if nama:
                    daftar_nama.append(f'@{nama}')
            if daftar_nama:
                bagian.append(
                    'Daftar nama anggota grup aktif (gunakan format @Nama persis bila ingin me-mention): '
                    + ', '.join(dict.fromkeys(daftar_nama))
                )
        if konteks.get('summary'):
            bagian.append('=== RINGKASAN MEMORI GRUP ===\n' + konteks['summary'])
        if konteks.get('recent'):
            lines = [
                f'[{r["ts"][11:16]}] {r["sender_name"]}: {r["text"][:400]}'
                for r in konteks['recent']
            ]
            bagian.append('=== RIWAYAT CHAT TERKINI ===\n' + '\n'.join(lines))
        return '\n\n'.join(bagian)

    def jawab_ask(
        self,
        *,
        chat_id,
        is_group,
        sender_jid,
        sender_name,
        is_owner,
        prompt_text,
        reply_context='',
        inbox_files=None,
        approved=False,
        participants=None,
    ):
        """Proses permintaan /ask atau @tag dan kembalikan dict respons terstruktur."""
        if not self.db.is_ask_enabled(chat_id):
            return {'status': 'disabled', 'teks': '', 'outbox_files': []}

        if participants:
            self.db.sinkron_peserta(chat_id, participants)

        if not self._api_key():
            return {
                'status': 'error',
                'teks': '⚠️ Fitur /ask belum aktif karena GEMINI_API_KEY belum diisi.',
                'outbox_files': [],
            }

        req_id = f'req_{int(time.time() * 1000)}_{os.getpid()}'
        _prune_old_files(self.outbox_dir)

        # Ringkas memori jika pesan belum diringkas menumpuk cukup banyak menjelang /ask
        if is_group:
            self.ringkas_jika_perlu(chat_id, ambang=25, sisakan=15)

        parts_inbox, meta_inbox = self._simpan_inbox_files(chat_id, req_id, inbox_files)
        inbox_refs = [
            {'filename': m['filename'], 'mime_type': m['mime_type'], 'path': m['path']}
            for m in meta_inbox
        ]

        # Layer 1 Owner Approval Gate untuk permintaan output non-teks dari non-owner
        niat_file = _deteksi_niat_output_nonteks(prompt_text)
        if niat_file and not is_owner and not approved:
            kode = self.db.buat_approval(
                requester_jid=sender_jid,
                requester_name=sender_name,
                chat_id=chat_id,
                is_group=is_group,
                prompt_text=prompt_text,
                reply_context=reply_context,
                inbox_files=inbox_refs,
                output_format=niat_file,
            )
            return {
                'status': 'needs_approval',
                'approval_code': kode,
                'output_format': niat_file,
                'teks': (
                    f'⏳ Permintaan pembuatan file non-teks (*.{niat_file}) dari non-owner '
                    f'memerlukan persetujuan owner terlebih dahulu (Kode: *{kode}*).'
                ),
                'owner_dm': (
                    f'🛡️ *Persetujuan /ask Outbox ({kode})*\n'
                    f'• Pengirim: {sender_name or sender_jid} ({sender_jid})\n'
                    f'• Chat: {"Grup " + chat_id if is_group else "DM Pribadi"}\n'
                    f'• Output diminta: .{niat_file}\n'
                    f'• Permintaan: {prompt_text[:500]}\n\n'
                    f'Balas */setuju {kode}* atau */tolak {kode}*'
                ),
                'outbox_files': [],
            }

        # Auto-prefetch maksimal 2 URL jika user menempel URL langsung di prompt atau pesan dikutip
        url_prefetched = []
        gabungan_url = f'{prompt_text or ""}\n{reply_context or ""}'
        for url in list(dict.fromkeys(_URL_RE.findall(gabungan_url)))[:MAKS_URL_AUTO]:
            try:
                url_prefetched.append(fetch_url(url))
            except Exception as e:
                url_prefetched.append(f'Gagal membuka {url}: {e}')

        bagian_user = []
        if reply_context:
            bagian_user.append({'text': f'[Pesan yang dikutip/dibalas]:\n{reply_context[:2000]}'})
        if url_prefetched:
            bagian_user.append({'text': '[Hasil pembacaan URL terkait]:\n' + '\n---\n'.join(url_prefetched)})
        bagian_user.extend(parts_inbox)
        if approved:
            bagian_user.append({'text': '[Status izin: sudah disetujui owner, silakan buat file outbox yang diminta.]'})
        bagian_user.append({'text': (
            f'Pengirim permintaan: {sender_name or sender_jid}\n'
            f'Permintaan: {prompt_text or "(lihat lampiran / pesan dikutip)"}'
        )})

        contents = [{'role': 'user', 'parts': bagian_user}]
        system_prompt = self._bangun_system_prompt(chat_id, is_group)
        tools = self._deklarasi_tools()
        outbox_files = []
        teks_akhir = ''

        for _ in range(MAKS_LOOP_TOOL):
            payload = {
                'system_instruction': {'parts': [{'text': system_prompt}]},
                'contents': contents,
                'tools': tools,
            }
            try:
                data = self._panggil_gemini_raw(payload, timeout=60)
            except AskAIGagal as e:
                print(f'[ask] Gagal memanggil Gemini: {e}')
                return {
                    'status': 'error',
                    'teks': f'⚠️ {e}',
                    'outbox_files': outbox_files,
                }
            cand = (data.get('candidates') or [{}])[0]
            content_model = cand.get('content') or {}
            parts = content_model.get('parts') or []
            if not parts:
                break
            contents.append({'role': 'model', 'parts': parts})

            function_calls = [p['functionCall'] for p in parts if p.get('functionCall')]
            teks_parts = [p.get('text', '') for p in parts if p.get('text') and not p.get('thought')]
            if teks_parts:
                teks_akhir = ''.join(teks_parts).strip()

            if not function_calls:
                break

            function_responses = []
            for fc in function_calls:
                nama_fn = str(fc.get('name') or '')
                args = fc.get('args') or {}
                if nama_fn == 'web_search':
                    try:
                        hasil_tool = {'result': self._panggil_web_search(str(args.get('query') or prompt_text))}
                    except Exception as e:
                        hasil_tool = {'error': str(e)}
                elif nama_fn == 'fetch_url':
                    try:
                        hasil_tool = {'result': fetch_url(str(args.get('url') or ''))}
                    except Exception as e:
                        hasil_tool = {'error': str(e)}
                elif nama_fn == 'create_outbox_file':
                    fname = str(args.get('filename') or 'output.pdf')
                    _, ext_norm = sanitasi_nama_file(fname)
                    # Layer 2 Hard Tool Execution Gate!
                    if not is_owner and not approved:
                        kode = self.db.buat_approval(
                            requester_jid=sender_jid,
                            requester_name=sender_name,
                            chat_id=chat_id,
                            is_group=is_group,
                            prompt_text=prompt_text,
                            reply_context=reply_context,
                            inbox_files=inbox_refs,
                            output_format=ext_norm.lstrip('.'),
                        )
                        return {
                            'status': 'needs_approval',
                            'approval_code': kode,
                            'output_format': ext_norm.lstrip('.'),
                            'teks': (
                                f'⏳ Pembuatan file *{fname}* untuk non-owner perlu persetujuan '
                                f'owner terlebih dahulu (Kode: *{kode}*).'
                            ),
                            'owner_dm': (
                                f'🛡️ *Persetujuan /ask Outbox ({kode})*\n'
                                f'• Pengirim: {sender_name or sender_jid} ({sender_jid})\n'
                                f'• Chat: {"Grup " + chat_id if is_group else "DM Pribadi"}\n'
                                f'• File direncanakan: {fname}\n'
                                f'• Permintaan: {prompt_text[:500]}\n\n'
                                f'Balas */setuju {kode}* atau */tolak {kode}*'
                            ),
                            'outbox_files': [],
                        }
                    if len(outbox_files) >= MAKS_FILE_OUTBOX:
                        hasil_tool = {'error': f'Maksimal {MAKS_FILE_OUTBOX} file outbox per permintaan.'}
                    else:
                        try:
                            fmeta = tulis_file_outbox(
                                self.outbox_dir,
                                req_id,
                                fname,
                                str(args.get('content') or ''),
                                judul=str(args.get('title') or ''),
                            )
                            outbox_files.append({
                                'filename': fmeta['filename'],
                                'mime_type': fmeta['mime_type'],
                                'data_base64': base64.b64encode(fmeta['bytes']).decode('ascii'),
                                'caption': str(args.get('caption') or ''),
                            })
                            hasil_tool = {'result': f'File {fmeta["filename"]} ({fmeta["size"]} byte) berhasil dibuat.'}
                        except Exception as e:
                            hasil_tool = {'error': str(e)}
                else:
                    hasil_tool = {'error': f'Tool tidak dikenal: {nama_fn}'}

                function_responses.append({
                    'functionResponse': {
                        'name': nama_fn,
                        'response': hasil_tool,
                    }
                })
            contents.append({'role': 'user', 'parts': function_responses})

        if not teks_akhir and outbox_files:
            teks_akhir = f'📎 File selesai dibuat: {", ".join(f["filename"] for f in outbox_files)}'
        return {
            'status': 'ok',
            'teks': teks_akhir or 'Maaf, saya belum mendapat jawaban yang tepat.',
            'outbox_files': outbox_files,
        }

    def proses_approval(self, code, setuju=True):
        """Eksekusi atau tolak permintaan outbox non-owner berdasarkan kode persetujuan owner."""
        rec = self.db.ambil_approval(code)
        if not rec:
            return {'ok': False, 'pesan': f'Kode persetujuan "{code}" tidak ditemukan.'}
        if rec['status'] != 'pending':
            return {'ok': False, 'pesan': f'Permintaan {rec["code"]} sudah berstatus "{rec["status"]}".'}
        try:
            exp = datetime.fromisoformat(rec['expires_at'])
        except ValueError:
            exp = None
        if exp is not None and sekarang_wib() > exp:
            self.db.ubah_status_approval(rec['code'], 'expired')
            return {'ok': False, 'pesan': f'Permintaan {rec["code"]} sudah kedaluwarsa (>30 menit).'}

        if not setuju:
            self.db.ubah_status_approval(rec['code'], 'rejected')
            return {
                'ok': True,
                'aksi': 'rejected',
                'code': rec['code'],
                'chat_id': rec['chat_id'],
                'requester_jid': rec['requester_jid'],
                'requester_name': rec['requester_name'],
                'pesan': f'🚫 Permintaan {rec["code"]} dari {rec["requester_name"]} ditolak.',
            }

        hydrated_inbox = []
        for ref in rec.get('inbox_files') or []:
            if ref.get('data_base64'):
                hydrated_inbox.append(ref)
                continue
            fpath = ref.get('path') or ''
            if fpath and os.path.isfile(fpath) and os.path.commonpath([self.inbox_dir, os.path.abspath(fpath)]) == os.path.abspath(self.inbox_dir):
                with open(fpath, 'rb') as f:
                    hydrated_inbox.append({
                        'filename': ref.get('filename') or os.path.basename(fpath),
                        'mime_type': ref.get('mime_type') or 'application/octet-stream',
                        'data_base64': base64.b64encode(f.read()).decode('ascii'),
                    })

        self.db.ubah_status_approval(rec['code'], 'approved')
        hasil = self.jawab_ask(
            chat_id=rec['chat_id'],
            is_group=bool(rec['is_group']),
            sender_jid=rec['requester_jid'],
            sender_name=rec['requester_name'],
            is_owner=False,
            prompt_text=rec['prompt_text'],
            reply_context=rec.get('reply_context') or '',
            inbox_files=hydrated_inbox,
            approved=True,
        )
        return {
            'ok': True,
            'aksi': 'approved',
            'code': rec['code'],
            'chat_id': rec['chat_id'],
            'requester_jid': rec['requester_jid'],
            'requester_name': rec['requester_name'],
            'teks': hasil.get('teks', ''),
            'outbox_files': hasil.get('outbox_files') or [],
            'pesan': f'✅ Permintaan {rec["code"]} disetujui dan dikirim ke {rec["chat_id"]}.',
        }
