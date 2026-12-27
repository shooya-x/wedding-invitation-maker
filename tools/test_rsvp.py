"""Uji API RSVP + proteksi file statis. Jalankan: python tools/test_rsvp.py"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix='rsvp-test-')
os.environ['RSVP_DB'] = os.path.join(TMP, 'rsvp.db')
sys.path.insert(0, ROOT)
import server  # noqa: E402


class RsvpApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server.init_db()
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        cls.base = 'http://127.0.0.1:%d' % cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server._db.close()

    def request(self, method, path, payload=None, ip='10.0.0.1', raw=None, headers=None):
        data = raw
        hdrs = {'CF-Connecting-IP': ip}
        if payload is not None:
            data = json.dumps(payload).encode('utf-8')
            hdrs['Content-Type'] = 'application/json'
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(self.base + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, dict(res.headers), res.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def json_of(self, body):
        return json.loads(body.decode('utf-8'))

    def test_post_and_list_per_undangan(self):
        payload = {
            'undangan': 'surya-fransiska',
            'nama': '  Budi  ',
            'kehadiran': 'Hadir',
            'pesan': 'Selamat menempuh hidup baru!\nSemoga sakinah.',
        }
        status, headers, body = self.request('POST', '/api/rsvp', payload, ip='10.0.0.2')
        self.assertEqual(status, 201)
        self.assertEqual(headers.get('Access-Control-Allow-Origin'), '*')
        item = self.json_of(body)['item']
        self.assertEqual(item['nama'], 'Budi')
        self.assertEqual(item['kehadiran'], 'Hadir')
        self.assertTrue(item['waktuIso'].endswith('Z'))

        status, _, body = self.request('GET', '/api/rsvp?undangan=surya-fransiska', ip='10.0.0.2')
        self.assertEqual(status, 200)
        data = self.json_of(body)
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['hadir'], 1)
        self.assertEqual(data['items'][0]['nama'], 'Budi')

        status, _, body = self.request('GET', '/api/rsvp?undangan=orang-lain', ip='10.0.0.2')
        self.assertEqual(status, 200)
        self.assertEqual(self.json_of(body)['items'], [])

    def test_validation_errors(self):
        bad_cases = [
            {'undangan': 'surya-fransiska', 'nama': '   ', 'kehadiran': 'Hadir'},
            {'undangan': 'surya-fransiska', 'nama': 'Ani', 'kehadiran': 'Mungkin'},
            {'undangan': '../evil', 'nama': 'Ani', 'kehadiran': 'Hadir'},
            {'undangan': 'surya-fransiska', 'nama': 'A' * 81, 'kehadiran': 'Hadir'},
            {'undangan': 'surya-fransiska', 'nama': 'Ani', 'kehadiran': 'Hadir', 'pesan': 'x' * 1001},
        ]
        for i, payload in enumerate(bad_cases):
            status, _, body = self.request('POST', '/api/rsvp', payload, ip='10.0.0.%d' % (10 + i))
            self.assertEqual(status, 400, payload)
            self.assertIn('error', self.json_of(body))

        status, _, _ = self.request('POST', '/api/rsvp', raw=b'{bukan json', ip='10.0.0.30',
                                    headers={'Content-Type': 'application/json'})
        self.assertEqual(status, 400)

    def test_options_cors(self):
        status, headers, _ = self.request('OPTIONS', '/api/rsvp')
        self.assertEqual(status, 204)
        self.assertEqual(headers.get('Access-Control-Allow-Origin'), '*')
        self.assertIn('POST', headers.get('Access-Control-Allow-Methods', ''))

    def test_static_files_and_private_paths(self):
        status, _, body = self.request('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn(b'Pembuat Undangan', body)
        for link in (b'href="buat.html"', b'href="demo/index.html"', b'href="demo2/index.html"'):
            self.assertIn(link, body)

        for path in ('/buat', '/buat/', '/demo', '/demo/', '/demo2', '/demo2/'):
            status, _, body = self.request('GET', path)
            self.assertEqual(status, 200, path)
            self.assertIn(b'<!DOCTYPE html>', body, path)

        for path in ('/data/rsvp.db', '/server.py', '/.git/config', '/.gitignore', '/tools/test_rsvp.py',
                     '/%2egit/config', '/data%2frsvp.db'):
            status, _, _ = self.request('GET', path)
            self.assertEqual(status, 404, path)

    def test_publish_invitation_and_update(self):
        sample = (
            '<!DOCTYPE html><html lang="id"><head><title>Uji</title></head>'
            '<body data-undangan="draft">'
            '<div class="cover" id="cover"></div>'
            '<form id="rsvp-form"></form></body></html>'
        )
        status, _, body = self.request(
            'POST', '/api/undangan',
            {'html': sample, 'slug': 'surya-fransiska'}, ip='10.2.0.1')
        self.assertEqual(status, 201, body)
        data = self.json_of(body)
        self.assertEqual(data['slug'], 'surya-fransiska')
        self.assertEqual(data['url'], '/surya-fransiska')
        self.assertEqual(data['updated'], False)
        token = data['token']
        self.assertTrue(len(token) > 10)

        status, headers, body = self.request('GET', '/surya-fransiska', ip='10.2.0.1')
        self.assertEqual(status, 200)
        self.assertIn('text/html', headers.get('Content-Type', ''))
        text = body.decode('utf-8')
        self.assertIn('data-undangan="surya-fransiska"', text)
        self.assertNotIn('data-undangan="draft"', text)

        status, _, _ = self.request('GET', '/surya-fransiska/', ip='10.2.0.1')
        self.assertEqual(status, 200)

        # slug sama tanpa token -> dapat slug unik berikutnya
        status, _, body = self.request(
            'POST', '/api/undangan',
            {'html': sample, 'slug': 'surya-fransiska'}, ip='10.2.0.1')
        self.assertEqual(status, 201)
        self.assertEqual(self.json_of(body)['slug'], 'surya-fransiska-2')

        # dengan token -> memperbarui yang lama, URL tetap
        updated = sample.replace('id="rsvp-form"', 'id="rsvp-form" data-v="2"')
        status, _, body = self.request(
            'POST', '/api/undangan',
            {'html': updated, 'slug': 'nama-baru', 'token': token}, ip='10.2.0.1')
        self.assertEqual(status, 200, body)
        data = self.json_of(body)
        self.assertEqual(data['slug'], 'surya-fransiska')
        self.assertEqual(data['updated'], True)
        status, _, body = self.request('GET', '/surya-fransiska', ip='10.2.0.1')
        self.assertIn('data-v="2"', body.decode('utf-8'))
        self.assertIn('data-undangan="surya-fransiska"', body.decode('utf-8'))

        # slug yang bentrok dengan path statis tidak dipakai
        status, _, body = self.request(
            'POST', '/api/undangan',
            {'html': sample, 'slug': 'demo'}, ip='10.2.0.1')
        self.assertEqual(status, 201)
        self.assertNotEqual(self.json_of(body)['slug'], 'demo')

        # dokumen tidak valid ditolak
        for bad in ('', '<html>bukan undangan</html>', 123, None):
            status, _, _ = self.request(
                'POST', '/api/undangan',
                {'html': bad, 'slug': 'surya-fransiska'}, ip='10.2.0.2')
            self.assertEqual(status, 400, repr(bad))

    def test_publish_rate_limit(self):
        sample = (
            '<!DOCTYPE html><html><body data-undangan="x">'
            '<div id="cover"></div><form id="rsvp-form"></form></body></html>'
        )
        statuses = []
        for i in range(server.PUBLISH_LIMIT + 1):
            status, _, _ = self.request(
                'POST', '/api/undangan',
                {'html': sample, 'slug': 'uji-terbit'}, ip='10.3.0.1')
            statuses.append(status)
        self.assertEqual(statuses[:server.PUBLISH_LIMIT], [201] * server.PUBLISH_LIMIT)
        self.assertEqual(statuses[-1], 429)

    def test_rate_limit(self):
        payload = {'undangan': 'uji-limit', 'nama': 'Tamu', 'kehadiran': 'Masih Ragu', 'pesan': ''}
        statuses = []
        for _ in range(server.RATE_LIMIT + 1):
            status, _, _ = self.request('POST', '/api/rsvp', payload, ip='10.9.9.9')
            statuses.append(status)
        self.assertEqual(statuses[:server.RATE_LIMIT], [201] * server.RATE_LIMIT)
        self.assertEqual(statuses[-1], 429)


if __name__ == '__main__':
    unittest.main(verbosity=2)
