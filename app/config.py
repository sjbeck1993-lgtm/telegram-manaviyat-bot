import os

TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHANNEL = os.environ["TELEGRAM_CHANNEL_USERNAME"]  # masalan @yangiqorgonmanaviyatsektori
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
DATABASE_URL = os.environ["DATABASE_URL"]  # Neon Postgres connection string

# Vergul bilan ajratilgan admin telegram ID'lari, masalan: "1935670925,583920174"
ADMIN_IDS = [int(x.strip()) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()]

# Webhook manzilini himoya qilish uchun maxfiy yo'l bo'lagi.
# Render'da o'zingiz xohlagan tasodifiy matn qo'yishingiz mumkin (masalan uzun tasodifiy satr).
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "change-me")

# cron-job.org dan kelayotgan so'rovlarni tekshirish uchun maxfiy token.
CRON_SECRET = os.environ.get("CRON_SECRET", "change-me-too")

# Render avtomatik beradigan tashqi manzil (https://xxxx.onrender.com)
RENDER_EXTERNAL_URL = os.environ.get("RENDER_EXTERNAL_URL", "")

# Postdan preview yuborilgach necha soniyadan keyin avtomatik joylanadi (standart: 1 soat)
AUTO_PUBLISH_DELAY_SECONDS = int(os.environ.get("AUTO_PUBLISH_DELAY_SECONDS", "3600"))

# IXTIYORIY: "Yangiqo'rg'on tarixidan" kabi rubrikalarda mahalliy context/images/
# papkasida rasm topilmasa, internetdan (Google Custom Search API orqali, faqat
# qayta ishlatish huquqi ochiq rasmlar) izlash uchun. Bo'sh qoldirilsa, bu bosqich
# jim o'tkazib yuboriladi va bot infografika/AI generatsiyaga o'tadi - hech narsa
# buzilmaydi. Bepul kunlik limit: 100 so'rov/kun.
GOOGLE_SEARCH_API_KEY = os.environ.get("GOOGLE_SEARCH_API_KEY", "")
GOOGLE_CSE_ID = os.environ.get("GOOGLE_CSE_ID", "")

# "Soha yangiliklari" rubrikasi: vergul bilan ajratilgan RSS manzillar (bo'sh bo'lsa,
# news_service.DEFAULT_FEEDS ishlatiladi) va yangilikdagi suratni postga qo'yish
# (standart: o'chiq, chunki manba suratida boshqa nashr suvbelgisi bo'lishi va mualliflik
# huquqi muammosi chiqishi mumkin; yoqish uchun NEWS_USE_SOURCE_IMAGE=1).
NEWS_FEEDS = os.environ.get("NEWS_FEEDS", "")
NEWS_USE_SOURCE_IMAGE = os.environ.get("NEWS_USE_SOURCE_IMAGE", "0") == "1"
