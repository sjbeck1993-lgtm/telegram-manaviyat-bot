"""
"Soha yangiliklari" rubrikasi uchun yangilik manbasi.

Ishlash tartibi:
1. Ishonchli O'zbekiston yangilik saytlarining RSS lentalari o'qiladi (ro'yxat
   NEWS_FEEDS muhit o'zgaruvchisi orqali almashtirilishi mumkin).
2. Faqat oxirgi MAX_AGE_DAYS kun ichidagi va bizning sohaga (ta'lim,
   ma'naviyat-ma'rifat, madaniyat, tarix, yoshlar, oila, mahalla...) oid
   yangiliklar qoldiriladi; jinoyat/halokat kabi mavzular tashlab yuboriladi.
3. Kanalda allaqachon chiqqan yangilik (havola bo'yicha) qayta olinmaydi.
4. Tanlangan yangilikning matni va (agar ruxsat berilgan bo'lsa) suratini
   sahifadan olamiz - Gemini uni O'Z SO'ZLARI bilan qisqa postga aylantiradi
   va oxirida manba ko'rsatiladi.

Hech narsa topilmasa NoNewsError ko'tariladi - bot sifatsiz post chiqarmaydi.
"""
import hashlib
import html
import logging
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from io import BytesIO
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import httpx

from . import config
from .context_loader import _norm_latin

try:
    from PIL import Image
except ImportError:
    Image = None

logger = logging.getLogger("news_service")

# MUHIM: bu manzillarni dasturchi tomondan jonli tekshirib bo'lmadi (tarmoq
# cheklovi) - shuning uchun ular ishlamasa, Render'da NEWS_FEEDS o'zgaruvchisiga
# vergul bilan ajratilgan o'zingizning RSS manzillaringizni yozing. Qaysi lenta
# ishlayotganini /diag/<CRON_SECRET> sahifasida ko'rasiz.
DEFAULT_FEEDS = [
    "https://kun.uz/news/rss",
    "https://daryo.uz/feed",
    "https://www.gazeta.uz/uz/rss/",
]

MAX_AGE_DAYS = 3
FETCH_TIMEOUT = 12
USER_AGENT = "Mozilla/5.0 (compatible; RMMMYangiqorgonBot/1.0)"

# Sohaga oid kalit o'zaklar (lotin, apostrofsiz; so'z BOSHIDAN qidiriladi). Kirill
# matn ham avtomatik lotinga o'giriladi (qarang: context_loader._norm_latin).
# KUCHLI so'zlar - yangilik shu so'zlardan kamida bittasini o'z ichiga olishi SHART.
STRONG_STEMS = [
    "talim", "maktab", "oqituvchi", "oqitish", "oquvchi", "talaba", "universitet", "oliygoh",
    "bogcha", "tarbiya", "olimpiad", "matematika", "kitob", "kutubxona", "adabiyot", "shoir",
    "yozuvchi", "madaniyat", "sanat", "teatr", "muzey", "tarixiy", "arxeolog", "qadriyat",
    "bayram", "navroz", "davlat tili", "manaviyat", "marifat", "ziyoli", "mutafakkir", "alloma",
    "namangan", "yangiqorgon",
]
# KUCHSIZ so'zlar - yolg'iz o'zi yetarli emas ("oila", "meros" - ko'chmas mulk yoki
# jinoyat yangiligida ham uchraydi), faqat kuchli so'z bilan birga ballni oshiradi.
WEAK_STEMS = ["bilim", "oila", "mahalla", "yoshlar", "ayollar", "fargona", "tarix", "meros", "fan "]
MIN_SCORE = 3  # masalan: sarlavhada kuchli so'z (3) yoki matnda ikkita kuchli so'z (2+2)

# Rasmiy ma'naviyat markazi kanaliga mos kelmaydigan mavzular.
EXCLUDE_STEMS = [
    "halok", "jinoyat", "qotil", "oldirdi", "oldirgan", "qamal", "sudlan", "hibsga", "ushlandi",
    "portlash", "avariya", "yongin", "zorlash", "firibgar", "pora ", "urush", "zilzila",
    "yuk mashina", "yol-transport", "kokain", "geroin", "giyohvand", "suitsid", "ozini osdi",
    "kochmas mulk", "dollar", "kredit", "ipoteka", "valyuta", "soliq", "bitkoin", "kripto",
    "sanatoriy", "futbol", "chempionat", "bukmeker",
    # Siyosiy / partiyaviy mavzular - rasmiy ma'naviyat kanali ularga aralashmasligi kerak.
    "saylov", "partiya", "deputat", "miting", "norozilik", "sanksiya", "referendum", "muxolif",
    "oppozitsiya", "diplomat", "parlament", "harbiy", "qurol", "armiya", "nato ", "mudofaa",
]


class NoNewsError(RuntimeError):
    """Mos, yangi yangilik topilmadi (bot post chiqarmaydi)."""


def _feeds() -> list:
    raw = getattr(config, "NEWS_FEEDS", "") or ""
    custom = [u.strip() for u in raw.split(",") if u.strip()]
    return custom or DEFAULT_FEEDS


