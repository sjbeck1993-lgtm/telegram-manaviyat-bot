"""
Loyiha Context papkasidagi manbalarni xotiraga yuklaydi.

Ishlash tartibi:
- context/ papkasidagi barcha .md va .txt fayllar o'qib olinadi (PDF'lar deploy oldidan
  matnga aylantirilib shu papkaga qo'shiladi - qarang: scripts/extract_pdfs.py).
- Har bir fayl RAG uchun juda katta bo'lmasin deb, Gemini so'roviga yuborishdan oldin
  oddiy kalit so'z mosligi orqali eng tegishli 2-3 ta fayl tanlab olinadi (token tejash uchun).
"""
import functools
import os
import random
import re
from pathlib import Path

CONTEXT_DIR = Path(__file__).resolve().parent.parent / "context"
# MUHIM: "Yangiqo'rg'on tarixidan" kabi joyga oid rubrikalar uchun AI o'zi rasm
# "o'ylab chiqarsa" haqiqatga mos kelmaydi (AI Yangiqo'rg'onning haqiqiy ko'rinishini
# bilmaydi). Shuning uchun context/images/ papkasiga qo'lda joylangan HAQIQIY
# rasmlardan foydalanamiz. Fayl nomi tavsif vazifasini bajaradi - masalan
# "eski_bozor_XIX_asr.jpg" nomi "bozor" so'zi bilan bog'liq g'oyalarga moslashtiriladi.
IMAGES_DIR = CONTEXT_DIR / "images"

RUBRIKALAR_JADVALI = """
| Vaqt  | Rubrika                 | Mazmun                              | Davriylik                  |
|-------|--------------------------|--------------------------------------|-----------------------------|
| 05:57 | Tong                     | Kun boshlanishi                      | Har kuni                    |
| 07:57 | Iqtibos                  | Yo'lda o'qiladigan qisqa fikr        | Har kuni                    |
| 10:27 | Soha yangiliklari        | Ta'lim, ma'naviyat, madaniyat yangiliklari | Har kuni              |
| 12:57 | Yangiqo'rg'on tarixidan  | Tushlik tanaffusi - uzunroq o'qish   | Dushanba, Chorshanba, Juma  |
| 16:57 | Bilasizmi                | Bilim va qiziqarli faktlar           | Har kuni                    |
| 18:57 | Viktorina                | 3 ta savol                           | Har kuni                    |
| 20:47 | Tun                      | Kun yakuni                           | Har kuni                    |
"""

