"""Layanan cuaca hybrid BMKG (kelurahan) + Open-Meteo + Nominatim untuk Bot WA.

Mengadaptasi logika cuaca Morgana Companion (gratis, tanpa API key):
  1. Pencarian lokasi hierarkis: Preset kota Indonesia -> Open-Meteo Geocoding ->
     OpenStreetMap Nominatim (mendukung kelurahan/kecamatan seperti "Gejayan, Sleman"
     atau koordinat langsung "-7.7542, 110.3971").
  2. Overlay BMKG resmi tingkat kelurahan/desa (`adm4` via wilayah.id) untuk Indonesia:
     suhu lokal, kelembapan, arah & kecepatan angin, tutupan awan, curah hujan (mm).
  3. Prakiraan Open-Meteo: suhu terasa (feels-like), peluang hujan (%),
     outlook per jam hari ini, dan prakiraan 5 hari global.
"""
import re
import threading
import time
from datetime import datetime, timedelta, timezone

try:
    import requests
except ImportError:
    requests = None

from penyimpanan import baca_pengaturan, tulis_pengaturan

WIB = timezone(timedelta(hours=7))

OPEN_METEO_FORECAST_URL = 'https://api.open-meteo.com/v1/forecast'
OPEN_METEO_GEOCODE_URL = 'https://geocoding-api.open-meteo.com/v1/search'
NOMINATIM_SEARCH_URL = 'https://nominatim.openstreetmap.org/search'
NOMINATIM_REVERSE_URL = 'https://nominatim.openstreetmap.org/reverse'
WILAYAH_API_BASE = 'https://wilayah.id/api'
BMKG_FORECAST_URL = 'https://api.bmkg.go.id/publik/prakiraan-cuaca'

USER_AGENT = 'BotWA-Morgana/1.0 (https://github.com/AtayaFiqriRisqullah/bot-wa)'

_ADM4_RE = re.compile(r'^\d{2}\.\d{2}\.\d{2}\.\d{4}$')
_COORDS_RE = re.compile(r'^\s*(-?\d+(?:\.\d+)?)\s*[,;\s]\s*(-?\d+(?:\.\d+)?)\s*$')

_WILAYAH_LOCK = threading.Lock()
_WILAYAH_CACHE = {}
_WILAYAH_CACHE_MAKS = 128

_CUACA_CACHE_LOCK = threading.Lock()
_CUACA_CACHE = {}          # kunci -> (monotonic_ts, data_dict)
_CUACA_CACHE_TTL = 900     # 15 menit
_CUACA_CACHE_MAKS = 32

HARI_PENDEK = ('Sen', 'Sel', 'Rab', 'Kam', 'Jum', 'Sab', 'Min')

CUACA_WMO = {
    0: ('Cerah', '☀️'),
    1: ('Cerah berawan', '🌤️'),
    2: ('Berawan sebagian', '⛅'),
    3: ('Berawan', '☁️'),
    4: ('Berawan tebal', '☁️'),
    5: ('Udara kabur', '🌫️'),
    10: ('Asap', '🌫️'),
    45: ('Berkabut', '🌫️'),
    48: ('Berkabut', '🌫️'),
    51: ('Gerimis ringan', '🌦️'),
    53: ('Gerimis', '🌦️'),
    55: ('Gerimis lebat', '🌦️'),
    56: ('Gerimis dingin', '🌦️'),
    57: ('Gerimis dingin', '🌦️'),
    60: ('Hujan ringan', '🌧️'),
    61: ('Hujan ringan', '🌧️'),
    63: ('Hujan sedang', '🌧️'),
    65: ('Hujan lebat', '🌧️'),
    66: ('Hujan dingin', '🌧️'),
    67: ('Hujan dingin', '🌧️'),
    71: ('Salju ringan', '🌨️'),
    73: ('Salju sedang', '🌨️'),
    75: ('Salju lebat', '❄️'),
    77: ('Butiran salju', '❄️'),
    80: ('Hujan lokal ringan', '🌦️'),
    81: ('Hujan lokal', '🌧️'),
    82: ('Hujan lokal deras', '🌧️'),
    85: ('Hujan salju ringan', '🌨️'),
    86: ('Hujan salju lebat', '❄️'),
    95: ('Badai petir', '⛈️'),
    96: ('Badai petir & hujan es', '⛈️'),
    97: ('Hujan petir', '⛈️'),
    99: ('Badai petir & hujan es', '⛈️'),
}

