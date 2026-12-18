import asyncio
import concurrent.futures
import logging
import time
from datetime import datetime, timezone

from fastapi import FastAPI, Request, HTTPException
from starlette.concurrency import run_in_threadpool

from . import config, db, news_service, telegram_service, gemini_service, scheduler

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("main")

app = FastAPI()


@app.get("/")
async def health():
    return {"status": "ok"}


@app.on_event("startup")
async def on_startup():
    # Baza (Neon) vaqtincha javob bermasa ham server ishga tushsin va webhook
    # o'rnatilsin - pool keyingi so'rovda qayta yaratiladi.
    try:
        await db.get_pool()  # jadval mavjudligini tekshiradi/yaratadi
    except Exception:
        logger.exception("Bazaga ulanib bo'lmadi (ishga tushishda) - keyinroq qayta uriniladi")
    if config.RENDER_EXTERNAL_URL:
        webhook_url = f"{config.RENDER_EXTERNAL_URL}/webhook/{config.WEBHOOK_SECRET}"
        try:
            result = await telegram_service.set_webhook(webhook_url)
            logger.info("Webhook o'rnatildi: %s", result)
        except Exception as e:
            logger.error("Webhook o'rnatishda xatolik: %s", e)


def _is_admin(user_id: int) -> bool:
    return user_id in config.ADMIN_IDS


TELEGRAM_CAPTION_LIMIT = 1024


def _safe_caption(text: str) -> str:
    """Telegram rasm izohi (caption) 1024 belgidan oshsa, sendPhoto/editMessageMedia
    "400 Bad Request" bilan butunlay muvaffaqiyatsiz tugaydi. Endi post matni oxiriga
    kanal havolasi ham qo'shilgani uchun, ehtiyot chorasi sifatida shu chegaraga
    moslab qisqartiramiz (juda kam holatlarda kerak bo'ladi, chunki AI'ga qisqa
    yozish haqida ko'rsatma berilgan)."""
    if len(text) <= TELEGRAM_CAPTION_LIMIT:
        return text
    trimmed = text[: TELEGRAM_CAPTION_LIMIT - 1].rstrip() + "…"
    # AI endi <b> va <blockquote> kabi HTML teglaridan ko'proq foydalanadi
    # (postni vizual boyitish uchun). Agar qisqartirish aynan shu teglardan
    # birining o'rtasiga to'g'ri kelib qolsa, Telegram "can't parse entities"
    # xatosi bilan butun postni rad etadi - shuning uchun ochiq qolgan
    # teglarni avtomatik yopib qo'yamiz.
    for tag in ("tg-spoiler", "blockquote", "b"):
        opens = trimmed.count(f"<{tag}>")
        closes = trimmed.count(f"</{tag}>")
        if opens > closes:
            trimmed += f"</{tag}>" * (opens - closes)
    return trimmed


# 402 (hisobda mablag' yo'q): har rejadagi post uchun qayta urinib, xabar yuboraverish o'rniga
# 3 soat jim turamiz va kuniga faqat BIR marta ogohlantiramiz.
PAYMENT_PAUSE_SECONDS = 3 * 3600
_payment_blocked_until = 0.0
_payment_notified_on = None


def _is_payment_error(e: Exception) -> bool:
    text = str(e)
    return "402" in text or "credits are depleted" in text or "PaymentRequired" in text


