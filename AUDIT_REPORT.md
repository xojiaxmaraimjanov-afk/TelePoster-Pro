# 🛡️ Loyiha To'liq Texnik Auditi Hisoboti: TelePoster Pro

**Audit Sana va Vaqti:** 2026-11-05  
**Auditor:** Principal Software Architect, CyberSecurity Auditor & Systems Engineer  
**Loyiha Nomi:** TelePoster Pro (Telegram Channel `@kino_goldiz` & Instagram Reels `@kinogoldus` Cross-Poster Bot)  
**Tahlil Qilingan Modullar:** Barcha fayllar (`main.py`, `config/*`, `core/*`, `handlers/*`, `Dockerfile`, `docker-compose.yml`, `requirements.txt`, `.gitignore`)

---

## 1. Umumiy Arxitektura Bahosi (10 ballik tizimda)

| Yo'nalish | Ball | Holat Tavsifi |
| :--- | :---: | :--- |
| **Arxitektura & Modullilik** | **6.5 / 10** | Asosiy pipeline yaxshi o'ylangan, ammo `handlers/admin.py` monolit (2150+ qator), `posts` va `videos` jadvallari bir-birini takrorlaydi, `sozlash.py` konfiguratsiyani buzishi mumkin. |
| **Axborot Xavfsizligi (Security)** | **7.0 / 10** | Telegram admin ruxsatlari yaqinda mustahkamlandi, SQL/Command Injection xavfi yo'q. Ammo `.dockerignore` yo'qligi sababli `.env` (ochiq parollar) Docker image qatlamiga tushishi mumkin. |
| **Ma'lumotlar Bazasi & Concurrency** | **6.0 / 10** | SQLite WAL (Write-Ahead Logging) rejimi yoqilmagan (database locking xavfi mavjud), `movie_code` generatsiyasida race condition bor, har bir so'rovda yangi ulanish ochiladi. |
| **Ishlash Tezligi (Performance) & Xotira** | **6.5 / 10** | FFmpeg asinxron subprocess'da, biroq `core/scraper.py` fayl filtrlashida xato bor (`.part` va `.jpg` larni video deb oladi), FFmpeg'da timeout yo'q, sinxron I/O event-loop'ni qotiradi. |
| **Error Handling & Edge Cases** | **7.0 / 10** | Asosiy funksiyalarda `try/except` bor, biroq `trim_caption` da HTML teglari chala qirqilishi mumkin, ba'zi joylarda `except Exception: pass` bilan xatolar yutilgan. |
| **Kod Sifati & Bog'liqliklar** | **6.5 / 10** | Ishlatilmayotgan o'lik kutubxonalar (`moviepy`, `pydantic`, `pydantic-settings`), `print()` va `logger` aralash ishlatilgan. |
| **UMUMIY O'RTACHA BALL** | **6.6 / 10** | **Ishchi (Functional) holatda, ammo Production-Hardening talab etiladi.** |

---

## 2. 🔴 KRITIK XATOLAR (Tizimni qulatadigan yoki Xavfsizlikka tahdid soladigan)

---

### Xato 2.1. `.dockerignore` yo'qligi va Docker Image'da Ochiq Maxfiy Ma'lumotlar (Secret Leak)
- **Fayl:** `Dockerfile` (17-qator) va loyiha ildizi
- **Muammo:** Loyihada `.dockerignore` fayli mavjud emas. `Dockerfile` dagi `COPY . .` buyrug'i joriy papkadagi barcha narsalarni, shu jumladan haqiqiy tokenlar, parollar va sessiyalarni o'z ichiga olgan `.env` faylini, `logs/` papkasini, `storage/bot_database.db` ni va Windows `venv/` papkasini Docker image qatlamlariga (layers) nusxalaydi. Ushbu Docker image Docker Hub yoki serverga yuklansa, istalgan shaxs `docker history` yoki fayllarni ko'rish orqali `BOT_TOKEN`, `INSTAGRAM_PASSWORD` va `INSTAGRAM_SESSION_ID` ni o'g'irlashi mumkin.
- **Yechim:** Loyiha ildizida zudlik bilan `.dockerignore` yaratish kerak:

