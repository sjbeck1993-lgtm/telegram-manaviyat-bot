"""
Haqiqiy rasm ham, internetdan topilgan ishonchli surat ham topilmaganda
ishlatiladigan bosqich: postdagi asosiy faktlar asosida o'zimiz DASTURIY
ravishda (Pillow bilan, sun'iy intellekt "chizmasdan") chiroyli, brendga mos
infografika tayyorlaymiz.

Bu usul AI orqali infografika "chizdirishdan" ataylab ustun qo'yilgan, chunki:
1. Matnni AI RASM modeli emas, shu fayl o'zi chizadi - shuning uchun sanalar,
   raqamlar va so'zlar HAR DOIM aniq va to'g'ri chiqadi (rasm generatsiya
   modellari ko'pincha matnni noto'g'ri yoki chalkash chizib qo'yadi - bu esa
   rasmiy kanal uchun jiddiy fakt xatosi bo'lardi).
2. Hech qanday qo'shimcha xarajat yoki mualliflik huquqi xavfi yo'q.
"""
import logging
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger("infographic")

FONTS_DIR = Path(__file__).resolve().parent / "assets" / "fonts"
FONT_BOLD_PATH = FONTS_DIR / "DejaVuSans-Bold.ttf"
FONT_REGULAR_PATH = FONTS_DIR / "DejaVuSans.ttf"

CANVAS_SIZE = 1080
BG_TOP = (21, 74, 45)       # to'q yashil (logotipdagi yashilga mos)
BG_BOTTOM = (33, 102, 63)   # biroz ochroq yashil
ACCENT = (250, 199, 47)     # logotipdagi quyosh sarig'i
TEXT_COLOR = (255, 255, 255)


def _load_font(path: Path, size: int) -> "ImageFont.FreeTypeFont":
    try:
        return ImageFont.truetype(str(path), size)
    except Exception:
        logger.warning("Shrift fayli topilmadi (%s), standart shriftga o'tildi", path)
        return ImageFont.load_default()


def _vertical_gradient(size: int, top: tuple, bottom: tuple) -> Image.Image:
    img = Image.new("RGB", (size, size), top)
    draw = ImageDraw.Draw(img)
    for y in range(size):
        t = y / max(1, size - 1)
        color = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        draw.line([(0, y), (size, y)], fill=color)
    return img


def _wrap_text(draw: "ImageDraw.ImageDraw", text: str, font, max_width: int) -> list:
    words = text.split()
    lines = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        bbox = draw.textbbox((0, 0), trial, font=font)
        if bbox[2] - bbox[0] <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def render_infographic(title: str, facts: list) -> bytes:
    """Berilgan sarlavha va 2-4 ta qisqa fakt asosida 1080x1080 (Telegram post
    uchun qulay kvadrat format) infografika chizadi va JPEG bytes qaytaradi."""
    size = CANVAS_SIZE
    img = _vertical_gradient(size, BG_TOP, BG_BOTTOM).convert("RGB")
    draw = ImageDraw.Draw(img)

    margin = 90
    max_width = size - margin * 2

    # Sarlavha ustidagi qisqa sarg'ish urg'u chizig'i (brend elementi)
    draw.rectangle([margin, 80, margin + 90, 87], fill=ACCENT)

    title_font = _load_font(FONT_BOLD_PATH, 58)
    title_lines = _wrap_text(draw, title.upper(), title_font, max_width)[:3]
    y = 112
    for line in title_lines:
        draw.text((margin, y), line, font=title_font, fill=TEXT_COLOR)
        bbox = draw.textbbox((0, 0), line, font=title_font)
        y += (bbox[3] - bbox[1]) + 20

    y += 50
    fact_font = _load_font(FONT_REGULAR_PATH, 40)

    for fact in facts[:4]:
        wrapped = _wrap_text(draw, fact, fact_font, max_width - 60)
        draw.ellipse([margin, y + 16, margin + 20, y + 36], fill=ACCENT)
        text_x = margin + 45
        for line in wrapped:
            draw.text((text_x, y), line, font=fact_font, fill=TEXT_COLOR)
            bbox = draw.textbbox((0, 0), line, font=fact_font)
            y += (bbox[3] - bbox[1]) + 14
        y += 30

    output = BytesIO()
    img.save(output, format="JPEG", quality=92)
    return output.getvalue()
