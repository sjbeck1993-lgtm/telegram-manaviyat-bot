import base64
import concurrent.futures
import html
import json
import logging
import re
import time
from io import BytesIO
from pathlib import Path
 
import httpx
from google import genai
from google.genai import types
 
try:
    from PIL import Image
except ImportError:  # Pillow hali requirements.txt orqali o'rnatilmagan bo'lsa ham dastur buzilmasin
    Image = None
 
from . import config, infographic, news_service, scheduler
from .context_loader import (
    RUBRIKALAR_JADVALI, USLUB_QOIDALARI, history_photo_context, pick_history_photo,
    pick_history_source, pick_quote_source,
    pick_random_file_source, pick_relevant_context, pick_relevant_image, pick_topic_image,
)
 
_KUN_NOMLARI = ["Dushanba", "Seshanba", "Chorshanba", "Payshanba", "Juma", "Shanba", "Yakshanba"]
 
 
def _current_time_str() -> str:
    now = scheduler.now_tashkent()
    return f"{_KUN_NOMLARI[now.weekday()]}, soat {now.strftime('%H:%M')}"
 
# "Yangiqo'rg'on tarixidan" - joyning o'ziga oid rubrika, shuning uchun bu yerda
# sun'iy intellekt tomonidan "o'ylab chiqarilgan" rasm o'rniga context/images/
# papkasidagi HAQIQIY rasmlardan foydalaniladi (agar mavjud bo'lsa).
REAL_PHOTO_RUBRIKALAR = {"Yangiqo'rg'on tarixidan"}
 
# Barcha postlardagi rasmlarga qo'yiladigan logotip shu papkada kutiladi.
# GitHub'ga yuklanganda fayl nomi "logo_1.png" bo'lib qolgan - shuning uchun
# bir nechta nomni tekshiramiz, aks holda logotip jim tushib qolardi.
BRANDING_DIR = Path(__file__).resolve().parent.parent / "context" / "branding"


def _find_logo_path() -> "Path | None":
    for name in ("logo.png", "logo_1.png"):
        candidate = BRANDING_DIR / name
        if candidate.exists():
            return candidate
    pngs = sorted(BRANDING_DIR.glob("*.png")) if BRANDING_DIR.exists() else []
    return pngs[0] if pngs else None


LOGO_PATH = _find_logo_path()
 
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
# MUHIM (2-marta tuzatish): "gemini-2.5-flash" 2026-yil avgustidan boshlab yangi
# (avgustdan keyin ochilgan) hisoblar uchun butunlay o'chirilgan ekan (404 xato
# bilan tasdiqlandi). Google buning o'rniga "gemini-3.6-flash"ni tavsiya qiladi -
# bu ham xuddi shu eski, barqaror generate_content (Models API) usuli bilan
# ishlaydi, faqat model nomi yangilanadi. Rasm modeli (Nano Banana) bo'yicha
# bunday cheklov yo'q - "gemini-3.1-flash-image" barcha hisoblar uchun ochiq.
TEXT_MODEL = "gemini-3.6-flash"
# Asosiy matn modeli "503 high demand" bilan band bo'lib qolsa, boshqa "flash" modellar
# sinab ko'riladi. Modellar nomini taxmin qilmaymiz: akkauntingizga HAQIQATDA ochiq
# modellar ro'yxati Google'dan so'raladi (qarang: _text_fallbacks, /diag).
_FALLBACK_CACHE = {"at": 0.0, "models": []}
_FALLBACK_TTL_SECONDS = 3600
_FALLBACK_SKIP_WORDS = ("image", "tts", "live", "audio", "embed", "robotics", "computer-use",
                        "imagen", "veo", "learnlm", "gemma")


def _text_fallbacks() -> list:
    now = time.time()
    if _FALLBACK_CACHE["models"] and now - _FALLBACK_CACHE["at"] < _FALLBACK_TTL_SECONDS:
        return _FALLBACK_CACHE["models"]
    found = []
    try:
        for m in get_client().models.list():
            name = (getattr(m, "name", "") or "").removeprefix("models/")
            actions = getattr(m, "supported_actions", None)
            if actions is not None and "generateContent" not in actions:
                continue
            if "flash" not in name or name == TEXT_MODEL:
                continue
            if any(w in name for w in _FALLBACK_SKIP_WORDS):
                continue
            found.append(name)
    except Exception as e:
        logger.warning("Modellar ro'yxatini olib bo'lmadi: %s", e)
        return _FALLBACK_CACHE["models"]
    # barqarorlari (preview/exp emas) oldinda, yangi versiyalar oldinda; ko'pi bilan 3 ta
    found.sort(key=lambda n: (("preview" in n) or ("exp" in n), "lite" in n, _neg(n)))
    _FALLBACK_CACHE["models"] = found[:3]
    _FALLBACK_CACHE["at"] = now
    return _FALLBACK_CACHE["models"]


def _neg(name: str) -> tuple:
    """Yangi versiya (masalan 3.6 > 2.5) oldinda turishi uchun."""
    nums = tuple(-int(x) for x in re.findall(r"\d+", name)[:3])
    return nums
IMAGE_MODEL = "gemini-3.1-flash-image"  # "Nano Banana 2"
# Rasm modeli ba'zi hisoblarda faqat "-preview" nomi bilan ochiq bo'ladi.
# Birinchisi 404 bersa, keyingisi sinab ko'riladi - shunda model nomi
# sababli butun post yaratilmay qolmaydi.
IMAGE_MODEL_CANDIDATES = [IMAGE_MODEL, "gemini-3.1-flash-image-preview"]
 
 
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
# Google "503 high demand" / "429" deganda 3 soniyadan keyin qayta urish
# foyda bermaydi - band bo'lish odatda 1-2 daqiqa davom etadi. Shunday
# xatolarda urinishlar orasida kattaroq, oshib boradigan pauza qilamiz.
OVERLOAD_DELAYS_SECONDS = [10, 30, 60]


def _is_daily_quota_error(e: Exception) -> bool:
    """Bepul tarifdagi KUNLIK so'rovlar limiti tugagan (429 + "PerDay"). Bunday xatoda
    kutib, qayta urinishning foydasi yo'q - limit ertasi kuni yangilanadi."""
    text = str(e)
    return "RESOURCE_EXHAUSTED" in text and ("PerDay" in text or "per day" in text.lower())


_EXHAUSTED_UNTIL: dict = {}  # model -> limit yangilanish vaqti (time.time())
_DEFAULT_EXHAUSTED_SECONDS = 6 * 3600