USLUB_QOIDALARI = """
- Til: o'zbek tili, lotin yozuvi. "oʻ" va "gʻ" belgilarini (U+02BB) to'g'ri ishlat, oddiy apostrofdan foydalanma.
- Matn tabiiy, inson yozgandek, mazmunli va Telegram formatiga mos bo'lsin.
- "Bugun biz...", "Aziz yurtdoshlar...", "Shuni alohida ta'kidlash joizki...",
  "Tumanimizdagi ko'plab..." kabi zerikarli, AI'ga xos klishe kirish jumlalarini ishlatma.
  Bir xil gap tuzilmalarini takrorlama.
- HOOK (KUCHLI BOSHLANISH) SHART: post birinchi jumlasidayoq o'quvchini ushlab qolishi kerak -
  qiziqarli savol, kutilmagan fakt yoki jonli sahna bilan boshla. Masalan: "Nega bu qishloq
  aynan shu nom bilan atalgan, bilasizmi?" kabi. Umumiy, sekin, tavsifiy kirishlardan qoch.
- Postni bo'sh, umumiy xulosa jumlasi bilan tugatma (masalan "Hududimizning har bir go'shasi
  o'ziga xos boy tarixga ega" kabi ma'nosiz klishe yakunlar taqiqlanadi). Buning o'rniga
  post aniq fakt bilan yakunlansin va, imkon qadar, qisqa yakuniy jumla qo'sh: o'ylantiradigan
  fikr yoki "foydali bo'lsa, yaqinlaringizga ulashing / saqlab qo'ying" kabi chaqiriq
  (har safar boshqacha ifodala). MUHIM: kanalda IZOH (comment) YO'Q - chat yopiq va kanal faqat
  targ'ibot uchun. Shuning uchun HECH QACHON "izohda yozing", "fikringizni qoldiring",
  "komment yozing" kabi so'rama; o'rniga ulashish, saqlash yoki reaksiya (👍❤️) bosishga chaqir.
- HIKOYAVIY DETAL: quruq fakt sanab o'tishning o'rniga, imkon qadar kamida bitta jonli,
  tasavvur qildiradigan detal qo'sh (masalan "Tasavvur qiling: XI asrda savdo karvonlari
  aynan shu yerda to'xtab, dam olgan..." kabi). Bu o'quvchida hissiy bog'lanish yaratadi.
- MUHIM SO'ZLARNI QALIN QIL: post matnida eng muhim so'z, ibora, sana yoki raqamlar
  Telegram HTML formatida <b>...</b> teglari bilan qalin qilib belgilansin - kamida 3-5 ta
  joyda (avvalgidan jasoratliroq foydalan, faqat 1-2 ta so'z bilan chegaralanma). Bu
  o'quvchi matnni tez skanerlashiga yordam beradi va postni vizual boy ko'rsatadi.
- IQTIBOS/AJRATIB KO'RSATISH: post ichida ENG E'TIBORLI fakt, raqam yoki ta'sirli jumlani
  Telegram HTML formatidagi <blockquote>...</blockquote> teg ichiga olib, alohida ajratib
  ko'rsat (odatda 1 marta, postning o'rtasida yoki muhim faktdan keyin). Bu Telegram'da
  chiroyli, chizilgan "iqtibos bloki" ko'rinishida chiqadi va postni vizual jihatdan
  ancha professional va boy ko'rsatadi - shuning uchun har bir postda albatta ishlatilsin.
- EMOJILAR MATN ICHIDA HAM: emoji faqat sarlavha yoki oxirida emas, balki matn ichida ham
  har bir asosiy fikr/paragraf oldida yoki ichida mavzuga mos holda ishlatilsin (masalan
  tarix uchun 🏛️📜⚔️🗺️, tabiat/joy uchun 🌿🏞️, bilim/fakt uchun 💡📚🔍, hunarmandchilik/mato
  uchun 🧵🎨, odamlar/voqea uchun 👳🏛️ kabi - mavzuga mosini tanla, tasodifiy qo'ymang).
  Bitta postda 4-6 ta emoji yetarli - haddan tashqari ko'paytirib yubormaslik kerak.
- HASHTAGLAR: post matni oxirida (yakuniy jumladan keyin, alohida qatorda) mavzuga oid
  2-3 ta o'zbekcha/lotincha hashtag qo'sh (masalan #Yangiqorgon #tarix #Namangan kabi -
  aynan shu so'zlarni emas, postning haqiqiy mavzusiga mos so'zlarni tanla). Hashtaglardan
  keyin hech narsa yozma - kanal havolasi shundan keyin avtomatik qo'shiladi.
- Context'da mavjud bo'lmagan faktlarni, sana, ism yoki tashkilot nomini o'zboshimchalik bilan
  o'ylab topma. Agar aniq manba bo'lmasa, umumiy ma'lum va ishonchli faktlardan ehtiyotkorlik
  bilan foydalan yoki mavzuni umumiyroq shaklda yorit.
- VIKTORINA (izoh yo'qligi uchun): har bir savolning javobini postning o'zida Telegram
  spoyleri ichida ber: <tg-spoiler>Javob: ...</tg-spoiler> (bosib ko'riladi). Savollarni
  1., 2., 3. deb raqamla, javoblarni alohida spoylerga qo'y. O'quvchidan javobni izohda
  yozishni so'rama.
- Iqtibos rubrikasida: muallifni almashtirma, mazmunini o'zgartirma, manbasi noaniq bo'lsa
  "internetda mashhur" gaplarni haqiqiy deb taqdim etma.
- UZUNLIK QATTIQ CHEGARA: post matni (sarlavha + asosiy matn + hashtaglar - HAMMASI
  BIRGALIKDA) 750 BELGIDAN OSHMASIN. Bu qattiq talab - HTML teglari (<b>, <blockquote>)
  ham shu hisobga kiradi. Oshirib yuborsang, kanal havolasi (post oxiriga avtomatik
  qo'shiladigan) joy yetishmay qirqilib qolishi mumkin - shuning uchun qisqa va
  ixcham yoz, "iloji boricha ko'proq fakt sig'diraman" deb uzun yozishga urinma.
"""