def _strip_tags(text: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text or "", flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(elem, *names) -> str:
    for child in elem:
        if _local(child.tag) in names and (child.text or "").strip():
            return child.text.strip()
    return ""


def _parse_date(value: str) -> "datetime | None":
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
    except Exception:
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except Exception:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def parse_feed(xml_bytes: bytes) -> list:
    """RSS 2.0 va Atom lentalarini [{title, link, summary, published, image}] ga o'giradi."""
    # XML "entity" hujumlaridan (billion laughs) himoya: DOCTYPE/ENTITY bor lentalar o'tkazib yuboriladi.
    head = xml_bytes[:4000].lower()
    if b"<!entity" in head or b"<!doctype" in head and b"[" in head:
        raise ValueError("Xavfli XML (ENTITY) - o'tkazib yuborildi")
    root = ET.fromstring(xml_bytes)
    items = []
    for elem in root.iter():
        if _local(elem.tag) not in ("item", "entry"):
            continue
        link = _child_text(elem, "link")
        if not link:  # Atom: <link href="..."/>
            for child in elem:
                if _local(child.tag) == "link" and child.get("href"):
                    link = child.get("href")
                    break
        image = None
        for child in elem:
            name = _local(child.tag)
            if name in ("enclosure", "content", "thumbnail") and child.get("url"):
                if name == "enclosure" and "image" not in (child.get("type") or "image"):
                    continue
                image = child.get("url")
                break
        title = _strip_tags(_child_text(elem, "title"))
        summary = _strip_tags(_child_text(elem, "description", "summary", "encoded", "content"))
        published = _parse_date(_child_text(elem, "pubdate", "published", "updated", "date"))
        if title and link:
            items.append({"title": title, "link": link.strip(), "summary": summary,
                          "published": published, "image": image})
    return items


def _has_stem(text: str, stem: str) -> bool:
    """Kalit o'zak so'z BOSHIDA kelganda mos hisoblanadi ("meros" -> "merosxo'r" emas, faqat
    so'z boshida; "kitob" -> "kitobxon" mos)."""
    return re.search(r"(?<![a-z])" + re.escape(stem), text) is not None


def _score(item: dict) -> int:
    text = _norm_latin(f"{item['title']} {item['summary']}")
    title = _norm_latin(item["title"])
    if any(s in text for s in EXCLUDE_STEMS):
        return 0
    score = strong_hits = 0
    for stem in STRONG_STEMS:
        if _has_stem(title, stem):
            score += 3
            strong_hits += 1
        elif _has_stem(text, stem):
            score += 2
            strong_hits += 1
    if strong_hits == 0:
        return 0
    for stem in WEAK_STEMS:
        if _has_stem(text, stem):
            score += 1
    return score if score >= MIN_SCORE else 0


def _ref(link: str) -> str:
    return "news:" + hashlib.sha1(link.encode("utf-8")).hexdigest()[:16]


# Tanilgan nashrlar uchun chiroyli nom; boshqalari uchun domen nomi ishlatiladi.
_SOURCE_TITLES = {
    "kun.uz": "Kun.uz", "daryo.uz": "Daryo.uz", "gazeta.uz": "Gazeta.uz", "uza.uz": "UzA",
    "gov.uz": "Gov.uz", "xabar.uz": "Xabar.uz", "kununiz.uz": "Kununiz.uz", "norma.uz": "Norma.uz",
}


def _source_name(link: str) -> str:
    host = urlsplit(link).netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    for dom, title in _SOURCE_TITLES.items():
        if host == dom or host.endswith("." + dom):
            return title
    return host


def _fetch(url: str) -> bytes:
    resp = httpx.get(url, timeout=FETCH_TIMEOUT, follow_redirects=True,
                     headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    resp.raise_for_status()
    return resp.content


def fetch_candidates(now: "datetime | None" = None) -> list:
    """Barcha lentalardan sohaga oid, yangi yangiliklar (eng yaxshisi birinchi)."""
    now = now or datetime.now(timezone.utc)
    oldest = now - timedelta(days=MAX_AGE_DAYS)
    found = []
    for url in _feeds():
        try:
            items = parse_feed(_fetch(url))
        except Exception as e:
            logger.warning("Yangilik lentasi o'qilmadi (%s): %s", url, e)
            continue
        for item in items:
            if item["published"] is not None and item["published"] < oldest:
                continue
            score = _score(item)
            if score <= 0:
                continue
            item["score"] = score
            item["ref"] = _ref(item["link"])
            item["source"] = _source_name(item["link"])
            found.append(item)
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    found.sort(key=lambda i: (i["score"], i["published"] or epoch), reverse=True)
    return found


def _meta_content(page: str, prop: str) -> "str | None":
    for pat in (
        rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']+)["\']',
        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{prop}["\']',
    ):
        m = re.search(pat, page, re.I)
        if m:
            return html.unescape(m.group(1)).strip()
    return None


def _article_details(link: str) -> dict:
    """Maqola sahifasidan to'liq matn (abzatslar) va og:image ni oladi."""
    try:
        page = _fetch(link).decode("utf-8", errors="ignore")
    except Exception as e:
        logger.warning("Yangilik sahifasi ochilmadi (%s): %s", link, e)
        return {"text": "", "image": None}
    paragraphs = [_strip_tags(p) for p in re.findall(r"<p[^>]*>(.*?)</p>", page, re.S | re.I)]
    text = " ".join(p for p in paragraphs if len(p) > 60)[:3500]
    return {"text": text, "image": _meta_content(page, "og:image")}


def _download_image(url: str) -> "bytes | None":
    if not url or Image is None:
        return None
    try:
        data = _fetch(url)
        img = Image.open(BytesIO(data))
        img.load()
        if img.width < 400 or img.height < 250:
            return None
        out = BytesIO()
        img.convert("RGB").save(out, format="JPEG", quality=90)
        return out.getvalue()
    except Exception as e:
        logger.warning("Yangilik surati yuklanmadi (%s): %s", url, e)
        return None


_SOURCE_RE = re.compile(r'Manba: <a href="[^"]*">([^<]+)</a>')


def recent_sources(posts: list) -> list:
    """Oxirgi yangilik postlarining manba nomlari (eng yangisi birinchi)."""
    out = []
    for p in posts or []:
        m = _SOURCE_RE.search(p.get("post_text") or "")
        if m and p.get("rubrika") == "Soha yangiliklari":
            out.append(html.unescape(m.group(1)))
    return out


def rotate_sources(candidates: list, recent: "list | None") -> list:
    """Manbalarni navbat bilan ishlatadi: avval hali ishlatilmagan, keyin eng uzoq vaqt
    ishlatilmagan nashr; har bir nashr ichida eng mos yangilik birinchi turadi."""
    recent = recent or []

    def staleness(source: str) -> int:
        return recent.index(source) if source in recent else len(recent) + 1  # katta = uzoq ishlatilmagan

    return sorted(candidates, key=lambda i: -staleness(i["source"]))  # barqaror saralash


def pick_news(used_refs: set, now: "datetime | None" = None, recent: "list | None" = None) -> dict:
    """Hali ishlatilmagan eng mos yangilikni qaytaradi yoki NoNewsError ko'taradi."""
    for item in rotate_sources(fetch_candidates(now), recent):
        if item["ref"] in used_refs:
            continue
        details = _article_details(item["link"])
        text = details["text"] or item["summary"]
        if len(text) < 120:  # mazmunsiz/juda qisqa - post yozishga yetmaydi
            continue
        image = None
        if getattr(config, "NEWS_USE_SOURCE_IMAGE", False):
            image = _download_image(item.get("image") or details["image"])
        return {**item, "text": text, "image_bytes": image}
    raise NoNewsError("Hozircha sohaga oid yangi yangilik topilmadi")


def format_context(news: dict) -> str:
    published = news["published"].strftime("%Y-%m-%d") if news.get("published") else "noma'lum"
    return (
        f"### Manba: {news['source']} ({published})\n"
        f"Sarlavha: {news['title']}\n"
        f"Havola: {news['link']}\n\n"
        f"Yangilik matni:\n{news['text']}"
    )


def source_line(news: dict) -> str:
    """Postning oxiridagi manba qatori: nashr nomi (havola bilan) va maqola sanasi."""
    date = news["published"].strftime("%d.%m.%Y") if news.get("published") else ""
    suffix = f" ({date})" if date else ""
    return (
        f'🔗 Manba: <a href="{html.escape(news["link"], quote=True)}">'
        f'{html.escape(news["source"])}</a>{suffix}'
    )


_NUM_SEP = re.compile(r"(?<=\d)[\s\u00a0\u202f](?=\d{3}(?!\d))")


def _numbers(text: str) -> set:
    """Matndagi 2 va undan ko'p xonali raqamlar ('1 000' -> '1000')."""
    text = _NUM_SEP.sub("", text or "")
    return {n for n in re.findall(r"\d+", text) if len(n) >= 2}


def unsupported_numbers(post_text: str, article_text: str) -> list:
    """Post matnidagi, lekin manba maqolada YO'Q raqamlar (AI o'zidan raqam to'qib qo'ymasin).
    Soat/sana kabi qismlar ham tekshiriladi - maqolada bo'lmasa, admin ko'rib chiqsin."""
    body = re.sub(r"<[^>]+>", " ", post_text or "")
    return sorted(_numbers(body) - _numbers(article_text), key=int)


def diagnose() -> dict:
    """/diag uchun: har bir lenta nechta yozuv berayotganini ko'rsatadi."""
    report = {}
    for url in _feeds():
        try:
            report[url] = f"ok, {len(parse_feed(_fetch(url)))} ta yozuv"
        except Exception as e:
            report[url] = f"XATO: {e!r}"
    try:  # qaysi nashrdan nechta SOHAGA MOS yangilik bor (filtrdan o'tgani)
        counts = {}
        for item in fetch_candidates():
            counts[item["source"]] = counts.get(item["source"], 0) + 1
        report["mos_yangiliklar_soni"] = counts or "hozircha yo'q"
    except Exception as e:
        report["mos_yangiliklar_soni"] = f"XATO: {e!r}"
    return report