def _mark_exhausted(model: str, e: Exception):
    m = re.search(r"retryDelay['\"]?:\s*['\"]?(\d+)s", str(e))
    wait = min(int(m.group(1)), 24 * 3600) if m else _DEFAULT_EXHAUSTED_SECONDS
    _EXHAUSTED_UNTIL[model] = time.time() + wait
    logger.warning("%s kunlik limiti tugagan - ~%d daqiqa ishlatilmaydi", model, wait // 60)


def _is_exhausted(model: str) -> bool:
    return _EXHAUSTED_UNTIL.get(model, 0) > time.time()


def _is_overload_error(e: Exception) -> bool:
    text = str(e)
    return any(s in text for s in ("503", "UNAVAILABLE", "high demand", "429", "overloaded"))
# Post yozish so'rovi ~20 ming belgilik context bilan ketadi - 30 soniya
# ba'zan yetmay, uchala urinish ham "timeout" bilan tugardi.
CALL_TIMEOUT_SECONDS = 60
 
_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4)
 
 
def _generate_with_retry(
    model: str,
    contents: str,
    config_obj: "types.GenerateContentConfig | None" = None,
    max_retries: int = MAX_RETRIES,
    timeout_seconds: int = CALL_TIMEOUT_SECONDS,
):
    """Matn modeli uchun: asosiy model band (503) yoki kunlik limiti tugagan (429) bo'lsa,
    akkauntdagi boshqa "flash" modellarga o'tadi (bepul tarifda har bir modelning limiti
    alohida). Boshqa modellar (rasm) uchun oddiy urinish."""
    if model != TEXT_MODEL:
        return _generate_one_model(model, contents, config_obj, max_retries, timeout_seconds)

    first_error: "Exception | None" = None
    for i, candidate in enumerate([TEXT_MODEL, *_text_fallbacks()]):
        if _is_exhausted(candidate):
            continue
        try:
            return _generate_one_model(
                candidate, contents, config_obj, max_retries if i == 0 else 1, timeout_seconds,
                patient=(i == 0), overload_waits=1 if i == 0 else None,
            )
        except Exception as e:
            first_error = first_error or e
            can_switch = (_is_overload_error(e) or _is_daily_quota_error(e)
                          or isinstance(e, concurrent.futures.TimeoutError))
            if not can_switch:
                raise
            logger.warning("%s ishlamadi (%s) - keyingi model sinab ko'riladi", candidate, str(e)[:120])
    if first_error is None:  # hamma model kunlik limitda
        first_error = RuntimeError(
            "429 RESOURCE_EXHAUSTED: barcha matn modellarining kunlik (bepul tarif) limiti tugagan, PerDay"
        )
    raise first_error


def _generate_one_model(
    model: str,
    contents: str,
    config_obj: "types.GenerateContentConfig | None" = None,
    max_retries: int = MAX_RETRIES,
    timeout_seconds: int = CALL_TIMEOUT_SECONDS,
    patient: bool = True,
    overload_waits: "int | None" = None,
):
    client = get_client()
    last_exc: Exception | None = None
    attempt = 0
    overload_count = 0
    while True:
        attempt += 1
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
                    "Gemini (%s) %d-urinish %d soniyada javob bermadi (osilib qoldi) - "
                    "kutmasdan qayta uramiz",
                    model, attempt, timeout_seconds,
                )
            else:
                logger.warning("Gemini (%s) %d-urinishda muvaffaqiyatsiz: %s", model, attempt, e)

            if _is_daily_quota_error(e):
                _mark_exhausted(model, e)
                raise last_exc

            # Google band bo'lsa - oddiy urinishlar sonidan qat'i nazar,
            # oshib boruvchi pauzalar bilan yana bir necha marta uramiz.
            max_waits = len(OVERLOAD_DELAYS_SECONDS) if overload_waits is None else overload_waits
            if patient and _is_overload_error(e) and overload_count < max_waits:
                delay = OVERLOAD_DELAYS_SECONDS[overload_count]
                overload_count += 1
                logger.info("Gemini band - %d soniyadan keyin qayta uriniladi", delay)
                time.sleep(delay)
                continue
            if attempt < max_retries and not _is_overload_error(e):
                time.sleep(RETRY_DELAY_SECONDS)
                continue
            raise last_exc
 
 
