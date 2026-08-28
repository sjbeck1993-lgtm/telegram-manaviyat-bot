import json
import asyncpg
from datetime import datetime, timedelta, timezone

from . import config

_pool: asyncpg.Pool | None = None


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


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(
            config.DATABASE_URL, min_size=1, max_size=5, init=_init_connection
        )
        await _init_schema(_pool)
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


async def create_post(idea_text: str, rubrika: str, post_text: str, image_prompt: str,
                       image_bytes: bytes, created_by: int, delay_seconds: int) -> int:
    pool = await get_pool()
    publish_at = datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO posts (idea_text, rubrika, post_text, image_prompt, image_bytes, created_by, publish_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            RETURNING id;
            """,
            idea_text, rubrika, post_text, image_prompt, image_bytes, created_by, publish_at,
        )
        return row["id"]


async def update_post_content(post_id: int, rubrika: str, post_text: str, image_prompt: str,
                               image_bytes: bytes, delay_seconds: int):
    pool = await get_pool()
    publish_at = datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE posts SET rubrika=$2, post_text=$3, image_prompt=$4, image_bytes=$5, publish_at=$6
            WHERE id=$1;
            """,
            post_id, rubrika, post_text, image_prompt, image_bytes, publish_at,
        )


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


async def get_post(post_id: int):
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow("SELECT * FROM posts WHERE id=$1;", post_id)


async def set_status(post_id: int, status: str):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("UPDATE posts SET status=$2 WHERE id=$1;", post_id, status)


async def mark_published(post_id: int):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE posts SET status='published', published_at=now() WHERE id=$1;", post_id
        )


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


async def get_due_posts():
    """1 soat (yoki belgilangan vaqt) o'tgan, hali 'pending' holatidagi postlar."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            "SELECT * FROM posts WHERE status='pending' AND publish_at <= now();"
        )
