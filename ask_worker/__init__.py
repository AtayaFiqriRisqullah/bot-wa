"""Paket backend terisolasi untuk fitur /ask Gemini AI pada bot-wa.

Dirancang agar dapat dijalankan sebagai user Linux terpisah (mis. user `botask`)
tanpa akses baca ke kredensial keuangan (.env, kunci-google.json, gmail_token.json).
"""