POST_SCHEMA = {
    "type": "object",
    "properties": {
        "rubrika": {
            "type": "string",
            "enum": ["Tong", "Iqtibos", "Yangiqo'rg'on tarixidan", "Soha yangiliklari", "Bilasizmi",
                     "Viktorina", "Tun"],
        },
        "post_text": {"type": "string"},
        "image_prompt": {
            "type": "string",
            "description": "Ingliz tilida, rasm generatsiya modeli uchun qisqa vizual tavsif. Rasm "
                           "AYNAN post mavzusini (qaysi joy, narsa, hunar, voqea) ko'rsatsin; joy bo'lsa - "
                           "Farg'ona vodiysi, O'zbekiston manzarasi va me'morchiligi. Aniq odam portreti "
                           "yoki yuzi yaqin plandagi shaxs bo'lmasin. Rasmda hech qanday matn/harf bo'lmasin.",
        },
    },
    "required": ["rubrika", "post_text", "image_prompt"],
}
 
 
def _build_prompt(idea_text: str, context_block: str, extra_facts: str, regenerate_note: str = "",
                  recent_block: str = "") -> str:
    extra_facts_block = (
        f"\nINTERNETDAN TOPILGAN QO'SHIMCHA MA'LUMOTLAR (agar mos va ishonchli bo'lsa ishlat,\n"
        f"aks holda e'tiborsiz qoldir):\n{extra_facts}\n"
        if extra_facts else ""
    )
    return f"""Sen O'zbek tilida Telegram kanali uchun professional kontent yozuvchisisan.
Loyiha: Yangiqo'rg'on tumani Ma'naviyat va ma'rifat markazi rasmiy Telegram kanali.
 
HOZIRGI VAQT (Toshkent): {_current_time_str()}
 
RUBRIKALAR JADVALI:
{RUBRIKALAR_JADVALI}
 
USLUB QOIDALARI:
{USLUB_QOIDALARI}
 
CONTEXT MANBALAR (ustuvor manba, faktlarni birinchi navbatda shundan ol):
{context_block}
{extra_facts_block}
{recent_block}
FOYDALANUVCHI G'OYASI:
{idea_text}
 
{regenerate_note}
 
Vazifa:
1. Rubrikani tanlashda quyidagi tartibga rioya qil:
   - Agar FOYDALANUVCHI G'OYASI aniq bir mavzu yoki rubrikani ko'rsatsa (masalan tarix,
     iqtibos, viktorina, tabrik va h.k.) - vaqtdan qat'iy nazar, ALBATTA o'sha mavzuga eng
     mos rubrikani tanla.
   - Agar g'oya umumiy, mavzusiz so'rov bo'lsa (masalan shunchaki "post yoz", "qiziqarli
     post ber", "biror narsa tayyorla" kabi), yuqoridagi HOZIRGI VAQTga qarab, jadvaldagi
     VAQT ustuniga ENG YAQIN keladigan rubrikani tanla (masalan hozir kechqurun soat 17:00
     bo'lsa, "Tun" (20:47) emas, balki "Bilasizmi" (16:57) kabi vaqtga yaqinroq rubrika
     tanlanishi kerak) - shunda post kun vaqtiga mazmunan mos keladi.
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
 
 
# 1-yozish + kerak bo'lsa qayta yozishlar (takroriy iqtibos, o'xshashlik yoki
# sifat nazorati rad etsa)
MAX_GENERATION_ATTEMPTS = 3
SIMILARITY_WINDOW = 60  # matn o'xshashligi shuncha oxirgi post bilan solishtiriladi

# Yangi post oxirgi postlardan biriga shu darajadan ko'p o'xshasa (so'zlar
# to'plami bo'yicha), u "takror" deb hisoblanadi va qayta yoziladi.
MAX_SIMILARITY = 0.35

# Foydalanuvchi g'oyasida shu so'zlardan boshqa aniq mavzu bo'lmasa, g'oya
# "umumiy" deb hisoblanadi va manba tasodifiy (ishlatilmagan) sahifadan olinadi.
_GENERIC_IDEA_WORDS = {
    "post", "tayyorla", "tayyorlang", "yoz", "yozing", "haqida", "bilan", "uchun", "bitta",
    "qiziqarli", "rubrika", "rubrikasi", "yangiqo'rg'on", "yangiqorgon", "yangiqo'rg'onning",
    "tumani", "tumanidagi", "tarix", "tarixi", "tarixidan", "tarixiy", "iqtibos", "bilasizmi",
    "viktorina", "tong", "tun", "xayrli", "kun", "uchun", "ber", "qil", "qilib", "mavzu",
}


def _plain_words(text: str) -> set:
    text = re.sub(r"<[^>]+>|#\w+|https?://\S+", " ", text or "").lower()
    return {w for w in re.findall(r"[\w'ʻ’]+", text) if len(w) > 3}


def _similarity(a: str, b: str) -> float:
    wa, wb = _plain_words(a), _plain_words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


# Iqtibos kabi qo'shtirnoq ichidagi gaplar. Iqtibos bir xil bo'lsa, atrofidagi
# matn boshqacha yozilgan bo'lsa ham post TAKROR hisoblanadi (masalan Avloniyning
# "Tarbiya biz uchun yo hayot - yo mamot..." so'zlari bir hafta ichida ikki marta
# chiqqan, so'zlar o'xshashligi esa atigi 22% edi).
_QUOTE_RE = re.compile(r"[“«„\"]([^”»“\"]{25,})[”»“\"]")


def _quote_keys(text: str) -> set:
    keys = set()
    for q in _QUOTE_RE.findall(re.sub(r"<[^>]+>", "", text or "")):
        norm = re.sub(r"[^\w]+", "", q.lower())
        if len(norm) >= 20:
            keys.add(norm[:60])
    return keys


# Mavzuni bildirmaydigan, deyarli har postda bo'ladigan hashtaglar.
_GENERIC_TAGS = {
    "yangiqorgon", "yangiqo'rg'on", "tarix", "tarixi", "iqtibos", "bilasizmi", "viktorina",
    "manaviyat", "ma'naviyat", "marifat", "ma'rifat", "namangan", "uzbekistan", "ozbekiston",
    "fakt", "qiziqarli", "tong", "tun", "xayrlitong", "xayrlitun", "rmmm", "yangiqorgontumani",
}
# Mavzu (hashtag) takrorlanishi tekshiriladigan rubrikalar - bu yerda bir xil
# qishloq/voqea haqida qayta yozish takror hisoblanadi.
_TOPIC_RUBRIKAS = {"Yangiqo'rg'on tarixidan", "Bilasizmi"}


def _topic_tags(text: str) -> set:
    return {t.lower() for t in re.findall(r"#([\w'ʻ’]+)", text or "")} - _GENERIC_TAGS


def _post_topic_words(text: str) -> set:
    """Post mavzusini bildiruvchi so'zlar: mavzuli hashtaglar + sarlavhadagi
    atoqli otlar (bosh harf bilan yozilgan, umumiy bo'lmagan so'zlar)."""
    words = set(_topic_tags(text))
    title = re.sub(r"<[^>]+>", "", text or "").strip().split("\n", 1)[0]
    for w in re.findall(r"[\w'ʻ’]+", title)[1:]:
        if w[:1].isupper() and len(w) > 3 and w.lower() not in _GENERIC_TAGS and not w.lower().startswith("yangiqo"):
            words.add(w.lower())
    return words


def _first_line(text: str) -> str:
    plain = re.sub(r"<[^>]+>", "", text or "").strip()
    return re.sub(r"\s+", " ", plain.split("\n", 1)[0])[:120]


def _same_rubrika_block(recent_posts: list, rubrika: "str | None") -> str:
    if not rubrika:
        return ""
    same = [p for p in recent_posts if p.get("rubrika") == rubrika][:30]
    if not same:
        return ""
    lines = "\n".join(f"- {_first_line(p.get('post_text'))}" for p in same)
    return (
        f"\n\"{rubrika}\" RUBRIKASIDA OLDIN YORITILGAN MAVZULAR (shu qishloq/shaxs/voqea/fakt "
        f"haqida QAYTA yozma - manbada ular tilga olinsa ham, BOSHQA mavzuni tanla):\n{lines}\n"
    )


def _used_quotes_block(recent_posts: list) -> str:
    quotes = []
    for p in recent_posts:
        for q in _QUOTE_RE.findall(re.sub(r"<[^>]+>", "", p.get("post_text") or "")):
            q = re.sub(r"\s+", " ", q).strip()
            if q not in quotes:
                quotes.append(q)
    if not quotes:
        return ""
    lines = "\n".join(f"- {q[:160]}" for q in quotes[:60])
    return (
        "\nKANALDA ALLAQACHON ISHLATILGAN IQTIBOSLAR (bularning HECH BIRINI qayta "
        f"ishlatma, boshqa iqtibos tanla):\n{lines}\n"
    )


def _is_generic_idea(idea_text: str) -> bool:
    words = {w.strip(".,!?:;\"'").lower() for w in idea_text.split()}
    return not {w for w in words if len(w) > 2} - _GENERIC_IDEA_WORDS


def _detect_rubrika(idea_text: str) -> "str | None":
    t = idea_text.lower()
    if "tarix" in t and ("yangiqo" in t or "qishloq" in t or "mahalla" in t):
        return "Yangiqo'rg'on tarixidan"
    if "iqtibos" in t:
        return "Iqtibos"
    if "bilasizmi" in t:
        return "Bilasizmi"
    if "yangilik" in t:
        return NEWS_RUBRIKA
    return None


HISTORY_RUBRIKA = "Yangiqo'rg'on tarixidan"
NEWS_RUBRIKA = "Soha yangiliklari"
# Bu rubrikalarga internetdan qo'shimcha fakt qidirish shart emas - har kuni 3 ta so'rov tejaladi
# (bepul tarifda kuniga atigi 20 ta so'rov bor).
NO_SEARCH_RUBRIKAS = {"Tong", "Iqtibos", "Tun"}

NEWS_POST_INSTRUCTION = """
YANGILIK POSTI (MUHIM): yuqoridagi CONTEXT - haqiqiy yangilik maqolasi. Rubrika:
"Soha yangiliklari".
- Yangilikni O'Z SO'ZLARING bilan, qisqa va aniq qilib qayta yoz: maqoladan gaplarni
  AYNAN KO'CHIRMA, tartibi va ifodasini o'zgartir.