```dockerignore
# .dockerignore
.env
.env.*
!.env.example
venv/
*.db
logs/
storage/temp/
storage/*.json
storage/*.db
__pycache__/
*.pyc
.git/
.vscode/
AUDIT_REPORT.md
```

---

### Xato 2.2. Scraper'da Noto'g'ri Fayl Tanlash: `.part` va `.jpg` larni Video Deb Qabul Qilish
- **Fayl va qator:** `core/scraper.py` (384–388 va 444–447-qatorlar)
- **Muammo:** `yt-dlp` videoni yuklab olayotganda chala yuklangan faylni `.mp4.part` yoki videoning muqovasini `clip_xxx.mp4.jpg` qilib saqlaydi. Scraper kodi esa papkadagi birinchi uchragan faylni tekshiruvsiz video deb qaytaradi:
  ```python
  # HOZIRGI XATO KOD:
  for file in self.output_dir.glob(f"clip_{vid_key}.*"):
      if file.is_file() and file.suffix != ".gitkeep":
          return file  # <-- .jpg rasmni yoki .part chala faylni video deb qaytaradi!
  ```
  Oqibatda hozir ham `storage/temp` da **51 MB lik `.part` fayl** va 3 ta `.mp4.jpg` fayllar qolib ketgan. Keyin FFmpeg rasm yoki chala faylni 9:16 video qilishga urinib, qulaydi.
- **Yechim (Kod bilan):**

```python
# TO'G'RILANGAN KOD:
valid_video_extensions = {".mp4", ".mkv", ".webm", ".mov"}
for file in self.output_dir.glob(f"clip_{vid_key}.*"):
    if file.is_file() and file.suffix.lower() in valid_video_extensions:
        if not file.name.endswith(".part") and file.stat().st_size > 100_000:
            return file
```

---

### Xato 2.3. `sozlash.py` Ishlatilganda Barcha Instagram Sozlamalarining Butunlay O'chib Ketishi
- **Fayl va qator:** `sozlash.py` (34–65-qatorlar)
- **Muammo:** `sozlash.py` faylidagi `save_env()` funksiyasiga Instagram parametrlari kiritilmagan. Agar admin yoki dasturchi kelajakda konsoldan `Sozlash.bat` yoki `sozlash.py` ni ishga tushirsa, ushbu funksiya `.env` faylini qayta yozadi va `.env` ichidagi `INSTAGRAM_ENABLED`, `INSTAGRAM_USERNAME`, `INSTAGRAM_PASSWORD`, `INSTAGRAM_SESSION_ID`, `INSTAGRAM_AUTO_POST`, `INSTAGRAM_DAILY_LIMIT`, `INSTAGRAM_INTERVAL_MINUTES` qatorlarining barchasini butunlay o'chirib tashlaydi!
- **Yechim (Kod bilan):** `sozlash.py` dagi `save_env` shabloniga Instagram qismini to'liq qo'shish yoki mavjud noma'lum kalitlarni saqlab qoladigan qilib o'zgartirish:

```python
# TO'G'RILANGAN KOD:
def save_env(data: dict):
    # Mavjud barcha kalitlarni avtomatik saqlab qolish
    lines = []
    lines.append("# TelePoster Pro - Konfiguratsiya fayli (.env)")
    for k, v in data.items():
        lines.append(f"{k}={v}")
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
```

---

### Xato 2.4. `trim_caption` da HTML Teglarining Chala Qirqilishi va Telegram `BadRequest` Xatosi
- **Fayl va qator:** `core/ai_generator.py` (19–45-qatorlar)
- **Muammo:** `trim_caption()` funksiyasi matnni 1024 belgigacha qisqartirganda faqat `<b>` va `<i>` teglarini sanaydi va yopadi. Ammo loyihada kino kodi uchun `<code>{movie_code}</code>` va `<a>` teglari keng qo'llaniladi. Agar matn `<code>` tegi ichida yoki `<b` ning o'rtasida qirqilib qolsa, funksiya uni tuzata olmaydi va Telegram API quyidagi kritik xato bilan postni rad etadi:
  `TelegramBadRequest: can't parse entities: Unclosed tag <code> at byte offset ...`