PRESET_KOTA = (
    {'name': 'Yogyakarta', 'region': 'Kota Yogyakarta, DI Yogyakarta', 'lat': -7.7956, 'lon': 110.3695, 'adm4': '34.71.04.1001'},
    {'name': 'Jakarta', 'region': 'DKI Jakarta', 'lat': -6.2088, 'lon': 106.8456, 'adm4': '31.74.01.1001'},
    {'name': 'Bandung', 'region': 'Kota Bandung, Jawa Barat', 'lat': -6.9175, 'lon': 107.6191, 'adm4': '32.73.01.1001'},
    {'name': 'Surabaya', 'region': 'Kota Surabaya, Jawa Timur', 'lat': -7.2575, 'lon': 112.7521, 'adm4': '35.78.07.1004'},
    {'name': 'Semarang', 'region': 'Kota Semarang, Jawa Tengah', 'lat': -6.9667, 'lon': 110.4167, 'adm4': '33.74.01.1001'},
    {'name': 'Solo', 'region': 'Kota Surakarta, Jawa Tengah', 'lat': -7.5755, 'lon': 110.8243, 'adm4': '33.72.03.1009'},
    {'name': 'Malang', 'region': 'Kota Malang, Jawa Timur', 'lat': -7.9666, 'lon': 112.6326, 'adm4': '35.73.01.1001'},
    {'name': 'Denpasar', 'region': 'Kota Denpasar, Bali', 'lat': -8.6705, 'lon': 115.2126, 'adm4': '51.71.03.2004'},
    {'name': 'Medan', 'region': 'Kota Medan, Sumatera Utara', 'lat': 3.5952, 'lon': 98.6722, 'adm4': '12.71.05.1002'},
    {'name': 'Makassar', 'region': 'Kota Makassar, Sulawesi Selatan', 'lat': -5.1477, 'lon': 119.4327, 'adm4': '73.71.13.1001'},
)

_ALIAS_WILAYAH = {
    'yogyakarta': 'daerah istimewa yogyakarta',
    'diy': 'daerah istimewa yogyakarta',
    'jogja': 'daerah istimewa yogyakarta',
    'special region of yogyakarta': 'daerah istimewa yogyakarta',
    'daerah khusus ibukota jakarta': 'dki jakarta',
    'jakarta': 'dki jakarta',
    'special capital region of jakarta': 'dki jakarta',
    'solo': 'kota surakarta',
    'surakarta': 'kota surakarta',
    'jakarta pusat': 'kota jakarta pusat',
    'jakarta selatan': 'kota jakarta selatan',
    'jakarta barat': 'kota jakarta barat',
    'jakarta timur': 'kota jakarta timur',
    'jakarta utara': 'kota jakarta utara',
    'west java': 'jawa barat',
    'central java': 'jawa tengah',
    'east java': 'jawa timur',
}


def _valid_adm4(raw):
    s = str(raw or '').strip()
    return s if _ADM4_RE.match(s) else ''


def _koordinat_indonesia(lat, lon):
    return -11.5 <= float(lat) <= 6.5 and 94.5 <= float(lon) <= 141.5


def _info_wmo(kode):
    if kode is None:
        return ('Cuaca tidak diketahui', '🌡️')
    try:
        return CUACA_WMO.get(int(kode), ('Cuaca tidak diketahui', '🌡️'))
    except (TypeError, ValueError):
        return ('Cuaca tidak diketahui', '🌡️')


def _hujan_wmo(kode):
    try:
        c = int(kode) if kode is not None else -1
    except (TypeError, ValueError):
        return False
    return c in (51, 53, 55, 56, 57, 60, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 97, 99)


def _tingkat_cuaca(kode):
    try:
        c = int(kode) if kode is not None else -1
    except (TypeError, ValueError):
        return 0
    if c in (95, 96, 97, 99):
        return 6
    if c in (65, 82):
        return 5
    if c in (63, 81):
        return 4
    if c in (60, 61, 80, 55):
        return 3
    if c in (51, 53, 56, 57):
        return 2
    if c in (3, 4, 45, 48):
        return 1
    return 0


def _float_aman(val):
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return None if f != f else f
    except (TypeError, ValueError):
        return None


def _int_aman(val):
    f = _float_aman(val)
    return int(round(f)) if f is not None else None


def _http_get_json(url, params=None, timeout=8.0):
    if requests is None:
        raise RuntimeError('Library requests belum terpasang.')
    r = requests.get(
        url,
        params=params or None,
        headers={'User-Agent': USER_AGENT, 'Accept': 'application/json'},
        timeout=timeout,
    )
    r.raise_for_status()
    return r.json()


# ---------------------------------------------------------------------------
# Lokasi default tersimpan di pengaturan.json
# ---------------------------------------------------------------------------

def lokasi_default():
    tersimpan = baca_pengaturan('cuaca_lokasi')
    if isinstance(tersimpan, dict) and tersimpan.get('name') and _float_aman(tersimpan.get('lat')) is not None and _float_aman(tersimpan.get('lon')) is not None:
        return {
            'name': str(tersimpan['name']),
            'region': str(tersimpan.get('region') or ''),
            'lat': float(tersimpan['lat']),
            'lon': float(tersimpan['lon']),
            'adm4': _valid_adm4(tersimpan.get('adm4')),
        }
    return dict(PRESET_KOTA[0])


def simpan_lokasi_default(loc):
    bersih = {
        'name': str(loc.get('name') or 'Yogyakarta'),
        'region': str(loc.get('region') or ''),
        'lat': round(float(loc['lat']), 4),
        'lon': round(float(loc['lon']), 4),
        'adm4': _valid_adm4(loc.get('adm4')),
    }
    tulis_pengaturan('cuaca_lokasi', bersih)
    return bersih


# ---------------------------------------------------------------------------
# Resolusi kode kelurahan BMKG (adm4) via wilayah.id
# ---------------------------------------------------------------------------

def _norm_admin(text, ketat=False):
    s = re.sub(r'[^a-z0-9\s]', ' ', str(text or '').lower())
    s = re.sub(r'\s+', ' ', s).strip()
    if ketat:
        return s
    for awalan in ('provinsi ', 'kabupaten ', 'kota ', 'kecamatan ', 'kelurahan ', 'desa ', 'kab '):
        if s.startswith(awalan):
            s = s[len(awalan):].strip()
    return s