- Faqat maqoladagi faktlardan foydalan. Sana, raqam, ism va lavozimni o'zgartirma, o'zingdan
  fakt qo'shma, o'z fikringni yoki baho berma - neytral, rasmiy-xabar ohangida yoz.
- RAQAMLARNI maqolada qanday yozilgan bo'lsa, AYNAN SHUNDAY ko'chir. Maqolada yo'q raqamni,
  foizni yoki sanani HECH QACHON yozma. Ishonching komil bo'lmagan raqamni umuman keltirma.
- Siyosiy baho, siyosatchilarga munosabat yoki partiyaviy fikr bildirma. Maqolada bo'lmagan
  "yaqin orada", "tez kunda" kabi va'dalarni yozma.
- Sarlavhani 📰 bilan boshla, 2-3 qisqa abzats, eng muhim joylarni <b>qalin</b> qil.
- Oxirida 2-3 hashtag qo'y. Kanalda izoh (comment) YO'Q: "izohda yozing", "fikringizni qoldiring" deb so'rama.
- "Manba" qatorini O'ZING YOZMA - u keyin avtomatik qo'shiladi.
- Post matni (hashtaglar bilan) 650 belgidan OSHMASIN.
- image_prompt maydoniga yangilik mavzusiga mos, odam yuzi yaqin planda bo'lmagan, matnsiz
  rasmning qisqa inglizcha tavsifini yoz.
"""

# Rasm yaratib bo'lmaganda (Google hisobi, tarmoq...) tayyorlangan zaxira rasmning belgisi:
# bunday post kanalga o'zi chiqmaydi, adminga ogohlantirish bilan yuboriladi.
FALLBACK_IMAGE_REF = "fallback"

PHOTO_POST_INSTRUCTION = """
SURATLI POST (MUHIM): ushbu so'rovga Yangiqo'rg'onnoma kitobidan olingan HAQIQIY SURAT
biriktirilgan va post aynan shu surat bilan kanalga chiqadi. Suratga diqqat bilan qara:
- Post AYNAN suratda ko'rinayotgan narsa haqida bo'lsin (tog', qadimiy tepalik, buloq,
  ariq, qazishma, sopol idish, qabr toshi, xarita va h.k.). Suratda yo'q narsani
  suratdagidek tasvirlama.
- Faktlarni FAQAT yuqoridagi CONTEXT (kitob sahifalari) dan ol. Suratdagi joy yoki
  buyumning aniq nomi kitobda yoki surat izohida tasdiqlanmasa, aniq nom berma - masalan
  "tumanimizdagi qadimiy tepaliklardan biri" kabi umumiy, lekin to'g'ri yoz.
- Suratdagi odamlarni nomlama va ular haqida taxmin qilma.
- Rubrika: "Yangiqo'rg'on tarixidan".
- image_prompt maydoniga suratning qisqa inglizcha tavsifini yoz (rasm generatsiya qilinmaydi).
"""


def _wants_book_photo(idea_text: str, rubrika_hint: "str | None") -> bool:
    """Rejadagi tarix posti yoki admin "kitobdan rasmli post" so'rasa - surat
    asosida post yoziladi."""
    if rubrika_hint == HISTORY_RUBRIKA:
        return True
    t = idea_text.lower()
    return ("rasm" in t or "surat" in t) and ("kitob" in t or "tarix" in t)


def _pick_context(idea_text: str, rubrika_hint: "str | None", used_refs: set) -> tuple:
    """(context_block, source_ref, source_page) qaytaradi. Rejadagi va umumiy
    g'oyalarda har safar hali ishlatilmagan manba olinadi; aniq mavzuli
    g'oyalarda (masalan "Navkent tarixi") kalit so'z bo'yicha qidiruv."""
    hint = rubrika_hint or _detect_rubrika(idea_text)
    generic = rubrika_hint is not None or _is_generic_idea(idea_text)
    history_quiz = hint == "Viktorina" and "tarix" in idea_text.lower()
    if (hint == "Yangiqo'rg'on tarixidan" or history_quiz) and generic:
        picked = pick_history_source(used_refs)
        if picked:
            return picked[1], picked[0], picked[2]
    if hint == "Iqtibos" and generic:
        picked = pick_quote_source(used_refs)
        if picked:
            return picked[1], picked[0], None
    if hint == "Bilasizmi" and generic:
        picked = pick_random_file_source(used_refs)
        if picked:
            return picked[1], picked[0], None
    return pick_relevant_context(idea_text), None, None


def _recent_block(recent_posts: list) -> str:
    if not recent_posts:
        return ""
    lines = []
    for p in recent_posts[:15]:
        text = re.sub(r"<[^>]+>", "", p.get("post_text") or "")
        text = re.sub(r"\s+", " ", text).strip()[:140]
        lines.append(f"- [{p.get('rubrika')}] {text}")
    return (
        "\nKANALDA YAQINDA CHIQQAN POSTLAR (bularni TAKRORLAMA - boshqa mavzu, boshqa fakt, "
        "boshqa boshlanish (hook) va boshqa yakuniy savol tanla; bir xil iboralarni ishlatma):\n"
        + "\n".join(lines) + "\n"
    )


