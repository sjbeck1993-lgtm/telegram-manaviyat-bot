import base64
import concurrent.futures
import json
import logging
import time

from google import genai

from . import config
from .context_loader import RUBRIKALAR_JADVALI, USLUB_QOIDALARI, pick_relevant_context

logger = logging.getLogger("gemini_service")

_client: genai.Client | None = None

# Google 2026-yil avgustida eski "gemini-2.5-flash" / Models API'ni yangi foydalanuvchilar
# uchun yopib, "Interactions API" + yangi model nomlariga o'tkazdi.
# "gemini-flash-latest" - Google'ning doimo eng so'nggi barqaror Flash modeliga ishora
# qiluvchi barqaror taxallus (alias) - model raqamlari o'zgarsa ham kod buzilmaydi.
TEXT_MODEL = "gemini-flash-latest"
# MUHIM: 2026-yilda Gemini API orqali (mobil ilova emas, aynan API) HECH QANDAY rasm
# modeli endi bepul tarifda ishlamaydi - barchasi (2.5-flash-image, 3.1-flash-image,
# 3-pro-image) faqat billing (to'lov usuli) yoqilgan loyihalarda ishlaydi.
# Billing yoqilgach, eng yaxshi sifat uchun eng yangi "Nano Banana 2" modelini ishlatamiz.
IMAGE_MODEL = "gemini-3.1-flash-image"


def _check_interaction(interaction) -> None:
    if getattr(interaction, "status", None) == "failed":
        raise RuntimeError(f"Gemini xatosi: {interaction.errors}")


def get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=config.GEMINI_API_KEY)
    return _client


# MUHIM: Google'ning "Interactions API"si (ayniqsa yangi 3.x modellar bilan) hozircha
# beqaror - ba'zan vaqtinchalik 401/500/503 xato qaytaradi, keyingi urinishda esa
# xuddi shu so'rov muvaffaqiyatli o'tadi. Battari, ba'zida so'rov xato ham QAYTARMAYDI -
# oddiygina osilib qoladi (Google tomonida bir necha DAQIQAgacha). Google SDK'ning o'z
# "timeout" sozlamasi ishlamasligi tan olingan nosozlik (googleapis/python-genai#911),
# shuning uchun o'zimiz alohida thread orqali qattiq vaqt chegarasi qo'yamiz - agar
# javob CALL_TIMEOUT_SECONDS ichida kelmasa, kutib o'tirmasdan darhol qayta uramiz.
MAX_RETRIES = 3
RETRY_DELAY_SECONDS = 3
CALL_TIMEOUT_SECONDS = 30

_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4)


def _create_interaction_with_retry(
    model: str, max_retries: int = MAX_RETRIES, timeout_seconds: int = CALL_TIMEOUT_SECONDS, **kwargs
):
    client = get_client()
    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        future = _executor.submit(client.interactions.create, model=model, **kwargs)
        try:
            interaction = future.result(timeout=timeout_seconds)
            _check_interaction(interaction)
            return interaction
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
        interaction = _create_interaction_with_retry(
            TEXT_MODEL,
            max_retries=1,
            timeout_seconds=20,
            input=(
                "Quyidagi post g'oyasi bilan bog'liq, ishonchli manbalardagi 2-4 ta aniq, "
                "dolzarb fakt, sana yoki iqtibos toping (muallif/sana kabi tafsilotlar bilan). "
                "Faqat O'zbek tilida, qisqa ro'yxat qilib yozing, boshqa hech qanday izoh "
                f"qo'shmang. Agar mos, ishonchli ma'lumot topilmasa, bo'sh javob qaytaring.\n\n"
                f"G'OYA: {idea_text}"
            ),
            tools=[{"type": "google_search"}],
        )
        return (getattr(interaction, "output_text", "") or "").strip()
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
        interaction = _create_interaction_with_retry(
            TEXT_MODEL,
            max_retries=2,
            timeout_seconds=25,
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": REVIEW_SCHEMA,
            },
        )
        return json.loads(interaction.output_text)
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
        interaction = _create_interaction_with_retry(
            TEXT_MODEL,
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": POST_SCHEMA,
            },
        )
        data = json.loads(interaction.output_text)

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
    interaction = _create_interaction_with_retry(IMAGE_MODEL, timeout_seconds=45, input=full_prompt)
    if getattr(interaction, "output_image", None) is not None:
        return base64.b64decode(interaction.output_image.data)
    raise RuntimeError("Gemini rasm qaytarmadi")