_CYRILLIC_TO_LATIN = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "x", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "yu",
    "я": "ya", "ў": "o'", "қ": "q", "ғ": "g'", "ҳ": "h",
}


def _cyrillic_to_latin_approx(text: str) -> str:
    """MUHIM: context/ papkasidagi ko'p fayllar (jumladan "Yangiqo'rg'onnoma"
    qo'llanmasi) o'zbek KIRILL yozuvida, foydalanuvchi g'oyalarni esa LOTIN
    yozuvida yozadi. Oddiy `text.count(so'z)` solishtirishi ikkala yozuv
    o'rtasida hech qachon mos kelmaydi va Kirill fayllar hech qachon
    tanlanmay qoladi. Bu funksiya SO'Z MOSLIGINI TEKSHIRISH uchun (asl matn
    o'rniga emas) Kirill matnni taxminiy Lotin ko'rinishiga o'giradi - aniqlik
    darajasi nashr uchun emas, faqat qidiruv uchun yetarli."""
    text = text.lower()
    return "".join(_CYRILLIC_TO_LATIN.get(ch, ch) for ch in text)


def load_context_files() -> dict[str, str]:
    """context/ papkasidagi barcha .md/.txt fayllarni {fayl_nomi: matn} ko'rinishida qaytaradi."""
    files = {}
    if not CONTEXT_DIR.exists():
        return files
    for path in CONTEXT_DIR.glob("**/*"):
        if IMAGES_DIR in path.parents:
            continue  # context/images/manifest.txt - bu matn konteksti emas, rasm tavsifi
        if path.suffix.lower() in (".md", ".txt") and path.is_file():
            try:
                files[path.name] = path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
    return files


