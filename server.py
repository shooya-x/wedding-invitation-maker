#!/usr/bin/env python3
"""Server statis + API RSVP & terbit undangan (hanya stdlib Python).

Jalankan: python server.py [port] [host]
(default port 8000 / env PORT, host 127.0.0.1 / env HOST)
Data disimpan di SQLite: data/rsvp.db (bisa diganti lewat env RSVP_DB).
"""
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get('RSVP_DB') or os.path.join(ROOT, 'data', 'rsvp.db')
UNDANGAN_RE = re.compile(r'^[a-z0-9-]{1,64}$')
SLUG_PATH_RE = re.compile(r'^/([a-z0-9][a-z0-9-]{0,63})/?$')
UNDANGAN_ATTR_RE = re.compile(r'(<body\b[^>]*\bdata-undangan=")[^"]*(")')
KEHADIRAN = ('Hadir', 'Tidak Hadir', 'Masih Ragu')
MAX_BODY = 16 * 1024
MAX_NAMA = 80
MAX_PESAN = 1000
MAX_UNDANGAN_HTML = 8 * 1024 * 1024
MAX_UNDANGAN_BODY = MAX_UNDANGAN_HTML + 64 * 1024
RATE_LIMIT = 10          # maksimal kiriman RSVP per IP ...
RATE_WINDOW = 60         # ... per detik
PUBLISH_LIMIT = 10       # maksimal terbit undangan baru per IP ...
PUBLISH_WINDOW = 3600    # ... per jam
RESERVED_SLUGS = ('api', 'u', 'buat', 'demo', 'demo2')
CLEAN_PATHS = {
    '/buat': '/buat.html',
    '/demo': '/demo/index.html', '/demo/': '/demo/index.html',
    '/demo2': '/demo2/index.html', '/demo2/': '/demo2/index.html',
}
CLEAN_REDIRECTS = {
    '/index.html': '/',
    '/buat.html': '/buat',
    '/buat/': '/buat',
    '/demo/index.html': '/demo',
    '/demo2/index.html': '/demo2',
}

_db = None
_db_lock = threading.Lock()
_rate_hits = {}
_publish_hits = {}
_rate_lock = threading.Lock()


def now_iso():
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec='milliseconds')
        .replace('+00:00', 'Z')
    )


def init_db():
    global _db
    folder = os.path.dirname(DB_PATH)
    if folder:
        os.makedirs(folder, exist_ok=True)
    _db = sqlite3.connect(DB_PATH, check_same_thread=False)
    _db.row_factory = sqlite3.Row
    with _db_lock:
        _db.execute('PRAGMA journal_mode=WAL')
        _db.execute(
            'CREATE TABLE IF NOT EXISTS rsvp ('
            ' id INTEGER PRIMARY KEY AUTOINCREMENT,'
            ' undangan TEXT NOT NULL,'
            ' nama TEXT NOT NULL,'
            ' kehadiran TEXT NOT NULL,'
            " pesan TEXT NOT NULL DEFAULT '',"
            ' waktu_iso TEXT NOT NULL)'
        )
        _db.execute(
            'CREATE INDEX IF NOT EXISTS idx_rsvp_undangan ON rsvp (undangan, id DESC)'
        )
        _db.execute(
            'CREATE TABLE IF NOT EXISTS undangan ('
            ' slug TEXT PRIMARY KEY,'
            ' html TEXT NOT NULL,'
            ' edit_token TEXT NOT NULL UNIQUE,'
            ' created_at TEXT NOT NULL,'
            ' updated_at TEXT NOT NULL)'
        )
        _db.commit()


def clean_text(value, multiline=False):
    if not isinstance(value, str):
        return ''
    keep = '\n\t' if multiline else ''
    return ''.join(ch for ch in value if ch >= ' ' or ch in keep).strip()


def list_entries(undangan):
    with _db_lock:
        rows = _db.execute(
            'SELECT nama, kehadiran, pesan, waktu_iso FROM rsvp'
            ' WHERE undangan = ? ORDER BY id DESC LIMIT 500',
            (undangan,),
        ).fetchall()
    return [
        {
            'nama': r['nama'],
            'kehadiran': r['kehadiran'],
            'pesan': r['pesan'],
            'waktuIso': r['waktu_iso'],
        }
        for r in rows
    ]


def add_entry(undangan, nama, kehadiran, pesan):
    now = now_iso()
    with _db_lock:
        _db.execute(
            'INSERT INTO rsvp (undangan, nama, kehadiran, pesan, waktu_iso)'
            ' VALUES (?, ?, ?, ?, ?)',
            (undangan, nama, kehadiran, pesan, now),
        )
        _db.commit()
    return {'nama': nama, 'kehadiran': kehadiran, 'pesan': pesan, 'waktuIso': now}


