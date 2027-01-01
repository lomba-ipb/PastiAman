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
   dan `ALLOWED_HOSTS` berisi nama host yang dipisahkan koma.

4. Unduh [Tailwind CSS CLI v4.3.5](https://github.com/tailwindlabs/tailwindcss/releases/tag/v4.3.5)
   untuk sistem operasi dan arsitektur kamu. Simpan di direktori proyek dengan
   nama `tailwindcss.exe` di Windows atau `tailwindcss` di macOS/Linux. Di
   macOS/Linux, jalankan `chmod +x ./tailwindcss` setelah mengunduhnya.
   Langkah ini hanya perlu dilakukan sekali.

5. Jalankan migrasi basis data:

   ```bash
   python manage.py migrate
   ```

6. Jalankan server pengembangan:

   ```bash
   python manage.py runserver
   ```

   Saat `DEBUG=True`, server otomatis menjalankan Tailwind untuk setiap file
   `styles/*.css` kecuali `theme.css` yang dipakai bersama. Tailwind membuat
   `static/css/<nama>-tailwind.css` saat server dimulai dan memperbaruinya
   saat CSS atau sumber yang tercantum di `@source` berubah. Muat ulang
   halaman untuk melihat hasilnya. Hentikan server untuk menghentikan Tailwind.

   Untuk memakai CSS yang sudah ada, jalankan `python manage.py runserver --no-tailwind`.
   Tailwind juga tidak dijalankan dengan `--nostatic` atau `DEBUG=False`.

7. Buka <http://127.0.0.1:8000> di browser.
   Klik **Masuk** untuk membuka `/akun/masuk/`. Jika belum punya akun,
   daftar di `/akun/daftar/`. Setelah masuk atau mendaftar, kamu akan
   diarahkan ke `/beranda/`.

## Deployment

The Vercel build command in `vercel.json` runs `scripts/build-vercel.sh`
to generate the landing, homepage, and auth stylesheets before `collectstatic`.
For other hosts, install the CLI from step 4 and build the stylesheets before
`collectstatic`:

```bash
for page in landing homepage auth; do
    ./tailwindcss --input "styles/$page.css" --output "static/css/$page-tailwind.css" --minify
done
```
