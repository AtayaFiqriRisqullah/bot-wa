# Panduan Deploy VPS 24 Jam (`bot-wa`: Auto-Play Roulette & Blackjack + Keuangan + Cuaca + Gmail + Media Bridge)

Arsitektur hybrid ringan: Decision Engine Roulette/Blackjack & arsip SQLite 50.000+ pesan berjalan **100% lokal (0 ms)**, ditambah **Hybrid AI Parser opsional** (Groq/Gemini/OpenRouter gratis) khusus untuk kalibrasi format bot game (`/gm scan`) & fallback format unik. Cukup 1 user Linux (`botwa`) dan 2 service systemd (`botwa-api` + `botwa-baileys`), sangat ringan (RAM < 200 MB).

## 1. Persiapan Awal di VPS (Ubuntu/Debian, RAM minimal 512 MB – 1 GB)

```bash
git clone https://github.com/AtayaFiqriRisqullah/bot-wa.git /tmp/bot-wa-init
sudo bash /tmp/bot-wa-init/deploy/vps/setup_vps.sh
rm -rf /tmp/bot-wa-init
```

## 2. Konfigurasi Kredensial (`/home/botwa/bot-wa/.env`)

Salin `.env.example` menjadi `.env`, set `chmod 600 /home/botwa/bot-wa/.env`, lalu isi:
- `NOMOR_KAMU` (nomor WhatsApp Owner)
- `SHEET_ID`, `CALENDAR_ID`, `CATATAN_DOC_ID` (opsional untuk fitur keuangan/jadwal/catatan)
- `MAX_HISTORY_PER_CHAT=50000`, `SYNC_HISTORY=true` (arsip chat grup SQLite untuk statistik & Auto-Play Roulette/Blackjack)
- `GROQ_API_KEY` dan/atau `GEMINI_API_KEY` / `OPENROUTER_API_KEY` (opsional, gratis tanpa kartu kredit — mengaktifkan auto-kalibrasi `/gm scan` & fallback live parser untuk bot game teman berformat unik; jika kosong bot tetap jalan 100% lokal)
- `MEDIA_BRIDGE_TOKEN=<token acak: openssl rand -hex 24>` & `MEDIA_DEFAULT_PLAYER=youtube` (opsional untuk kontrol lagu PC)

Salin juga `kunci-google.json` ke `/home/botwa/bot-wa/kunci-google.json` (`chmod 600`).

### Otorisasi Gmail Read-Only (`BNI` & `Mandiri`, Opsional)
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
2. Nyalakan kedua layanan di VPS:
   ```bash
   sudo systemctl start botwa-api botwa-baileys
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
3. Dari WhatsApp Owner (`NOMOR_KAMU`), uji: `/lagu status`, `/play beneath the mask`, `/pause`, `/next`, `/stop`.

## 5. Backup Harian (Opsional via Cron)
```bash
# Tambahkan via: sudo crontab -e
0 3 * * * sqlite3 /home/botwa/bot-wa/data/arsip_game.db ".backup '/var/backups/botwa-arsip-game.db'" && tar -czf /var/backups/botwa-state.tar.gz /home/botwa/bot-wa/*.json 2>/dev/null
```