def generate_post(idea_text: str, regenerate_note: str = "", rubrika_hint: "str | None" = None,
                  recent_posts: "list | None" = None, used_image_refs: "set | None" = None) -> dict:
    """To'liq konveyer: 1) takrorlanmaydigan manba tanlash, 2) internet qidiruvi,
    3) yozish, 4) sifat nazorati, 5) oldingi postlarga o'xshashlik tekshiruvi
    (kerak bo'lsa avtomatik qayta yozish)."""
    recent_posts = recent_posts or []
    used_refs = {p["source_ref"] for p in recent_posts if p.get("source_ref")}
    photo = None
    news = None
    if (rubrika_hint or _detect_rubrika(idea_text)) == NEWS_RUBRIKA:
        news = news_service.pick_news(used_refs, recent=news_service.recent_sources(recent_posts))  # topilmasa NoNewsError
        rubrika_hint = NEWS_RUBRIKA
    elif _wants_book_photo(idea_text, rubrika_hint):
        recent_order = [p["image_ref"] for p in recent_posts if p.get("image_ref")]
        photo = pick_history_photo(used_image_refs or set(), recent_order)
        if photo is None:
            logger.info("Tarixiy kitob suratlari topilmadi - matnli post yoziladi")
    news_limit = 0
    if news is not None:
        # Manba qatori va kanal havolasi postning oxirida turadi - ular qirqilib ketmasligi uchun
        # asosiy matnga (HTML teglari bilan) beriladigan joy oldindan hisoblanadi.
        news_limit = MAX_TOTAL_CAPTION_LEN - _cta_len() - len(news_service.source_line(news)) - 2
        context_block = news_service.format_context(news)
        source_ref, source_page = news["ref"], None
        extra_facts = ""
    elif photo is not None:
        context_block = history_photo_context(photo[1])
        source_ref, source_page = f"photo:{photo[1]}", None
        extra_facts = ""
        rubrika_hint = HISTORY_RUBRIKA
    else:
        context_block, source_ref, source_page = _pick_context(idea_text, rubrika_hint, used_refs)
        extra_facts = "" if rubrika_hint in NO_SEARCH_RUBRIKAS else _search_extra_facts(idea_text)
    hint_for_block = rubrika_hint or _detect_rubrika(idea_text)
    recent_block = (
        _recent_block(recent_posts)
        + _same_rubrika_block(recent_posts, hint_for_block)
        + _used_quotes_block(recent_posts)
    )
    used_quote_keys = set().union(*(_quote_keys(p.get("post_text") or "") for p in recent_posts))
    # Matn o'xshashligi faqat yaqin postlar bilan solishtiriladi; ishlatilgan
    # manba va iqtiboslar esa uzoqroq tarix (bir necha oy) bo'yicha tekshiriladi.
    similarity_posts = recent_posts[:SIMILARITY_WINDOW]

    note = regenerate_note
    data: dict = {}
    for attempt in range(1, MAX_GENERATION_ATTEMPTS + 1):
        prompt = _build_prompt(idea_text, context_block, extra_facts, note, recent_block)
        contents = prompt
        if news is not None:
            contents = prompt + NEWS_POST_INSTRUCTION + (
                f"- Birinchi yoki ikkinchi gapda manbani ko'rsat: «{news['source']} xabariga ko'ra» "
                f"yoki «{news['source']} yozishicha» (aynan shu nom bilan).\n"
                f"- QAT'IY CHEKLOV: post matni HTML teglari va hashtaglar bilan birga {news_limit} "
                f"belgidan OSHMASIN (yuqoridagi 650 o'rniga shu chegara amal qiladi).\n"
            )
        elif photo is not None:
            contents = [
                types.Part.from_bytes(data=photo[0], mime_type="image/jpeg"),
                prompt + PHOTO_POST_INSTRUCTION,
            ]
        response = _generate_with_retry(
            TEXT_MODEL,
            contents=contents,
            config_obj=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=POST_SCHEMA,
            ),
        )
        data = json.loads(response.text)

        if news is not None:
            # Sarlavhadagi raqam ham manbaning o'zi (ba'zi saytlarda sana faqat sarlavhada bo'ladi).
            source_text = f"{news.get('title', '')} {news.get('summary', '')} {news['text']}"
            bad_numbers = news_service.unsupported_numbers(data["post_text"], source_text)
            if bad_numbers:
                if attempt == MAX_GENERATION_ATTEMPTS:
                    raise RuntimeError(
                        "Yangilik postidagi raqamlar manba maqolada tasdiqlanmadi: " + ", ".join(bad_numbers)
                    )
                logger.info("Yangilik postida manbada yo'q raqamlar: %s - qayta yoziladi", bad_numbers)
                note = (
                    f"MUHIM: oldingi variantdagi {', '.join(bad_numbers)} raqam(lar)i manba maqolada YO'Q. "
                    f"Faqat maqolada bor raqamlarni aynan shunday yoz, qolganini olib tashla."
                )
                continue
            if len(data["post_text"]) > news_limit:
                if attempt < MAX_GENERATION_ATTEMPTS:
                    logger.info("Yangilik posti uzun (%d > %d) - qisqartirib qayta yoziladi", len(data["post_text"]), news_limit)
                    note = (
                        f"MUHIM: oldingi variant juda uzun ({len(data['post_text'])} belgi). "
                        f"HTML teglari va hashtaglar bilan birga {news_limit} belgidan OSHMASIN: "
                        f"faqat eng muhim faktlarni qoldir."
                    )
                    continue
                data["post_text"] = _trim_html(data["post_text"], news_limit)

        repeated_quotes = _quote_keys(data["post_text"]) & used_quote_keys
        if repeated_quotes:
            if attempt == MAX_GENERATION_ATTEMPTS:
                raise RuntimeError("AI kanalda allaqachon chiqqan iqtibosni qayta tanlayverdi")
            logger.info("Post kanalda allaqachon chiqqan iqtibosni ishlatdi - qayta yoziladi")
            note = (
                "MUHIM: oldingi variantdagi iqtibos kanalda ALLAQACHON chiqqan. Butunlay boshqa "
                "iqtibos (boshqa gap) tanla va post mavzusini ham o'zgartir."
            )
            continue

        same_rubrika = [p for p in recent_posts if p.get("rubrika") == data.get("rubrika")]
        # Suratli postda yangilikni suratning o'zi kafolatlaydi (yaqinda ishlatilgan
        # suratlar qayta olinmaydi); ikki xil tepalik surati bir xil #QadimiyTepa
        # hashtagini olishi mumkin - shuning uchun hashtag tekshiruvi bu yerda yo'q.
        if data.get("rubrika") in _TOPIC_RUBRIKAS and photo is None:
            repeated_topic = next(
                (p for p in same_rubrika if _topic_tags(p.get("post_text")) & _topic_tags(data["post_text"])),
                None,
            )
            if repeated_topic is not None:
                tags = ", ".join("#" + t for t in _topic_tags(data["post_text"]) & _topic_tags(repeated_topic["post_text"]))
                if attempt == MAX_GENERATION_ATTEMPTS:
                    raise RuntimeError(f"AI kanalda allaqachon yoritilgan mavzuni ({tags}) qayta tanlayverdi")
                logger.info("Mavzu takrorlandi (%s) - qayta yoziladi", tags)
                note = (
                    f"MUHIM: {tags} mavzusi bu rubrikada ALLAQACHON yoritilgan "
                    f"(\"{_first_line(repeated_topic['post_text'])}\"). Manbadagi BOSHQA "
                    f"qishloq, shaxs yoki voqeani tanlab, butunlay yangi mavzuda yoz."
                )
                continue

        compare_with = similarity_posts + [p for p in same_rubrika if p not in similarity_posts]
        similar = max(compare_with, key=lambda p: _similarity(data["post_text"], p.get("post_text") or ""),
                      default=None)
        score = _similarity(data["post_text"], similar.get("post_text") or "") if similar else 0.0
        if score > MAX_SIMILARITY and attempt < MAX_GENERATION_ATTEMPTS:
            logger.info("Post oldingisiga juda o'xshash (%.2f) - qayta yoziladi", score)
            note = (
                f"MUHIM: oldingi variant kanalda allaqachon chiqqan postga juda o'xshab qoldi "
                f"(\"{(similar.get('post_text') or '')[:200]}\"). Butunlay boshqa fakt, boshqa "
                f"burchak va boshqa so'zlar bilan yoz."
            )
            continue

        review = _review_post(data, idea_text)
        if review.get("approved", True):
            break

        logger.info(
            "Sifat nazorati postni rad etdi (%d/%d-urinish): %s",
            attempt, MAX_GENERATION_ATTEMPTS, review.get("feedback"),
        )
        note = (
            f"MUHIM: oldingi variant sifat nazoratidan o'tmadi. Muharrir izohi: "
            f"\"{review.get('feedback')}\". Shu kamchiliklarni albatta tuzat."
        )

    data["source_ref"] = source_ref
    data["source_page"] = source_page
    if photo is not None:
        data["rubrika"] = HISTORY_RUBRIKA
        data["photo_bytes"], data["photo_ref"] = photo
    if news is not None:
        data["rubrika"] = NEWS_RUBRIKA
        # Manba qatorini AI'ga yozdirmaymiz - havola va nom doim to'g'ri bo'lsin.
        data["post_text"] = data["post_text"].rstrip() + "\n\n" + news_service.source_line(news)
        if news.get("image_bytes"):
            data["photo_bytes"] = news["image_bytes"]
            data["photo_ref"] = "newsimg:" + news["ref"][5:]

    # Sifat nazoratidan o'tgan "toza" matnga endi doim bir xil, ishonchli kanal
    # havolasini qo'shamiz - buni AI'ga yozdirmaymiz, chunki u har safar boshqacha
    # yozishi yoki havolani noto'g'ri keltirishi mumkin.
    # Rasm tanlashda AI yozgan TO'LIQ POST MATNI ishlatiladi (qisqa buyruq emas).
    data["image_search_text"] = data["post_text"]
    data["post_text"] = _append_channel_cta(data["post_text"])
    return data
 
 
