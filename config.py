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

# Gmail Bank Monitor (OAuth 2.0 gmail.readonly -> Monthly Budget, 100% regex lokal)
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

# Arsip Chat & Engine Auto-Play Game Lokal (Roulette & Blackjack)
GAME_DB_PATH = os.environ.get('GAME_DB_PATH', '').strip()
_raw_max_hist = (
    os.environ.get('MAX_HISTORY_PER_CHAT')
    or os.environ.get('ASK_MAX_HISTORY_PER_CHAT')
    or '50000'
).strip()
try:
    MAX_HISTORY_PER_CHAT = 0 if int(_raw_max_hist) <= 0 else max(1000, int(_raw_max_hist))
except ValueError:
    MAX_HISTORY_PER_CHAT = 50000

# Opsional: AI Parser JSON Ringan untuk Auto-Kalibrasi Format Bot Game (`/gm scan`) & Fallback Live
# Jika semua key kosong, bot tetap berjalan 100% lokal dengan regex & matematika deterministik.
AI_PROVIDERS = os.environ.get('AI_PROVIDERS', 'groq,gemini,openrouter,custom').strip()
GROQ_API_KEY = os.environ.get('GROQ_API_KEY', '').strip()
GROQ_MODELS = os.environ.get(
    'GROQ_MODELS',
    'openai/gpt-oss-20b,qwen/qwen3.8-27b,openai/gpt-oss-120b',
).strip()
GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY', '').strip()
GEMINI_MODELS = os.environ.get(
    'GEMINI_MODELS',
    'gemini-3.1-flash-lite,gemini-3.5-flash-lite',
).strip()
OPENROUTER_API_KEY = os.environ.get('OPENROUTER_API_KEY', '').strip()
OPENROUTER_MODELS = os.environ.get('OPENROUTER_MODELS', 'openrouter/free').strip()
AI_CUSTOM_BASE_URL = os.environ.get('AI_CUSTOM_BASE_URL', '').strip()
AI_CUSTOM_API_KEY = os.environ.get('AI_CUSTOM_API_KEY', '').strip()
AI_CUSTOM_MODEL = os.environ.get('AI_CUSTOM_MODEL', '').strip()
try:
    AI_COOLDOWN_MENIT = max(5, min(180, int((os.environ.get('AI_COOLDOWN_MENIT', '30') or '30').strip())))
except ValueError:
    AI_COOLDOWN_MENIT = 30

# Bridge Kontrol Musik Windows PC (Morgana Companion -> VPS)
MEDIA_BRIDGE_TOKEN = os.environ.get('MEDIA_BRIDGE_TOKEN', '').strip()
MEDIA_DEFAULT_PLAYER = (os.environ.get('MEDIA_DEFAULT_PLAYER', 'youtube').strip().lower()) or 'youtube'