def _friendly_error_message(e: Exception) -> str:
    """Google'ning Gemini API'si hozir vaqti-vaqti bilan juda sekinlashib,
    hech qanday javob bermay qoladi (bu Google tomonidagi ma'lum muammo,
    bizning tomonimizdan emas). Bunday holatda foydalanuvchiga tushunarli,
    tinchlantiruvchi xabar ko'rsatamiz - xom Python xatosi o'rniga."""
    if isinstance(e, concurrent.futures.TimeoutError) or "Timeout" in type(e).__name__:
        return (
            "⚠️ Google'ning AI xizmati hozir sekinlashib qolgan (bir necha marta "
            "qayta urinib ko'rdik, baribir javob kelmadi). Bu vaqtinchalik, "
            "Google tomonidagi muammo. Iltimos, bir necha daqiqadan so'ng "
            "g'oyangizni qayta yuboring."
        )
    if isinstance(e, news_service.NoNewsError):
        return (
            "📰 Hozircha sohaga oid yangi yangilik topilmadi (yoki yangilik lentalari ochilmadi), "
            "shuning uchun bugungi yangilik posti tayyorlanmadi. Lentalar holatini "
            "/diag sahifasida ko'rishingiz mumkin."
        )
    text = str(e)
    if gemini_service._is_daily_quota_error(e):
        return (
            "⚠️ Google AI'ning BEPUL tarifdagi kunlik limiti (har modelga kuniga 20 ta so'rov) "
            "tugagan. Limit ertaga yangilanadi. Doimiy yechim: aistudio.google.com/usage "
            "orqali hisobni to'ldirib, pullik tarifga o'ting."
        )
    if gemini_service._is_overload_error(e):
        return (
            "⚠️ Google'ning AI serverlari hozir juda band (503). Bir necha marta "
            "kutib, qayta urinib ko'rdik. Bu vaqtinchalik - 10-15 daqiqadan so'ng "
            "g'oyangizni qayta yuboring."
        )
    if "402" in text or "credits are depleted" in text:
        return (
            "⚠️ Google AI Studio hisobidagi mablag' tugagan (402). Hisobni to'ldiring: "
            "https://aistudio.google.com/usage - shundan keyin bot yana ishlaydi."
        )
    if "exceeded the quota" in text:
        return (
            "⚠️ Baza (Neon) bepul oylik limiti tugagan. Yangi bazaga (masalan Supabase) o'tib, "
            "Render'dagi DATABASE_URL'ni almashtiring (DEPLOY.md, 6-bo'lim)."
        )
    return (
        f"⚠️ Xatolik yuz berdi: {e or type(e).__name__}. "
        f"Iltimos, birozdan so'ng qayta urinib ko'ring."
    )


# Rasm yaratib bo'lmagan (zaxira rasmli) post sifatsiz ko'rinadi - shuning uchun u
# kanalga O'ZI chiqmaydi: adminga ogohlantirish bilan yuboriladi va faqat admin
# "Tasdiqlash" bosganda joylanadi (yoki "Qayta yaratish" bilan yangi rasm so'raladi).
HOLD_SECONDS = 30 * 24 * 3600
FALLBACK_WARNING = (
    "⚠️ <b>Rasm yaratilmadi</b> (Google AI hisobi yoki tarmoq muammosi bo'lishi mumkin: "
    "aistudio.google.com/usage). Shuning uchun post avtomatik joylanmaydi - "
    "«Tasdiqlash» bosing yoki «Qayta yaratish» bilan qayta urinib ko'ring.\n\n"
)


NEWS_NOTICE = (
    "📰 Manba va raqamlarni tekshiring. Avto-nashr o'chiq.\n\n"
)


def _publish_delay(image_ref: "str | None", rubrika: "str | None" = None) -> int:
    # Yangilik postlari (xato yoki siyosiy xavf) va rasmsiz postlar kanalga O'ZI chiqmaydi.
    if rubrika == gemini_service.NEWS_RUBRIKA or image_ref == gemini_service.FALLBACK_IMAGE_REF:
        return HOLD_SECONDS
    return config.AUTO_PUBLISH_DELAY_SECONDS


def _preview_caption(data: dict, image_ref: "str | None") -> str:
    warning = FALLBACK_WARNING if image_ref == gemini_service.FALLBACK_IMAGE_REF else ""
    notice = NEWS_NOTICE if data["rubrika"] == gemini_service.NEWS_RUBRIKA else ""
    return _safe_caption(f"{warning}{notice}<b>Rubrika:</b> {data['rubrika']}\n\n{data['post_text']}")


