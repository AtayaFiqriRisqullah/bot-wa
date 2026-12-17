#!/usr/bin/env bash
# Skrip setup VPS Ubuntu/Debian (100% lokal tanpa AI: 1 user Linux terisolasi botwa).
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

echo "==> 2. Membuat user Linux terisolasi: botwa..."
id -u botwa >/dev/null 2>&1 || useradd -m -s /bin/bash botwa
chmod 700 /home/botwa

echo "==> 3. Clone / update kode untuk user botwa (/home/botwa/bot-wa)..."
if [[ ! -d /home/botwa/bot-wa/.git ]]; then
  sudo -u botwa git clone "$REPO_URL" /home/botwa/bot-wa
else
  sudo -u botwa git -C /home/botwa/bot-wa pull --ff-only
fi
mkdir -p /home/botwa/bot-wa/data
chown -R botwa:botwa /home/botwa/bot-wa/data
chmod 700 /home/botwa/bot-wa

echo "==> 4. Menyiapkan Python venv & Node modules untuk botwa..."
sudo -u botwa python3 -m venv /home/botwa/bot-wa/.venv
sudo -u botwa /home/botwa/bot-wa/.venv/bin/pip install -q --upgrade pip
sudo -u botwa /home/botwa/bot-wa/.venv/bin/pip install -q -r /home/botwa/bot-wa/requirements.txt
if command -v npm >/dev/null 2>&1; then
  sudo -u botwa bash -c 'cd /home/botwa/bot-wa/bot-baileys && npm ci --omit=dev'
fi

echo "==> 5. Memasang service systemd (botwa-api & botwa-baileys)..."
if systemctl list-unit-files | grep -q '^botask-worker\.service'; then
  systemctl disable --now botask-worker.service >/dev/null 2>&1 || true
  rm -f /etc/systemd/system/botask-worker.service
fi
cp /home/botwa/bot-wa/deploy/vps/botwa-api.service /etc/systemd/system/
cp /home/botwa/bot-wa/deploy/vps/botwa-baileys.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable botwa-api.service botwa-baileys.service

echo ""
echo "✅ Setup dasar VPS selesai (100% lokal tanpa AI/LLM)!"
echo "Langkah selanjutnya:"
echo "  1. Salin .env.example ke /home/botwa/bot-wa/.env lalu isi (NOMOR_KAMU, SHEET_ID, MEDIA_BRIDGE_TOKEN, dll.)."
echo "  2. Salin kunci-google.json & (opsional) jalankan setup Gmail OAuth:"
echo "     sudo -u botwa /home/botwa/bot-wa/.venv/bin/python /home/botwa/bot-wa/setup_gmail_oauth.py --headless"
echo "  3. Pastikan bot Termux dimatikan dulu (agar tidak error 440), lalu mulai kedua service:"
echo "     systemctl start botwa-api botwa-baileys"
echo "  4. Lihat QR code WhatsApp pertama kali:"
echo "     journalctl -u botwa-baileys -f"
