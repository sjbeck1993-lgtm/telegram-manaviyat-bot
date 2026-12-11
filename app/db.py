import asyncio
import functools
import json
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import asyncpg

from . import config

logger = logging.getLogger("db")

_pool: asyncpg.Pool | None = None

# asyncpg tushunmaydigan, lekin Neon o'z ulanish satriga qo'shib beradigan
# parametrlar. asyncpg ularni Postgres sozlamasi sifatida yuborib yuboradi va
# server "unrecognized configuration parameter" deb ulanishni rad etadi.
_UNSUPPORTED_DSN_PARAMS = {"channel_binding", "options"}

# Neon bepul tarifda ~5 daqiqa faoliyatsizlikdan keyin "uxlaydi" va ochiq
# ulanishlarni uzib yuboradi. Pool'dagi eski ulanishlar shundan oldin
# yopilsin - aks holda keyingi so'rov "connection was closed" bilan yiqiladi.
_MAX_IDLE_SECONDS = 60


def _clean_dsn(dsn: str) -> str:
    parts = urlsplit(dsn)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in _UNSUPPORTED_DSN_PARAMS]
    return urlunsplit(parts._replace(query=urlencode(query)))


_RETRYABLE = (
    asyncpg.exceptions.ConnectionDoesNotExistError,
    asyncpg.exceptions.InterfaceError,
    asyncpg.exceptions.CannotConnectNowError,
    asyncpg.exceptions.PostgresConnectionError,
    asyncpg.exceptions.OperatorInterventionError,  # Neon uxlashga ketganda (admin shutdown)
    asyncpg.exceptions.InternalClientError,  # uzilgan ulanishda protokol holati buziladi
    ConnectionError,
    OSError,
    asyncio.TimeoutError,
)


def _retry_on_disconnect(fn):
    """Neon uyg'onayotgan paytda birinchi so'rov uzilib qolishi mumkin -
    bir-ikki soniya kutib qayta urinamiz."""
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        for attempt in range(1, 4):
            try:
                return await fn(*args, **kwargs)
            except _RETRYABLE as e:
                if attempt == 3:
                    raise
                logger.warning("Baza ulanishi uzildi (%s), %d-marta qayta urinilmoqda", e, attempt)
                await asyncio.sleep(2 * attempt)
    return wrapper


async def _init_connection(conn: asyncpg.Connection):
    """MUHIM: asyncpg standart holatda JSONB ustunlarni Python dict/list emas,
    xom matn (str) sifatida qaytaradi. Shu sabab admin_message_ids ustuni
    o'qilganda kod uni dict deb hisoblab .items() chaqirsa, "'str' object has
    no attribute 'items'" xatosi paydo bo'lardi. Har bir yangi ulanish uchun
    jsonb/json turlarini avtomatik dict/list'ga o'giradigan "codec" o'rnatamiz -
    shunda butun kod bo'ylab admin_message_ids doim to'g'ri dict bo'lib keladi."""
    await conn.set_type_codec(
        "jsonb",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
    )
    await conn.set_type_codec(
        "json",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
    )


@_retry_on_disconnect
async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        pool = await asyncpg.create_pool(
            _clean_dsn(config.DATABASE_URL),
            min_size=0,
            max_size=5,
            init=_init_connection,
            max_inactive_connection_lifetime=_MAX_IDLE_SECONDS,
            statement_cache_size=0,  # Supabase/Neon pooler (pgbouncer) bilan ham ishlashi uchun
            timeout=30,  # uxlab yotgan Neon uyg'onishi uchun yetarli vaqt
        )
        await _init_schema(pool)
        _pool = pool
    return _pool


async def _init_schema(pool: asyncpg.Pool):
    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS posts (
                id SERIAL PRIMARY KEY,
                idea_text TEXT NOT NULL,
                rubrika TEXT,
                post_text TEXT,
                image_prompt TEXT,
                image_bytes BYTEA,
                admin_message_ids JSONB DEFAULT '{}'::jsonb,
                status TEXT NOT NULL DEFAULT 'pending',  -- pending | cancelled | published | error
                created_by BIGINT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                publish_at TIMESTAMPTZ NOT NULL,
                published_at TIMESTAMPTZ
            );
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS processed_updates (
                update_id BIGINT PRIMARY KEY,
                processed_at TIMESTAMPTZ NOT NULL DEFAULT now()
            );
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schedule_runs (
                rubrika TEXT NOT NULL,
                run_date DATE NOT NULL,
                ran_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (rubrika, run_date)
            );
            """
        )
        # Takrorlanishni oldini olish uchun: post qaysi manba (sahifa/iqtibos)
        # va qaysi rasm asosida tayyorlangani saqlanadi.
        await conn.execute("ALTER TABLE posts ADD COLUMN IF NOT EXISTS source_ref TEXT;")
        await conn.execute("ALTER TABLE posts ADD COLUMN IF NOT EXISTS image_ref TEXT;")
        # Joylangan/bekor qilingan postlarning rasmi endi kerak emas - Neon
        # bepul tarifidagi 0.5 GB joyni tejash uchun o'chiramiz.
        await conn.execute(
            "UPDATE posts SET image_bytes=NULL WHERE status<>'pending' AND image_bytes IS NOT NULL;"
        )


@_retry_on_disconnect
async def try_mark_update_processed(update_id: int) -> bool:
    """Telegram webhook update'ni "ko'rilgan" deb belgilaydi.

    True - bu update birinchi marta keldi, davom etish kerak.
    False - bu update avval ham kelgan (Telegram qayta-qayta yuborgan,
    masalan bot sekin javob berganda) - butunlay e'tiborsiz qoldirish kerak,
    aks holda bitta g'oyadan bir nechta post yaratilaveradi.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "INSERT INTO processed_updates (update_id) VALUES ($1) ON CONFLICT DO NOTHING;",
            update_id,
        )
        return result.endswith(" 1")


