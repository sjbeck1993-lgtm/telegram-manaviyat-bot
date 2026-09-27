import httpx

from . import config

API_BASE = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}"


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=30)


def cancel_regen_keyboard(post_id: int) -> dict:
    return {
        "inline_keyboard": [
            [{"text": "✅ Tasdiqlash va joylash", "callback_data": f"confirm:{post_id}"}],
            [
                {"text": "❌ Bekor qilish", "callback_data": f"cancel:{post_id}"},
                {"text": "\U0001f504 Qayta yaratish", "callback_data": f"regen:{post_id}"},
            ],
        ]
    }


async def send_message(chat_id: int, text: str, reply_markup: dict | None = None) -> dict:
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    async with _client() as c:
        r = await c.post(f"{API_BASE}/sendMessage", json=payload)
        r.raise_for_status()
        return r.json()["result"]


async def send_photo(chat_id: int | str, photo_bytes: bytes, caption: str,
                      reply_markup: dict | None = None) -> dict:
    files = {"photo": ("post.png", photo_bytes, "image/png")}
    data = {"chat_id": str(chat_id), "caption": caption, "parse_mode": "HTML"}
    if reply_markup:
        import json
        data["reply_markup"] = json.dumps(reply_markup)
    async with _client() as c:
        r = await c.post(f"{API_BASE}/sendPhoto", data=data, files=files)
        r.raise_for_status()
        return r.json()["result"]


async def edit_message_caption(chat_id: int, message_id: int, caption: str,
                                reply_markup: dict | None = None) -> dict:
    payload = {"chat_id": chat_id, "message_id": message_id, "caption": caption, "parse_mode": "HTML"}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    async with _client() as c:
        r = await c.post(f"{API_BASE}/editMessageCaption", json=payload)
        r.raise_for_status()
        return r.json()["result"]


async def edit_message_media(chat_id: int, message_id: int, photo_bytes: bytes, caption: str,
                              reply_markup: dict | None = None) -> dict:
    import json
    media = {"type": "photo", "media": "attach://photo", "caption": caption, "parse_mode": "HTML"}
    data = {"chat_id": str(chat_id), "message_id": str(message_id), "media": json.dumps(media)}
    if reply_markup is not None:
        data["reply_markup"] = json.dumps(reply_markup)
    files = {"photo": ("post.png", photo_bytes, "image/png")}
    async with _client() as c:
        r = await c.post(f"{API_BASE}/editMessageMedia", data=data, files=files)
        r.raise_for_status()
        return r.json()["result"]


async def answer_callback_query(callback_query_id: str, text: str = "") -> None:
    async with _client() as c:
        await c.post(f"{API_BASE}/answerCallbackQuery",
                      json={"callback_query_id": callback_query_id, "text": text})


async def set_webhook(url: str) -> dict:
    async with _client() as c:
        r = await c.post(f"{API_BASE}/setWebhook", json={"url": url, "allowed_updates": ["message", "callback_query"]})
        r.raise_for_status()
        return r.json()


async def get_me() -> dict:
    async with _client() as c:
        r = await c.get(f"{API_BASE}/getMe")
        return r.json()


async def get_webhook_info() -> dict:
    async with _client() as c:
        r = await c.get(f"{API_BASE}/getWebhookInfo")
        return r.json()
