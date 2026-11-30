# TelePoster Pro - O'zgarishlar va Yangilanishlar Hisoboti (2026-11-10)

## 👑 1. Asoschi va Rahbar ma'lumotlari:
- **Asoschi va Super Admin:** 👑 **Kino Gold / Xojiaxmad**
- **Telegram Username:** `@xojiaxmad_01`
- **Telegram ID:** `5081174452`
- **Barcha joylarda nom to'g'rilandi:**
  - `core/database.py`
  - `handlers/admin.py` (`/start`, `ℹ️ Bot haqida`, tizim ma'lumotlari)
  - `storage/bot_database.db` (Super Admin profili)

---

## 👥 2. Adminlar boshqaruvi va Maxfiylik:
- **Super Adminni ro'yxatdan yashirish:**
  - Bosh Administrator (`5081174452`) adminlar ro'yxatida ko'rsatilmaydi, faqat qo'shilgan yordamchi adminlar chiqadi.
  - Qo'shimcha admin bo'lmaganida: *«ℹ️ Hozircha qo'shimcha administratorlar qo'shilmagan»* deb xabar chiqadi.
- **2 xil Admin darajasi (Rollari):**
  - 👑 **Super Admin (Polniy dostup):** Barcha 9 ta huquq yoqiladi (kinolar, shorts, statistika, jadval/cron, YouTube, Instagram, AI strateg, kino qidiruv, admin qo'shish).
  - 👤 **Oddiy Admin (Faqat kino & taklif):** Faqat kino qo'shish (`can_post_movie=1`), shorts (`can_post_shorts=1`) va kino qidiruv/taklif (`can_search_movies=1`) ruxsatlari beriladi. Qolgan bo'limlar to'liq yopiq bo'ladi.
- **Tezkor rol almashtirish tugmalari:**
  - `[👑 Super Admin qilish (Polniy dostup)]`
  - `[👤 Oddiy Admin qilish (Faqat kino & taklif)]`
  - Faol rol `(Hozir faol) ✅` belgisi bilan ajratib ko'rsatiladi.

---

## ⏳ 3. Adminlarga Soat va Muddat (Obuna) Tizimi:
- **Ma'lumotlar bazasi ustunlari:**
  - `expires_at TEXT` (Tugash vaqti: `YYYY-MM-DD HH:MM:SS`)
  - `duration_label TEXT` («1 oylik (30 kun)», «6 oylik (180 kun)», «1 yillik (365 kun)», «Umrbod»)
  - `is_expired INTEGER` (1 = muddati o'tgan)
  - `warned_expiring INTEGER` (1 = 24 soatlik ogohlantirish yuborilgan)
- **1 bosishda muddat belgilash tugmalari:**
  - `[⏳ 1 oy (30 kun)]` — 30 kunlik muddat beradi (faol bo'lsa +30 kunga uzaytiradi).
  - `[⏳ 6 oy (180 kun)]` — 180 kunlik (6 oylik) muddat.
  - `[⏳ 1 yil (365 kun)]` — 365 kunlik (1 yillik) muddat.
  - `[♾ Umrbod (Cheksiz)]` — Cheksiz muddat.
  - `[✍️ Qo'lda kun/soat yozish]` — Istalgan vaqtni yozish (`15 kun`, `45 kun`, `12 soat`, `2 oy`).
  - `[⏹ Muddatni to'xtatish]` — Zudlik bilan admin huquqlarini to'xtatish (muzlatish).
- **Avtomatik tugash (Auto-expire):**
  - **Real-time tekshiruv:** `has_admin_permission` har bir buyruqda tekshiradi, muddati o'tgan bo'lsa huquqlar darhol bloklanadi.
  - **Avtomatik Scheduler:** Har 5 daqiqada muddati tugagan adminlarni aniqlaydi:
    - Super Adminga xabar beradi (`⚠️ Adminlik muddati tugadi`).
    - Adminga xabar beradi (`⚠️ Sizning adminlik muddatingiz tugadi`).
    - 24 soat qolganda eslatma yuboradi.

---

## 💎 4. VIP Tariflar va Narxlar:
- 1 oylik: 15 000 so'm
- 6 oylik: 75 000 so'm
- 1 yillik: 120 000 so'm
- Administrator: `@xojiaxmad_01`

---

## 📦 5. Yaratilgan zaxira (Backup) fayllari:
1. `Desktop/TelePoster_Pro_Backup_20261110_110401.zip`
2. `storage/backups/TelePoster_Pro_Full_Latest.zip`
3. `storage/backups/bot_database_20261110_110401.db`
4. `storage/backups/latest/bot_database.db`
5. `C:\Projects\TelePoster` (Ko'zgu nusxa)