def _cocokkan_wilayah(items, kandidat, prefer_kota=False):
    if not items:
        return None
    ketat_list = []
    longgar_list = []
    for raw in kandidat:
        if not raw:
            continue
        nk = _norm_admin(raw, ketat=True)
        nl = _norm_admin(raw, ketat=False)
        if not nk:
            continue
        alias = _ALIAS_WILAYAH.get(nk) or _ALIAS_WILAYAH.get(nl)
        if alias:
            ketat_list.append(_norm_admin(alias, ketat=True))
            longgar_list.append(_norm_admin(alias, ketat=False))
        ketat_list.append(nk)
        longgar_list.append(nl)
        if prefer_kota and not nk.startswith(('kota ', 'kabupaten ')):
            ketat_list.insert(0, 'kota ' + nk)

    for c in ketat_list:
        for it in items:
            if _norm_admin(it.get('name'), ketat=True) == c:
                return it

    terurut = (
        sorted(items, key=lambda x: 0 if _norm_admin(x.get('name'), ketat=True).startswith('kota ') else 1)
        if prefer_kota else items
    )
    for c in longgar_list:
        for it in terurut:
            if _norm_admin(it.get('name'), ketat=False) == c:
                return it

    for c in longgar_list:
        if len(c) < 3:
            continue
        for it in terurut:
            n = _norm_admin(it.get('name'), ketat=False)
            if n and (c in n or n in c):
                return it
    return None


def _ambil_wilayah(endpoint, timeout=6.0):
    with _WILAYAH_LOCK:
        cached = _WILAYAH_CACHE.get(endpoint)
        if cached is not None:
            return cached
    data = _http_get_json(f'{WILAYAH_API_BASE}/{endpoint}', timeout=timeout)
    raw_items = data.get('data') if isinstance(data, dict) else data
    bersih = [
        {'code': str(it.get('code') or ''), 'name': str(it.get('name') or '')}
        for it in (raw_items or [])
        if isinstance(it, dict) and it.get('code') and it.get('name')
    ]
    with _WILAYAH_LOCK:
        if len(_WILAYAH_CACHE) >= _WILAYAH_CACHE_MAKS:
            _WILAYAH_CACHE.clear()
        _WILAYAH_CACHE[endpoint] = bersih
    return bersih


def cari_adm4_bmkg(lat, lon, *, address_hint=None, display_name='', timeout=6.0):
    """Kembalikan (adm4_code, label_resmi) untuk koordinat Indonesia, atau ('', '')."""
    if not _koordinat_indonesia(lat, lon):
        return ('', '')

    addr = dict(address_hint) if isinstance(address_hint, dict) else {}
    disp = str(display_name or '')
    if not addr:
        try:
            rev = _http_get_json(
                NOMINATIM_REVERSE_URL,
                {
                    'lat': f'{float(lat):.5f}',
                    'lon': f'{float(lon):.5f}',
                    'format': 'jsonv2',
                    'addressdetails': 1,
                    'accept-language': 'id',
                },
                timeout=timeout,
            )
            if isinstance(rev, dict):
                addr = rev.get('address') if isinstance(rev.get('address'), dict) else {}
                if not disp:
                    disp = str(rev.get('display_name') or '')
        except Exception:
            return ('', '')

    cc = str(addr.get('country_code') or '').lower()
    if cc and cc != 'id':
        return ('', '')

    disp_parts = [p.strip() for p in disp.split(',') if p.strip() and not p.strip().isdigit()]
    try:
        provs = _ambil_wilayah('provinces.json', timeout=timeout)
        prov = _cocokkan_wilayah(provs, [addr.get('state'), addr.get('city'), addr.get('region'), *disp_parts[-3:]])
        if not prov:
            return ('', '')

        regs = _ambil_wilayah(f"regencies/{prov['code']}.json", timeout=timeout)
        is_city = bool(addr.get('city')) and not addr.get('county')
        r_cands = [
            addr.get('county'),
            addr.get('city_district') if prov['code'] == '31' else None,
            addr.get('city'),
            addr.get('state_district'),
            *disp_parts,
        ]
        reg = _cocokkan_wilayah(regs, r_cands, prefer_kota=is_city)
        if not reg:
            return ('', '')

        dists = _ambil_wilayah(f"districts/{reg['code']}.json", timeout=timeout)
        d_cands = [
            addr.get('municipality'),
            addr.get('city_district'),
            addr.get('suburb'),
            addr.get('town'),
            *disp_parts,
            addr.get('county'),
        ]
        dist = _cocokkan_wilayah(dists, d_cands) or (dists[0] if dists else None)
        if not dist:
            return ('', '')

        vills = _ambil_wilayah(f"villages/{dist['code']}.json", timeout=timeout)
        v_cands = [
            addr.get('village'),
            addr.get('suburb'),
            addr.get('neighbourhood'),
            addr.get('quarter'),
            addr.get('hamlet'),
            *disp_parts,
        ]
        vill = _cocokkan_wilayah(vills, v_cands) or (vills[0] if vills else None)
        if not vill:
            return ('', '')
        kode = _valid_adm4(vill['code'])
        label = f"{vill['name']}, {dist['name']}, {reg['name']}"
        return (kode, label)
    except Exception:
        return ('', '')