async def _recent_posts_safe() -> list:
    """Oxirgi postlar - takrorlanmaslik uchun. Baza xato bersa ham post
    yaratish to'xtamasin (shunchaki tarixsiz davom etiladi)."""
    try:
        # ~6 post/kun: 300 ta post taxminan 50 kunlik tarix. Avval 40 ta (≈1 hafta)
        # edi va bir xil iqtibos roppa-rosa 7 kundan keyin qaytib chiqqan.
        return await db.get_recent_posts(limit=300)
    except Exception:
        logger.exception("Oxirgi postlarni o'qib bo'lmadi - takrorlanish tekshiruvisiz davom etiladi")
        return []


async def _make_post_content(idea_text: str, regenerate_note: str, rubrika_hint: "str | None",
                             recent: list) -> tuple:
    used_images = {p["image_ref"] for p in recent if p.get("image_ref")}
    data = await run_in_threadpool(
        gemini_service.generate_post, idea_text, regenerate_note, rubrika_hint, recent, used_images
    )
    if data.get("photo_bytes"):
        # Post kitobdagi surat asosida yozilgan - aynan shu surat qo'yiladi.
        image_bytes = await run_in_threadpool(gemini_service._add_logo_watermark, data.pop("photo_bytes"))
        return data, image_bytes, data["photo_ref"]
    image_bytes, image_ref = await run_in_threadpool(
        gemini_service.get_post_image, data["rubrika"], data["image_search_text"], data["image_prompt"],
        data.get("source_page"), used_images,
    )
    return data, image_bytes, image_ref


async def _generate_and_send_preview(idea_text: str, created_by: int, regenerate_note: str = "",
                                     rubrika_hint: "str | None" = None):
    recent = await _recent_posts_safe()
    data, image_bytes, image_ref = await _make_post_content(idea_text, regenerate_note, rubrika_hint, recent)

    post_id = await db.create_post(
        idea_text=idea_text,
        rubrika=data["rubrika"],
        post_text=data["post_text"],
        image_prompt=data["image_prompt"],
        image_bytes=image_bytes,
        created_by=created_by,
        delay_seconds=_publish_delay(image_ref, data["rubrika"]),
        source_ref=data.get("source_ref"),
        image_ref=image_ref,
    )
    _invalidate_due_cache()

    caption = _preview_caption(data, image_ref)
    message_ids = {}
    for admin_id in config.ADMIN_IDS:
        try:
            result = await telegram_service.send_photo(
                admin_id, image_bytes, caption, telegram_service.cancel_regen_keyboard(post_id)
            )
            message_ids[str(admin_id)] = result["message_id"]
        except Exception as e:
            logger.error("Admin %s ga yuborishda xatolik: %s", admin_id, e)
    await db.set_admin_message_ids(post_id, message_ids)
    global _payment_blocked_until
    _payment_blocked_until = 0.0  # post yaratildi - demak, hisob ishlayapti


async def _regenerate_and_update(post_id: int):
    post = await db.get_post(post_id)
    if post is None or post["status"] != "pending":
        return None

    regenerate_note = (
        "MUHIM: bu qayta yaratish so'rovi. Oldingi variantdan sezilarli farq qiladigan, "
        "yangi burchakdan yozilgan variant tayyorla (mavzuni takrorlama, faqat ifodani o'zgartir)."
    )
    # Qayta yaratishda joriy variant ham "ishlatilgan" hisoblanadi - shunda
    # boshqa sahifa/iqtibos va boshqa rasm tanlanadi.
    recent = await _recent_posts_safe()
    scheduled_rubrikas = {e["rubrika"] for e in scheduler.SCHEDULE}
    hint = post["rubrika"] if post["rubrika"] in scheduled_rubrikas else None
    data, image_bytes, image_ref = await _make_post_content(post["idea_text"], regenerate_note, hint, recent)

    await db.update_post_content(
        post_id=post_id,
        rubrika=data["rubrika"],
        post_text=data["post_text"],
        image_prompt=data["image_prompt"],
        image_bytes=image_bytes,
        delay_seconds=_publish_delay(image_ref, data["rubrika"]),
        source_ref=data.get("source_ref"),
        image_ref=image_ref,
    )
    _invalidate_due_cache()

    caption = _preview_caption(data, image_ref)
    message_ids = post["admin_message_ids"] or {}
    for chat_id_str, message_id in message_ids.items():
        try:
            await telegram_service.edit_message_media(
                int(chat_id_str), message_id, image_bytes, caption,
                telegram_service.cancel_regen_keyboard(post_id),
            )
        except Exception as e:
            logger.error("Regenerate xabarini yangilashda xatolik: %s", e)
    return data