def _best_excerpt(text: str, idea_words: set[str], max_chars: int,
                   window: int = 2000, step: int = 1000) -> str:
    """Katta fayllar (masalan 200+ sahifalik "Yangiqo'rg'onnoma" qo'llanmasi) uchun
    faylning FAQAT BOSHIDAN emas, balki g'oyaga eng mos keladigan qismidan olib
    beradi. Fayl bo'ylab "oyna"ni siljitib, eng ko'p kalit so'z uchraydigan joyni
    topadi va o'sha joy atrofidan max_chars hajmida qirqib qaytaradi."""
    if len(text) <= max_chars or not idea_words:
        return text[:max_chars]

    # Qidiruv uchun Kirill->Lotin taxminiy o'girish qilinadi, lekin pastda
    # ASL matn (o'zgartirilmagan) qaytariladi - shuning uchun harflar soni
    # biroz farq qilishi mumkin bo'lsa ham, bu faqat "qaysi hudud mos" degan
    # taxminiy tanlov uchun, aniq pozitsiya emas.
    text_lower = _cyrillic_to_latin_approx(text)
    best_score = -1
    best_start = 0
    for start in range(0, max(1, len(text) - window), step):
        chunk = text_lower[start:start + window]
        score = sum(chunk.count(w) for w in idea_words)
        if score > best_score:
            best_score = score
            best_start = start

    if best_score <= 0:
        return text[:max_chars]

    half = max_chars // 2
    start = max(0, best_start - half // 2)
    end = min(len(text), start + max_chars)
    start = max(0, end - max_chars)
    return text[start:end]


def pick_relevant_context(idea_text: str, max_files: int = 3, max_chars_per_file: int = 6000) -> str:
    """G'oya matniga eng mos fayllarni oddiy kalit so'z mosligi bilan tanlab, birlashtirib qaytaradi.
    Fayl hajmi bo'yicha normallashtirilgan ball ishlatiladi - aks holda juda katta
    fayl (masalan "Yangiqo'rg'onnoma") faqat kattaligi tufayli har doim ustunlik
    qilib, kichikroq, aniqrog'i mos fayllarni chetlab o'tishi mumkin edi."""
    files = load_context_files()
    if not files:
        return "(Context papkasida hozircha fayl topilmadi - umumiy bilim asosida davom et.)"

    idea_words = set(w.lower() for w in idea_text.split() if len(w) > 3)

    scored = []
    for name, text in files.items():
        text_lower = _cyrillic_to_latin_approx(text)
        raw_score = sum(text_lower.count(w) for w in idea_words)
        normalized_score = raw_score / max(len(text), 1) * 1000
        scored.append((normalized_score, name, text))

    scored.sort(key=lambda x: x[0], reverse=True)
    top = scored[:max_files]

    chunks = []
    for score, name, text in top:
        excerpt = _best_excerpt(text, idea_words, max_chars_per_file)
        chunks.append(f"### Manba: {name}\n{excerpt}")
    return "\n\n".join(chunks)


def list_context_images() -> list[Path]:
    """context/images/ papkasidagi barcha rasm fayllarini qaytaradi."""
    if not IMAGES_DIR.exists():
        return []
    return [
        p for p in IMAGES_DIR.glob("*")
        if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
    ]


IMAGES_MANIFEST_PATH = IMAGES_DIR / "manifest.txt"


def _load_images_manifest() -> dict[str, str]:
    """context/images/manifest.txt faylini o'qiydi (ixtiyoriy).

    Format: har bir qatorda TAB bilan ajratilgan
        fayl_nomi.jpg<TAB>...<TAB>tavsif/kalit so'zlar matni
    (masalan "Yangiqo'rg'onnoma" qo'llanmasidan chiqarilgan rasmlar uchun shu
    rasm joylashgan sahifadagi matn - qarang: extract_pdf_context.py).
    Fayl mavjud bo'lmasa, bo'sh lug'at qaytadi va faqat fayl nomi bo'yicha
    moslashtirishga qaytiladi."""
    if not IMAGES_MANIFEST_PATH.exists():
        return {}
    manifest: dict[str, str] = {}
    try:
        for line in IMAGES_MANIFEST_PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
            parts = line.split("\t")
            if not parts:
                continue
            fname = parts[0].strip()
            if fname:
                manifest[fname] = " ".join(p.strip() for p in parts[1:])
    except Exception:
        return {}
    return manifest


# Tavsif bilan solishtirishda hisobga olinmaydigan, deyarli har bir postda
# uchraydigan umumiy so'zlar. Avval aynan shular ("yilda", "bo'lib", "mashhur"...)
# sababli har bir tarix postiga bir xil rasm (9-sahifadagi surat) tushib qolardi.
_IMAGE_STOPWORDS = {
    "yilda", "yili", "yillar", "bo'lib", "bo'lgan", "bo'lganlar", "biri", "bilan", "uchun",
    "mashhur", "tarix", "tarixi", "tarixiy", "tarixidan", "haqida", "qilgan", "etgan",
    "ularning", "uning", "bizning", "tumani", "tumanimiz", "yangiqo'rg'on", "namangan",
    "asrda", "asrga", "qadimiy", "zamonasining", "shunday", "hamda", "ammo", "lekin",
}
MIN_IMAGE_DISTINCT_MATCHES = 3  # kamida shuncha xil "ma'noli" so'z mos kelishi shart


def _image_page(path: Path) -> "int | None":
    m = re.match(r"p(\d+)_", path.name)
    return int(m.group(1)) if m else None


def _norm_latin(text: str) -> str:
    """Kirill/lotin matnni solishtirish uchun bir xil ko'rinishga keltiradi
    (apostrof turlari olib tashlanadi: "Yangiqoʻrgʻon" == "yangiqorgon")."""
    return re.sub(r"[ʻʼ’`']", "", _cyrillic_to_latin_approx(text))


def pick_topic_image(topic_words: "set[str]", preferred_page: "int | None" = None,
                     used_image_refs: "set[str] | None" = None) -> "tuple[bytes, str] | None":
    """Kitobdagi suratlar orasidan post MAVZUSIGA mosini tanlaydi: surat
    turgan sahifaning matnida (izohida) post mavzusi (masalan "Xandon")
    tilga olingan bo'lishi shart. Mos surat yo'q bo'lsa - None: kitobdan
    tasodifiy, mavzuga aloqasiz surat qo'yilmaydi.

    MUHIM: hozircha 82 ta suratli sahifadan faqat bittasida (9-sahifa) matn
    bor - qolgan suratlarning izohi PDF'dan chiqmagan. Shuning uchun ular
    manifest.txt'ga tavsif yozilmaguncha (pick_relevant_image) tanlanmaydi."""
    used = used_image_refs or set()
    stems = {_norm_latin(w)[:6] for w in topic_words if len(_norm_latin(w)) >= 5}
    if not stems:
        return None
    pages = _yangiqorgonnoma_pages()
    best = None
    for path in list_context_images():
        if path.name in used:
            continue
        page = _image_page(path)
        page_text = _norm_latin(pages.get(page, "")) if page is not None else ""
        if not page_text:
            continue
        score = sum(page_text.count(stem) for stem in stems)
        if score < MIN_TOPIC_MENTIONS:
            continue
        rank = (page in (preferred_page, (preferred_page or 0) + 1), score)
        if best is None or rank > best[0]:
            best = (rank, path)
    if best is None:
        return None
    try:
        return best[1].read_bytes(), best[1].name
    except Exception:
        return None


MIN_TOPIC_MENTIONS = 1


def pick_relevant_image(idea_text: str, used_image_refs: "set[str] | None" = None) -> "tuple[bytes, str] | None":
    """context/images/ dagi rasmlar orasidan post matniga mosini tavsif
    (manifest.txt) bo'yicha qidiradi. Faqat kamida MIN_IMAGE_DISTINCT_MATCHES
    ta ma'noli (umumiy bo'lmagan) so'z mos kelsa tanlanadi, yaqinda
    ishlatilgan rasmlar o'tkazib yuboriladi. Mos rasm bo'lmasa - None
    (keyingi bosqich: internet qidiruvi, infografika yoki AI rasm)."""
    used = used_image_refs or set()
    images = [p for p in list_context_images() if p.name not in used]
    if not images:
        return None

    idea_words = {
        w.strip(".,;:!?\"«»()").lower() for w in idea_text.split()
    }
    idea_words = {w for w in idea_words if len(w) >= 5 and w not in _IMAGE_STOPWORDS}
    if not idea_words:
        return None

    manifest = _load_images_manifest()
    best = None
    for path in images:
        description = manifest.get(path.name, "")
        if not description:
            continue
        desc_words = set(re.split(r"[^\w']+", _cyrillic_to_latin_approx(description)))
        matches = len(idea_words & desc_words)
        if matches >= MIN_IMAGE_DISTINCT_MATCHES and (best is None or matches > best[0]):
            best = (matches, path)
    if best is None:
        return None
    try:
        return best[1].read_bytes(), best[1].name
    except Exception:
        return None


# --- Takrorlanmaydigan manba tanlash -------------------------------------
# Rejadagi postlarda g'oya matni har kuni deyarli bir xil ("Yangiqo'rg'on
# tarixidan post tayyorla"), shuning uchun kalit so'z bo'yicha qidiruv har
# safar kitobning AYNAN BIR XIL bo'lagini qaytarardi va postlar bir-birini
# takrorlardi. Endi har safar hali ishlatilmagan sahifa/iqtibos tanlanadi va
# tanlov "source_ref" sifatida bazada saqlanadi.

YANGIQORGONNOMA_FILE = "Yangiqorgonnoma.md"
IQTIBOS_FILE = "Iqtiboslar_bazasi.md"
MIN_PAGE_CHARS = 800  # bundan qisqa sahifalar (asosan rasm/sarlavha) o'tkaziladi


@functools.lru_cache(maxsize=1)
def _yangiqorgonnoma_pages() -> dict:
    path = CONTEXT_DIR / YANGIQORGONNOMA_FILE
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8", errors="ignore")
    parts = re.split(r"\n--- Sahifa (\d+) ---\n", text)
    pages = {}
    for i in range(1, len(parts) - 1, 2):
        pages[int(parts[i])] = parts[i + 1].strip()
    return pages


def pick_history_source(used_refs: "set[str]", max_chars: int = 6000) -> "tuple[str, str, int] | None":
    """Yangiqo'rg'onnoma'dan hali ishlatilmagan, yetarlicha matnli sahifani
    tasodifiy tanlaydi. (source_ref, context_matni, sahifa_raqami) qaytaradi."""
    pages = _yangiqorgonnoma_pages()
    good = [n for n, t in pages.items() if len(t) >= MIN_PAGE_CHARS]
    if not good:
        return None
    fresh = [n for n in good if f"yangiqorgonnoma:{n}" not in used_refs] or good
    page = random.choice(fresh)
    text = pages[page]
    if len(text) < max_chars // 2 and (page + 1) in pages:
        text += "\n" + pages[page + 1]
    block = f"### Manba: Yangiqo'rg'onnoma, {page}-sahifa\n{text[:max_chars]}"
    return f"yangiqorgonnoma:{page}", block, page


@functools.lru_cache(maxsize=1)
def _quote_entries() -> dict:
    path = CONTEXT_DIR / IQTIBOS_FILE
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8", errors="ignore")
    entries = {}
    for m in re.finditer(r"^### (\d{3})\s*\n(.*?)(?=^### \d{3}|^# |\Z)", text, re.M | re.S):
        body = m.group(2).strip()
        if "**Iqtibos:**" in body:
            entries[m.group(1)] = body
    return entries


# --- "Avval surat, keyin matn" (tarix postlari uchun) --------------------
# Kitobdagi ~160 suratning izohi yo'q, shuning uchun mos suratni matnga qarab
# topib bo'lmaydi. Buning o'rniga avval suratni tanlaymiz, keyin Gemini
# suratni KO'RIB, aynan unda tasvirlangan narsa haqida post yozadi.
# Faqat kitobning birinchi surat qismi (3-14-sahifalar) tarixga oid: xarita,
# tog'lar, qadimiy tepaliklar, buloq, qazishmalar, sopol idishlar, qabr toshi,
# ariqlar. Qolgan suratlar zamonaviy (maktab, dala, tadbirlar) va ko'pincha
# aniq odamlar tasvirlangan - ular tarix postiga olinmaydi.
HISTORY_PHOTO_PAGES = range(3, 15)
# Yaqin plandagi aniq odam tasvirlangan suratlar - tarix postiga qo'yilmaydi.
EXCLUDED_HISTORY_PHOTOS = {"p009_1_f3a42fed.jpeg", "p012_1_11d9d000.jpeg"}
# Kitobning arxeologiya, qadimiy qo'rg'on va tepaliklar, buloq va ariqlar
# haqidagi sahifalari - suratli post faktlari shu yerdan olinadi.
HISTORY_PHOTO_CONTEXT_PAGES = [2, 59, 72, 73, 74, 75, 76, 77, 78, 79, 80, 81]


def history_photos() -> "list[Path]":
    return sorted(
        p for p in list_context_images()
        if _image_page(p) in HISTORY_PHOTO_PAGES and p.name not in EXCLUDED_HISTORY_PHOTOS
    )


def pick_history_photo(used_image_refs: "set[str]",
                       recent_order: "list[str] | None" = None) -> "tuple[bytes, str] | None":
    """Tarixga oid kitob suratlaridan tanlaydi. Avval hali ishlatilmaganlar;
    hammasi ishlatib bo'lingan bo'lsa (kitobda atigi ~22 ta tarixiy surat bor) -
    ENG UZOQ vaqt oldin ishlatilgani (recent_order: yangidan eskiga rasm nomlari)
    qayta olinadi. Shunda tarix posti hech qachon rasmsiz/infografikasiz qolmaydi
    va bir xil surat ketma-ket chiqmaydi."""
    photos = history_photos()
    if not photos:
        return None
    fresh = [p for p in photos if p.name not in used_image_refs]
    if fresh:
        chosen = random.choice(fresh)
    else:
        order = recent_order or []
        last_use = {}
        for idx, name in enumerate(order):
            last_use.setdefault(name, idx)  # eng yangi ishlatilgan o'rni
        oldest_idx = max(last_use.get(p.name, len(order)) for p in photos)
        chosen = random.choice([p for p in photos if last_use.get(p.name, len(order)) == oldest_idx])
    try:
        return chosen.read_bytes(), chosen.name
    except Exception:
        return None


def history_photo_context(photo_name: str, max_chars: int = 24000) -> str:
    pages = _yangiqorgonnoma_pages()
    parts = []
    photo_page = _image_page(IMAGES_DIR / photo_name)
    caption = pages.get(photo_page, "").strip() if photo_page else ""
    if len(caption) > 10:
        parts.append(f"### Surat turgan sahifadagi izoh ({photo_page}-sahifa)\n{caption}")
    for n in HISTORY_PHOTO_CONTEXT_PAGES:
        text = pages.get(n, "").strip()
        if len(text) > 100:
            parts.append(f"### Manba: Yangiqo'rg'onnoma, {n}-sahifa\n{text}")
    return "\n\n".join(parts)[:max_chars]


def pick_quote_source(used_refs: "set[str]") -> "tuple[str, str] | None":
    """Iqtiboslar bazasidan hali ishlatilmagan iqtibosni tanlaydi."""
    entries = _quote_entries()
    if not entries:
        return None
    fresh = [k for k in entries if f"iqtibos:{k}" not in used_refs]
    key = random.choice(fresh or list(entries))
    block = (
        "### Manba: Iqtiboslar bazasi (FAQAT shu iqtibosni ishlat, matni va muallifini "
        f"o'zgartirma)\n{entries[key]}"
    )
    return f"iqtibos:{key}", block


def pick_random_file_source(used_refs: "set[str]", max_chars: int = 5000) -> "tuple[str, str] | None":
    """'Bilasizmi' kabi rubrikalar uchun: context/ dagi boshqa maqolalardan
    (Yangiqo'rg'onnoma va iqtiboslar bazasidan tashqari) hali ishlatilmagan
    tasodifiy bo'lakni tanlaydi."""
    files = {
        name: text for name, text in load_context_files().items()
        if name not in (YANGIQORGONNOMA_FILE, IQTIBOS_FILE) and len(text) > 500
    }
    if not files:
        return None
    candidates = []
    for name, text in files.items():
        for chunk_no in range(0, max(1, len(text) // max_chars)):
            ref = f"file:{name}:{chunk_no}"
            if ref not in used_refs:
                candidates.append((ref, name, chunk_no))
    if not candidates:
        name = random.choice(list(files))
        candidates = [(f"file:{name}:0", name, 0)]
    ref, name, chunk_no = random.choice(candidates)
    start = chunk_no * max_chars
    return ref, f"### Manba: {name}\n{files[name][start:start + max_chars]}"