# ---------------------------------------------------------------------------
# Pencarian lokasi (Preset -> Open-Meteo -> Nominatim)
# ---------------------------------------------------------------------------

def _format_region_nominatim(addr, name):
    low = name.lower()
    bagian = []
    for key in ('village', 'suburb', 'municipality', 'city_district', 'county', 'city', 'state', 'country'):
        val = str(addr.get(key) or '').strip()
        if not val or val.lower() == low:
            continue
        if any(val.lower() == p.lower() for p in bagian):
            continue
        bagian.append(val)
    return ', '.join(bagian[:4])


def cari_lokasi_cuaca(query, timeout=8.0):
    """Cari 1 lokasi terbaik dari query nama kota/kelurahan/koordinat, atau None jika tidak ketemu."""
    q = str(query or '').strip()
    if len(q) < 2:
        return None

    # 1. Cek koordinat langsung ("-7.7542, 110.3971")
    cm = _COORDS_RE.match(q)
    if cm:
        lat = _float_aman(cm.group(1))
        lon = _float_aman(cm.group(2))
        if lat is None or lon is None or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            return None
        nama = f'Titik {lat:.3f}, {lon:.3f}'
        region = f'{lat:.4f}, {lon:.4f}'
        adm4 = ''
        try:
            rev = _http_get_json(
                NOMINATIM_REVERSE_URL,
                {
                    'lat': f'{lat:.5f}',
                    'lon': f'{lon:.5f}',
                    'format': 'jsonv2',
                    'addressdetails': 1,
                    'accept-language': 'id',
                },
                timeout=min(timeout, 6.0),
            )
            if isinstance(rev, dict):
                addr = rev.get('address') if isinstance(rev.get('address'), dict) else {}
                nama = (
                    addr.get('village') or addr.get('suburb') or addr.get('municipality')
                    or addr.get('city_district') or addr.get('city') or nama
                )
                region = _format_region_nominatim(addr, str(nama)) or region
                adm4, _ = cari_adm4_bmkg(
                    lat, lon, address_hint=addr,
                    display_name=str(rev.get('display_name') or ''),
                    timeout=min(timeout, 6.0),
                )
        except Exception:
            pass
        return {'name': str(nama), 'region': region, 'lat': round(lat, 4), 'lon': round(lon, 4), 'adm4': adm4}

    # 2. Cek preset kota Indonesia (persis)
    low_q = q.lower()
    if low_q == 'jogja':
        low_q = 'yogyakarta'
    for p in PRESET_KOTA:
        if p['name'].lower() == low_q:
            return dict(p)

    # 3. Query detail/hierarkis (ada koma atau banyak kata): coba Nominatim dulu
    punya_koma = ',' in q or len(q.split()) >= 3
    if punya_koma:
        try:
            nom = _http_get_json(
                NOMINATIM_SEARCH_URL,
                {'q': q, 'format': 'jsonv2', 'addressdetails': 1, 'accept-language': 'id', 'limit': 3},
                timeout=timeout,
            )
            if isinstance(nom, list) and nom:
                r = nom[0]
                lat = _float_aman(r.get('lat'))
                lon = _float_aman(r.get('lon'))
                if lat is not None and lon is not None:
                    addr = r.get('address') if isinstance(r.get('address'), dict) else {}
                    disp = str(r.get('display_name') or '').strip()
                    nama = str(r.get('name') or '').strip() or (disp.split(',')[0].strip() if disp else q)
                    region = _format_region_nominatim(addr, nama)
                    adm4, _ = cari_adm4_bmkg(lat, lon, address_hint=addr, display_name=disp, timeout=min(timeout, 6.0))
                    return {'name': nama, 'region': region, 'lat': round(lat, 4), 'lon': round(lon, 4), 'adm4': adm4}
        except Exception:
            pass

    # 4. Open-Meteo Geocoding
    try:
        geo = _http_get_json(
            OPEN_METEO_GEOCODE_URL,
            {'name': q, 'count': 5, 'language': 'id', 'format': 'json'},
            timeout=timeout,
        )
        results = geo.get('results') if isinstance(geo, dict) else None
        if isinstance(results, list) and results:
            # Prioritaskan Indonesia jika nama sama
            terpilih = next((it for it in results if str(it.get('country_code') or '').upper() == 'ID'), results[0])
            lat = _float_aman(terpilih.get('latitude'))
            lon = _float_aman(terpilih.get('longitude'))
            if lat is not None and lon is not None:
                nama = str(terpilih.get('name') or q)
                parts = [str(terpilih.get(k) or '').strip() for k in ('admin2', 'admin1', 'country') if str(terpilih.get(k) or '').strip()]
                region = ', '.join(parts)
                adm4 = ''
                if _koordinat_indonesia(lat, lon):
                    adm4, _ = cari_adm4_bmkg(lat, lon, timeout=min(timeout, 6.0))
                return {'name': nama, 'region': region, 'lat': round(lat, 4), 'lon': round(lon, 4), 'adm4': adm4}
    except Exception:
        pass

    # 5. Fallback Nominatim untuk query pendek (kelurahan/kecamatan 1-2 kata)
    if not punya_koma:
        try:
            nom = _http_get_json(
                NOMINATIM_SEARCH_URL,
                {'q': q, 'format': 'jsonv2', 'addressdetails': 1, 'accept-language': 'id', 'limit': 3},
                timeout=timeout,
            )
            if isinstance(nom, list) and nom:
                r = nom[0]
                lat = _float_aman(r.get('lat'))
                lon = _float_aman(r.get('lon'))
                if lat is not None and lon is not None:
                    addr = r.get('address') if isinstance(r.get('address'), dict) else {}
                    disp = str(r.get('display_name') or '').strip()
                    nama = str(r.get('name') or '').strip() or (disp.split(',')[0].strip() if disp else q)
                    region = _format_region_nominatim(addr, nama)
                    adm4, _ = cari_adm4_bmkg(lat, lon, address_hint=addr, display_name=disp, timeout=min(timeout, 6.0))
                    return {'name': nama, 'region': region, 'lat': round(lat, 4), 'lon': round(lon, 4), 'adm4': adm4}
        except Exception:
            pass

    return None