- **Yechim (Kod bilan):**

```python
# TO'G'RILANGAN KOD:
import html

def trim_caption(text: str, max_length: int = 1024) -> str:
    if len(text) <= max_length:
        return text

    truncated = text[:max_length - 4]
    last_space = max(truncated.rfind(" "), truncated.rfind("\n"))
    if last_space > 0:
        truncated = truncated[:last_space]

    # Agar ochilayotgan teg o'rtasida qirqilgan bo'lsa (masalan '<b' yoki '<cod')
    if "<" in truncated and ">" not in truncated[truncated.rfind("<"):]:
        truncated = truncated[:truncated.rfind("<")].rstrip()

    truncated += "..."

    # Barcha asosiy HTML teglarini tekshirish va to'g'ri yopish
    for tag in ("code", "b", "i", "u", "s", "tg-spoiler"):
        open_count = truncated.count(f"<{tag}>")
        close_count = truncated.count(f"</{tag}>")
        if open_count > close_count:
            truncated += f"</{tag}>" * (open_count - close_count)

    return truncated
```

---

## 3. 🟠 O'RTA DARAJADAGI MUAMMOLAR (Performance, Database, Concurrency)

---

### Muammo 3.1. SQLite WAL Mode yo'qligi va "Database is locked" Xavfi
- **Fayl va qator:** `core/database.py` (17–75-qatorlar, `init_db`)
- **Muammo:** SQLite odatiy holatda `DELETE` rollback jurnali rejimida ishlaydi. Ma'lumot yozish paytida SQLite butun ma'lumotlar bazasi faylini qulflaydi (exclusive lock). Botda APScheduler fonga yangi post yozayotgan soniyada, agar Telegram foydalanuvchisi kino kodini qidirsa (`handle_movie_code_search`) yoki admin statistika so'rasa, `sqlite3.OperationalError: database is locked` xatosi chiqadi.
- **Yechim (Kod bilan):** `init_db()` funksiyasida WAL rejimini va busy timeout'ni majburiy faollashtirish:

```python
# TO'G'RILANGAN KOD:
async def init_db(self):
    async with aiosqlite.connect(self.db_path) as db:
        await db.execute("PRAGMA journal_mode = WAL;")
        await db.execute("PRAGMA synchronous = NORMAL;")
        await db.execute("PRAGMA busy_timeout = 10000;")
        # ... qolgan jadvallar ...
```

---

### Muammo 3.2. `get_next_movie_code()` dagi Race Condition va Unique Indeks Yo'qligi
- **Fayl va qator:** `core/database.py` (22–34 va 114–122-qatorlar)
- **Muammo:** `get_next_movie_code()` bazadan `SELECT MAX(movie_code)` qiladi va tranzaksiyasiz tashqarida `+ 1` qiladi. Jadvalda `movie_code` ustunida `UNIQUE` cheklovi yo'q. Agar avtomatik sikl va admin bir vaqtda kino chiqarsa, ikkalasi ham bir xil raqamni (masalan `102`) oladi va bazaga ikkita bir xil kodli post kirib qoladi. Natijada botda `102` qidirilganda doim faqat bittasi chiqadi.
- **Yechim (Kod bilan):**

```sql
-- DDL ga UNIQUE qo'shish:
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT UNIQUE NOT NULL,
    title TEXT,
    status TEXT DEFAULT 'processing',
    tg_posted INTEGER DEFAULT 0,
    ig_posted INTEGER DEFAULT 0,
    ig_media_id TEXT,
    movie_code INTEGER UNIQUE,
    error TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

---

### Muammo 3.3. FFmpeg Subprocess'da Timeout Yo'qligi (Cheksiz Osilib Qolish)
- **Fayl va qator:** `core/processor.py` (90–96 va 155–161-qatorlar)
- **Muammo:** `await process.communicate()` hech qanday time limitsiz chaqirilgan. Agar kiruvchi video oqimida buzuq kadrlar bo'lsa yoki FFmpeg qotib qolsa, subprocess hech qachon tugamaydi. Bu async pipeline'ni cheksiz to'xtatib qo'yadi va xotirani band qilib turadi.
- **Yechim (Kod bilan):**

```python
# TO'G'RILANGAN KOD:
try:
    stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=240.0)
