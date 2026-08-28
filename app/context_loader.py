"""
Loyiha Context papkasidagi manbalarni xotiraga yuklaydi.

Ishlash tartibi:
- context/ papkasidagi barcha .md va .txt fayllar o'qib olinadi (PDF'lar deploy oldidan
  matnga aylantirilib shu papkaga qo'shiladi - qarang: scripts/extract_pdfs.py).
- Har bir fayl RAG uchun juda katta bo'lmasin deb, Gemini so'roviga yuborishdan oldin
  oddiy kalit so'z mosligi orqali eng tegishli 2-3 ta fayl tanlab olinadi (token tejash uchun).
"""
import os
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
  post aniq fakt bilan yakunlansin va, imkon qadar, o'quvchini izoh qoldirishga undaydigan
  qisqa savol qo'sh (masalan: "Sizningcha, yana qaysi joy nomlari qiziqarli tarixga ega?").
  Bu izohlar sonini oshirish uchun muhim.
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
- HASHTAGLAR: post matni oxirida (izoh so'ragan savoldan keyin, alohida qatorda) mavzuga oid
  2-3 ta o'zbekcha/lotincha hashtag qo'sh (masalan #Yangiqorgon #tarix #Namangan kabi -
  aynan shu so'zlarni emas, postning haqiqiy mavzusiga mos so'zlarni tanla). Hashtaglardan
  keyin hech narsa yozma - kanal havolasi shundan keyin avtomatik qo'shiladi.
- Context'da mavjud bo'lmagan faktlarni, sana, ism yoki tashkilot nomini o'zboshimchalik bilan
  o'ylab topma. Agar aniq manba bo'lmasa, umumiy ma'lum va ishonchli faktlardan ehtiyotkorlik
  bilan foydalan yoki mavzuni umumiyroq shaklda yorit.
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


MIN_IMAGE_MATCH_SCORE = 2  # kamida shuncha ball bo'lmasa, "mos rasm yo'q" deb hisoblanadi


def pick_relevant_image(idea_text: str) -> bytes | None:
    """context/images/ papkasidagi HAQIQIY rasmlar orasidan g'oyaga eng mos
    keladiganini tanlaydi. Avval manifest.txt'dagi tavsif (masalan rasm
    olingan sahifadagi matn) bilan solishtiradi - bu ancha aniqroq moslik
    beradi; manifest bo'lmasa yoki mos topilmasa, fayl nomidagi so'zlarga
    qarab urinib ko'radi.

    MUHIM: agar haqiqiy (yetarlicha kuchli) moslik topilmasa, funksiya endi
    TASODIFIY rasm tanlamaydi - buning o'rniga None qaytaradi. Avval shu
    yerda "hech bo'lmasa tasodifiy haqiqiy rasm" mantiq bor edi, lekin bu
    mavzuga umuman aloqasi bo'lmagan rasm chiqib qolishiga sabab bo'lardi
    (masalan tarixiy voqea haqidagi postga tasodifan boshqa mavzudagi surat
    tushib qolgan). Endi None qaytarilsa, chaqiruvchi (get_post_image)
    keyingi, ancha ishonchli bosqichlarga (internet qidiruvi, so'ngra
    infografika) o'tadi."""
    images = list_context_images()
    if not images:
        return None

    idea_words = {w.lower() for w in idea_text.split() if len(w) > 3}
    if not idea_words:
        return None

    manifest = _load_images_manifest()
    scored = []
    for path in images:
        description = manifest.get(path.name, "")
        desc_words = set(re.split(r"[^\w']+", _cyrillic_to_latin_approx(description)))
        name_words = set(re.split(r"[_\-.\s]+", path.stem.lower()))
        score = len(idea_words & desc_words) * 2 + len(idea_words & name_words)
        scored.append((score, path))
    scored.sort(key=lambda x: x[0], reverse=True)

    if scored[0][0] < MIN_IMAGE_MATCH_SCORE:
        return None

    try:
        return scored[0][1].read_bytes()
    except Exception:
        return None