# ---------------------------------------------------------------------------
# Fetch & merge Hybrid BMKG + Open-Meteo
# ---------------------------------------------------------------------------

def _label_hari(date_iso, idx):
    if idx == 0:
        return 'Hari ini'
    if idx == 1:
        return 'Besok'
    try:
        d = datetime.strptime(date_iso[:10], '%Y-%m-%d').date()
        return f'{HARI_PENDEK[d.weekday()]} {d.day}/{d.month}'
    except ValueError:
        return date_iso[:10]


def _ambil_open_meteo(loc, timeout=8.0):
    raw = _http_get_json(
        OPEN_METEO_FORECAST_URL,
        {
            'latitude': f"{float(loc['lat']):.4f}",
            'longitude': f"{float(loc['lon']):.4f}",
            'timezone': 'auto',
            'forecast_days': 5,
            'current': 'temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m,cloud_cover,precipitation',
            'hourly': 'temperature_2m,precipitation_probability,precipitation,weather_code',
            'daily': 'weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum',
        },
        timeout=timeout,
    )
    if not isinstance(raw, dict):
        return None
    cur = raw.get('current') or {}
    daily = raw.get('daily') or {}
    hourly = raw.get('hourly') or {}

    cur_code = _int_aman(cur.get('weather_code'))
    cur_desc, cur_icon = _info_wmo(cur_code)

    d_times = daily.get('time') or []
    d_codes = daily.get('weather_code') or []
    d_maxs = daily.get('temperature_2m_max') or []
    d_mins = daily.get('temperature_2m_min') or []
    d_rains = daily.get('precipitation_probability_max') or []
    d_precs = daily.get('precipitation_sum') or []

    daily_list = []
    for i, d_iso in enumerate(d_times[:5]):
        dc = _int_aman(d_codes[i]) if i < len(d_codes) else None
        dd, di = _info_wmo(dc)
        p_sum = _float_aman(d_precs[i]) if i < len(d_precs) else None
        daily_list.append({
            'date_iso': str(d_iso),
            'day_label': _label_hari(str(d_iso), i),
            'temp_min': _int_aman(d_mins[i]) if i < len(d_mins) else None,
            'temp_max': _int_aman(d_maxs[i]) if i < len(d_maxs) else None,
            'rain_prob': _int_aman(d_rains[i]) if i < len(d_rains) else None,
            'code': dc,
            'icon': di,
            'desc': dd,
            'precip_mm': round(p_sum, 1) if p_sum is not None else None,
        })

    h_times = hourly.get('time') or []
    h_temps = hourly.get('temperature_2m') or []
    h_rains = hourly.get('precipitation_probability') or []
    h_codes = hourly.get('weather_code') or []
    cur_prefix = str(cur.get('time') or '')[:13]

    start_idx = 0
    if cur_prefix and h_times:
        for i, ht in enumerate(h_times):
            if str(ht)[:13] >= cur_prefix:
                start_idx = i
                break

    hourly_list = []
    # Ambil slot per 3 jam (4 slot ke depan = 12 jam ke depan) agar ringkas di WA
    for offset in (0, 3, 6, 9):
        idx = start_idx + offset
        if idx >= len(h_times):
            break
        ht = str(h_times[idx])
        hc = _int_aman(h_codes[idx]) if idx < len(h_codes) else None
        hd, hi = _info_wmo(hc)
        hourly_list.append({
            'time': ht[11:16] if len(ht) >= 16 else ht,
            'temp': _int_aman(h_temps[idx]) if idx < len(h_temps) else None,
            'rain_prob': _int_aman(h_rains[idx]) if idx < len(h_rains) else None,
            'icon': hi,
            'desc': hd,
        })

    today = daily_list[0] if daily_list else {}
    cur_prec = _float_aman(cur.get('precipitation'))
    return {
        'name': str(loc.get('name') or 'Lokasi'),
        'region': str(loc.get('region') or ''),
        'source': 'Open-Meteo',
        'bmkg_area': '',
        'current_temp': _int_aman(cur.get('temperature_2m')),
        'feels_like': _int_aman(cur.get('apparent_temperature')),
        'humidity': _int_aman(cur.get('relative_humidity_2m')),
        'wind_kmh': _int_aman(cur.get('wind_speed_10m')),
        'wind_dir': '',
        'cloud_cover': _int_aman(cur.get('cloud_cover')),
        'precip_mm': round(cur_prec, 1) if cur_prec is not None else None,
        'current_code': cur_code,
        'current_icon': cur_icon,
        'current_desc': cur_desc,
        'today_min': today.get('temp_min'),
        'today_max': today.get('temp_max'),
        'today_rain_prob': today.get('rain_prob'),
        'today_code': today.get('code', cur_code),
        'today_icon': today.get('icon', cur_icon),
        'today_desc': today.get('desc', cur_desc),
        'hourly': hourly_list,
        'daily': daily_list,
    }


