"""
Kunlik avtomatik post rejasi. RUBRIKALAR_JADVALI (context_loader.py) faqat
AI uchun "ma'lumotnoma" bo'lsa, bu fayl haqiqiy avtomatik ishga tushirish
vaqtlarini belgilaydi - /cron/{secret} har chaqirilganda (cron-job.org
orqali, taxminan har 15 daqiqada) main.py shu jadvalni tekshiradi va vaqti
kelgan rubrikalar uchun o'zi g'oya tanlab, post generatsiya qilishni
boshlaydi (keyin bu ham oddiy admin preview + 1 soatlik avto-joylash
jarayonidan o'tadi - hech qanday yangi UI kerak emas).
"""
import random
from datetime import date, datetime, time, timedelta, timezone

# O'zbekiston yozgi vaqtga o'tmaydi, shuning uchun doimiy UTC+5 offset yetarli
# (murakkab tzdata kutubxonasi shart emas).
TASHKENT_TZ = timezone(timedelta(hours=5))

# Cron-job.org taxminan har 15 daqiqada bir marta chaqiradi. Bu oyna shundan
# kengroq (20 daqiqa) qilib qo'yilgan - agar bitta chaqiruv biroz kechiksa ham,
# rejadagi post baribir o'tkazib yuborilmasin deb.
TRIGGER_WINDOW_MINUTES = 20

# Har bir rubrika uchun bir nechta variant - har safar bittasi (oxirgi
# ishlatilganidan boshqasi) tasodifiy tanlanadi, shunda bir xil mavzu har kuni
# aynan bir xil ko'rinishda takrorlanib qolmaydi.
# Xarajatni kamaytirish uchun kuniga aynan 5 ta post: Tong, Yangilik, Tarix (Dush/Chor/Juma) yoki
# Iqtibos (qolgan kunlar), Bilasizmi, Viktorina.
SCHEDULE = [
    {
        "rubrika": "Tong",
        "time": time(5, 57),
        "days": None,  # har kuni
        "ideas": [
            "Bugungi kun uchun ijobiy va kuch beruvchi 'Xayrli tong' posti tayyorla.",
            "Yangi kunni matonat va ijobiy kayfiyat bilan boshlash haqida qisqa tong posti yoz.",
            "Ertalabki tetiklik va rejalashtirish ahamiyati haqida ilhomlantiruvchi tong posti tayyorla.",
        ],
    },
    {
        "rubrika": "Iqtibos",
        "time": time(7, 57),
        "days": {1, 3, 5, 6},  # Seshanba, Payshanba, Shanba, Yakshanba (Dush/Chor/Jumada - "Tarix" posti)
        "ideas": [
            "Yo'lda o'qish uchun mashhur mutafakkirdan ishonchli, ma'noli iqtibos post tayyorla.",
            "Mehnat va bilim ahamiyati haqida ibratli iqtibos post tayyorla.",
            "Ma'naviyat va ma'rifat mavzusidagi chuqur ma'noli iqtibos post tayyorla.",
        ],
    },
    {
        "rubrika": "Yangiqo'rg'on tarixidan",
        "time": time(12, 57),
        "days": {0, 2, 4},  # Dushanba, Chorshanba, Juma
        "ideas": [
            "Yangiqo'rg'on tumanidagi biror qishloq yoki mahalla nomining kelib chiqishi tarixi haqida post tayyorla.",
            "Yangiqo'rg'on hududidagi tarixiy shaxs yoki voqea haqida qiziqarli post tayyorla.",
            "Yangiqo'rg'on tumanidagi qadimiy an'ana yoki hunarmandchilik turi haqida post tayyorla.",
            "Yangiqo'rg'on orqali o'tgan savdo yo'llari va ularning tarixiy ahamiyati haqida post tayyorla.",
        ],
    },
    {
        "rubrika": "Soha yangiliklari",
        "time": time(10, 27),
        "days": None,
        "ideas": [
            "Ta'lim, ma'naviyat-ma'rifat va madaniyat sohasidagi eng dolzarb yangilikni qisqa post qilib tayyorla.",
        ],
    },
    {
        "rubrika": "Bilasizmi",
        "time": time(16, 57),
        "days": None,
        "ideas": [
            "'Bilasizmi' rubrikasi uchun matematika yoki fan sohasidagi qiziqarli fakt haqida post tayyorla.",
            "'Bilasizmi' rubrikasi uchun O'zbekiston tarixi yoki madaniyati haqida kam ma'lum fakt tayyorla.",
            "'Bilasizmi' rubrikasi uchun umumbashariy bilim sohasidan qiziqarli fakt tanlab post tayyorla.",
        ],
    },
    {
        "rubrika": "Viktorina",
        "time": time(18, 57),
        "days": None,
        "ideas": [
            "3 ta savoldan iborat, mahalliy tarix mavzusidagi viktorina post tayyorla (javoblar <tg-spoiler> ichida postning o'zida).",
            "3 ta savoldan iborat, umumiy bilim mavzusidagi viktorina post tayyorla (javoblar <tg-spoiler> ichida postning o'zida).",
        ],
    },
]


def now_tashkent() -> datetime:
    return datetime.now(timezone.utc).astimezone(TASHKENT_TZ)


def get_due_schedule_entries(now: "datetime | None" = None) -> list:
    """Hozirgi vaqtga (Toshkent) qarab, ishga tushirilishi kerak bo'lgan
    jadval yozuvlarini qaytaradi (odatda 0 yoki 1 ta, ba'zan bir necha
    rubrikaning vaqti bir vaqtga to'g'ri kelib qolsa - undan ko'p ham)."""
    now = now or now_tashkent()
    today = now.date()
    weekday = now.weekday()  # Dushanba=0 ... Yakshanba=6

    due = []
    for entry in SCHEDULE:
        if entry["days"] is not None and weekday not in entry["days"]:
            continue
        scheduled_dt = datetime.combine(today, entry["time"], tzinfo=TASHKENT_TZ)
        diff_seconds = (now - scheduled_dt).total_seconds()
        if 0 <= diff_seconds < TRIGGER_WINDOW_MINUTES * 60:
            due.append(entry)
    return due


def pick_idea(entry: dict, recent_idea_texts: list) -> str:
    """Oxirgi ishlatilgan g'oyalardan farqli birini tanlashga harakat qiladi -
    bir xil mavzu ketma-ket ikki marta chiqib qolmasligi uchun."""
    ideas = entry["ideas"]
    recent_set = set(recent_idea_texts or [])
    fresh = [i for i in ideas if i not in recent_set]
    pool = fresh if fresh else ideas
    return random.choice(pool)