# Telegram caption chegarasi 1024. Bu yerda ancha ehtiyotkor (900) chegara
# qo'yilgan - chunki admin preview xabarida post_text oldiga yana
# "<b>Rubrika:</b> ...\n\n" prefiksi ham qo'shiladi (main.py'da), shuning
# uchun bo'sh joy qoldirish kerak.
MAX_TOTAL_CAPTION_LEN = 900
 
 
def _cta_len() -> int:
    """Postga qo'shiladigan kanal havolasi (CTA) uzunligi."""
    return len(_append_channel_cta(""))


def _trim_html(text: str, limit: int) -> str:
    """Matnni abzats yoki gap chegarasida qisqartiradi va ochiq teglarni yopadi."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in ("\n\n", ". ", "! ", "? "):
        i = cut.rfind(sep)
        if i >= limit * 0.5:
            cut = cut[: i + (0 if sep == "\n\n" else 1)]
            break
    cut = cut.rstrip()
    for tag in ("tg-spoiler", "blockquote", "b"):
        opens, closes = cut.count(f"<{tag}>"), cut.count(f"</{tag}>")
        if opens > closes:
            cut += f"</{tag}>" * (opens - closes)
    return cut


def _append_channel_cta(post_text: str) -> str:
    """Post matni oxiriga doimiy, ishonchli kanal havolasini qo'shadi.
 
    MUHIM: agar AI (yangi qalin/iqtibos/hashtag talablari tufayli) ko'rsatilgan
    700-800 belgidan uzunroq matn yozib qo'ysa-yu, buni shu yerda hisobga
    olmasak, main.py'dagi _safe_caption umumiy matnni oxiridan qisqartirar edi -
    natijada aynan ENG MUHIM qism, ya'ni kanal HAVOLASI, qirqilib tashlanib
    qolardi (bu haqiqatda sodir bo'lgan xato). Shuning uchun bu yerda, CTA
    qo'shishdan OLDIN, asosiy matnga kerak bo'lsa joy bo'shatiladi - shunda
    havola HECH QACHON qirqilmaydi."""
    channel_username = (config.TELEGRAM_CHANNEL or "").lstrip("@")
    if not channel_username:
        return post_text
    link = f"https://t.me/{channel_username}"
    cta = f"\n\n📢 Har kuni shunday qiziqarli va foydali postlar - kanalimizga qo'shiling: {link}"
 
    max_body_len = MAX_TOTAL_CAPTION_LEN - len(cta)
    if len(post_text) > max_body_len:
        post_text = post_text[:max_body_len].rstrip()
        # HTML teglari (<b>, <blockquote>) yarim qirqilib qolmasligi uchun yopamiz
        for tag in ("tg-spoiler", "blockquote", "b"):
            opens = post_text.count(f"<{tag}>")
            closes = post_text.count(f"</{tag}>")
            if opens > closes:
                post_text += f"</{tag}>" * (opens - closes)
 
    return post_text.rstrip() + cta
 
 
def generate_image(image_prompt: str) -> bytes:
    full_prompt = (
        f"{image_prompt}. Professional, premium look, no text or letters anywhere in the image, "
        f"clean composition, suitable as a Telegram channel post cover image."
    )
    last_exc: Exception = RuntimeError("Gemini rasm qaytarmadi")
    for model in IMAGE_MODEL_CANDIDATES:
        try:
            response = _generate_with_retry(
                model,
                contents=full_prompt,
                config_obj=types.GenerateContentConfig(response_modalities=["TEXT", "IMAGE"]),
                max_retries=2,
                timeout_seconds=60,
            )
        except Exception as e:
            logger.warning("Rasm modeli (%s) ishlamadi: %s", model, e)
            last_exc = e
            continue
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
        last_exc = RuntimeError(f"Gemini ({model}) rasm qaytarmadi")
    raise last_exc
 
 
def _add_logo_watermark(image_bytes: bytes) -> bytes:
    """Har bir post rasmiga (AI generatsiya qilingan bo'lsimi, haqiqiy rasm
    bo'lsimi - farqi yo'q) o'ng-pastki burchakka logotipni qo'yadi. Logotip
    fayli (context/branding/logo.png) hali yuklanmagan bo'lsa yoki Pillow
    kutubxonasi o'rnatilmagan bo'lsa, rasm logotipsiz, o'zgarishsiz qaytadi -
    bu holat botni to'xtatib qo'ymaydi."""
    if Image is None or LOGO_PATH is None or not LOGO_PATH.exists():
        return image_bytes
    try:
        base = Image.open(BytesIO(image_bytes)).convert("RGBA")
        logo = Image.open(LOGO_PATH).convert("RGBA")
 
        logo_width = max(1, int(base.width * 0.16))
        logo_height = max(1, int(logo.height * (logo_width / logo.width)))
        logo = logo.resize((logo_width, logo_height), Image.LANCZOS)
 
        margin = int(base.width * 0.03)
        position = (base.width - logo_width - margin, base.height - logo_height - margin)
 
        base.alpha_composite(logo, dest=position)
 
        output = BytesIO()
        base.convert("RGB").save(output, format="JPEG", quality=92)
        return output.getvalue()
    except Exception:
        logger.warning("Logotipni rasmga qo'yishda xatolik, logotipsiz davom etiladi", exc_info=True)
        return image_bytes
 
 
def _build_web_search_query(search_text: str) -> str:
    """Post matnidan internet-qidiruv uchun qisqa so'rov tuzadi - avval bosh
    harfli (atoqli) so'zlarni ustuvor oladi (joy/shaxs nomlari ko'pincha aynan
    shular), yetarli topilmasa oddiy so'zlarga qaytadi."""
    words = [w.strip(".,;:!?\"'()«»") for w in search_text.split()]
    words = [w for w in words if w]
    proper_nouns = [w for w in words if w[:1].isupper() and len(w) > 2]
    chosen = list(dict.fromkeys(proper_nouns))[:6] if len(proper_nouns) >= 2 else words[:8]
    query = " ".join(chosen)
    return f"{query} tarixiy foto".strip()
 
 
