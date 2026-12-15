# Panduan Deploy VPS 24 Jam (`bot-wa` + Gmail Bank + `/ask` Terisolasi + Media Bridge)

## 1. Persiapan Awal di VPS (Ubuntu/Debian, RAM minimal 1 GB)

Jalankan skrip provisioning otomatis untuk membuat 2 user Linux terisolasi (`botwa` untuk keuangan/WA/Gmail dan `botask` untuk worker publik `/ask`):

```bash
git clone https://github.com/AtayaFiqriRisqullah/bot-wa.git /tmp/bot-wa-init
sudo bash /tmp/bot-wa-init/deploy/vps/setup_vps.sh
rm -rf /tmp/bot-wa-init
```

## 2. Konfigurasi Kredensial

### A. User `botwa` (`/home/botwa/bot-wa/.env`)
Salin `.env.example` menjadi `.env`, set `chmod 600 /home/botwa/bot-wa/.env`, lalu isi:
- `NOMOR_KAMU`, `SHEET_ID`, `CALENDAR_ID`, `CATATAN_DOC_ID`, `GEMINI_API_KEY`
- `ASK_AKTIF=true`
- `ASK_WORKER_URL=http://127.0.0.1:8090`
- `ASK_INTERNAL_TOKEN=<salin persis dari /home/botask/agent/.env>`
- `MEDIA_BRIDGE_TOKEN=<token acak: openssl rand -hex 24>`
- `MEDIA_DEFAULT_PLAYER=youtube` (atau `spotify`)

Salin juga `kunci-google.json` ke `/home/botwa/bot-wa/kunci-google.json` (`chmod 600`).

### B. User Terisolasi `botask` (`/home/botask/agent/.env`)
Isi `ASK_GEMINI_API_KEY` di `/home/botask/agent/.env`. User `botask` berjalan dengan `ProtectHome=tmpfs` sehingga **tidak dapat membaca** `.env`, `kunci-google.json`, `gmail_token.json`, atau `auth_info` milik `botwa`.

### C. Otorisasi Gmail Read-Only (`BNI` & `Mandiri`)
1. Di Google Cloud Console (project yang sama), aktifkan **Gmail API** lalu buat **OAuth Client ID (Desktop App)** dan unduh sebagai `/home/botwa/bot-wa/gmail_credentials.json` (`chmod 600`).
2. Jalankan otorisasi satu kali (mode headless untuk VPS SSH):
   ```bash
   sudo -u botwa /home/botwa/bot-wa/.venv/bin/python /home/botwa/bot-wa/setup_gmail_oauth.py --headless
   ```
3. Buka tautan yang tercetak di browser laptop/HP, izinkan akses baca Gmail, lalu salin URL redirect (`http://127.0.0.1:8765/?code=...`) dan tempel ke terminal VPS.

## 3. Migrasi Aman dari Termux (Hindari Error `440`)
1. Matikan bot lama di Termux terlebih dahulu:
   ```bash
   pkill -f node && pkill -f python
   ```
2. Nyalakan ketiga layanan di VPS:
   ```bash
   sudo systemctl start botask-worker botwa-api botwa-baileys
   ```
3. Lihat QR WhatsApp pertama kali dan scan dengan HP nomor bot:
   ```bash
   journalctl -u botwa-baileys -f
   ```

## 4. Menghubungkan Kontrol Lagu Windows PC (Morgana Companion)
1. Pasang Caddy (`sudo apt-get install -y caddy`), salin `deploy/vps/Caddyfile.example` ke `/etc/caddy/Caddyfile`, ganti domain, lalu `sudo systemctl reload caddy`.
2. Buka **Morgana Companion -> Settings -> Integrations -> WhatsApp Media Bridge**:
   - Centang **Enable WhatsApp Media Bridge**.
   - Isi **VPS Bridge URL**: `https://media.domainkamu.com` (atau `http://IP_VPS:8000` jika sementara via tunnel/VPN).
   - Isi **Bridge Token** persis sama dengan `MEDIA_BRIDGE_TOKEN` di VPS.
   - Pilih **Default Player** (`YouTube` atau `Spotify`) lalu klik **TEST** dan **SAVE**.
3. Dari WhatsApp owner (`NOMOR_KAMU`), uji: `/lagu status`, `/play beneath the mask`, `/pause`, `/next`, `/stop`.

## 5. Backup Harian (Opsional via Cron)
```bash
# Tambahkan via: sudo crontab -e
0 3 * * * sqlite3 /home/botask/agent/memori.db ".backup '/var/backups/botask-memori.db'" && tar -czf /var/backups/botwa-state.tar.gz /home/botwa/bot-wa/*.json 2>/dev/null
```
