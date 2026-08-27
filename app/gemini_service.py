import json
import logging

from google import genai
from google.genai import types

from . import config
from .context_loader import RUBRIKALAR_JADVALI, USLUB_QOIDALARI, pick_relevant_context

logger = logging.getLogger("gemini_service")

_client: genai.Client | None = None


def get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=config.GEMINI_API_KEY)
    return _client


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


def _build_prompt(idea_text: str, context_block: str, regenerate_note: str = "") -> str:
    return f"""Sen O'zbek tilida Telegram kanali uchun professional kontent yozuvchisisan.
Loyiha: Yangiqo'rg'on tumani Ma'naviyat va ma'rifat markazi rasmiy Telegram kanali.

RUBRIKALAR JADVALI:
{RUBRIKALAR_JADVALI}

USLUB QOIDALARI:
{USLUB_QOIDALARI}

CONTEXT MANBALAR (ustuvor manba, faktlarni shundan ol):
{context_block}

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


def generate_post(idea_text: str, regenerate_note: str = "") -> dict:
    context_block = pick_relevant_context(idea_text)
    prompt = _build_prompt(idea_text, context_block, regenerate_note)

    client = get_client()
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=POST_SCHEMA,
            temperature=0.9 if regenerate_note else 0.7,
        ),
    )
    data = json.loads(response.text)
    return data


def generate_image(image_prompt: str) -> bytes:
    client = get_client()
    full_prompt = (
        f"{image_prompt}. Professional, premium look, no text or letters anywhere in the image, "
        f"clean composition, suitable as a Telegram channel post cover image."
    )
    response = client.models.generate_content(
        model="gemini-2.5-flash-image",
        contents=full_prompt,
    )
    for part in response.candidates[0].content.parts:
        if getattr(part, "inline_data", None) is not None:
            return part.inline_data.data
    raise RuntimeError("Gemini rasm qaytarmadi")
