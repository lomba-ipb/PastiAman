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

4. Jalankan migrasi basis data:

   ```bash
   python manage.py migrate
   ```

5. Jalankan server pengembangan:

   ```bash
   python manage.py runserver
   ```

6. Buka <http://127.0.0.1:8000> di browser.