async def _publish_post(post, note_prefix: str) -> bool:
    """Postni haqiqiy kanalga joylaydi (config.TELEGRAM_CHANNEL) va admin
    xabaridagi izohni yangilaydi. Ham cron orqali avtomatik (1 soatdan keyin),
    ham admin '✅ Tasdiqlash' tugmasini bosganda (darhol) shu funksiya
    ishlatiladi - ikkalasida ham bir xil, tekshirilgan mantiq bo'lishi
    uchun. True qaytarsa - muvaffaqiyatli joylandi."""
    try:
        await telegram_service.send_photo(
            config.TELEGRAM_CHANNEL, post["image_bytes"], _safe_caption(post["post_text"])
        )
        await db.mark_published(post["id"])

        note = _safe_caption(f"{note_prefix}\n\n{post['post_text']}")
        message_ids = post["admin_message_ids"] or {}
        for chat_id_str, message_id in message_ids.items():
            try:
                await telegram_service.edit_message_caption(int(chat_id_str), message_id, note, None)
            except Exception:
                pass
        return True
    except Exception:
        logger.exception("Postni joylashda xatolik: %s", post["id"])
        return False


SCHEDULED_POST_ATTEMPTS = 2  # har bir urinish pulli: 3 emas, 2 ta
SCHEDULED_POST_RETRY_SECONDS = 10 * 60


async def _run_scheduled_post(entry: dict):
    """Rejadagi vaqti kelgan rubrika uchun avtomatik g'oya tanlab, oddiy
    (admin qo'lda yozgandagi bilan bir xil) pipeline orqali post tayyorlaydi -
    ya'ni bu ham adminlarga Bekor qilish/Qayta yaratish tugmalari bilan
    preview sifatida yuboriladi va 1 soatdan keyin avtomatik joylanadi."""
    global _payment_blocked_until, _payment_notified_on
    if time.time() < _payment_blocked_until:
        logger.info("Rejadagi '%s' posti o'tkazib yuborildi: hisobda mablag' yo'q (402) pauzasi", entry["rubrika"])
        return
    recent = await db.get_recent_idea_texts(entry["rubrika"], limit=5)
    idea_text = scheduler.pick_idea(entry, recent)
    created_by = config.ADMIN_IDS[0] if config.ADMIN_IDS else 0
    logger.info("Rejadagi post ishga tushdi: rubrika=%s, g'oya=%s", entry["rubrika"], idea_text)
    # Google vaqtincha band bo'lsa (503), rejadagi post yo'qolib ketmasin:
    # butun jarayonni bir necha daqiqadan keyin qayta boshlaymiz va adminni
    # faqat oxirgi urinish ham muvaffaqiyatsiz bo'lgandagina bezovta qilamiz.
    last_error: Exception = RuntimeError("noma'lum xato")
    for attempt in range(1, SCHEDULED_POST_ATTEMPTS + 1):
        try:
            await _generate_and_send_preview(idea_text, created_by, rubrika_hint=entry["rubrika"])
            return
        except news_service.NoNewsError as e:
            # Bu Google xatosi emas - qayta urinishdan foyda yo'q, lekin bot ham
            # sifatsiz "to'ldirma" post chiqarmaydi.
            logger.info("Yangilik rubrikasi o'tkazib yuborildi: %s", e)
            for admin_id in config.ADMIN_IDS:
                try:
                    await telegram_service.send_message(admin_id, f"ℹ️ {_friendly_error_message(e)}")
                except Exception:
                    pass
            return
        except Exception as e:
            last_error = e
            logger.exception(
                "Rejadagi post yaratishda xatolik (%s), %d/%d-urinish",
                entry["rubrika"], attempt, SCHEDULED_POST_ATTEMPTS,
            )
            if gemini_service._is_daily_quota_error(e):
                break  # kunlik limit tugagan - 10 daqiqadan keyin ham o'zgarmaydi
            if _is_payment_error(e):
                _payment_blocked_until = time.time() + PAYMENT_PAUSE_SECONDS
                break  # pul bo'lmaguncha qayta urinish befoyda va har urinish xabar/so'rov
            if attempt < SCHEDULED_POST_ATTEMPTS:
                await asyncio.sleep(SCHEDULED_POST_RETRY_SECONDS)
    error_text = _friendly_error_message(last_error)
    if _is_payment_error(last_error):
        today = datetime.now(timezone.utc).date()
        if _payment_notified_on == today:
            return  # bugun allaqachon ogohlantirilgan
        _payment_notified_on = today
    for admin_id in config.ADMIN_IDS:
        try:
            await telegram_service.send_message(
                admin_id, f"⚠️ Rejadagi '{entry['rubrika']}' posti yaratilmadi: {error_text}"
            )
        except Exception:
            pass


