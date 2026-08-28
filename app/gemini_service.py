import base64
import concurrent.futures
import json
import logging
import time

from google import genai
from google.genai import types

from . import config
from .context_loader import RUBRIKALAR_JADVALI, USLUB_QOIDALARI, pick_relevant_context

logger = logging.getLogger("gemini_service")

_client: genai.Client | None = None

# MUHIM: Google 2026-yil iyunida yangi "Interactions API"ni chiqargan edi, lekin bu API
# hozircha juda beqaror - so'rovlar necha daqiqalab osilib qolishi, tasodifiy 401/500
# xatolar berishi Google'ning o'z rivojlantiruvchilar forumida ham tan olingan, hech
# qanday tuzatish muddati e'lon qilinmagan muammo.
# Eski, ancha uzoq vaqtdan beri ishlatilayotgan va mustahkamlangan "Models API"
# (generate_content) esa Google tomonidan hali ham TO'LIQ qo'llab-quvvatlanadi
# (deprecatsiya rejasi yo'q) - shuning uchun ishonchlilik uchun ana shu, "legacy"
# lekin ancha barqaror usulga qaytamiz. Bir xil hisob, bir xil billing - faqat
# chaqiruv usuli o'zgaradi.
TEXT_MODEL = "gemini-2.5-flash"
IMAGE_MODEL = "gemini-2.5-flash-image"  # asl "Nano Banana"


def get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=config.GEMINI_API_KEY)
    return _client


# Google SDK'ning o'z "timeout" sozlamasi ishlamasligi tan olingan nosozlik
# (googleapis/python-genai#911), shuning uchun o'zimiz alohida thread orqali
# qattiq vaqt chegarasi qo'yamiz - agar javob CALL_TIMEOUT_SECONDS ichida kelmasa,
# kutib o'tirmasdan darhol qayta uramiz.
MAX_RETRIES = 3
RETRY_DELAY_SECONDS = 3
CALL_TIMEOUT_SECONDS = 30

_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4)


def _generate_with_retry(
    model: str,
    contents: str,
    config_obj: "types.GenerateContentConfig | None" = None,
    max_retries: int = MAX_RETRIES,
    timeout_seconds: int = CALL_TIMEOUT_SECONDS,
):
    client = get_client()
    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        kwargs = {"model": model, "contents": contents}
        if config_obj is not None:
            kwargs["config"] = config_obj
        future = _executor.submit(client.models.generate_content, **kwargs)
        try:
            return future.result(timeout=timeout_seconds)
        except Exception as e:
            last_exc = e
            if isinstance(e, concurrent.futures.TimeoutError):
                logger.warning(
                    "Gemini (%s) %d/%d-urinish %d soniyada javob bermadi (osilib qoldi) - "
                    "kutmasdan qayta uramiz",
                    model, attempt, max_retries, timeout_seconds,
                )
            else:
                logger.warning(
                    "Gemini (%s) %d/%d-urinishda muvaffaqiyatsiz: %s",
                    model, attempt, max_retries, e,
                )
            if attempt < max_retries:
                time.sleep(RETRY_DELAY_SECONDS)
    raise last_exc


POST_SCHEMA = {
    "type": "object",
    "properties": {
        "rubrika": {
            "type": "string",
            "enum": ["Tong", "Iqtibos", "Yangiqo'rg'on tarixidan", "Bilasizmi", "Viktorina", "Tun"],
        },
        "post_text": {"type": "string"},
        "image_prompt": {
            "type": "string",
            "description": "Ingliz tilida, rasm generatsiya modeli uchun qisqa vizual tavsif. Rasmda hech qanday matn/harf bo'lmasin.",
        },
    },
    "required": ["rubrika", "post_text", "image_prompt"],
}


def _build_prompt(idea_text: str, context_block: str, extra_facts: str, regenerate_note: str = "") -> str:
    extra_facts_block = (
        f"\nINTERNETDAN TOPILGAN QO'SHIMCHA MA'LUMOTLAR (agar mos va ishonchli bo'lsa ishlat,\n"
        f"aks holda e'tiborsiz qoldir):\n{extra_facts}\n"
        if extra_facts else ""
    )
    return f"""Sen O'zbek tilida Telegram kanali uchun professional kontent yozuvchisisan.
Loyiha: Yangiqo'rg'on tumani Ma'naviyat va ma'rifat markazi rasmiy Telegram kanali.

RUBRIKALAR JADVALI:
{RUBRIKALAR_JADVALI}

USLUB QOIDALARI:
{USLUB_QOIDALARI}

CONTEXT MANBALAR (ustuvor manba, faktlarni birinchi navbatda shundan ol):
{context_block}
{extra_facts_block}
FOYDALANUVCHI G'OYASI:
{idea_text}

{regenerate_note}

Vazifa:
1. Yuqoridagi g'oya va context'ga qarab, jadvaldagi 6 ta rubrikadan ENG MOS keladiganini tanla.
2. Shu rubrikaga mos, tayyor holda kanalga joylash mumkin bo'lgan to'liq post matnini yoz
   (sarlavha, emoji va formatlashni Telegram uslubida, oshirib yubormasdan, ishlat).
3. Post mavzusiga mos, matnsiz (harflarsiz), professional ko'rinishdagi rasm uchun ingliz tilida
   qisqa vizual tavsif (image prompt) yoz.

Javobni FAQAT berilgan JSON sxemasi bo'yicha qaytar."""