def _overlay_bmkg(base, loc, adm4, timeout=6.0):
    kode = _valid_adm4(adm4)
    if not kode:
        return base
    try:
        bmkg = _http_get_json(BMKG_FORECAST_URL, {'adm4': kode}, timeout=timeout)
    except Exception:
        return base
    if not isinstance(bmkg, dict) or not isinstance(bmkg.get('data'), list) or not bmkg['data']:
        return base

    entry = bmkg['data'][0]
    if not isinstance(entry, dict):
        return base
    loc_meta = bmkg.get('lokasi') if isinstance(bmkg.get('lokasi'), dict) else entry.get('lokasi') or {}
    bmkg_area = ', '.join(
        str(loc_meta.get(k) or '').strip()
        for k in ('desa', 'kecamatan', 'kotkab')
        if str(loc_meta.get(k) or '').strip()
    )

    days_raw = entry.get('cuaca') if isinstance(entry.get('cuaca'), list) else []
    flat_slots = []
    by_date = {}
    for group in days_raw:
        if not isinstance(group, list):
            continue
        for s in group:
            if not isinstance(s, dict):
                continue
            ldt = str(s.get('local_datetime') or '')
            if len(ldt) < 16:
                continue
            flat_slots.append(s)
            by_date.setdefault(ldt[:10], []).append(s)

    if not flat_slots:
        return base

    now_str = datetime.now(WIB).strftime('%Y-%m-%d %H:%M')
    cur_slot = flat_slots[0]
    for s in flat_slots:
        if str(s.get('local_datetime') or '')[:16] <= now_str:
            cur_slot = s
        else:
            break

    bm_code = _int_aman(cur_slot.get('weather'))
    wmo_desc, bm_icon = _info_wmo(bm_code)
    bm_desc = str(cur_slot.get('weather_desc') or '').strip() or wmo_desc
    bm_temp = _int_aman(cur_slot.get('t'))
    bm_hu = _int_aman(cur_slot.get('hu'))
    bm_ws = _int_aman(cur_slot.get('ws'))
    bm_wd = str(cur_slot.get('wd') or '').strip()
    bm_tcc = _int_aman(cur_slot.get('tcc'))
    bm_tp = _float_aman(cur_slot.get('tp'))

    bm_daily_by_date = {}
    for d_idx, d_iso in enumerate(sorted(by_date.keys())[:3]):
        slots = by_date[d_iso]
        temps = [_int_aman(s.get('t')) for s in slots if _int_aman(s.get('t')) is not None]
        tps = [_float_aman(s.get('tp')) or 0.0 for s in slots]
        best_slot = max(slots, key=lambda s: _tingkat_cuaca(_int_aman(s.get('weather'))))
        dc = _int_aman(best_slot.get('weather'))
        wd_txt, wi = _info_wmo(dc)
        dd = str(best_slot.get('weather_desc') or '').strip() or wd_txt
        bm_daily_by_date[d_iso] = {
            'date_iso': d_iso,
            'day_label': _label_hari(d_iso, d_idx),
            'temp_min': min(temps) if temps else None,
            'temp_max': max(temps) if temps else None,
            'rain_prob': None,
            'code': dc,
            'icon': wi,
            'desc': dd,
            'precip_mm': round(sum(tps), 1) if tps else None,
        }

    if base is None:
        hourly_fallback = []
        for s in flat_slots[:4]:
            ldt = str(s.get('local_datetime') or '')
            sc = _int_aman(s.get('weather'))
            sd_txt, si = _info_wmo(sc)
            sd = str(s.get('weather_desc') or '').strip() or sd_txt
            hourly_fallback.append({
                'time': ldt[11:16],
                'temp': _int_aman(s.get('t')),
                'rain_prob': None,
                'icon': si,
                'desc': sd,
            })
        d_list = list(bm_daily_by_date.values())
        today_d = d_list[0] if d_list else {}
        return {
            'name': str(loc.get('name') or 'Lokasi'),
            'region': str(loc.get('region') or bmkg_area),
            'source': 'BMKG',
            'bmkg_area': bmkg_area,
            'current_temp': bm_temp,
            'feels_like': bm_temp,
            'humidity': bm_hu,
            'wind_kmh': bm_ws,
            'wind_dir': bm_wd,
            'cloud_cover': bm_tcc,
            'precip_mm': round(bm_tp, 1) if bm_tp is not None else None,
            'current_code': bm_code,
            'current_icon': bm_icon,
            'current_desc': bm_desc,
            'today_min': today_d.get('temp_min', bm_temp),
            'today_max': today_d.get('temp_max', bm_temp),
            'today_rain_prob': None,
            'today_code': today_d.get('code', bm_code),
            'today_icon': today_d.get('icon', bm_icon),
            'today_desc': today_d.get('desc', bm_desc),
            'hourly': hourly_fallback,
            'daily': d_list,
        }

    merged_daily = []
    for d in base['daily']:
        bm_d = bm_daily_by_date.get(d['date_iso'][:10])
        if bm_d is not None:
            merged_daily.append({
                'date_iso': d['date_iso'],
                'day_label': d['day_label'],
                'temp_min': bm_d['temp_min'] if bm_d['temp_min'] is not None else d['temp_min'],
                'temp_max': bm_d['temp_max'] if bm_d['temp_max'] is not None else d['temp_max'],
                'rain_prob': d['rain_prob'],
                'code': bm_d['code'] if bm_d['code'] is not None else d['code'],
                'icon': bm_d['icon'] or d['icon'],
                'desc': bm_d['desc'] or d['desc'],
                'precip_mm': bm_d['precip_mm'] if bm_d['precip_mm'] is not None else d['precip_mm'],
            })
        else:
            merged_daily.append(d)

    base['source'] = 'BMKG + Open-Meteo'
    base['bmkg_area'] = bmkg_area
    if bm_temp is not None:
        base['current_temp'] = bm_temp
    if bm_hu is not None:
        base['humidity'] = bm_hu
    if bm_ws is not None:
        base['wind_kmh'] = bm_ws
    if bm_wd:
        base['wind_dir'] = bm_wd
    if bm_tcc is not None:
        base['cloud_cover'] = bm_tcc
    if bm_tp is not None:
        base['precip_mm'] = round(bm_tp, 1)
    if bm_code is not None:
        base['current_code'] = bm_code
        base['current_icon'] = bm_icon
        base['current_desc'] = bm_desc
    if merged_daily:
        today_m = merged_daily[0]
        base['today_min'] = today_m['temp_min']
        base['today_max'] = today_m['temp_max']
        base['today_code'] = today_m['code']
        base['today_icon'] = today_m['icon']
        base['today_desc'] = today_m['desc']
    base['daily'] = merged_daily
    return base


