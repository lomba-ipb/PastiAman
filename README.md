# PastiAman

Projek ini dibuat untuk lomba *Software Development* **IPB Tech League 2026**.

## Prasyarat

- Python 3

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
   Simpan foto transaksi di bucket privat `evidence`. Foto profil memakai
   filesystem lokal jika kredensial S3 kosong. Untuk Supabase, buat bucket
   privat `profile-photos`, aktifkan S3 di pengaturan Storage, lalu isi
   `SUPABASE_S3_ENDPOINT_URL`, `SUPABASE_S3_REGION`, `SUPABASE_S3_ACCESS_KEY_ID`,
   dan `SUPABASE_S3_SECRET_ACCESS_KEY` dari konfigurasi S3 proyek. Simpan
   kredensial tersebut hanya di environment server atau `.env` lokal; jangan
   masukkan nilainya ke Git. URL foto dari bucket privat berlaku 5 menit.

   Variabel lingkungan server diprioritaskan atas `.env`. Gunakan proyek
   pengembangan untuk lokal dan Preview, serta proyek produksi untuk
   Production. Di produksi, atur `DEBUG=False`, `SECRET_KEY` khusus produksi,
   dan `ALLOWED_HOSTS` berisi nama host yang dipisahkan koma. Pemberitahuan
   login memakai email Django; pengembangan mencetak email ke terminal. Isi
   variabel `EMAIL_BACKEND`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`,
   `EMAIL_HOST_PASSWORD`, `EMAIL_TIMEOUT`, `EMAIL_USE_TLS`, dan
   `DEFAULT_FROM_EMAIL` di server untuk mengaktifkan pengiriman SMTP.

4. Unduh [Tailwind CSS CLI v4.3.5](https://github.com/tailwindlabs/tailwindcss/releases/tag/v4.3.5)
   untuk sistem operasi dan arsitektur kamu. Simpan di direktori proyek dengan
   nama `tailwindcss.exe` di Windows atau `tailwindcss` di macOS/Linux. Di
   macOS/Linux, jalankan `chmod +x ./tailwindcss` setelah mengunduhnya.
   Buat stylesheet landing page, beranda, halaman akun, transaksi, dan profil dengan perintah berikut:

   ```bash
   ./tailwindcss --input styles/landing.css --output static/css/landing-tailwind.css --minify
   ./tailwindcss --input styles/homepage.css --output static/css/homepage-tailwind.css --minify
   ./tailwindcss --input styles/auth.css --output static/css/auth-tailwind.css --minify
   ./tailwindcss --input styles/deals.css --output static/css/deals-tailwind.css --minify
   ./tailwindcss --input styles/profile.css --output static/css/profile-tailwind.css --minify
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
   Klik **Masuk** untuk membuka `/akun/masuk/`. Jika belum punya akun,
   daftar di `/akun/daftar/`. Setelah masuk atau mendaftar, kamu akan
   diarahkan ke `/beranda/`.

## Deployment

The Vercel build command in `vercel.json` runs `scripts/build-vercel.sh`
to generate all five stylesheets before Vercel runs Django's `collectstatic`.
For other hosts, run all five Tailwind commands in step 4 before `collectstatic`,
including the login/registration, deal room, and profile stylesheets:

```bash
./tailwindcss --input styles/auth.css --output static/css/auth-tailwind.css --minify
./tailwindcss --input styles/deals.css --output static/css/deals-tailwind.css --minify
./tailwindcss --input styles/profile.css --output static/css/profile-tailwind.css --minify
```
