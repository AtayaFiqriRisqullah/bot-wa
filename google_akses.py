import json
import os


def muat_kunci():
    if os.environ.get('GOOGLE_KEY_JSON'):
        return json.loads(os.environ['GOOGLE_KEY_JSON'])
    with open('kunci-google.json', encoding='utf-8') as f:
        return json.load(f)


def _resolusi_path_lokal(nama_file):
    if os.path.isabs(nama_file):
        return nama_file
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), nama_file)


def muat_credentials_gmail(path_file=None):
    """Muat file OAuth 2.0 client (gmail_credentials.json) atau dict dari GMAIL_CREDENTIALS_JSON."""
    if os.environ.get('GMAIL_CREDENTIALS_JSON'):
        return json.loads(os.environ['GMAIL_CREDENTIALS_JSON'])
    target = path_file or os.environ.get('GMAIL_CREDENTIALS_FILE', 'gmail_credentials.json')
    p = _resolusi_path_lokal(target)
    if not os.path.isfile(p):
        p = target
    with open(p, encoding='utf-8') as f:
        return json.load(f)


def muat_token_gmail(path_file=None):
    """Muat token OAuth 2.0 Gmail jika tersedia, atau None jika belum dibuat."""
    if os.environ.get('GMAIL_TOKEN_JSON'):
        return json.loads(os.environ['GMAIL_TOKEN_JSON'])
    target = path_file or os.environ.get('GMAIL_TOKEN_FILE', 'gmail_token.json')
    for kandidat in (_resolusi_path_lokal(target), target):
        if os.path.isfile(kandidat):
            with open(kandidat, encoding='utf-8') as f:
                return json.load(f)
    return None


def simpan_token_gmail(data, path_file=None):
    """Simpan token OAuth Gmail secara atomik dengan permission ketat (0600 di POSIX)."""
    target = path_file or os.environ.get('GMAIL_TOKEN_FILE', 'gmail_token.json')
    p = _resolusi_path_lokal(target)
    parent = os.path.dirname(os.path.abspath(p))
    if parent:
        os.makedirs(parent, exist_ok=True)
    sementara = p + '.tmp'
    with open(sementara, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(sementara, 0o600)
    except OSError:
        pass
    os.replace(sementara, p)
    return p