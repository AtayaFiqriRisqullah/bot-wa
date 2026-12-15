"""Broker perintah kontrol musik antara Bot WA (VPS) dan Morgana Companion (Windows PC).

Mendukung koneksi keluar (outbound) dari PC ke VPS melalui HTTPS Long-Polling
(`/media/poll` + `/media/result`) maupun WebSocket (`/ws/media`) tanpa memerlukan
IP publik, port forwarding, atau Tailscale di PC.
"""
import hmac
import secrets
import threading
import time
from collections import deque

import config


class MediaHub:
    """Antrean perintah thread-safe antara WhatsApp owner dan PC Bridge."""

    def __init__(self):
        self._lock = threading.RLock()
        self._antrean = deque()
        self._ada_perintah = threading.Event()
        self._menunggu = {}  # cmd_id -> {'event': Event, 'result': None}
        self._active_pollers = 0
        self._active_ws = 0
        self._last_seen = 0.0
        self._device_name = ''
        self._last_now_playing = ''

    def token_aktif(self):
        return (getattr(config, 'MEDIA_BRIDGE_TOKEN', '') or '').strip()

    def verifikasi_token(self, kandidat):
        expected = self.token_aktif()
        if not expected:
            return False
        return hmac.compare_digest((kandidat or '').strip().encode('utf-8'), expected.encode('utf-8'))

    def catat_koneksi_mulai(self, device_name='', via_ws=False):
        with self._lock:
            if via_ws:
                self._active_ws += 1
            else:
                self._active_pollers += 1
            self._last_seen = time.monotonic()
            if device_name:
                self._device_name = str(device_name).strip()[:60]

    def catat_koneksi_selesai(self, via_ws=False):
        with self._lock:
            if via_ws:
                self._active_ws = max(0, self._active_ws - 1)
            else:
                self._active_pollers = max(0, self._active_pollers - 1)
            self._last_seen = time.monotonic()

    def apakah_online(self):
        with self._lock:
            if self._active_pollers > 0 or self._active_ws > 0:
                return True
            if self._last_seen <= 0:
                return False
            # Toleransi jeda antar siklus long-poll (15 detik)
            return (time.monotonic() - self._last_seen) <= 15.0

    def status_ringkas(self):
        with self._lock:
            return {
                'online': self.apakah_online(),
                'device_name': self._device_name or 'PC',
                'now_playing': self._last_now_playing,
                'token_terkonfigurasi': bool(self.token_aktif()),
            }

    def ambil_perintah_berikutnya(self, wait_detik=25.0, device_name=''):
        """Dipanggil oleh PC client untuk menunggu perintah masuk (long-poll)."""
        batas = max(0.0, min(30.0, float(wait_detik)))
        self.catat_koneksi_mulai(device_name=device_name, via_ws=False)
        tenggat = time.monotonic() + batas
        try:
            while True:
                with self._lock:
                    if self._antrean:
                        cmd = self._antrean.popleft()
                        if not self._antrean:
                            self._ada_perintah.clear()
                        return cmd
                    self._ada_perintah.clear()
                sisa = tenggat - time.monotonic()
                if sisa <= 0:
                    return None
                self._ada_perintah.wait(timeout=min(sisa, 1.0))
        finally:
            self.catat_koneksi_selesai(via_ws=False)

    def terima_hasil(self, cmd_id, ok, message='', now_playing=''):
        """Dipanggil oleh PC client setelah mengeksekusi perintah musik."""
        with self._lock:
            self._last_seen = time.monotonic()
            if now_playing is not None and str(now_playing).strip():
                self._last_now_playing = str(now_playing).strip()[:160]
            slot = self._menunggu.get(str(cmd_id))
            if slot is None:
                return False
            slot['result'] = {
                'ok': bool(ok),
                'message': str(message or '').strip(),
                'now_playing': str(now_playing or '').strip(),
            }
            slot['event'].set()
            return True

    def kirim_perintah(self, action, query='', player='', timeout=12.0):
        """Kirim perintah musik ke PC yang terhubung dan tunggu hasilnya hingga `timeout` detik."""
        if not self.token_aktif():
            return {
                'ok': False,
                'message': (
                    '⚠️ MEDIA_BRIDGE_TOKEN belum diatur di `.env` VPS.\n'
                    'Isi token acak di `.env` lalu masukkan URL VPS + token yang sama di Settings Morgana Companion.'
                ),
            }
        if not self.apakah_online():
            return {
                'ok': False,
                'message': (
                    '💻 PC / Morgana Companion sedang offline atau belum tersambung ke VPS.\n'
                    'Pastikan Morgana Companion aktif di Windows dan Media Bridge menyala di Settings.'
                ),
            }

        cmd_id = secrets.token_hex(6)
        ev = threading.Event()
        cmd = {
            'id': cmd_id,
            'action': str(action or '').strip().lower(),
            'query': str(query or '').strip()[:300],
            'player': str(player or getattr(config, 'MEDIA_DEFAULT_PLAYER', 'youtube') or 'youtube').strip().lower(),
        }
        with self._lock:
            self._menunggu[cmd_id] = {'event': ev, 'result': None}
            self._antrean.append(cmd)
            self._ada_perintah.set()

        try:
            if not ev.wait(timeout=max(1.0, float(timeout))):
                with self._lock:
                    # Buang dari antrean jika ternyata belum sempat diambil PC
                    self._antrean = deque(c for c in self._antrean if c['id'] != cmd_id)
                return {
                    'ok': False,
                    'message': '⏱️ PC tidak merespons tepat waktu. Pastikan Morgana Companion aktif di Windows.',
                }
            with self._lock:
                res = (self._menunggu.get(cmd_id) or {}).get('result')
            return res or {'ok': False, 'message': 'Tidak ada respons dari PC.'}
        finally:
            with self._lock:
                self._menunggu.pop(cmd_id, None)


hub_media = MediaHub()