def _search_extra_facts(idea_text: str) -> str:
    """2-BOSQICH: Internetdan (Google Search grounding orqali) g'oyaga oid dolzarb,
    aniq faktlarni qidiradi. Agar bu ishlamasa (tarmoq, kvota va h.k.), botni
    to'xtatmaslik uchun bo'sh satr qaytaradi - bu holda post faqat statik context
    fayllari asosida yoziladi, hech narsa buzilmaydi."""
    try:
        response = _generate_with_retry(
            TEXT_MODEL,
            contents=(
                "Quyidagi post g'oyasi bilan bog'liq, ishonchli manbalardagi 2-4 ta aniq, "
                "dolzarb fakt, sana yoki iqtibos toping (muallif/sana kabi tafsilotlar bilan). "
                "Faqat O'zbek tilida, qisqa ro'yxat qilib yozing, boshqa hech qanday izoh "
                f"qo'shmang. Agar mos, ishonchli ma'lumot topilmasa, bo'sh javob qaytaring.\n\n"
                f"G'OYA: {idea_text}"
            ),
            config_obj=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
            ),
            max_retries=1,
            timeout_seconds=20,
        )
        return (response.text or "").strip()
    except Exception as e:
        logger.warning("Internetdan qidirishda xatolik (context'siz davom etiladi): %s", e)
        return ""


REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "approved": {"type": "boolean"},
        "feedback": {
            "type": "string",
            "description": "approved=false bo'lsa, nimani tuzatish kerakligi haqida aniq "
                            "ko'rsatma. approved=true bo'lsa, bo'sh qoldirish mumkin.",
        },
    },
    "required": ["approved", "feedback"],
}


def _review_post(data: dict, idea_text: str) -> dict:
    """4-BOSQICH: Sifat nazorati. Yozilgan postni USLUB QOIDALARI'ga va rubrikaga
    mosligiga qarab tekshiradi - AI-uslubiga o'xshab qolgan klishelarni tutib oladi.
    Bu bosqich xato bersa, postni "o'tdi" deb hisoblab, jarayonni to'xtatmaymiz."""
    prompt = f"""Sen qattiqqo'l tahririyat muharririsan. Quyidagi tayyor postni tekshir.

USLUB QOIDALARI (shularga rioya qilinishi shart):
{USLUB_QOIDALARI}

FOYDALANUVCHI G'OYASI: {idea_text}

TEKSHIRILADIGAN POST:
Rubrika: {data.get('rubrika')}
Matn: {data.get('post_text')}

Tekshir:
1. Matn sun'iy intellekt yozganiga o'xshab qolmaganmi (klishe iboralar, sun'iy/robotsimon ohang)?
2. Rubrika g'oyaga chindan ham mosmi?
3. Uzunlik va format Telegram post uchun qulaymi (oshirib yuborilmaganmi)?

Agar hammasi yaxshi bo'lsa approved=true qaytar. Aks holda approved=false va feedback'da
aniq nima tuzatish kerakligini yoz."""

    try:
        response = _generate_with_retry(
            TEXT_MODEL,
            contents=prompt,
            config_obj=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=REVIEW_SCHEMA,
            ),
            max_retries=2,
            timeout_seconds=25,
        )
        return json.loads(response.text)
    except Exception as e:
        logger.warning("Sifat nazorati bosqichida xatolik (post shundayligicha qoldiriladi): %s", e)
        return {"approved": True, "feedback": ""}


MAX_QC_ATTEMPTS = 2  # 1-yozish + kerak bo'lsa 1-qayta yozish (sifat nazorati rad etsa)


def generate_post(idea_text: str, regenerate_note: str = "") -> dict:
    """To'liq konveyer: 1) statik context, 2) internet qidiruvi, 3) yozish,
    4) sifat nazorati (kerak bo'lsa avtomatik qayta yozish)."""
    context_block = pick_relevant_context(idea_text)
    extra_facts = _search_extra_facts(idea_text)

    note = regenerate_note
    data: dict = {}
    for attempt in range(1, MAX_QC_ATTEMPTS + 1):
        prompt = _build_prompt(idea_text, context_block, extra_facts, note)
        response = _generate_with_retry(
            TEXT_MODEL,
            contents=prompt,
            config_obj=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=POST_SCHEMA,
            ),
        )
        data = json.loads(response.text)

        review = _review_post(data, idea_text)
        if review.get("approved", True):
            break

        logger.info(
            "Sifat nazorati postni rad etdi (%d/%d-urinish): %s",
            attempt, MAX_QC_ATTEMPTS, review.get("feedback"),
        )
        note = (
            f"MUHIM: oldingi variant sifat nazoratidan o'tmadi. Muharrir izohi: "
            f"\"{review.get('feedback')}\". Shu kamchiliklarni albatta tuzat."
        )

    return data


def generate_image(image_prompt: str) -> bytes:
    full_prompt = (
        f"{image_prompt}. Professional, premium look, no text or letters anywhere in the image, "
        f"clean composition, suitable as a Telegram channel post cover image."
    )
    response = _generate_with_retry(
        IMAGE_MODEL,
        contents=full_prompt,
        config_obj=types.GenerateContentConfig(response_modalities=["TEXT", "IMAGE"]),
        timeout_seconds=45,
    )
    for candidate in (response.candidates or []):
        content = getattr(candidate, "content", None)
        if content is None:
            continue
        for part in (content.parts or []):
            inline_data = getattr(part, "inline_data", None)
            if inline_data is not None and inline_data.data:
                data = inline_data.data
                if isinstance(data, str):
                    return base64.b64decode(data)
                return data
    raise RuntimeError("Gemini rasm qaytarmadi")
