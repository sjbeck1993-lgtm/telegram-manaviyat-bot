"""
Loyiha Context papkasidagi manbalarni xotiraga yuklaydi.

Ishlash tartibi:
- context/ papkasidagi barcha .md va .txt fayllar o'qib olinadi (PDF'lar deploy oldidan
  matnga aylantirilib shu papkaga qo'shiladi - qarang: scripts/extract_pdfs.py).
- Har bir fayl RAG uchun juda katta bo'lmasin deb, Gemini so'roviga yuborishdan oldin
  oddiy kalit so'z mosligi orqali eng tegishli 2-3 ta fayl tanlab olinadi (token tejash uchun).
"""
import os
from pathlib import Path

CONTEXT_DIR = Path(__file__).resolve().parent.parent / "context"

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
- "Bugun biz...", "Aziz yurtdoshlar...", "Shuni alohida ta'kidlash joizki..." kabi AI'ga xos
  klishelarni ishlatma. Bir xil gap tuzilmalarini takrorlama.
- Context'da mavjud bo'lmagan faktlarni, sana, ism yoki tashkilot nomini o'zboshimchalik bilan
  o'ylab topma. Agar aniq manba bo'lmasa, umumiy ma'lum va ishonchli faktlardan ehtiyotkorlik
  bilan foydalan yoki mavzuni umumiyroq shaklda yorit.
- Iqtibos rubrikasida: muallifni almashtirma, mazmunini o'zgartirma, manbasi noaniq bo'lsa
  "internetda mashhur" gaplarni haqiqiy deb taqdim etma.
"""


def load_context_files() -> dict[str, str]:
    """context/ papkasidagi barcha .md/.txt fayllarni {fayl_nomi: matn} ko'rinishida qaytaradi."""
    files = {}
    if not CONTEXT_DIR.exists():
        return files
    for path in CONTEXT_DIR.glob("**/*"):
        if path.suffix.lower() in (".md", ".txt") and path.is_file():
            try:
                files[path.name] = path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
    return files


def pick_relevant_context(idea_text: str, max_files: int = 3, max_chars_per_file: int = 6000) -> str:
    """G'oya matniga eng mos fayllarni oddiy kalit so'z mosligi bilan tanlab, birlashtirib qaytaradi."""
    files = load_context_files()
    if not files:
        return "(Context papkasida hozircha fayl topilmadi - umumiy bilim asosida davom et.)"

    idea_words = set(w.lower() for w in idea_text.split() if len(w) > 3)

    scored = []
    for name, text in files.items():
        text_lower = text.lower()
        score = sum(text_lower.count(w) for w in idea_words)
        scored.append((score, name, text))

    scored.sort(key=lambda x: x[0], reverse=True)
    top = scored[:max_files]

    chunks = []
    for score, name, text in top:
        chunks.append(f"### Manba: {name}\n{text[:max_chars_per_file]}")
    return "\n\n".join(chunks)