def rate_limited(ip, now, hits_map=None, limit=None, window=None):
    hits_map = _rate_hits if hits_map is None else hits_map
    limit = RATE_LIMIT if limit is None else limit
    window = RATE_WINDOW if window is None else window
    with _rate_lock:
        hits = [t for t in hits_map.get(ip, []) if now - t < window]
        if len(hits) >= limit:
            hits_map[ip] = hits
            return True
        hits.append(now)
        hits_map[ip] = hits
        if len(hits_map) > 1000:
            for key in [k for k, v in hits_map.items() if not v or now - v[-1] >= window]:
                del hits_map[key]
        return False


# ---------- Undangan terbit ----------

def patch_undangan(html, slug):
    return UNDANGAN_ATTR_RE.sub(
        lambda m: m.group(1) + slug + m.group(2), html, count=1
    )


def valid_invitation_html(html):
    if not isinstance(html, str) or len(html.encode('utf-8')) > MAX_UNDANGAN_HTML:
        return False
    return (
        'id="rsvp-form"' in html
        and 'id="cover"' in html
        and UNDANGAN_ATTR_RE.search(html) is not None
    )


def slug_exists(slug):
    with _db_lock:
        return _db.execute(
            'SELECT 1 FROM undangan WHERE slug = ?', (slug,)
        ).fetchone() is not None


def find_undangan(slug):
    with _db_lock:
        row = _db.execute(
            'SELECT slug, html FROM undangan WHERE slug = ?', (slug,)
        ).fetchone()
    return dict(row) if row else None


def find_slug_by_token(token):
    with _db_lock:
        row = _db.execute(
            'SELECT slug FROM undangan WHERE edit_token = ?', (token,)
        ).fetchone()
    return row['slug'] if row else None


def pilih_slug(base):
    base = re.sub(r'[^a-z0-9]+', '-', (base or '').lower()).strip('-')[:48] or 'undangan'
    candidates = [base] + ['%s-%d' % (base, n) for n in range(2, 100)]
    for candidate in candidates:
        if candidate in RESERVED_SLUGS or os.path.exists(os.path.join(ROOT, candidate)):
            continue
        if not slug_exists(candidate):
            return candidate
    return base + '-' + secrets.token_hex(3)


def create_undangan(base, html):
    for _ in range(5):
        slug = pilih_slug(base)
        token = secrets.token_urlsafe(24)
        ts = now_iso()
        try:
            with _db_lock:
                _db.execute(
                    'INSERT INTO undangan (slug, html, edit_token, created_at, updated_at)'
                    ' VALUES (?, ?, ?, ?, ?)',
                    (slug, patch_undangan(html, slug), token, ts, ts),
                )
                _db.commit()
            return {'slug': slug, 'url': '/' + slug, 'token': token, 'updated': False}
        except sqlite3.IntegrityError:
            continue
    raise RuntimeError('slug tidak tersedia')


