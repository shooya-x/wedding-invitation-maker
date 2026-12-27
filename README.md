# Pembuat Undangan

Situs statis: form untuk mengisi data calon pengantin, lalu mengunduh undangan jadi **satu file HTML** siap diunggah ke hosting mana pun (atau dikirim langsung ke tamu).

- `/` (index.html) — beranda
- `/buat` (buat.html) — form + pratinjau
- `/demo/` — contoh undangan hasilnya (juga jadi sumber template)
- `/demo2/` — contoh tema kedua (editorial minimal); berdiri sendiri, bukan sumber template

## Pakai

1. Buka `index.html` lalu klik **Buat Undangan** (atau buka `buat.html` langsung).
2. Isi data mempelai, acara, lokasi, rekening.
3. **Buat Undangan** → pilih **Unduh Undangan** (`undangan-{nama}.html`) atau **Aktifkan Link Undangan**. Opsi kedua menerbitkan undangan langsung di `https://gasinvite.web.id/{nama-pasangan}` (mis. `https://gasinvite.web.id/surya-fransiska`); menekannya lagi dari browser yang sama memperbarui undangan di link yang sama. Token pembaruan disimpan di localStorage browser.
4. Atau unggah file hasil unduhan ke hosting apa pun. Semua CSS, JS, motif batik, dan galeri sudah di dalamnya.

Isian tersimpan otomatis sebagai draf di browser yang sama. Musik latar boleh dilepas kalau ingin file kecil (≈75 KB); dengan musik file jadi ≈5,6 MB karena lagu ikut ditanam di dalam file.

Foto pasangan bersifat opsional. Kalau diunggah, foto dikecilkan dulu ke maksimal 1200 px (JPEG) lalu ditanam di dalam HTML; kalau tidak diunggah, undangan memakai bingkai ornamen seperti biasa. Foto tidak ikut tersimpan di draf, jadi perlu dipilih ulang setelah halaman dimuat ulang.

Untuk memberi tamu link, unggah file hasilnya ke folder repo, mis. `undangan/surya-fransiska.html`, lalu bagikan `https://username.github.io/nama-repo/undangan/surya-fransiska.html`.

## RSVP & ucapan (butuh `server.py`)

Form Ucapan & Kehadiran mengirim data ke `POST /api/rsvp` dan daftar ucapan dibaca dari `GET /api/rsvp?undangan={slug}`. Data tersimpan di SQLite `data/rsvp.db` (folder ini tidak disajikan ke publik). Undangan hasil unduhan tetap bisa diunggah ke hosting statis mana pun karena `js/app.js` menanamkan alamat API `https://gasinvite.web.id/api/rsvp` + ID undangan (`data-undangan`) ke dalam file.

Jalankan server di host yang sama dengan sebelumnya, ganti `python -m http.server` menjadi:

```
python server.py        # atau: python server.py 8080 [host] / env PORT, HOST
```

Default bind `127.0.0.1` (cocok di belakang Cloudflare Tunnel). Tanpa `server.py`, situs tetap tampil statis tetapi RSVP hanya tersimpan lokal di browser tamu (tidak terkirim ke mempelai). Uji API: `python tools/test_rsvp.py`. Cadangkan `data/rsvp.db` secara berkala; setelah memperbarui file di belakang Cloudflare, purge cache bila `js/main.js` atau `js/template.js` masih versi lama.

## Ubah desain undangan

Desain tinggal di `demo/index.html` + `demo/style.css` + `js/main.js`. Setelah salah satunya diubah, jalankan:

```
node tools/build-template.mjs
```

Perintah itu memperbarui `js/template.js` (HTML + CSS + JS + motif galeri yang sudah ditanam) dan `js/audio.js` (lagu, dimuat hanya saat dibutuhkan). Tanpa langkah ini, unduhan masih memakai desain lama.

Field yang bisa diisi form terhubung lewat `id` di `demo/index.html` (mis. `#cover-pria`, `#pria-nama`, `#akad-jam`). Menambah field berarti menambah `id` di `demo/index.html`, entri di `FIELD_DEFS` + markup input di `buat.html`, lalu pemetaan di `bangunDokumen()` pada `js/app.js`.

## Isi folder

```
index.html      beranda
buat.html       form + pratinjau (iframe sandbox)
server.py       server statis + API RSVP & terbit undangan (Python stdlib + SQLite, data di data/rsvp.db)
css/home.css    tampilan beranda
css/builder.css tampilan form
js/app.js       validasi, draf, penyusunan dokumen, unduhan, terbit link
js/main.js      skrip undangan (dipakai demo + sumber template)
js/template.js  HASIL GENERATE — jangan diedit manual
js/audio.js     HASIL GENERATE — jangan diedit manual
demo/index.html undangan contoh (sumber template)
demo/style.css  gaya undangan (dipakai demo + sumber template)
demo2/          contoh tema kedua (editorial minimal)
assets/         motif batik, galeri SVG, lagu, ornamen demo2
tools/build-template.mjs  pembuat js/template.js + js/audio.js
tools/test_rsvp.py        uji API RSVP & proteksi file
data/           database RSVP (dibuat otomatis, tidak ikut git)
```

## Terbit link

- `POST /api/undangan` `{html, slug, token?}` → `201/200 {slug, url, token, updated}`. Tanpa token membuat slug baru (bila sudah dipakai jadi `slug-2`, dst.); dengan token memperbarui undangan yang sama.
- `GET /{slug}` menyajikan undangan tersimpan dengan `data-undangan` sudah disamakan ke slug final; RSVP-nya masuk ke `GET/POST /api/rsvp?undangan={slug}`.
- Batas: HTML ≤ 8 MB, 10 penerbitan baru per IP per jam (pembaruan dengan token tidak dihitung).
- Halaman terbit berbagi origin dengan builder; jangan buka link terbit dari sumber yang tidak dipercaya di browser yang menyimpan draf/token penting.