@_retry_on_disconnect
async def create_post(idea_text: str, rubrika: str, post_text: str, image_prompt: str,
                       image_bytes: bytes, created_by: int, delay_seconds: int,
                       source_ref: "str | None" = None, image_ref: "str | None" = None) -> int:
    pool = await get_pool()
    publish_at = datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO posts (idea_text, rubrika, post_text, image_prompt, image_bytes, created_by,
                               publish_at, source_ref, image_ref)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            RETURNING id;
            """,
            idea_text, rubrika, post_text, image_prompt, image_bytes, created_by, publish_at,
            source_ref, image_ref,
        )
        return row["id"]


@_retry_on_disconnect
async def update_post_content(post_id: int, rubrika: str, post_text: str, image_prompt: str,
                               image_bytes: bytes, delay_seconds: int,
                               source_ref: "str | None" = None, image_ref: "str | None" = None):
    pool = await get_pool()
    publish_at = datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE posts SET rubrika=$2, post_text=$3, image_prompt=$4, image_bytes=$5, publish_at=$6,
                             source_ref=$7, image_ref=$8
            WHERE id=$1;
            """,
            post_id, rubrika, post_text, image_prompt, image_bytes, publish_at, source_ref, image_ref,
        )


@_retry_on_disconnect
async def set_admin_message_ids(post_id: int, message_ids: dict):
    pool = await get_pool()
    async with pool.acquire() as conn:
        # MUHIM: endi ulanishda jsonb "codec" o'rnatilgan (yuqoridagi
        # _init_connection'ga qarang) - shuning uchun bu yerda json.dumps()
        # chaqirmaymiz, aks holda ma'lumot ikki marta kodlanib, noto'g'ri
        # saqlanib qoladi. dict'ni to'g'ridan-to'g'ri uzatamiz.
        await conn.execute(
            "UPDATE posts SET admin_message_ids=$2::jsonb WHERE id=$1;",
            post_id, message_ids,
        )


@_retry_on_disconnect
async def get_post(post_id: int):
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow("SELECT * FROM posts WHERE id=$1;", post_id)


@_retry_on_disconnect
async def set_status(post_id: int, status: str):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE posts SET status=$2, image_bytes=CASE WHEN $2='pending' THEN image_bytes END WHERE id=$1;",
            post_id, status,
        )


@_retry_on_disconnect
async def mark_published(post_id: int):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE posts SET status='published', published_at=now(), image_bytes=NULL WHERE id=$1;",
            post_id,
        )


@_retry_on_disconnect
async def try_mark_schedule_run(rubrika: str, run_date) -> bool:
    """Rejadagi (avtomatik) post shu rubrika uchun shu kunda allaqachon ishga
    tushirilganmi, tekshiradi. True - birinchi marta (davom etish kerak),
    False - bugun bu rubrika uchun allaqachon ishga tushirilgan (cron har
    15 daqiqada bir necha marta tekshiruv qilgani uchun, aynan bitta oyna
    ichida bir necha marta ishga tushib ketmasligi uchun muhim)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "INSERT INTO schedule_runs (rubrika, run_date) VALUES ($1, $2) ON CONFLICT DO NOTHING;",
            rubrika, run_date,
        )
        return result.endswith(" 1")


@_retry_on_disconnect
async def get_recent_idea_texts(rubrika: str, limit: int = 5) -> list:
    """Shu rubrika uchun oxirgi marta ishlatilgan g'oyalar matnini qaytaradi -
    avtomatik post yaratishda bir xil mavzu ketma-ket takrorlanib qolmasligi
    uchun ishlatiladi."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT idea_text FROM posts WHERE rubrika=$1 ORDER BY created_at DESC LIMIT $2;",
            rubrika, limit,
        )
        return [r["idea_text"] for r in rows]


@_retry_on_disconnect
async def get_due_posts():
    """1 soat (yoki belgilangan vaqt) o'tgan, hali 'pending' holatidagi postlar."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            "SELECT * FROM posts WHERE status='pending' AND publish_at <= now();"
        )


@_retry_on_disconnect
async def get_next_publish_at():
    """Eng yaqin 'pending' postning joylanish vaqti (yoki None)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT min(publish_at) FROM posts WHERE status='pending';")


@_retry_on_disconnect
async def get_recent_posts(limit: int = 40) -> list:
    """Oxirgi postlar (bekor qilinganlardan tashqari) - AI'ga "bular allaqachon
    yozilgan, takrorlama" deb ko'rsatish va ishlatilgan sahifa/rasmlarni
    qayta tanlamaslik uchun."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT rubrika, post_text, source_ref, image_ref FROM posts
            WHERE status <> 'cancelled' ORDER BY created_at DESC LIMIT $1;
            """,
            limit,
        )
        return [dict(r) for r in rows]