def _search_web_image(query: str) -> "bytes | None":
    """2-BOSQICH: mahalliy context/images/ papkasida rasm topilmasa, Google
    Custom Search (Image) API orqali internetdan izlaydi. Mualliflik huquqi
    xavfini kamaytirish uchun FAQAT qayta ishlatish huquqi ochiq (Creative
    Commons/jamoat mulki) deb belgilangan rasmlar bilan cheklanadi - va,
    eng muhimi, har bir post baribir avtomatik joylanishdan oldin adminlarga
    ko'rib chiqish uchun yuboriladi (Bekor qilish/Qayta yaratish tugmalari
    bilan), shuning uchun mos kelmagan rasm avtomatik e'lon qilinmaydi.
 
    API kalitlar (GOOGLE_SEARCH_API_KEY/GOOGLE_CSE_ID) hali sozlanmagan bo'lsa,
    bu funksiya jim o'tkazib yuboriladi (bot buzilmaydi) - keyingi bosqichga
    (infografika) o'tiladi."""
    if not config.GOOGLE_SEARCH_API_KEY or not config.GOOGLE_CSE_ID or Image is None:
        return None
    try:
        resp = httpx.get(
            "https://www.googleapis.com/customsearch/v1",
            params={
                "key": config.GOOGLE_SEARCH_API_KEY,
                "cx": config.GOOGLE_CSE_ID,
                "q": query,
                "searchType": "image",
                "num": 5,
                "rights": "cc_publicdomain|cc_attribute|cc_sharealike",
                "safe": "active",
            },
            timeout=15,
        )
        resp.raise_for_status()
        items = resp.json().get("items", [])
        for item in items:
            image_url = item.get("link")
            if not image_url:
                continue
            try:
                img_resp = httpx.get(image_url, timeout=10, follow_redirects=True)
                if img_resp.status_code != 200:
                    continue
                content = img_resp.content
                test_img = Image.open(BytesIO(content))
                test_img.load()
                if test_img.width < 300 or test_img.height < 300:
                    continue
                return content
            except Exception:
                continue
    except Exception as e:
        logger.warning("Internetdan rasm qidirishda xatolik (keyingi bosqichga o'tiladi): %s", e)
    return None
 
 
INFOGRAPHIC_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": "Infografika uchun juda qisqa (3-6 so'z), diqqat tortadigan sarlavha, lotin yozuvida.",
        },
        "facts": {
            "type": "array",
            "items": {"type": "string"},
            "description": "2 dan 4 gacha juda qisqa (60 belgidan oshmasin) fakt/sana/raqam - "
                            "to'liq gap emas, infografika uchun qisqartirilgan ibora shaklida.",
        },
    },
    "required": ["title", "facts"],
}
 
 
def _get_infographic_facts(search_text: str) -> "dict | None":
    try:
        response = _generate_with_retry(
            TEXT_MODEL,
            contents=(
                "Quyidagi post matnidan infografika uchun eng muhim 2-4 ta qisqa fakt/sana/"
                "raqamni va juda qisqa (3-6 so'zli) sarlavhani ajratib ol. Har bir fakt "
                "60 belgidan oshmasligi va to'liq gap emas, qisqa ibora bo'lishi kerak.\n\n"
                f"POST MATNI:\n{search_text}"
            ),
            config_obj=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=INFOGRAPHIC_SCHEMA,
            ),
            max_retries=2,
            timeout_seconds=20,
        )
        data = json.loads(response.text)
        if data.get("title") and data.get("facts"):
            return data
    except Exception as e:
        logger.warning("Infografika uchun fakt ajratishda xatolik: %s", e)
    return None
 
 
