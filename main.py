import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

import psycopg
import redis
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from config import APP_HOST, APP_PORT, get_postgres_dsn, get_redis_url

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)

logger = logging.getLogger("fastapi_app")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)

    file_handler = logging.FileHandler(LOG_DIR / "app.log", encoding="utf-8")
    file_handler.setFormatter(formatter)

    logger.addHandler(stream_handler)
    logger.addHandler(file_handler)
    logger.propagate = False

CACHE_KEY_ITEMS = "demo:items"
CACHE_TTL_SECONDS = 30

# Sengaja dibuat lambat agar perbedaan cache HIT vs query PostgreSQL terlihat jelas.
SLOW_QUERY_DELAY_SECONDS = 2

app = FastAPI(
    title="FastAPI + PostgreSQL + Redis Status App",
    description="Aplikasi sederhana untuk memantau status PostgreSQL dan Redis serta demo cache & database.",
    version="1.0.0",
)


class ItemCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    note: str = Field(default="", max_length=300)


def check_postgres_status() -> dict[str, Any]:
    dsn = get_postgres_dsn()
    start = time.perf_counter()
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT version();")
                version_row = cur.fetchone()
                cur.execute("SELECT current_database(), current_user;")
                db_row = cur.fetchone()
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        version_str = version_row[0].split(",")[0] if version_row else "PostgreSQL"
        return {
            "status": "connected",
            "online": True,
            "latency_ms": latency_ms,
            "version": version_str,
            "database": db_row[0] if db_row else os.getenv("POSTGRES_DB", "postgres"),
            "user": db_row[1] if db_row else os.getenv("POSTGRES_USER", "postgres"),
            "host": f"{os.getenv('POSTGRES_HOST', 'localhost')}:{os.getenv('POSTGRES_PORT', '5432')}",
            "error": None,
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return {
            "status": "disconnected",
            "online": False,
            "latency_ms": latency_ms,
            "version": None,
            "database": os.getenv("POSTGRES_DB", "postgres"),
            "user": os.getenv("POSTGRES_USER", "postgres"),
            "host": f"{os.getenv('POSTGRES_HOST', 'localhost')}:{os.getenv('POSTGRES_PORT', '5432')}",
            "error": str(exc).strip(),
        }


def check_redis_status() -> dict[str, Any]:
    url = get_redis_url()
    start = time.perf_counter()
    client = None
    try:
        client = redis.Redis.from_url(
            url,
            socket_connect_timeout=3,
            socket_timeout=3,
            decode_responses=True,
        )
        pong = client.ping()
        info = client.info("server")
        db_size = client.dbsize()
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return {
            "status": "connected" if pong else "disconnected",
            "online": bool(pong),
            "latency_ms": latency_ms,
            "version": f"Redis {info.get('redis_version', 'unknown')}",
            "mode": info.get("redis_mode", "standalone"),
            "keys_count": db_size,
            "host": f"{os.getenv('REDIS_HOST', 'localhost')}:{os.getenv('REDIS_PORT', '6379')}",
            "db": os.getenv("REDIS_DB", "0"),
            "error": None,
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return {
            "status": "disconnected",
            "online": False,
            "latency_ms": latency_ms,
            "version": None,
            "mode": None,
            "keys_count": None,
            "host": f"{os.getenv('REDIS_HOST', 'localhost')}:{os.getenv('REDIS_PORT', '6379')}",
            "db": os.getenv("REDIS_DB", "0"),
            "error": str(exc).strip(),
        }
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def get_redis_client() -> redis.Redis:
    return redis.Redis.from_url(
        get_redis_url(),
        socket_connect_timeout=2,
        socket_timeout=2,
        decode_responses=True,
    )


def ensure_items_table(conn: psycopg.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS demo_items (
                id SERIAL PRIMARY KEY,
                name VARCHAR(120) NOT NULL,
                note VARCHAR(300) NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )
        conn.commit()


def invalidate_items_cache() -> None:
    redis_client = None
    try:
        redis_client = get_redis_client()
        deleted = redis_client.delete(CACHE_KEY_ITEMS)
        if deleted:
            logger.info("Redis Cache '%s' dihapus (invalidasi)", CACHE_KEY_ITEMS)
    except Exception as exc:
        logger.warning("Gagal menghapus Redis Cache '%s': %s", CACHE_KEY_ITEMS, exc)
    finally:
        if redis_client is not None:
            try:
                redis_client.close()
            except Exception:
                pass


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/status")
def get_status() -> dict[str, Any]:
    pg_status = check_postgres_status()
    redis_status = check_redis_status()
    overall = "healthy" if (pg_status["online"] and redis_status["online"]) else "degraded"
    if not pg_status["online"] and not redis_status["online"]:
        overall = "down"

    return {
        "overall": overall,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "postgresql": pg_status,
        "redis": redis_status,
    }


@app.get("/api/items")
def list_items() -> dict[str, Any]:
    # 1. Coba ambil dari cache Redis terlebih dahulu
    redis_client = None
    try:
        redis_client = get_redis_client()
        cached = redis_client.get(CACHE_KEY_ITEMS)
        if cached is not None:
            ttl = redis_client.ttl(CACHE_KEY_ITEMS)
            logger.info("GET /api/items -> Redis Cache HIT (ttl=%ss)", ttl)
            return {
                "source": "redis_cache",
                "cache_ttl_seconds": ttl,
                "items": json.loads(cached),
            }
        logger.info("GET /api/items -> Redis Cache MISS, mengambil data dari PostgreSQL")
    except Exception as exc:
        logger.warning("GET /api/items -> Redis tidak tersedia (%s), lanjut ke PostgreSQL", exc)
        redis_client = None
    finally:
        if redis_client is not None:
            try:
                redis_client.close()
            except Exception:
                pass

    # 2. Jika cache miss atau Redis mati, ambil dari PostgreSQL
    query_start = time.perf_counter()
    try:
        with psycopg.connect(get_postgres_dsn(), connect_timeout=3) as conn:
            ensure_items_table(conn)
            with conn.cursor() as cur:
                cur.execute("SELECT pg_sleep(%s);", (SLOW_QUERY_DELAY_SECONDS,))
                cur.execute(
                    "SELECT id, name, note, created_at FROM demo_items ORDER BY id DESC LIMIT 50;"
                )
                rows = cur.fetchall()
    except Exception as exc:
        logger.error("GET /api/items -> Gagal query PostgreSQL: %s", exc)
        raise HTTPException(
            status_code=503,
            detail=f"PostgreSQL tidak dapat diakses: {exc}",
        ) from exc
    query_ms = round((time.perf_counter() - query_start) * 1000, 2)

    items = [
        {
            "id": row[0],
            "name": row[1],
            "note": row[2],
            "created_at": row[3].strftime("%Y-%m-%d %H:%M:%S") if row[3] else "",
        }
        for row in rows
    ]
    logger.info(
        "GET /api/items -> Berhasil mengambil %d item dari PostgreSQL dalam %.2f ms",
        len(items),
        query_ms,
    )

    # 3. Simpan ke cache Redis jika tersedia
    cache_saved = False
    redis_client = None
    try:
        redis_client = get_redis_client()
        redis_client.setex(CACHE_KEY_ITEMS, CACHE_TTL_SECONDS, json.dumps(items))
        cache_saved = True
        logger.info("GET /api/items -> Data disimpan ke Redis Cache (ttl=%ss)", CACHE_TTL_SECONDS)
    except Exception as exc:
        cache_saved = False
        logger.warning("GET /api/items -> Gagal menyimpan ke Redis Cache: %s", exc)
    finally:
        if redis_client is not None:
            try:
                redis_client.close()
            except Exception:
                pass

    return {
        "source": "postgresql",
        "query_duration_ms": query_ms,
        "cache_saved": cache_saved,
        "cache_ttl_seconds": CACHE_TTL_SECONDS if cache_saved else 0,
        "items": items,
    }


@app.post("/api/items", status_code=201)
def create_item(payload: ItemCreate) -> dict[str, Any]:
    try:
        with psycopg.connect(get_postgres_dsn(), connect_timeout=3) as conn:
            ensure_items_table(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO demo_items (name, note)
                    VALUES (%s, %s)
                    RETURNING id, name, note, created_at;
                    """,
                    (payload.name.strip(), payload.note.strip()),
                )
                row = cur.fetchone()
                conn.commit()
    except Exception as exc:
        logger.error("POST /api/items -> Gagal menyimpan ke PostgreSQL: %s", exc)
        raise HTTPException(
            status_code=503,
            detail=f"Gagal menyimpan ke PostgreSQL: {exc}",
        ) from exc

    logger.info("POST /api/items -> Item disimpan ke PostgreSQL (id=%s, name=%r)", row[0], row[1])
    invalidate_items_cache()

    return {
        "message": "Item berhasil ditambahkan",
        "item": {
            "id": row[0],
            "name": row[1],
            "note": row[2],
            "created_at": row[3].strftime("%Y-%m-%d %H:%M:%S") if row[3] else "",
        },
    }


@app.delete("/api/items/{item_id}")
def delete_item(item_id: int) -> dict[str, Any]:
    try:
        with psycopg.connect(get_postgres_dsn(), connect_timeout=3) as conn:
            ensure_items_table(conn)
            with conn.cursor() as cur:
                cur.execute("DELETE FROM demo_items WHERE id = %s RETURNING id;", (item_id,))
                deleted = cur.fetchone()
                conn.commit()
    except Exception as exc:
        logger.error("DELETE /api/items/%s -> Gagal menghapus dari PostgreSQL: %s", item_id, exc)
        raise HTTPException(
            status_code=503,
            detail=f"Gagal menghapus dari PostgreSQL: {exc}",
        ) from exc

    if not deleted:
        logger.warning("DELETE /api/items/%s -> Item tidak ditemukan", item_id)
        raise HTTPException(status_code=404, detail="Item tidak ditemukan")

    logger.info("DELETE /api/items/%s -> Item dihapus dari PostgreSQL", item_id)
    invalidate_items_cache()

    return {"message": "Item berhasil dihapus", "id": item_id}


@app.post("/api/db-warning")
def trigger_db_warning(message: str = "Simulasi warning dari FastAPI test") -> dict[str, Any]:
    """Mengirim pesan WARNING ke log server PostgreSQL menggunakan RAISE WARNING."""
    clean_message = message.strip() or "Simulasi warning dari FastAPI test"
    try:
        with psycopg.connect(get_postgres_dsn(), connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT set_config('app.warning_msg', %s, true);", (clean_message,))
                cur.execute(
                    "DO $$ BEGIN RAISE WARNING '%', current_setting('app.warning_msg'); END $$;"
                )
                conn.commit()
    except Exception as exc:
        logger.error("POST /api/db-warning -> Gagal mengirim warning ke PostgreSQL: %s", exc)
        raise HTTPException(
            status_code=503,
            detail=f"Gagal mengirim warning ke PostgreSQL: {exc}",
        ) from exc

    logger.warning("POST /api/db-warning -> Warning dikirim ke log PostgreSQL: %s", clean_message)
    return {
        "status": "sent",
        "level": "WARNING",
        "message": clean_message,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host=APP_HOST, port=APP_PORT, reload=True)
