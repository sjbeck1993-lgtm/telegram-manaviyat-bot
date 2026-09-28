# Render'da ishga tushirish

## 1. Neon'da baza yaratish
1. console.neon.tech → loyihangizni oching (yoki yangi Project yarating).
2. "Connection string" (yoki "Connection details") bo'limidan `postgresql://...` ko'rinishidagi
   to'liq ulanish satrini nusxalab oling. Bu `DATABASE_URL` bo'ladi.

## 2. Render'da Web Service yaratish
1. render.com → "New +" → "Web Service".
2. Shu kodni saqlagan GitHub repo'ni tanlang.
3. Sozlamalar:
   - **Runtime:** Python 3
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   - **Instance Type:** Free
4. "Environment" bo'limiga quyidagi o'zgaruvchilarni qo'shing:

| Kalit | Qiymat |
|---|---|
| `TELEGRAM_BOT_TOKEN` | @BotFather bergan token |
| `TELEGRAM_CHANNEL_USERNAME` | masalan `@yangiqorgonmanaviyatsektori` |
| `GEMINI_API_KEY` | Google AI Studio kaliti |
| `DATABASE_URL` | Neon'dan olingan connection string |
| `ADMIN_IDS` | vergul bilan, masalan `1935670925` |
| `WEBHOOK_SECRET` | o'zingiz o'ylab topgan uzun tasodifiy matn |
| `CRON_SECRET` | o'zingiz o'ylab topgan yana bir tasodifiy matn |

`RENDER_EXTERNAL_URL` maxsus qo'shish shart emas — Render buni avtomatik beradi.

5. "Create Web Service" tugmasini bosing. Deploy tugagach, servis ishga tushganda
   webhook o'zi avtomatik ro'yxatdan o'tadi (log'larda "Webhook o'rnatildi" yozuvini
   ko'rasiz).

## 3. cron-job.org'da soatlik tekshiruv sozlash
1. cron-job.org'da ro'yxatdan o'ting (karta shart emas).
2. "Create cronjob":
   - **URL:** `https://<sizning-render-manzilingiz>.onrender.com/cron/<CRON_SECRET>`
   - **Schedule:** har 5 daqiqada (`*/5 * * * *`)
3. Saqlang. Shu servis endi har 5 daqiqada botni "uyg'otib", muddati (1 soat) o'tgan
   postlarni avtomatik kanalga joylab turadi.

### Zaxira: GitHub Actions
cron-job.org ketma-ket xatolardan keyin vazifani o'zi o'chirib qo'yishi mumkin.
Shunga qarshi repo'da `.github/workflows/keepalive.yml` bor. Yoqish uchun GitHub'da
**Settings → Secrets and variables → Actions → New repository secret**:
- **Name:** `CRON_URL`
- **Secret:** `https://<sizning-render-manzilingiz>.onrender.com/cron/<CRON_SECRET>`

## 4. Tekshirish
Bot username'ingizga (@rmmmpostbot) Telegram'da yozing — istalgan g'oyani yuboring.
Bir necha soniyada rasm + matn bilan preview kelishi kerak, ostida "Bekor qilish" va
"Qayta yaratish" tugmalari bilan.

## 5. Bot ishlamay qolsa
Brauzerda oching: `https://<sizning-render-manzilingiz>.onrender.com/diag/<CRON_SECRET>`.
Sahifa Telegram webhook, baza (Neon), Gemini modellari va sozlamalarning holatini
ko'rsatadi - "XATO" yozilgan joy muammo qayerdaligini bildiradi.

Neon connection string'dagi `channel_binding=require` qismini kod o'zi olib tashlaydi
(asyncpg uni tushunmaydi) - satrni o'zgartirmasdan qo'yavering.

## 6. Neon limiti tugasa
`/diag` da `exceeded the quota` chiqsa, Neon bepul oylik limiti tugagan. Limit har oyning
boshida yangilanadi. Kutmaslik uchun console.neon.tech'da yangi Project yarating, yangi
connection string'ni Render'dagi `DATABASE_URL` ga qo'ying - jadvallar o'zi yaratiladi.
Kod bazaga faqat kerak bo'lganda murojaat qiladi va joylangan postlarning rasmlarini
o'chiradi, shuning uchun limit endi tez tugamasligi kerak.
