"""Tool web fetch yang aman (anti-SSRF) untuk backend /ask."""
import html
import ipaddress
import json
import re
import socket
import urllib.parse

try:
    import requests
except ImportError:
    requests = None

MAKS_BODY_BYTE = 2 * 1024 * 1024  # 2 MB
MAKS_TEKS_BALIK = 12000
MAKS_REDIRECT = 5

_HOST_TERLARANG = {'localhost', 'localhost.localdomain', 'metadata.google.internal'}


def _ip_publik_sah(ip_obj):
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return False
    # Cek IPv4-mapped IPv6 (mis. ::ffff:127.0.0.1)
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
        return _ip_publik_sah(ip_obj.ipv4_mapped)
    return True


def validasi_url_publik(url):
    """Pastikan URL ber-skema http/https dan mengarah hanya ke IP publik (bukan LAN/localhost/metadata)."""
    parsed = urllib.parse.urlparse((url or '').strip())
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('URL harus dimulai dengan http:// atau https://')
    host = (parsed.hostname or '').strip().lower().rstrip('.')
    if not host or host in _HOST_TERLARANG or host.endswith('.local') or host.endswith('.internal'):
        raise ValueError(f'Host tidak diizinkan: {host}')

    # Jika host literal IP
    try:
        ip_lit = ipaddress.ip_address(host)
        if not _ip_publik_sah(ip_lit):
            raise ValueError(f'Alamat IP privat/lokal diblokir: {host}')
        return parsed.geturl()
    except ValueError as exc:
        if 'diblokir' in str(exc):
            raise

    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as e:
        raise ValueError(f'Gagal resolve host {host}: {e}') from e
    if not infos:
        raise ValueError(f'Host tidak memiliki alamat IP: {host}')

    for info in infos:
        sockaddr = info[4]
        ip_str = sockaddr[0].split('%')[0]
        ip_obj = ipaddress.ip_address(ip_str)
        if not _ip_publik_sah(ip_obj):
            raise ValueError(f'Akses ke jaringan privat/lokal diblokir ({host} -> {ip_str})')
    return parsed.geturl()


def _html_ke_teks_bersih(raw_html):
    judul = ''
    m_title = re.search(r'<title\b[^>]*>(.*?)</title>', raw_html, flags=re.IGNORECASE | re.DOTALL)
    if m_title:
        judul = ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', m_title.group(1))).split())
    teks = re.sub(r'<(script|style|noscript|svg)\b[^>]*>.*?</\1>', ' ', raw_html, flags=re.IGNORECASE | re.DOTALL)
    teks = re.sub(r'<br\s*/?>', '\n', teks, flags=re.IGNORECASE)
    teks = re.sub(r'</(p|div|li|tr|h[1-6]|section|article)>', '\n', teks, flags=re.IGNORECASE)
    teks = re.sub(r'<[^>]+>', ' ', teks)
    teks = html.unescape(teks)
    baris = [' '.join(b.split()) for b in teks.splitlines()]
    bersih = '\n'.join(b for b in baris if b)
    if judul and not bersih.lower().startswith(judul.lower()):
        bersih = f'Judul: {judul}\n\n{bersih}'
    return bersih


def fetch_url(url, timeout=15):
    """Ambil konten halaman web publik dengan validasi SSRF di tiap hop redirect."""
    if requests is None:
        raise RuntimeError('Library requests belum terpasang.')

    saat_ini = validasi_url_publik(url)
    headers = {
        'User-Agent': 'Mozilla/5.0 (compatible; BotWA-Ask/1.0)',
        'Accept': 'text/html,application/xhtml+xml,application/json,text/plain;q=0.9,*/*;q=0.5',
    }

    resp = None
    for _ in range(MAKS_REDIRECT + 1):
        resp = requests.get(
            saat_ini,
            headers=headers,
            timeout=timeout,
            allow_redirects=False,
            stream=True,
        )
        if resp.status_code in (301, 302, 303, 307, 308):
            lokasi = resp.headers.get('Location') or ''
            resp.close()
            if not lokasi:
                break
            berikutnya = urllib.parse.urljoin(saat_ini, lokasi)
            saat_ini = validasi_url_publik(berikutnya)
            continue
        break
    else:
        raise ValueError('Terlalu banyak redirect.')

    try:
        if resp.status_code >= 400:
            raise ValueError(f'HTTP {resp.status_code} saat membuka {saat_ini}')
        potongan = []
        total = 0
        for chunk in resp.iter_content(chunk_size=16384):
            if not chunk:
                continue
            potongan.append(chunk)
            total += len(chunk)
            if total >= MAKS_BODY_BYTE:
                break
        raw = b''.join(potongan)[:MAKS_BODY_BYTE]
        ctype = (resp.headers.get('Content-Type') or '').lower()
        encoding = resp.encoding or 'utf-8'
    finally:
        resp.close()

    if 'application/pdf' in ctype or 'image/' in ctype or 'application/octet-stream' in ctype:
        return f'[Konten biner {ctype} dari {saat_ini}, ukuran terbaca {len(raw)} byte]'

    teks = raw.decode(encoding, errors='replace')
    if 'html' in ctype or '<html' in teks[:400].lower():
        bersih = _html_ke_teks_bersih(teks)
    elif 'json' in ctype:
        try:
            bersih = json.dumps(json.loads(teks), ensure_ascii=False, indent=2)
        except ValueError:
            bersih = teks
    else:
        bersih = teks

    if len(bersih) > MAKS_TEKS_BALIK:
        bersih = bersih[:MAKS_TEKS_BALIK] + '\n...[dipotong karena batas ukuran]'
    return f'URL: {saat_ini}\n{bersih}'


def cari_web_ddg(query, maks_hasil=5, timeout=15):
    """Fallback pencarian web ringan via DuckDuckGo HTML bila Google Search grounding tidak tersedia."""
    if requests is None:
        raise RuntimeError('Library requests belum terpasang.')
    q = (query or '').strip()
    if not q:
        return 'Kata kunci pencarian kosong.'
    resp = requests.post(
        'https://html.duckduckgo.com/html/',
        data={'q': q},
        headers={'User-Agent': 'Mozilla/5.0 (compatible; BotWA-Ask/1.0)'},
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise ValueError(f'Pencarian web fallback gagal (HTTP {resp.status_code})')

    hasil = []
    pola = re.compile(
        r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?'
        r'(?:<a[^>]*class="result__snippet"[^>]*>(.*?)</a>|<div[^>]*class="result__snippet"[^>]*>(.*?)</div>)',
        flags=re.IGNORECASE | re.DOTALL,
    )
    for m in pola.finditer(resp.text):
        href = html.unescape(m.group(1))
        if 'uddg=' in href:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            href = (qs.get('uddg') or [href])[0]
        judul = ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', m.group(2))).split())
        snip_raw = m.group(3) or m.group(4) or ''
        snip = ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', snip_raw)).split())
        if judul:
            hasil.append(f'- {judul}\n  {snip}\n  Sumber: {href}')
        if len(hasil) >= maks_hasil:
            break
    return '\n'.join(hasil) if hasil else 'Tidak ada hasil pencarian yang ditemukan.'