def _try_infographic(search_text: str) -> "bytes | None":
    """3-BOSQICH: internetdan ham rasm topilmasa, postdagi faktlar asosida
    o'zimiz (Pillow bilan, AI'siz) infografika chizamiz - qarang: infographic.py."""
    data = _get_infographic_facts(search_text)
    if not data:
        return None
    try:
        return infographic.render_infographic(data["title"], data["facts"])
    except Exception:
        logger.warning("Infografika chizishda xatolik", exc_info=True)
        return None
 
 
# AI rasm pulli: bu rubrikalarga AI o'rniga dasturiy chizilgan matnli karta qo'yiladi (xarajat 0).
TEXT_CARD_RUBRIKAS = {"Iqtibos", "Viktorina", "Tun"}


def _make_text_card(rubrika: str, post_text: str) -> "bytes | None":
    """Iqtibos uchun iqtibosning o'zi, Viktorina uchun sarlavhali karta. Xato bo'lsa None."""
    try:
        if rubrika == "Viktorina":
            return infographic.render_title_card("Viktorina", "Javoblar postning ichida")
        if rubrika == "Iqtibos":
            m = re.search(r"<blockquote[^>]*>(.*?)</blockquote>", post_text, re.S | re.I)
            if m:
                quote = re.sub(r"<[^>]+>", " ", m.group(1))
                rest = post_text[m.end():]
            else:
                paragraphs = [re.sub(r"<[^>]+>", " ", x) for x in post_text.split("\n\n")]
                paragraphs = [x for x in paragraphs if x.strip()]
                quote = max(paragraphs[:4], key=len) if paragraphs else ""
                rest = ""
            quote = html.unescape(re.sub(r"\s+", " ", quote)).strip().strip("\u201c\u201d\"«»")
            if len(quote) < 15:
                return None
            author = ""
            am = re.search(r"[\u2014\u2013-]\s*([^\n<]{3,70})", rest or post_text[-300:])
            if am:
                author = html.unescape(re.sub(r"<[^>]+>", "", am.group(1))).strip(" .")
            return infographic.render_quote_card(quote[:420], author)
    except Exception:
        logger.warning("Matnli karta chizilmadi - AI rasmga o'tiladi", exc_info=True)
    return None


def get_post_image(rubrika: str, search_text: str, image_prompt: str,
                   source_page: "int | None" = None,
                   used_image_refs: "set | None" = None) -> "tuple[bytes, str | None]":
    """Post uchun rasmni tanlaydi va (rasm, image_ref) qaytaradi. Joyga oid
    rubrikalarda ("Yangiqo'rg'on tarixidan"):
      1) post yozilgan Yangiqo'rg'onnoma SAHIFASIDAGI haqiqiy rasm;
      2) bo'lmasa - tavsifi post matniga aniq mos keladigan haqiqiy rasm;
      3) internetdan (qayta ishlatish huquqi ochiq) haqiqiy rasm;
      4) postdagi faktlar asosida chizilgan infografika;
      5) oxirida - AI orqali tematik rasm.
    Yaqinda ishlatilgan rasmlar qayta tanlanmaydi (used_image_refs)."""
    used = used_image_refs or set()
    if rubrika in TEXT_CARD_RUBRIKAS:
        card = _make_text_card(rubrika, search_text)
        if card is not None:
            logger.info("'%s' rubrikasi uchun matnli karta chizildi (AI rasm ishlatilmadi)", rubrika)
            return _add_logo_watermark(card), None
    if rubrika in REAL_PHOTO_RUBRIKALAR:
        # Kitobdagi surat faqat post MAVZUSI (hashtag yoki sarlavhadagi atoqli
        # ot, masalan "Nanay") surat turgan sahifada tilga olingan bo'lsa olinadi.
        real = pick_topic_image(_post_topic_words(search_text), source_page, used)
        if real is None:
            real = pick_relevant_image(search_text, used)
        if real is not None:
            logger.info("'%s' rubrikasi uchun haqiqiy rasm: %s", rubrika, real[1])
            return _add_logo_watermark(real[0]), real[1]

        query = _build_web_search_query(search_text)
        web_photo = _search_web_image(query)
        if web_photo is not None:
            logger.info("'%s' rubrikasi uchun internetdan rasm topildi: %s", rubrika, query)
            return _add_logo_watermark(web_photo), None

        # Infografika (yashil fonda matn) bu yerda ataylab ishlatilmaydi - u
        # faqat AI rasm ham ishlamay qolgandagi oxirgi zaxira.
        logger.info("'%s' rubrikasi uchun hech qanday manba topilmadi - AI orqali generatsiya qilinadi", rubrika)
    try:
        return _add_logo_watermark(generate_image(image_prompt)), None
    except Exception:
        # AI rasm bera olmasa ham post yo'qolmasin: avval infografika, u ham
        # bo'lmasa - brend ranglaridagi oddiy sarlavhali rasm.
        logger.exception("AI rasm generatsiyasi muvaffaqiyatsiz - zaxira rasmga o'tiladi")
        info_bytes = _try_infographic(search_text)
        if info_bytes is not None:
            return _add_logo_watermark(info_bytes), FALLBACK_IMAGE_REF
        return _add_logo_watermark(infographic.render_infographic(rubrika, [])), FALLBACK_IMAGE_REF


def diagnose(run_text_test: bool = False) -> dict:
    """/diag uchun: matn va rasm modellari shu API kaliti bilan ochiqmi-yo'qmi
    tekshiradi (rasm yaratmaydi - pul sarflamaydi)."""
    result = {}
    client = get_client()
    result["zaxira_matn_modellari"] = _text_fallbacks() or "topilmadi"
    for model in [TEXT_MODEL, *IMAGE_MODEL_CANDIDATES]:
        try:
            client.models.get(model=model)
            result[model] = "ok"
        except Exception as e:
            result[model] = f"XATO: {e}"
    result["kunlik_limiti_tugagan_modellar"] = {
        m: f"~{int((t - time.time()) // 60)} daqiqadan keyin yangilanadi"
        for m, t in _EXHAUSTED_UNTIL.items() if t > time.time()
    } or "yo'q"
    if run_text_test:  # 1 ta so'rov sarflaydi - faqat /diag/<kod>?test=1 da
        try:
            r = _generate_with_retry(TEXT_MODEL, contents="Faqat 'ok' deb javob ber.", max_retries=1)
            result["text_test"] = (r.text or "").strip()[:50] or "bo'sh javob"
        except Exception as e:
            result["text_test"] = f"XATO: {str(e)[:300]}"
    else:
        result["text_test"] = "o'tkazib yuborildi (so'rov sarflamaslik uchun); sinash: ?test=1"
    return result