@app.post("/webhook/{secret}")
async def webhook(secret: str, request: Request):
    if secret != config.WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="forbidden")

    update = await request.json()

    # Telegram ba'zan bir xil update'ni qayta-qayta yuboradi (masalan, bot javob
    # berishi 60 soniyadan sekinroq bo'lsa - Render "uyg'onishi" + rasm generatsiyasi
    # shuncha vaqt olishi mumkin). Shuning uchun har bir update_id faqat bir marta
    # qayta ishlanadi - aks holda bitta g'oyadan bir nechta post yaratilaveradi.
    update_id = update.get("update_id")
    if update_id is not None:
        try:
            is_new = await db.try_mark_update_processed(update_id)
        except Exception:
            # Baza ishlamasa ham Telegram'ga 500 qaytarmaymiz (aks holda u bir
            # xil update'ni qayta-qayta yuboraveradi) - foydalanuvchi keyingi
            # bosqichda tushunarli xato xabarini oladi.
            logger.exception("update_id'ni bazaga yozib bo'lmadi")
            is_new = True
        if not is_new:
            logger.info("Takroriy update e'tiborsiz qoldirildi: %s", update_id)
            return {"ok": True}

    if "message" in update:
        msg = update["message"]
        sender_id = msg.get("from", {}).get("id")
        text = msg.get("text", "")

        if not text:
            return {"ok": True}

        if text.startswith("/start"):
            await telegram_service.send_message(
                sender_id,
                "Salom! Menga post g'oyasini yozing - men uni tahlil qilib, rasm bilan tayyor "
                "post ko'rinishida sizga yuboraman. 1 soat ichida hech narsa qilmasangiz, "
                "post avtomatik ravishda kanalga joylanadi.",
            )
            return {"ok": True}

        if not _is_admin(sender_id):
            await telegram_service.send_message(sender_id, "Kechirasiz, sizda bu botdan foydalanish huquqi yo'q.")
            return {"ok": True}

        await telegram_service.send_message(sender_id, "⏳ G'oyangiz qabul qilindi, post tayyorlanmoqda...")

        # MUHIM: og'ir ishni (Gemini matn + rasm generatsiyasi) fon vazifasi sifatida
        # ishga tushiramiz va Telegram'ga DARHOL javob qaytaramiz. Aks holda Telegram
        # javobni kutmasdan turib xuddi shu update'ni qayta yuborishi mumkin.
        async def _run_generate():
            try:
                await _generate_and_send_preview(text, sender_id)
            except Exception as e:
                logger.exception("Post yaratishda xatolik")
                try:
                    await telegram_service.send_message(sender_id, _friendly_error_message(e))
                except Exception:
                    pass

        asyncio.create_task(_run_generate())
        return {"ok": True}

    if "callback_query" in update:
        cq = update["callback_query"]
        sender_id = cq["from"]["id"]
        data = cq.get("data", "")

        if not _is_admin(sender_id):
            await telegram_service.answer_callback_query(cq["id"], "Ruxsat yo'q")
            return {"ok": True}

        if ":" not in data:
            await telegram_service.answer_callback_query(cq["id"])
            return {"ok": True}

        action, post_id_str = data.split(":", 1)
        post_id = int(post_id_str)
        post = await db.get_post(post_id)

        if post is None:
            await telegram_service.answer_callback_query(cq["id"], "Post topilmadi")
            return {"ok": True}

        if post["status"] != "pending":
            await telegram_service.answer_callback_query(cq["id"], "Bu post bo'yicha qaror allaqachon qabul qilingan")
            return {"ok": True}

        if action == "confirm":
            await telegram_service.answer_callback_query(cq["id"], "Joylanmoqda...")

            async def _run_confirm():
                success = await _publish_post(post, "✅ <b>Siz tomoningizdan tasdiqlandi</b>")
                if not success:
                    error_text = _friendly_error_message(RuntimeError("Kanalga joylashda xatolik"))
                    try:
                        await telegram_service.send_message(sender_id, error_text)
                    except Exception:
                        pass

            asyncio.create_task(_run_confirm())

        elif action == "cancel":
            await db.set_status(post_id, "cancelled")
            caption = _safe_caption(f"❌ <b>Bekor qilindi</b>\n\n{post['post_text']}")
            message_ids = post["admin_message_ids"] or {}
            for chat_id_str, message_id in message_ids.items():
                try:
                    await telegram_service.edit_message_caption(int(chat_id_str), message_id, caption, None)
                except Exception:
                    pass
            await telegram_service.answer_callback_query(cq["id"], "Bekor qilindi")

        elif action == "regen":
            await telegram_service.answer_callback_query(cq["id"], "Qayta yaratilmoqda...")

            async def _run_regen():
                try:
                    await _regenerate_and_update(post_id)
                except Exception as e:
                    logger.exception("Regenerate xatolik")
                    message_ids = (post["admin_message_ids"] or {}) if post else {}
                    error_text = _friendly_error_message(e)
                    if message_ids:
                        for chat_id_str in message_ids:
                            try:
                                await telegram_service.send_message(int(chat_id_str), error_text)
                            except Exception:
                                pass
                    else:
                        try:
                            await telegram_service.send_message(sender_id, error_text)
                        except Exception:
                            pass

            asyncio.create_task(_run_regen())

        return {"ok": True}

    return {"ok": True}


