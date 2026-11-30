# 🚀 TelePoster Pro — Kino va Video Avto-Post Tizimi

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%20%7C%203.12-blue?logo=python" alt="Python Version">
  <img src="https://img.shields.io/badge/Framework-aiogram%203.x-green?logo=telegram" alt="aiogram 3">
  <img src="https://img.shields.io/badge/AI-Google%20Gemini-orange?logo=google" alt="Google Gemini AI">
  <img src="https://img.shields.io/badge/Video-FFmpeg-red?logo=ffmpeg" alt="FFmpeg">
  <img src="https://img.shields.io/badge/License-MIT-yellow" alt="License">
</p>

**TelePoster Pro** — Telegram kanallari, Instagram Reels va YouTube Shorts uchun to'liq avtomatlashtirilgan, sun'iy intellekt (AI) bilan boyitilgan professional cross-posting va kontent boshqaruv boti.

---

## ⚡ Asosiy Imkoniyatlar

1. 🎬 **3 Tomonlama Cross-Posting:**
   - Bitta film yoki video qismini bir vaqtning o'zida **Telegram**, **Instagram Reels** va **YouTube Shorts**'ga unikal kod bilan e'lon qilish.
2. 🤖 **Google Gemini AI Strateg & Vision:**
   - Har bir post uchun viral sarlavhalar, sharhlar va xeshteglar avtomatik generatsiya qilinadi.
   - Multimodal Vision: YouTube Studio skrinshotlari, xatoliklar yoki afishalarni botga tashlab, zudlik bilan tahlil va tavsiyalar olish mumkin.
3. 🎥 **Video Protsessor (FFmpeg):**
   - Videolarni 9:16 vertikal formatga keltirish.
   - Matnli va grafik watermark tamg'alarini video ustiga chiroyli joylashtirish.
4. 👑 **Super Admin & RBAC Tizimi:**
   - Jamoa adminlarini qo'shish va ularga alohida ruxsatlar (Kino, Shorts, YouTube, Instagram, AI) berish.
   - Adminlik muddati tugaganda avtomatik ogohlantirish va rollarni bekor qilish.
5. 📅 **24/7 Avtomatlashtirilgan Reja (APScheduler):**
   - Belgilangan oraliq (masalan, har 3 soatda) avtomatik postlar chiqarish.
   - Har 24 soatda barcha platformalar bo'yicha to'liq statistik hisobot.
6. 🛡 **Moderatsiya Rejimlari:**
   - **REVIEW:** Post kanalga chiqishdan oldin adminga yuboriladi (Tasdiqlash / Rad etish / AI qayta yozish).
   - **AUTO:** To'g'ridan-to'g'ri to'liq avtomat tarzda e'lon qilinadi.

---

## 📁 Loyiha Strukturasi

```text
TelePoster-Pro/
├── config/              # Sozlamalar va muhit o'zgaruvchilari
├── core/                # Asosiy modullar (AI, Video, Uploader, DB, Scheduler)
│   ├── ai_generator.py          # Google Gemini matn generatori
│   ├── ai_youtube_strategist.py # Gemini Vision & YouTube strateg
│   ├── database.py              # Asinxron SQLite ma'lumotlar bazasi
│   ├── video_engine.py          # FFmpeg video qayta ishlash
│   ├── youtube_uploader.py      # YouTube Data API v3 uploader
│   ├── instagram_poster.py      # Instagram Reels avtoposting
│   └── scheduler.py             # APScheduler vazifalar menejeri
├── handlers/            # Telegram bot handlerlari (aiogram 3)
│   ├── admin.py                 # Admin boshqaruv paneli va rasm tahlili
│   ├── common.py                # Asosiy buyruqlar va menyu
│   └── keyboards.py             # Inline va Reply tugmalar
├── storage/             # Ma'lumotlar bazasi, tokenlar va kesh (gitignored)
├── api_server.py        # Webhook va Web monitoring API
├── main.py              # Asosiy kirish nuqtasi (Entrypoint)
├── requirements.txt     # Python kutubxonalari
├── Dockerfile           # Docker konteyner fayli
└── .env.example         # Konfiguratsiya andozasi
```

---

## 🛠 O'rnatish va Ishga Tushirish

### 1. Repozitoriyani klonlash:
```bash
git clone https://github.com/xojiaxmaraimjanov-afk/TelePoster-Pro.git
cd TelePoster-Pro
```

### 2. Virtual muhit yaratish va kutubxonalarni o'rnatish:
```bash
python -m venv venv
# Windows:
venv\Scripts\activate
# Linux/macOS:
source venv/bin/activate

pip install -r requirements.txt
```

### 3. Konfiguratsiyani sozlash:
`.env.example` faylidan nusxa olib `.env` yarating va o'z ma'lumotlaringizni kiriting:
```bash
cp .env.example .env
```

`.env` dagi asosiy parametrlar:
- `BOT_TOKEN`: Telegram [@BotFather](https://t.me/BotFather) dan olingan bot tokeni.
- `CHANNEL_ID`: Postlar chiqadigan asosiy kanal (`@kanal_nomi`).
- `ADMIN_ID`: Bosh admin Telegram ID raqami.
- `GEMINI_API_KEY`: Google AI Studio API kaliti.

### 4. Ishga tushirish:
```bash
# Windows uchun tayyor skript:
.\Ishga_Tushirish.bat

# Yoki to'g'ridan-to'g'ri:
python main.py
```

---

## 🐳 Docker Orqali Ishga Tushirish

```bash
docker-compose up -d --build
```

---

## 🔒 Xavfsizlik

Maxfiy ma'lumotlar (`.env`, tokenlar, sessiyalar, bazalar) `.gitignore` ro'yxatiga kiritilgan va ochiq repozitoriyaga chiqmaydi.

---

## 📄 Litsenziya

Ushbu loyiha [MIT](LICENSE) litsenziyasi ostida tarqatiladi.
