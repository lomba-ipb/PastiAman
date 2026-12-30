# PastiAman

Projek ini dibuat untuk lomba *Software Development* **IPB Tech League 2026**.

## Prasyarat

- Python 3.12+

## Cara Menjalankan

1. Buat *virtual environment*:

   ```bash
   python -m venv env
   ```

2. Aktifkan *virtual environment*:

   - **Windows**
     ```bash
     env\Scripts\activate
     ```
   - **macOS / Linux**
     ```bash
     source env/bin/activate
     ```

3. Pasang dependensi:

   ```bash
   pip install -r requirements.txt
   ```

   Salin `.env.example` ke `.env` di samping `manage.py`. Buat kunci unik
   dengan perintah berikut dan isi `SECRET_KEY` di dalam tanda petik tunggal.

   ```bash
   python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
   ```

   Kosongkan `SUPABASE_URL` untuk memakai gambar lokal. Untuk Supabase,
   unggah semua WebP dari `static/images/landing/` ke folder `landing/` di bucket
   publik `assets`, lalu isi `SUPABASE_URL` dengan URL proyek tanpa garis
   miring di akhir. Gambar publik dapat dimuat tanpa `SUPABASE_SECRET_KEY`.
   Simpan foto transaksi di bucket privat `evidence`.

   Variabel lingkungan server diprioritaskan atas `.env`. Gunakan proyek
   pengembangan untuk lokal dan Preview, serta proyek produksi untuk
   Production. Di produksi, atur `DEBUG=False`, `SECRET_KEY` khusus produksi,
   dan `ALLOWED_HOSTS` berisi nama host yang dipisahkan koma.

4. Unduh [Tailwind CSS CLI v4.3.5](https://github.com/tailwindlabs/tailwindcss/releases/tag/v4.3.5)
   untuk sistem operasi dan arsitektur kamu. Simpan di direktori proyek dengan
   nama `tailwindcss.exe` di Windows atau `tailwindcss` di macOS/Linux. Di
   macOS/Linux, jalankan `chmod +x ./tailwindcss` setelah mengunduhnya.
   Buat stylesheet landing page dan beranda dengan perintah berikut:

   ```bash
   ./tailwindcss --input styles/landing.css --output static/css/landing-tailwind.css --minify
   ./tailwindcss --input styles/homepage.css --output static/css/homepage-tailwind.css --minify
   ```

   Tambahkan `--watch` untuk membangun ulang stylesheet saat template atau CSS berubah.

5. Jalankan migrasi basis data:

   ```bash
   python manage.py migrate
   ```

6. Jalankan server pengembangan:

   ```bash
   python manage.py runserver
   ```

7. Buka <http://127.0.0.1:8000> di browser.
   Dengan `DEBUG=True` di komputer yang menjalankan server, klik **Masuk** untuk
   melihat data contoh di `/beranda/` tanpa membuat sesi login. Di luar pratinjau
   lokal ini, pengunjung tanpa sesi akan kembali ke landing page.

## Photo quality checks

Install the pinned requirements above to include Pillow. Run
`python manage.py test apps.inspections.test_quality` to test with synthetic
patterns and the intact and damaged AI-generated shoes in `apps/inspections/testdata/`. The blur
test applies a Gaussian blur in memory. No credentials are required.

`check_image_quality(image_bytes)` accepts still JPEG and PNG files up to 10 MiB
and 20 megapixels. Unreadable, unsupported or oversized images and photos with a
short side below 480 px require replacement. Exposure and low edge detail only
flag otherwise usable photos for review. These thresholds are provisional until
tested on real shoe photos.

## Gemini shoe view and defect checks

Run `python manage.py test apps.inspections.test_gemini apps.inspections.test_defects`
after installing the requirements. Tests use generated photos and a mock HTTP
transport, with no API key. The tests crop the intact shoe in memory to compare
an off-center but complete view with a view missing the toe. Pillow measures
image quality. The framing decisions, canvas tear and toe scuff are hand-written
mock observations. These tests do not measure model accuracy.

The internal `inspect_photo_view` function sends one authorized JPEG or PNG to
Gemini per attempt. Set `GEMINI_API_KEY` on the server for live use. The default
`GEMINI_MODEL` is `gemini-3.5-flash-lite` and `GEMINI_TIMEOUT_SECONDS` defaults to
20 (allowed range 1–30). Provider errors are separate from retake recommendations.

Each presell response includes up to five visible defect observations for human
review. Check `evidence_sufficient` first. An insufficient view requires a retake
and must have an empty `defects` list. On a sufficient view, an empty list means
no defect was reported in that photo. It says nothing about unseen areas.

## Deployment

The Vercel build command in `vercel.json` runs `scripts/build-vercel.sh`
to generate both stylesheets before Vercel runs Django's `collectstatic`.
For other hosts, run both Tailwind commands in step 4 before `collectstatic`.