@app.get("/cron/{secret}")
async def cron_check(secret: str):
    if secret != config.CRON_SECRET:
        raise HTTPException(status_code=403, detail="forbidden")

    # cron-job.org javobni ~30 soniya kutadi, keyin "muvaffaqiyatsiz" deb
    # hisoblaydi va ketma-ket xatolardan keyin vazifani O'ZI O'CHIRIB QO'YADI.
    # Baza uyg'onishi va kanalga rasm yuborish shundan uzoq cho'zilishi mumkin,
    # shuning uchun ishni fonda bajarib, darhol javob qaytaramiz.
    asyncio.create_task(_run_cron())
    return {"ok": True}


_cron_lock = asyncio.Lock()

# Neon bepul tarifi "ishlash soatlari" bilan cheklangan va baza faqat 5 daqiqa
# so'rov kelmasa uxlaydi. Cron har 5 daqiqada bazaga murojaat qilsa, Neon hech
# qachon uxlamaydi va oylik limit tugab qoladi. Shuning uchun eng yaqin post
# vaqtini xotirada saqlaymiz va bazaga faqat kerak bo'lganda murojaat qilamiz.
_due_cache = {"known": False, "next_publish_at": None}
_scheduled_today: set = set()  # (sana, rubrika) - bugun ishga tushganlar


def _invalidate_due_cache():
    _due_cache["known"] = False


def _needs_due_check(now: datetime) -> bool:
    if not _due_cache["known"]:
        return True
    next_at = _due_cache["next_publish_at"]
    return next_at is not None and next_at <= now


