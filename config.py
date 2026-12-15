import os

try:
    from dotenv import load_dotenv
    load_dotenv()   # membaca file .env di folder ini
except ImportError:
    pass

# Google Sheets, Calendar, Tasks, Docs
SHEET_ID = os.environ.get('SHEET_ID', '')
CALENDAR_ID = os.environ.get('CALENDAR_ID', '')
TUGAS_URL = os.environ.get('TUGAS_URL', '')
TUGAS_KUNCI = os.environ.get('TUGAS_KUNCI', '')
CATATAN_DOC_ID = os.environ.get('CATATAN_DOC_ID', '')

# WhatsApp & Keamanan (Whitelist)
NOMOR_KAMU = os.environ.get('NOMOR_KAMU', '')
WHITELIST_GRUP = os.environ.get('WHITELIST_GRUP', '')
VERIFY_TOKEN = os.environ.get('VERIFY_TOKEN', '')
WA_TOKEN = os.environ.get('WA_TOKEN', '')
PHONE_NUMBER_ID = os.environ.get('PHONE_NUMBER_ID', '')
APP_SECRET = os.environ.get('APP_SECRET', '')

# Input Cerdas (Scan Struk, Voice Note, Bahasa Natural / LLM Fallback)
GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY', '').strip()
GEMINI_MODEL = (
    os.environ.get('GEMINI_MODEL', '').strip().lstrip('/').removeprefix('models/').strip('/')
    or 'gemini-3.5-flash-lite'
)
OPENAI_API_KEY = os.environ.get('OPENAI_API_KEY', '').strip()
OPENAI_MODEL = os.environ.get('OPENAI_MODEL', '').strip() or 'gpt-4o-mini'
AI_AKTIF = os.environ.get('AI_AKTIF', 'true').strip().lower() not in ('0', 'false', 'no', 'off')

# Sinkronisasi /deadline ke Google Calendar secara otomatis
DEADLINE_KE_KALENDER = os.environ.get('DEADLINE_KE_KALENDER', 'true').strip().lower() not in (
    '0', 'false', 'no', 'off'
)

# Server API Lokal (Python <-> Node.js Baileys)
API_HOST = os.environ.get('API_HOST', '127.0.0.1')
API_PORT = int(os.environ.get('API_PORT', '8000'))

# Sinkronisasi Morgana Companion via Google Sheets (tab khusus di spreadsheet yang sama)
MORGANA_SHEET_TAB = os.environ.get('MORGANA_SHEET_TAB', 'Morgana').strip() or 'Morgana'
MORGANA_SYNC_INTERVAL_MENIT = max(
    1, int(os.environ.get('MORGANA_SYNC_INTERVAL_MENIT', '5') or '5')
)
MORGANA_PENGINGAT_AKTIF = os.environ.get('MORGANA_PENGINGAT_AKTIF', 'true').strip().lower() not in (
    '0', 'false', 'no', 'off'
)

# Gmail Bank Monitor (OAuth 2.0 gmail.readonly -> Monthly Budget)
GMAIL_AKTIF = os.environ.get('GMAIL_AKTIF', 'true').strip().lower() not in (
    '0', 'false', 'no', 'off'
)
GMAIL_CREDENTIALS_FILE = os.environ.get('GMAIL_CREDENTIALS_FILE', 'gmail_credentials.json').strip()
GMAIL_TOKEN_FILE = os.environ.get('GMAIL_TOKEN_FILE', 'gmail_token.json').strip()
GMAIL_TOKEN_JSON = os.environ.get('GMAIL_TOKEN_JSON', '').strip()
GMAIL_POLL_INTERVAL_MENIT = max(
    1, int(os.environ.get('GMAIL_POLL_INTERVAL_MENIT', '3') or '3')
)
GMAIL_QUERY_HARI = max(1, int(os.environ.get('GMAIL_QUERY_HARI', '2') or '2'))
GMAIL_BANK_SENDERS = os.environ.get('GMAIL_BANK_SENDERS', '').strip()

# Gemini /ask & Worker Terisolasi (default aktif: mode AI-First terpadu)
ASK_AKTIF = os.environ.get('ASK_AKTIF', 'true').strip().lower() not in ('0', 'false', 'no', 'off')
ASK_WORKER_URL = (os.environ.get('ASK_WORKER_URL', 'local').strip().rstrip('/')) or 'local'
ASK_INTERNAL_TOKEN = os.environ.get('ASK_INTERNAL_TOKEN', '').strip()
try:
    ASK_TIMEOUT_DETIK = max(15, min(180, int((os.environ.get('ASK_TIMEOUT_DETIK', '75') or '75').strip())))
except ValueError:
    ASK_TIMEOUT_DETIK = 75

# Bridge Kontrol Musik Windows PC (Morgana Companion -> VPS)
MEDIA_BRIDGE_TOKEN = os.environ.get('MEDIA_BRIDGE_TOKEN', '').strip()
MEDIA_DEFAULT_PLAYER = (os.environ.get('MEDIA_DEFAULT_PLAYER', 'youtube').strip().lower()) or 'youtube'