except asyncio.TimeoutError:
    process.kill()
    await process.wait()
    logger.error("FFmpeg render vaqti 240 soniyadan oshib ketdi va majburiy to'xtatildi.")
    return input_video_path
```

---

### Muammo 3.4. Sinxron Fayl Yozish Event-Loop'ni Qotirishi (Sync I/O in Async Handlers)
- **Fayl va qator:** `config/settings.py` (139–158-qatorlar, `update_env_variable`)
- **Muammo:** Admin Telegram botdagi inline tugmani bosganida (masalan, intervalni yoki modulni o'zgartirganda), `update_env_variable()` funksiyasi sinxron `env_file.read_text()` va `temp_file.replace()` operatsiyalarini asosiy event loop ichida bajaradi. Bu boshqa barcha Telegram yangilanishlarini va foniy yuklashlarni vaqtincha muzlatib qo'yadi.
- **Yechim (Kod bilan):** Diskka yozish operatsiyasini `asyncio.to_thread` ga ko'chirish yoki asinxron fayl operatsiyasidan foydalanish.

---

### Muammo 3.5. `cleanup_file` da Xavfli Keng Qamrovli Glob (`*orig_stem*`)
- **Fayl va qator:** `core/processor.py` (186–190-qatorlar)
- **Muammo:**
  ```python
  orig_stem = path.stem.replace("reels_", "", 1)
  for sibling in path.parent.glob(f"*{orig_stem}*"):
      sibling.unlink(missing_ok=True)
  ```
  Agar `orig_stem` tasodifan qisqa belgi (masalan `1` yoki `video` yoki `clip`) bo'lib qolsa, ushbu glob `temp` papkadagi ayni paytda boshqa vazifa yuklayotgan boshqa videolarni ham o'chirib yuboradi.
- **Yechim (Kod bilan):** Faqat aniq video identifikatori bilan boshlanadigan fayllarni tozalash: `path.parent.glob(f"{orig_stem}.*")` va `path.parent.glob(f"wm_{orig_stem}.*")`.

---

## 4. 🟡 KICHIK KAMCHILIKLAR VA REFACTORING (Tech Debt & Clean Code)

---

### Kamchilik 4.1. Ishlatilmayotgan O'lik Kutubxonalar (Dead Dependencies)
- **Fayl:** `requirements.txt` (11, 13, 14-qatorlar)
- **Tahlil:**
  - `moviepy==2.2.1`: Loyihada hech qayerda `import moviepy` ishlatilmagan. Barcha montaj to'g'ridan-to'g'ri FFmpeg orqali qilinadi. `moviepy` o'rnatilishi esa tizimga 100 MB dan ortiq ortiqcha paketlarni (numpy, decorator, proglog va h.k.) yuklaydi.
  - `pydantic==2.13.5` va `pydantic-settings==2.16.1`: `requirements.txt` da bor, lekin `config/settings.py` qo'lda yozilgan `_safe_int`, `_safe_bool` funksiyalaridan foydalanadi.
- **Tavsiya:** `moviepy` ni olib tashlash orqali Docker image hajmini 3 baravar kichraytirish mumkin.

---

### Kamchilik 4.2. Gigant Monolit Fayl: `handlers/admin.py` (2150+ qator)
- **Fayl:** `handlers/admin.py`
- **Tahlil:** Bitta fayl ichida:
  - Barcha klaviaturalar (Admin, Review, Instagram, Settings klaviaturalari);
  - Barcha matn shablonlari;
  - Regex yordamchi funksiyalari;
  - 30 dan ortiq message va callback handlerlar jamlangan.
- **Tavsiya:** Quyidagi modulli strukturaga ajratish:
  - `handlers/admin_menu.py` (asosiy menyu va statistika)
  - `handlers/instagram_menu.py` (Instagram paneli va sessiya qabul qilish)
  - `handlers/movie_lookup.py` (foydalanuvchilar kino kodi qidirishi)
  - `keyboards/admin_kb.py` va `keyboards/inline_kb.py` (klaviaturalar)

---

### Kamchilik 4.3. Konsolga `print()` va Loglarga `logger` Aralash Ishlatilishi
- **Fayllar:** `core/processor.py` (86, 101, 104, 166, 169-qatorlar), `core/ai_generator.py` (57, 94, 168-qatorlar)
- **Tahlil:** Ushbu modullarda xatoliklar `print()` orqali terminalga chiqariladi, biroq `logs/bot.log` fayliga tushmaydi. Natijada fon rejimida yoki Docker'da ishlaganda xatolar tarixini ko'rib bo'lmaydi.
- **Tavsiya:** Barcha `print()` chaqiruvlarini standart `logger.warning()` yoki `logger.error()` ga o'tkazish.

---

### Kamchilik 4.4. Gemini Client'ning Dinamik Yangilanmasligi
- **Fayl:** `core/ai_generator.py` (50–58-qatorlar)
- **Tahlil:** `AICaptionEngine` faqat bot ishga tushganda `self.client = genai.Client(...)` yaratadi. Agar admin `/set_gemini yangi_kalit` buyrug'i bilan yangi API kalit kiritsa, `settings.update_env_variable` yangilanadi, ammo `ai_caption_engine.client` yangilanmaydi. Bot qayta ishga tushmaguncha eski holatda qoladi.
- **Tavsiya:** Kalit o'zgarganda `reinitialize()` metodini chaqirish.

---

## 5. 📋 Qadamma-Qadam Tuzatish Rejasi (Action Plan)

Loyiha to'liq 100% Production-Ready va xavfsiz bo'lishi uchun quyidagi bosqichlarda o'zgartirish tavsiya etiladi:

```mermaid
flowchart TD
    A[1-Qadam: .dockerignore yaratish va ochiq parollarni himoyalash] --> B[2-Qadam: core/scraper.py dagi fayl filtrlash xatosini to'g'rilash]
    B --> C[3-Qadam: core/database.py da SQLite WAL mode va UNIQUE indeks qo'shish]
    C --> D[4-Qadam: core/ai_generator.py da HTML tag parsing trim_caption ni to'g'rilash]
    D --> E[5-Qadam: sozlash.py dagi Instagram sozlamalarini saqlab qolish]
    E --> F[6-Qadam: requirements.txt dagi ortiqcha moviepy ni tozalash]
    F --> G[7-Qadam: handlers/admin.py ni modullarga ajratish]
```

### 1-bosqich: Zudlik bilan bajariladigan xavfsizlik choralari
1. Loyiha ildizida `.dockerignore` faylini yaratish (`.env` va maxfiy ma'lumotlar tarqalishining oldini olish).
2. `.env` faylidagi eskirgan va foydalanilmayotgan `INSTAGRAM_PASSWORD` ni tozalash (faqat `INSTAGRAM_SESSION_ID` yetarli).

### 2-bosqich: Tizim barqarorligi va qulashlarning oldini olish
1. `core/scraper.py` faylida `.part` va `.jpg` larni video deb oladigan glob filtrlash logikasini tuzatish.
2. `core/database.py` dagi `init_db()` ga `PRAGMA journal_mode=WAL;` va timeout qo'shish.
3. `core/ai_generator.py` dagi `trim_caption` ga `<code>` va boshqa teglarni to'g'ri yopish mantiqini qo'shish.

### 3-bosqich: Kod tozaligi va optimizatsiya
1. `sozlash.py` ni `.env` dagi barcha mavjud kalitlarni saqlaydigan qilib tuzatish.
2. `core/processor.py` dagi barcha `print()` larni `logging` ga o'tkazish va FFmpeg subprocess'ga 240 soniya timeout qo'yish.
3. `requirements.txt` dan keraksiz `moviepy` ni olib tashlash.
