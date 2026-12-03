"""
TelePoster Pro - Tizim Sozlamalari (Configuration)
"""
import os
import re
from pathlib import Path
from dotenv import load_dotenv

# Asosiy papkalar yo'llari
BASE_DIR = Path(__file__).resolve().parent.parent
STORAGE_DIR = BASE_DIR / "storage"
TEMP_DIR = STORAGE_DIR / "temp"
CLIPS_DIR = STORAGE_DIR / "clips"
DB_PATH = STORAGE_DIR / "bot_database.db"

# Kerakli kataloglarni mavjudligini ta'minlash
TEMP_DIR.mkdir(parents=True, exist_ok=True)
CLIPS_DIR.mkdir(parents=True, exist_ok=True)

# .env faylini yuklash
ENV_FILE = BASE_DIR / ".env"
if ENV_FILE.exists():
    load_dotenv(ENV_FILE)
else:
    load_dotenv()


def _clean_env(env_var: str, default: str = "") -> str:
    """Muhit o'zgaruvchisini bo'sh joy, qo'shtirnoq va tasodifiy 'KEY=' prefiksidan tozalaydi"""
    val = os.getenv(env_var, default).strip()
    if not val:
        return default
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        val = val[1:-1].strip()
    prefix_match = re.match(rf"^{re.escape(env_var)}\s*=\s*(.+)$", val, flags=re.IGNORECASE)
    if prefix_match:
        val = prefix_match.group(1).strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        val = val[1:-1].strip()
    return val


def _safe_int(env_var: str, default: int) -> int:
    """Xatoliksiz butun songa o'tkazish (bo'sh yoki noto'g'ri qiymatda default qaytaradi)"""
    val = _clean_env(env_var, "")
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        return default


def _safe_bool(env_var: str, default: bool) -> bool:
    """Xatoliksiz mantiqiy (bool) qiymatga o'tkazish"""
    val = _clean_env(env_var, "").lower()
    if not val:
        return default
    return val in ("true", "1", "yes", "y", "ha")