def update_undangan(slug, html):
    with _db_lock:
        _db.execute(
            'UPDATE undangan SET html = ?, updated_at = ? WHERE slug = ?',
            (patch_undangan(html, slug), now_iso(), slug),
        )
        _db.commit()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    # ---------- util ----------

    def _cors_headers(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self._cors_headers()
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _send_html(self, status, html):
        body = html.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _static_allowed(self):
        path = unquote(urlsplit(self.path).path).replace('\\', '/')
        parts = [p for p in path.split('/') if p]
        blocked = any(
            p.startswith('.')
            or p in ('data', 'tools')
            or p.lower().endswith('.py')
            for p in parts
        )
        if blocked:
            self.send_error(404)
            return False
        return True

    def _parse_undangan(self, raw):
        if not isinstance(raw, str):
            raw = ''
        value = raw.strip().lower() or 'umum'
        return value if UNDANGAN_RE.match(value) else None

    def _read_json(self, max_bytes):
        try:
            length = int(self.headers.get('Content-Length') or '0')
        except ValueError:
            length = 0
        if length <= 0:
            self._send_json(400, {'error': 'Data kiriman kosong.'})
            return None
        if length > max_bytes:
            self.close_connection = True
            self._send_json(413, {'error': 'Data kiriman terlalu besar.'})
            return None
        try:
            data = json.loads(self.rfile.read(length).decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            self._send_json(400, {'error': 'Format data tidak valid.'})
            return None
        if not isinstance(data, dict):
            self._send_json(400, {'error': 'Format data tidak valid.'})
            return None
        return data

    def _client_ip(self):
        return (self.headers.get('CF-Connecting-IP') or self.client_address[0] or '').strip()

    # ---------- HTTP ----------

    def do_OPTIONS(self):
        if urlsplit(self.path).path in ('/api/rsvp', '/api/undangan'):
            self.send_response(204)
            self._cors_headers()
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        self.send_error(404)

    def _redirect_clean(self):
        parts = urlsplit(self.path)
        target = CLEAN_REDIRECTS.get(parts.path)
        if not target:
            return False
        if parts.query:
            target += '?' + parts.query
        self.send_response(302)
        self.send_header('Location', target)
        self.send_header('Content-Length', '0')
        self.end_headers()
        return True

    def do_HEAD(self):
        path = urlsplit(self.path).path
        if path.startswith('/api/'):
            self.send_error(405)
            return
        if self._redirect_clean():
            return
        if path in CLEAN_PATHS:
            self.path = CLEAN_PATHS[path]
            if self._static_allowed():
                super().do_HEAD()
            return
        m = SLUG_PATH_RE.match(path)
        if m:
            row = find_undangan(m.group(1))
            if row:
                self._send_html(200, row['html'])
                return
        if not self._static_allowed():
            return
        super().do_HEAD()

    def do_GET(self):
        parts = urlsplit(self.path)
        if parts.path == '/api/rsvp':
            qs = parse_qs(parts.query)
            undangan = self._parse_undangan((qs.get('undangan') or [''])[0])
            if not undangan:
                self._send_json(400, {'error': 'ID undangan tidak valid.'})
                return
            items = list_entries(undangan)
            hadir = sum(1 for i in items if i['kehadiran'] == 'Hadir')
            self._send_json(200, {'items': items, 'total': len(items), 'hadir': hadir})
            return
        if parts.path.startswith('/api/'):
            self._send_json(404, {'error': 'Endpoint tidak ditemukan.'})
            return
        if self._redirect_clean():
            return
        if parts.path in CLEAN_PATHS:
            self.path = CLEAN_PATHS[parts.path]
            if self._static_allowed():
                super().do_GET()
            return
        # Undangan terbit: https://gasinvite.web.id/{nama-pasangan}
        m = SLUG_PATH_RE.match(parts.path)
        if m:
            row = find_undangan(m.group(1))
            if row:
                self._send_html(200, row['html'])
                return
        if not self._static_allowed():
            return
        super().do_GET()

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == '/api/rsvp':
            self._post_rsvp()
        elif path == '/api/undangan':
            self._post_undangan()
        else:
            self._send_json(404, {'error': 'Endpoint tidak ditemukan.'})

    def _post_rsvp(self):
        if rate_limited(self._client_ip(), time.monotonic()):
            self._send_json(429, {'error': 'Terlalu banyak kiriman. Coba lagi sebentar.'})
            return

        data = self._read_json(MAX_BODY)
        if data is None:
            return

        undangan = self._parse_undangan(data.get('undangan'))
        if not undangan:
            self._send_json(400, {'error': 'ID undangan tidak valid.'})
            return

        nama = clean_text(data.get('nama'))
        pesan = clean_text(data.get('pesan'), multiline=True)
        kehadiran = data.get('kehadiran') if isinstance(data.get('kehadiran'), str) else ''

        if not nama:
            self._send_json(400, {'error': 'Mohon isi nama Anda.'})
            return
        if len(nama) > MAX_NAMA:
            self._send_json(400, {'error': 'Nama terlalu panjang (maks. 80 karakter).'})
            return
        if kehadiran not in KEHADIRAN:
            self._send_json(400, {'error': 'Status kehadiran tidak valid.'})
            return
        if len(pesan) > MAX_PESAN:
            self._send_json(400, {'error': 'Ucapan terlalu panjang (maks. 1000 karakter).'})
            return

        item = add_entry(undangan, nama, kehadiran, pesan)
        self._send_json(201, {'item': item})

    def _post_undangan(self):
        data = self._read_json(MAX_UNDANGAN_BODY)
        if data is None:
            return

        html = data.get('html')
        if not valid_invitation_html(html):
            self._send_json(400, {'error': 'Dokumen undangan tidak valid atau terlalu besar.'})
            return

        token = data.get('token') if isinstance(data.get('token'), str) else ''
        if token:
            slug = find_slug_by_token(token)
            if slug:
                update_undangan(slug, html)
                self._send_json(200, {
                    'slug': slug, 'url': '/' + slug, 'token': token, 'updated': True,
                })
                return

        if rate_limited(
            self._client_ip(), time.monotonic(),
            _publish_hits, PUBLISH_LIMIT, PUBLISH_WINDOW,
        ):
            self._send_json(429, {'error': 'Terlalu banyak penerbitan. Coba lagi nanti.'})
            return

        try:
            result = create_undangan(data.get('slug'), html)
        except RuntimeError:
            self._send_json(500, {'error': 'Gagal menyimpan undangan. Coba lagi.'})
            return
        self._send_json(201, result)


def main():
    init_db()
    port = int(sys.argv[1] if len(sys.argv) > 1 else os.environ.get('PORT', '8000'))
    host = sys.argv[2] if len(sys.argv) > 2 else os.environ.get('HOST', '127.0.0.1')
    server = ThreadingHTTPServer((host, port), Handler)
    print('Menyajikan undangan di http://%s:%d (API RSVP + terbit undangan aktif)' % (host, port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
