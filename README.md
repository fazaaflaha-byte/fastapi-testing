# FastAPI + PostgreSQL + Redis Status App

Program web sederhana menggunakan **FastAPI**, **PostgreSQL**, **Redis**, dan **HTML** untuk memantau status koneksi PostgreSQL dan Redis secara real-time, lengkap dengan demo penyimpanan data (PostgreSQL) dan cache (Redis).

## 1. Konfigurasi `.env`

Edit file `.env` sesuai kredensial PostgreSQL dan Redis Anda:

```env
APP_HOST=0.0.0.0
APP_PORT=8000

POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_DB=postgres
POSTGRES_USER=postgres
POSTGRES_PASSWORD=your_password

REDIS_HOST=localhost
REDIS_PORT=6379
REDIS_DB=0
REDIS_USERNAME=
REDIS_PASSWORD=
REDIS_SSL=False
```

> Anda juga dapat langsung mengisi `DATABASE_URL` atau `REDIS_URL` di `.env` jika menggunakan URL koneksi lengkap.

## 2. Instalasi & Menjalankan Server

```bash
uv venv
.venv\Scripts\activate
uv pip install -r requirements.txt
python main.py
```

Atau menggunakan `pip`:

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Buka browser di: `http://127.0.0.1:8000`

## Endpoint yang Tersedia

- `GET /` — Halaman dashboard HTML status PostgreSQL & Redis + demo data.
- `GET /api/status` — Status koneksi JSON untuk PostgreSQL dan Redis (termasuk latency, versi, dan pesan error jika terputus).
- `GET /api/items` — Mengambil daftar item (dari Redis Cache jika tersedia, atau dari PostgreSQL).
- `POST /api/items` — Menambah item ke PostgreSQL dan menginvalidasi cache Redis.
- `DELETE /api/items/{id}` — Menghapus item dari PostgreSQL dan menginvalidasi cache Redis.