class Settings:
    """Ilova parametrlarini xavfsiz boshqarish klassi"""

    # Telegram sozlamalari
    BOT_TOKEN: str = _clean_env("BOT_TOKEN", "")
    CHANNEL_ID: str = _clean_env("CHANNEL_ID", "")
    ADMIN_ID: int = _safe_int("ADMIN_ID", 0)
    ADMIN_USERNAME: str = _clean_env("ADMIN_USERNAME", "@xojiaxmad_01")

    # Ishlash rejimi: "REVIEW" (admin tasdiqlashi) yoki "AUTO" (to'g'ridan-to'g'ri kanalga)
    POST_MODE: str = _clean_env("POST_MODE", "REVIEW").upper()

    # AI (Gemini) API kaliti
    GEMINI_API_KEY: str = _clean_env("GEMINI_API_KEY", "")

    # AI Avtopilot (Telegram va YouTube kanallarini mustaqil tahlil qilib yuritish)
    AI_AUTOPILOT_ENABLED: bool = _safe_bool("AI_AUTOPILOT_ENABLED", True)

    # TMDB API kaliti (Rasmiy kinolar bazasi, afisha va treylerlar)
    TMDB_API_KEY: str = _clean_env("TMDB_API_KEY", "")

    # Rejalashtiruvchi sozlamalari (xavfsiz standartlar)
    SCRAPE_INTERVAL_MINUTES: int = _safe_int("SCRAPE_INTERVAL_MINUTES", 140)
    DAILY_POST_LIMIT: int = _safe_int("DAILY_POST_LIMIT", 6)
    ACTIVE_HOURS_START: int = _safe_int("ACTIVE_HOURS_START", 9)
    ACTIVE_HOURS_END: int = _safe_int("ACTIVE_HOURS_END", 23)

    # Kontent turi: "MIXED" (Ikkalasi navbatma-navbat), "MOVIES" (Faqat to'liq kino), "SHORTS" (Faqat qisqa video)
    CONTENT_TYPE: str = _clean_env("CONTENT_TYPE", "MIXED").upper()

    # Qidiruv kalit so'zlari
    _raw_keywords = _clean_env("SEARCH_KEYWORDS", "kinolar,tarjima kinolar,yangi filmlar,kino premyera")
    SEARCH_KEYWORDS: list[str] = [k.strip() for k in _raw_keywords.split(",") if k.strip()]

    # Video Watermark va Mualliflik huquqi xavfsizligi
    ALLOW_VIDEO_DOWNLOAD: bool = _safe_bool("ALLOW_VIDEO_DOWNLOAD", False)
    WATERMARK_TEXT: str = _clean_env("WATERMARK_TEXT", "@kino_goldiz")
    ENABLE_WATERMARK: bool = _safe_bool("ENABLE_WATERMARK", True)

    # Instagram sozlamalari (Reels Cross-posting)
    INSTAGRAM_ENABLED: bool = _safe_bool("INSTAGRAM_ENABLED", False)
    INSTAGRAM_USERNAME: str = _clean_env("INSTAGRAM_USERNAME", "")
    INSTAGRAM_PASSWORD: str = _clean_env("INSTAGRAM_PASSWORD", "")
    INSTAGRAM_SESSION_ID: str = _clean_env("INSTAGRAM_SESSION_ID", "")
    INSTAGRAM_AUTO_POST: bool = _safe_bool("INSTAGRAM_AUTO_POST", False)
    INSTAGRAM_DAILY_LIMIT: int = _safe_int("INSTAGRAM_DAILY_LIMIT", 5)
    INSTAGRAM_INTERVAL_MINUTES: int = _safe_int("INSTAGRAM_INTERVAL_MINUTES", 120)
    INSTAGRAM_SESSION_FILE: Path = STORAGE_DIR / "instagram_session.json"
    INSTAGRAM_PROXY: str = _clean_env("INSTAGRAM_PROXY", "")

    # YouTube sozlamalari (Shorts Cross-posting)
    YOUTUBE_ENABLED: bool = _safe_bool("YOUTUBE_ENABLED", True)
    YOUTUBE_AUTO_POST: bool = _safe_bool("YOUTUBE_AUTO_POST", True)
    YOUTUBE_CHANNEL_NAME: str = _clean_env("YOUTUBE_CHANNEL_NAME", "Kinogolduz")

    # Yo'llar
    BASE_DIR = BASE_DIR
    STORAGE_DIR = STORAGE_DIR
    TEMP_DIR = TEMP_DIR
    DB_PATH = DB_PATH

    @classmethod
    def is_unlimited(cls) -> bool:
        """Kunlik limit cheksizmi?"""
        return cls.DAILY_POST_LIMIT <= 0 or cls.DAILY_POST_LIMIT >= 9999

    @classmethod
    def is_24_7(cls) -> bool:
        """24/7 rejim yoqilganmi?"""
        return cls.ACTIVE_HOURS_START == 0 and cls.ACTIVE_HOURS_END >= 23

    @classmethod
    def update_env_variable(cls, key: str, value: str):
        """ .env faylidagi o'zgaruvchini yangilaydi va xotiradagi tipni to'g'ri o'rnatadi """
        # Yangi qator belgilaridan tozalash
        clean_value = str(value).replace("\r", "").replace("\n", "").strip()

        int_keys = {
            "SCRAPE_INTERVAL_MINUTES", "DAILY_POST_LIMIT", "ACTIVE_HOURS_START", "ACTIVE_HOURS_END",
            "ADMIN_ID", "INSTAGRAM_DAILY_LIMIT", "INSTAGRAM_INTERVAL_MINUTES"
        }
        bool_keys = {"ENABLE_WATERMARK", "ALLOW_VIDEO_DOWNLOAD", "INSTAGRAM_ENABLED", "INSTAGRAM_AUTO_POST", "YOUTUBE_ENABLED", "YOUTUBE_AUTO_POST"}
        list_keys = {"SEARCH_KEYWORDS"}

        if key in int_keys:
            try:
                setattr(cls, key, int(clean_value))
            except ValueError:
                setattr(cls, key, clean_value)
        elif key in bool_keys:
            bool_res = clean_value.lower() in ("true", "1", "yes", "y", "ha")
            setattr(cls, key, bool_res)
            clean_value = "true" if bool_res else "false"
        elif key in list_keys:
            parsed_list = [k.strip() for k in clean_value.split(",") if k.strip()]
            setattr(cls, key, parsed_list)
        else:
            setattr(cls, key, clean_value)

        env_file = cls.BASE_DIR / ".env"
        if not env_file.exists():
            return

        try:
            content = env_file.read_text(encoding="utf-8")
            lines = content.splitlines()
            updated = False
            new_lines = []
            for line in lines:
                if line.startswith(f"{key}=") or line.startswith(f"{key} ="):
                    new_lines.append(f"{key}={clean_value}")
                    updated = True
                else:
                    new_lines.append(line)
            if not updated:
                new_lines.append(f"{key}={clean_value}")

            # Atomik saqlash (ma'lumotlar yo'qolishining oldini olish)
            temp_file = cls.BASE_DIR / ".env.tmp"
            temp_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
            temp_file.replace(env_file)
        except Exception as e:
            print(f"[Settings] .env faylini saqlashda xatolik: {e}")

    @classmethod
    def validate(cls) -> list[str]:
        """Tizim ishga tushishi uchun muhim sozlamalarni to'liq tekshiradi"""
        errors = []

        # Token tekshiruvi (zamonaviy bot tokenlari 35-50 belgi oralig'ida bo'ladi)
        if not cls.BOT_TOKEN or cls.BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
            errors.append("BOT_TOKEN kiritilmagan! .env fayliga Telegram bot tokeningizni kiriting.")
        elif not re.match(r"^\d{8,12}:[A-Za-z0-9_-]{35,50}$", cls.BOT_TOKEN):
            errors.append("BOT_TOKEN formati noto'g'ri ko'rinadi (masalan: 123456789:ABCDefgh...).")

        # Kanal va Admin tekshiruvi
        if not cls.CHANNEL_ID or cls.CHANNEL_ID == "@kanalingiz":
            errors.append("CHANNEL_ID ko'rsatilmagan! Masalan: @kino_goldiz")

        if cls.ADMIN_ID <= 0:
            errors.append("ADMIN_ID ko'rsatilmagan! Bot adminining Telegram raqamli ID si kerak.")

        # Rejimlar tekshiruvi
        if cls.POST_MODE not in ("AUTO", "REVIEW"):
            errors.append(f"POST_MODE noto'g'ri ({cls.POST_MODE}). Faqat AUTO yoki REVIEW bo'lishi mumkin.")

        if cls.CONTENT_TYPE not in ("MIXED", "MOVIES", "SHORTS"):
            errors.append(f"CONTENT_TYPE noto'g'ri ({cls.CONTENT_TYPE}). Faqat MIXED, MOVIES yoki SHORTS bo'lishi mumkin.")

        if not (0 <= cls.ACTIVE_HOURS_START <= 23) or not (0 <= cls.ACTIVE_HOURS_END <= 24):
            errors.append("Faol soatlar oralig'i (ACTIVE_HOURS_START/END) 0 dan 24 gacha bo'lishi kerak.")

        return errors


settings = Settings()