def ambil_data_cuaca(loc, gunakan_cache=True):
    """Ambil dict cuaca hybrid BMKG + Open-Meteo untuk `loc`, atau None jika gagal."""
    if requests is None:
        return None
    cache_key = (round(float(loc['lat']), 3), round(float(loc['lon']), 3), _valid_adm4(loc.get('adm4')))
    kini_mono = time.monotonic()
    if gunakan_cache:
        with _CUACA_CACHE_LOCK:
            entri = _CUACA_CACHE.get(cache_key)
            if entri and (kini_mono - entri[0]) < _CUACA_CACHE_TTL:
                return dict(entri[1])

    base = None
    try:
        base = _ambil_open_meteo(loc, timeout=8.0)
    except Exception:
        base = None

    adm4 = _valid_adm4(loc.get('adm4'))
    if not adm4 and _koordinat_indonesia(loc['lat'], loc['lon']):
        adm4, _ = cari_adm4_bmkg(loc['lat'], loc['lon'], timeout=6.0)
    if adm4:
        base = _overlay_bmkg(base, loc, adm4, timeout=6.0)

    if base is not None:
        with _CUACA_CACHE_LOCK:
            if len(_CUACA_CACHE) >= _CUACA_CACHE_MAKS:
                _CUACA_CACHE.clear()
            _CUACA_CACHE[cache_key] = (kini_mono, dict(base))
    return base


# ---------------------------------------------------------------------------
# Pemformatan teks untuk /pagi dan /cuaca
# ---------------------------------------------------------------------------

def _saran_cuaca(data):
    rain = data.get('today_rain_prob') or 0
    kode = data.get('current_code') if data.get('current_code') is not None else data.get('today_code')
    tmax = data.get('today_max') if data.get('today_max') is not None else data.get('current_temp')
    precip = data.get('precip_mm') or 0.0
    nama = data['name']
    if kode in (95, 96, 97, 99):
        return f'⚡ Waspada badai petir di {nama}! Hindari aktivitas luar ruangan jika tidak mendesak.'
    if rain >= 60 or precip >= 1.5 or _hujan_wmo(kode):
        return f'☂️ Ada potensi hujan di {nama} — jangan lupa bawa payung atau jas hujan!'
    if rain >= 40:
        return f'🌦️ Langit {nama} agak labil ({rain}% hujan). Siapkan payung lipat untuk jaga-jaga.'
    if tmax is not None and tmax >= 34:
        return f'🥵 Cuaca cukup terik di {nama} ({tmax}°C) — perbanyak minum air putih!'
    if tmax is not None and tmax <= 20:
        return f'🧥 Udara di {nama} cukup sejuk ({tmax}°C) — cocok pakai jaket tipis.'
    return f'✨ Cuaca {nama} relatif bersahabat hari ini!'


def ambil_cuaca_singkat():
    """Ringkasan cuaca satu baris untuk pesan /pagi (memakai lokasi default tersimpan)."""
    loc = lokasi_default()
    data = ambil_data_cuaca(loc)
    if not data:
        return None
    ikon = data.get('today_icon') or data.get('current_icon') or '🌡️'
    desc = (data.get('today_desc') or data.get('current_desc') or 'Cuaca tidak diketahui').lower()
    bagian = [f"{ikon} Cuaca {data['name']}: {desc}"]
    tmin, tmax = data.get('today_min'), data.get('today_max')
    cur = data.get('current_temp')
    if tmin is not None and tmax is not None:
        bagian.append(f'{tmin}–{tmax}°C')
    elif cur is not None:
        bagian.append(f'{cur}°C')
    rain = data.get('today_rain_prob')
    precip = data.get('precip_mm')
    if rain is not None:
        ekor = f'peluang hujan {rain}%'
        if rain >= 50:
            ekor += ' (bawa payung)'
        bagian.append(ekor)
    elif precip is not None and precip >= 0.5:
        bagian.append(f'curah {precip:.1f}mm (bawa payung)')
    return ', '.join(bagian)