async def _run_cron():
    if _cron_lock.locked():
        return  # oldingi tekshiruv hali tugamagan
    async with _cron_lock:
        try:
            await _cron_check_impl()
        except Exception:
            logger.exception("Cron tekshiruvida xatolik")


async def _cron_check_impl():
    due_posts = []
    published = []
    if _needs_due_check(datetime.now(timezone.utc)):
        due_posts = await db.get_due_posts()
        for post in due_posts:
            if await _publish_post(post, "✅ <b>Avtomatik joylandi</b>"):
                published.append(post["id"])
        _due_cache["next_publish_at"] = await db.get_next_publish_at()
        _due_cache["known"] = True

    # Kunlik reja bo'yicha avtomatik post yaratish vaqti kelgan-kelmaganini
    # tekshiramiz (qarang: scheduler.py). Har bir rubrika kuniga faqat bir
    # marta ishga tushishi uchun schedule_runs jadvali orqali "band qilinadi" -
    # cron har 15 daqiqada qayta-qayta chaqirilsa ham, takroriy ishga
    # tushib ketmaydi.
    scheduled_triggered = []
    today = scheduler.now_tashkent().date()
    for entry in scheduler.get_due_schedule_entries():
        key = (today, entry["rubrika"])
        if key in _scheduled_today:
            continue
        is_new = await db.try_mark_schedule_run(entry["rubrika"], today)
        _scheduled_today.add(key)
        if is_new:
            scheduled_triggered.append(entry["rubrika"])
            asyncio.create_task(_run_scheduled_post(entry))

    logger.info(
        "Cron: tekshirildi=%d, joylandi=%s, rejadagi=%s",
        len(due_posts), published, scheduled_triggered,
    )


@app.get("/diag/{secret}")
async def diag(secret: str, test: int = 0):
    """Bot ishlamay qolganda brauzerda ochib, qaysi qism buzilganini ko'rish
    uchun: https://<render-manzil>/diag/<CRON_SECRET>"""
    if secret != config.CRON_SECRET:
        raise HTTPException(status_code=403, detail="forbidden")

    report = {
        "render_external_url": config.RENDER_EXTERNAL_URL or "BO'SH (webhook o'rnatilmaydi!)",
        "admin_ids": config.ADMIN_IDS or "BO'SH (hech kim botdan foydalana olmaydi!)",
        "channel": config.TELEGRAM_CHANNEL,
        "webhook_secret_default": config.WEBHOOK_SECRET == "change-me",
        "cron_secret_default": config.CRON_SECRET == "change-me-too",
    }

    try:
        me = await telegram_service.get_me()
        report["telegram_bot"] = me.get("result", {}).get("username") if me.get("ok") else me
    except Exception as e:
        report["telegram_bot"] = f"XATO: {e!r}"

    try:
        info = (await telegram_service.get_webhook_info()).get("result", {})
        expected = f"{config.RENDER_EXTERNAL_URL}/webhook/{config.WEBHOOK_SECRET}"
        report["webhook"] = {
            "url_togri": info.get("url") == expected,
            "pending_update_count": info.get("pending_update_count"),
            "last_error_message": info.get("last_error_message"),
        }
    except Exception as e:
        report["webhook"] = f"XATO: {e!r}"

    try:
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            report["db_pending_posts"] = await conn.fetchval(
                "SELECT count(*) FROM posts WHERE status='pending';"
            )
            last = await conn.fetchrow(
                "SELECT id, status, created_at, published_at FROM posts ORDER BY id DESC LIMIT 1;"
            )
            report["db_last_post"] = dict(last) if last else None
    except Exception as e:
        report["db"] = f"XATO: {e!r}"

    try:
        report["gemini"] = await run_in_threadpool(gemini_service.diagnose, bool(test))
    except Exception as e:
        report["gemini"] = f"XATO: {e!r}"

    try:
        report["news_feeds"] = await run_in_threadpool(news_service.diagnose)
    except Exception as e:
        report["news_feeds"] = f"XATO: {e!r}"

    return report
