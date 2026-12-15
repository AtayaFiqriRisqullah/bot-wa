"""Skrip setup satu kali untuk otorisasi Gmail OAuth 2.0 (scope gmail.readonly).

Mendukung mode desktop (browser lokal + callback 127.0.0.1) maupun mode headless
(VPS lewat SSH: buka tautan di browser mana saja lalu tempel URL redirect ke terminal).
Tidak memerlukan dependensi pip tambahan di luar requirements.txt.
"""
import argparse
import base64
import hashlib
import http.server
import json
import secrets
import sys
import threading
import urllib.parse
import webbrowser

import requests

import config
from google_akses import muat_credentials_gmail, simpan_token_gmail

GMAIL_SCOPES = ['https://www.googleapis.com/auth/gmail.readonly']
TOKEN_URI_DEFAULT = 'https://oauth2.googleapis.com/token'
AUTH_URI_DEFAULT = 'https://accounts.google.com/o/oauth2/v2/auth'


def _ekstrak_klien_oauth(raw):
    if 'installed' in raw:
        return raw['installed']
    if 'web' in raw:
        return raw['web']
    raise ValueError('Format gmail_credentials.json tidak dikenali (harus berisi "installed" atau "web").')


def _buat_pkce():
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode('ascii')).digest()
    challenge = base64.urlsafe_b64encode(digest).decode('ascii').rstrip('=')
    return verifier, challenge


def _ekstrak_code_dari_input(teks, state_diharapkan):
    t = (teks or '').strip()
    if not t:
        raise ValueError('Input kosong.')
    if t.startswith('http://') or t.startswith('https://'):
        parsed = urllib.parse.urlparse(t)
        qs = urllib.parse.parse_qs(parsed.query)
        if 'error' in qs:
            raise RuntimeError(f"Otorisasi ditolak Google: {qs['error'][0]}")
        state_dapat = (qs.get('state') or [''])[0]
        if state_diharapkan and state_dapat and state_dapat != state_diharapkan:
            raise RuntimeError('State OAuth tidak cocok. Ulangi proses setup.')
        codes = qs.get('code') or []
        if not codes:
            raise ValueError('Parameter "code" tidak ditemukan pada URL yang ditempel.')
        return codes[0]
    return t