def format_cuaca_lengkap(data):
    area = data.get('bmkg_area') or data.get('region') or ''
    judul = f"{data['current_icon']} Cuaca {data['name']}"
    if area:
        judul += f'\n📍 {area}'

    suhu_str = f"{data['current_temp']}°C" if data.get('current_temp') is not None else '-°C'
    if data.get('feels_like') is not None and data['feels_like'] != data.get('current_temp'):
        suhu_str += f" (terasa {data['feels_like']}°C)"
    baris = [judul, f"Sekarang: {data['current_desc']}, {suhu_str}"]

    detail = []
    if data.get('humidity') is not None:
        detail.append(f"💧 Kelembapan {data['humidity']}%")
    if data.get('wind_kmh') is not None:
        arah = f" {data['wind_dir']}" if data.get('wind_dir') else ''
        detail.append(f"💨 Angin {data['wind_kmh']} km/j{arah}")
    if data.get('today_rain_prob') is not None:
        detail.append(f"🌧️ Peluang hujan {data['today_rain_prob']}%")
    elif data.get('precip_mm') is not None and data['precip_mm'] > 0:
        detail.append(f"🌧️ Curah {data['precip_mm']:.1f} mm")
    if data.get('cloud_cover') is not None:
        detail.append(f"☁️ Awan {data['cloud_cover']}%")
    if detail:
        baris.append(' · '.join(detail))

    hourly = data.get('hourly') or []
    if hourly:
        slot_teks = []
        for h in hourly:
            t_s = f"{h['temp']}°" if h.get('temp') is not None else '-'
            r_s = f" {h['rain_prob']}%" if h.get('rain_prob') is not None else ''
            slot_teks.append(f"{h['time']} {h['icon']}{t_s}{r_s}")
        baris.append('\n🕒 Per 3 jam:\n' + ' · '.join(slot_teks))

    daily = data.get('daily') or []
    if daily:
        baris.append('\n📅 Prakiraan:')
        for d in daily[:4]:
            r_min = d.get('temp_min')
            r_max = d.get('temp_max')
            suhu_d = f'{r_min}–{r_max}°C' if (r_min is not None and r_max is not None) else ''
            hujan_d = f" · 🌧️{d['rain_prob']}%" if d.get('rain_prob') is not None else ''
            baris.append(f"• {d['day_label']}: {d['icon']} {d['desc']} {suhu_d}{hujan_d}".rstrip())

    baris.append('\n' + _saran_cuaca(data))
    baris.append(f"Sumber: {data.get('source', 'Open-Meteo')}")
    return '\n'.join(baris)


def perintah_cuaca(argumen):
    """/cuaca | /cuaca <kota/kelurahan/koordinat> | /cuaca set <lokasi> | /cuaca lokasi"""
    arg = str(argumen or '').strip()
    if not arg:
        loc = lokasi_default()
        data = ambil_data_cuaca(loc)
        if not data:
            return f"⚠️ Cuaca untuk {loc['name']} sedang tidak bisa diambil. Coba lagi sebentar."
        return format_cuaca_lengkap(data)

    bagian = arg.split(None, 1)
    sub = bagian[0].lower()

    if sub in ('lokasi', 'default'):
        loc = lokasi_default()
        ket = f" ({loc['region']})" if loc.get('region') else ''
        adm = f"\nKode BMKG: {loc['adm4']}" if loc.get('adm4') else ''
        return (f"📍 Lokasi cuaca bawaan: {loc['name']}{ket}{adm}\n"
                "Ubah: /cuaca set <kota atau kelurahan>\n"
                "Contoh: /cuaca set Gejayan, Sleman")

    if sub in ('set', 'atur', 'ubah'):
        query = bagian[1].strip() if len(bagian) > 1 else ''
        if not query:
            return ('Format: /cuaca set <kota/kelurahan/koordinat>\n'
                    'Contoh: /cuaca set Gejayan, Sleman\n'
                    'Atau: /cuaca set Bandung')
        loc = cari_lokasi_cuaca(query)
        if not loc:
            return f'⚠️ Lokasi "{query}" tidak ditemukan. Coba tulis lebih lengkap (mis. "Gejayan, Sleman, DIY").'
        tersimpan = simpan_lokasi_default(loc)
        data = ambil_data_cuaca(tersimpan, gunakan_cache=False)
        header = f"✅ Lokasi cuaca bawaan diubah ke: {tersimpan['name']}"
        if tersimpan.get('region'):
            header += f" ({tersimpan['region']})"
        if not data:
            return header
        return header + '\n\n' + format_cuaca_lengkap(data)

    loc = cari_lokasi_cuaca(arg)
    if not loc:
        return (f'⚠️ Lokasi "{arg}" tidak ditemukan.\n'
                'Coba nama kota/kelurahan (mis. "/cuaca Gejayan, Sleman") atau koordinat ("/cuaca -7.79, 110.37").')
    data = ambil_data_cuaca(loc)
    if not data:
        return f"⚠️ Cuaca untuk {loc['name']} sedang tidak bisa diambil. Coba lagi sebentar."
    return format_cuaca_lengkap(data)
