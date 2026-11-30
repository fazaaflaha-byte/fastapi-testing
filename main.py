import json
import os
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
CACHE_KEY_ITEMS = "demo:items"
CACHE_TTL_SECONDS = 30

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


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "index.html")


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
            return {
                "source": "redis_cache",
                "cache_ttl_seconds": ttl,
                "items": json.loads(cached),
            }
    except Exception:
        redis_client = None
    finally:
        if redis_client is not None:
            try:
                redis_client.close()
            except Exception:
                pass

    # 2. Jika cache miss atau Redis mati, ambil dari PostgreSQL
    try:
        with psycopg.connect(get_postgres_dsn(), connect_timeout=3) as conn:
            ensure_items_table(conn)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, name, note, created_at FROM demo_items ORDER BY id DESC LIMIT 50;"
                )
                rows = cur.fetchall()
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"PostgreSQL tidak dapat diakses: {exc}",
        ) from exc

    items = [
        {
            "id": row[0],
            "name": row[1],
            "note": row[2],
            "created_at": row[3].strftime("%Y-%m-%d %H:%M:%S") if row[3] else "",
        }
        for row in rows
    ]

    # 3. Simpan ke cache Redis jika tersedia
    cache_saved = False
    try:
        redis_client = get_redis_client()
        redis_client.setex(CACHE_KEY_ITEMS, CACHE_TTL_SECONDS, json.dumps(items))
        cache_saved = True
    except Exception:
        cache_saved = False
    finally:
        if redis_client is not None:
            try:
                redis_client.close()
            except Exception:
                pass

    return {
        "source": "postgresql",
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
        raise HTTPException(
            status_code=503,
            detail=f"Gagal menyimpan ke PostgreSQL: {exc}",
        ) from exc

    # Hapus cache Redis agar data berikutnya segar dari PostgreSQL
    redis_client = None
    try:
        redis_client = get_redis_client()
        redis_client.delete(CACHE_KEY_ITEMS)
    except Exception:
        pass
    finally:
        if redis_client is not None:
            try:
                redis_client.close()
            except Exception:
                pass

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
        raise HTTPException(
            status_code=503,
            detail=f"Gagal menghapus dari PostgreSQL: {exc}",
        ) from exc

    if not deleted:
        raise HTTPException(status_code=404, detail="Item tidak ditemukan")

    redis_client = None
    try:
        redis_client = get_redis_client()
        redis_client.delete(CACHE_KEY_ITEMS)
    except Exception:
        pass
    finally:
        if redis_client is not None:
            try:
                redis_client.close()
            except Exception:
                pass

    return {"message": "Item berhasil dihapus", "id": item_id}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host=APP_HOST, port=APP_PORT, reload=True)
