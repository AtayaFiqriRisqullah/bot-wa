#!/usr/bin/env bash
# Skrip setup VPS Ubuntu/Debian (2 user Linux terisolasi: botwa & botask).
# Jalankan sebagai root/sudo: sudo bash deploy/vps/setup_vps.sh <REPO_URL>
set -euo pipefail

REPO_URL="${1:-https://github.com/AtayaFiqriRisqullah/bot-wa.git}"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Jalankan skrip ini dengan sudo: sudo bash $0 [REPO_URL]" >&2
  exit 1
fi

echo "==> 1. Memastikan paket sistem (git, python3-venv, sqlite3, curl)..."
apt-get update -qq
apt-get install -y -qq git python3 python3-venv python3-pip sqlite3 curl

if ! command -v node >/dev/null 2>&1 || [[ "$(node -v | sed 's/v//' | cut -d. -f1)" -lt 20 ]]; then
  echo "⚠️ Node.js >= 20 belum terpasang. Pasang Node.js 22 LTS (mis. via NodeSource) sebelum menyalakan botwa-baileys."
fi

echo "==> 2. Membuat user Linux terisolasi: botwa & botask..."
id -u botwa >/dev/null 2>&1 || useradd -m -s /bin/bash botwa
id -u botask >/dev/null 2>&1 || useradd -m -s /usr/sbin/nologin botask
chmod 700 /home/botwa
mkdir -p /home/botask/agent/inbox /home/botask/agent/outbox
chown -R botask:botask /home/botask/agent
chmod 700 /home/botask /home/botask/agent

echo "==> 3. Clone / update kode untuk user botwa (/home/botwa/bot-wa)..."
if [[ ! -d /home/botwa/bot-wa/.git ]]; then
  sudo -u botwa git clone "$REPO_URL" /home/botwa/bot-wa
else
  sudo -u botwa git -C /home/botwa/bot-wa pull --ff-only
fi
chmod 700 /home/botwa/bot-wa

echo "==> 4. Menyiapkan Python venv & Node modules untuk botwa..."
sudo -u botwa python3 -m venv /home/botwa/bot-wa/.venv
sudo -u botwa /home/botwa/bot-wa/.venv/bin/pip install -q --upgrade pip
sudo -u botwa /home/botwa/bot-wa/.venv/bin/pip install -q -r /home/botwa/bot-wa/requirements.txt
if command -v npm >/dev/null 2>&1; then
  sudo -u botwa bash -c 'cd /home/botwa/bot-wa/bot-baileys && npm ci --omit=dev'
fi

echo "==> 5. Menyalin kode ask_worker & snapshot sumber read-only ke /opt/botask-app (aman tanpa .env/rahasia)..."
mkdir -p /opt/botask-app/ask_worker /opt/botask-app/project_src
cp -r /home/botwa/bot-wa/ask_worker/* /opt/botask-app/ask_worker/
rm -rf /opt/botask-app/project_src/*
git -C /home/botwa/bot-wa archive HEAD | tar -x -C /opt/botask-app/project_src
python3 -m venv /opt/botask-app/.venv
/opt/botask-app/.venv/bin/pip install -q --upgrade pip
/opt/botask-app/.venv/bin/pip install -q -r /opt/botask-app/ask_worker/requirements-worker.txt
chown -R root:botask /opt/botask-app
chmod -R g+rX,o-rwx /opt/botask-app

if [[ ! -f /home/botask/agent/.env ]]; then
  ASK_TOKEN="$(openssl rand -hex 24)"
  cat > /home/botask/agent/.env <<EOF
# Kredensial khusus worker /ask (user botask) - terpisah dari .env keuangan botwa
ASK_GEMINI_API_KEY=
ASK_GEMINI_MODEL=gemini-3.1-flash-lite
ASK_DEEP_MODELS=gemini-4-hydrogen,gemini-4-neon
ASK_MODEL_COOLDOWN_MENIT=45
ASK_FALLBACK_AKTIF=true
# Provider fallback gratis opsional (biarkan kosong jika belum dipakai)
ASK_GROQ_API_KEY=
ASK_GROQ_MODELS=llama-3.3-70b-versatile,llama-3.1-8b-instant
ASK_OPENROUTER_API_KEY=
ASK_OPENROUTER_MODELS=openrouter/free,meta-llama/llama-3.3-70b-instruct:free
ASK_FALLBACK_PROVIDERS=groq,openrouter
ASK_THINKING_LEVEL=auto
ASK_RECENT_LIMIT=12
ASK_RAG_LIMIT=5
ASK_MAX_HISTORY_PER_CHAT=50000
ASK_SUMMARY_COOLDOWN_DETIK=300
ASK_MAX_RETRIES=3
ASK_TIMEOUT_DETIK=75
ASK_RATE_LIMIT_MENIT=6
ASK_RATE_LIMIT_JAM=30
ASK_PROJECT_ROOT=/opt/botask-app/project_src
ASK_BOT_API_URL=http://127.0.0.1:8000
ASK_INTERNAL_TOKEN=${ASK_TOKEN}
EOF
  chown botask:botask /home/botask/agent/.env
  chmod 600 /home/botask/agent/.env
  echo "🔑 ASK_INTERNAL_TOKEN baru dibuat di /home/botask/agent/.env (salin nilai yang sama ke /home/botwa/bot-wa/.env)."
fi

echo "==> 6. Memasang service systemd..."
cp /home/botwa/bot-wa/deploy/vps/botwa-api.service /etc/systemd/system/
cp /home/botwa/bot-wa/deploy/vps/botwa-baileys.service /etc/systemd/system/
cp /home/botwa/bot-wa/deploy/vps/botask-worker.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable botask-worker.service botwa-api.service botwa-baileys.service

echo ""
echo "✅ Setup dasar VPS selesai!"
echo "Langkah selanjutnya:"
echo "  1. Isi /home/botwa/bot-wa/.env (NOMOR_KAMU, SHEET_ID, GEMINI_API_KEY, ASK_AKTIF=true, ASK_WORKER_URL=http://127.0.0.1:8090, ASK_INTERNAL_TOKEN, MEDIA_BRIDGE_TOKEN)."
echo "  2. Isi ASK_GEMINI_API_KEY di /home/botask/agent/.env."
echo "  3. Salin kunci-google.json & jalankan setup Gmail OAuth:"
echo "     sudo -u botwa /home/botwa/bot-wa/.venv/bin/python /home/botwa/bot-wa/setup_gmail_oauth.py --headless"
echo "  4. Pastikan bot Termux dimatikan dulu (agar tidak error 440), lalu mulai semua service:"
echo "     systemctl start botask-worker botwa-api botwa-baileys"
echo "  5. Lihat QR code WhatsApp pertama kali:"
echo "     journalctl -u botwa-baileys -f"