def _tangkap_callback_lokal(state_diharapkan, timeout_detik=180):
    hasil = {'code': None, 'error': None}
    selesai = threading.Event()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if 'error' in qs:
                hasil['error'] = qs['error'][0]
                isi = '<h3>Otorisasi dibatalkan. Silakan tutup tab ini.</h3>'
            elif 'code' in qs:
                state_dapat = (qs.get('state') or [''])[0]
                if state_diharapkan and state_dapat != state_diharapkan:
                    hasil['error'] = 'State tidak cocok.'
                    isi = '<h3>State OAuth tidak cocok.</h3>'
                else:
                    hasil['code'] = qs['code'][0]
                    isi = '<h3>Berhasil! Token Gmail tersimpan. Anda dapat menutup tab ini.</h3>'
            else:
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(isi.encode('utf-8'))
            selesai.set()

        def log_message(self, format, *args):
            return

    server = http.server.HTTPServer(('127.0.0.1', 0), _Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, port, selesai, hasil


def tukar_code_ke_token(client_id, client_secret, token_uri, code, redirect_uri, code_verifier):
    resp = requests.post(
        token_uri,
        data={
            'client_id': client_id,
            'client_secret': client_secret,
            'code': code,
            'code_verifier': code_verifier,
            'grant_type': 'authorization_code',
            'redirect_uri': redirect_uri,
        },
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f'Gagal menukar authorization code ({resp.status_code}): {resp.text[:300]}')
    data = resp.json()
    if 'refresh_token' not in data:
        raise RuntimeError(
            'Google tidak mengembalikan refresh_token. Coba cabut akses aplikasi di '
            'myaccount.google.com/permissions lalu jalankan ulang skrip ini.'
        )
    return {
        'token': data.get('access_token', ''),
        'refresh_token': data['refresh_token'],
        'token_uri': token_uri,
        'client_id': client_id,
        'client_secret': client_secret,
        'scopes': GMAIL_SCOPES,
    }


def main():
    parser = argparse.ArgumentParser(description='Setup OAuth 2.0 Gmail Read-Only untuk bot-wa.')
    parser.add_argument('--credentials', default=config.GMAIL_CREDENTIALS_FILE,
                        help='Path file client OAuth (default: gmail_credentials.json)')
    parser.add_argument('--token', default=config.GMAIL_TOKEN_FILE,
                        help='Path output token (default: gmail_token.json)')
    parser.add_argument('--headless', action='store_true',
                        help='Mode terminal/VPS: tempel URL hasil redirect secara manual.')
    args = parser.parse_args()

    try:
        raw_cred = muat_credentials_gmail(args.credentials)
    except FileNotFoundError:
        print(f'File credentials tidak ditemukan: {args.credentials}')
        print('Unduh OAuth Client ID (Desktop App) dari Google Cloud Console lalu simpan sebagai gmail_credentials.json.')
        return 1

    klien = _ekstrak_klien_oauth(raw_cred)
    client_id = klien['client_id']
    client_secret = klien.get('client_secret', '')
    auth_uri = klien.get('auth_uri', AUTH_URI_DEFAULT)
    token_uri = klien.get('token_uri', TOKEN_URI_DEFAULT)
    state = secrets.token_urlsafe(24)
    verifier, challenge = _buat_pkce()

    server = None
    if args.headless:
        redirect_uri = 'http://127.0.0.1:8765/'
        selesai = hasil = None
    else:
        server, port, selesai, hasil = _tangkap_callback_lokal(state)
        redirect_uri = f'http://127.0.0.1:{port}/'

    params = urllib.parse.urlencode({
        'client_id': client_id,
        'redirect_uri': redirect_uri,
        'response_type': 'code',
        'scope': ' '.join(GMAIL_SCOPES),
        'access_type': 'offline',
        'prompt': 'consent',
        'state': state,
        'code_challenge': challenge,
        'code_challenge_method': 'S256',
    })
    auth_url = f'{auth_uri}?{params}'

    print('\n=== Setup Gmail OAuth 2.0 (Read-Only) ===')
    print('1. Buka URL ini di browser dan setujui akses baca Gmail:\n')
    print(auth_url)
    print('')

    code = None
    try:
        if not args.headless:
            try:
                webbrowser.open(auth_url)
            except Exception:
                pass
            print('Menunggu callback otomatis di http://127.0.0.1 ... (maks 3 menit)')
            if selesai.wait(timeout=180):
                if hasil['error']:
                    raise RuntimeError(f"Otorisasi gagal: {hasil['error']}")
                code = hasil['code']
            else:
                print('Waktu callback lokal habis; beralih ke input manual.')
        else:
            print('2. Setelah klik Izinkan, browser akan diarahkan ke http://127.0.0.1:8765/?code=...')
            print('   (Halaman tersebut wajar tidak bisa dibuka di laptop karena bot ada di VPS).')
            print('   Salin SELURUH URL di address bar browser lalu tempel di bawah ini.\n')
            mentah = input('Tempel URL redirect (atau kode): ').strip()
            code = _ekstrak_code_dari_input(mentah, state)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()

    if not code:
        mentah = input('Tempel URL redirect (atau kode): ').strip()
        code = _ekstrak_code_dari_input(mentah, state)

    token_data = tukar_code_ke_token(
        client_id, client_secret, token_uri, code, redirect_uri, verifier,
    )
    path_out = simpan_token_gmail(token_data, args.token)
    print(f'\n✅ Berhasil! Token tersimpan aman di: {path_out}')
    print('Catatan: Pastikan OAuth Consent Screen berstatus Production (bukan Testing) agar refresh_token tidak kedaluwarsa tiap 7 hari.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
