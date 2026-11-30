import os
from urllib.parse import quote_plus
from dotenv import load_dotenv

load_dotenv()


def get_postgres_dsn() -> str:
    database_url = os.getenv("DATABASE_URL", "").strip()
    if database_url:
        return database_url

    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    db = os.getenv("POSTGRES_DB", "postgres")
    user = quote_plus(os.getenv("POSTGRES_USER", "postgres"))
    password = quote_plus(os.getenv("POSTGRES_PASSWORD", ""))

    if password:
        return f"postgresql://{user}:{password}@{host}:{port}/{db}"
    return f"postgresql://{user}@{host}:{port}/{db}"


def get_redis_url() -> str:
    redis_url = os.getenv("REDIS_URL", "").strip()
    if redis_url:
        return redis_url

    host = os.getenv("REDIS_HOST", "localhost")
    port = os.getenv("REDIS_PORT", "6379")
    db = os.getenv("REDIS_DB", "0")
    username = quote_plus(os.getenv("REDIS_USERNAME", "").strip())
    password = quote_plus(os.getenv("REDIS_PASSWORD", "").strip())
    ssl_enabled = os.getenv("REDIS_SSL", "False").strip().lower() in {"true", "1", "yes"}
    scheme = "rediss" if ssl_enabled else "redis"

    if username and password:
        auth = f"{username}:{password}@"
    elif password:
        auth = f":{password}@"
    elif username:
        auth = f"{username}@"
    else:
        auth = ""

    return f"{scheme}://{auth}{host}:{port}/{db}"


APP_HOST = os.getenv("APP_HOST", "0.0.0.0")
APP_PORT = int(os.getenv("APP_PORT", "8000"))
