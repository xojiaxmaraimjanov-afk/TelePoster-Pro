"""
TelePoster Pro - Oson Sozlash Ustasi (Interactive Setup Wizard)
Terminal orqali .env faylini to'ldirish va yangilash
"""
import sys
from pathlib import Path

# UTF-8 qo'llab-quvvatlash
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdin.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"


def parse_env() -> dict:
    """Mavjud .env faylini lug'at sifatida o'qiydi"""
    data = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                data[k.strip()] = v.strip()
    return data


def save_env(data: dict):
    """Barcha parametrlarni (jumladan Instagram sozlamalarini) xavfsiz holda .env fayliga saqlaydi"""
    known_keys = {
        'BOT_TOKEN', 'CHANNEL_ID', 'ADMIN_ID', 'POST_MODE', 'GEMINI_API_KEY',
        'SCRAPE_INTERVAL_MINUTES', 'DAILY_POST_LIMIT', 'ACTIVE_HOURS_START', 'ACTIVE_HOURS_END',
        'CONTENT_TYPE', 'SEARCH_KEYWORDS', 'WATERMARK_TEXT', 'ENABLE_WATERMARK', 'TMDB_API_KEY',
        'ALLOW_VIDEO_DOWNLOAD', 'INSTAGRAM_ENABLED', 'INSTAGRAM_USERNAME', 'INSTAGRAM_PASSWORD',
        'INSTAGRAM_SESSION_ID', 'INSTAGRAM_AUTO_POST', 'INSTAGRAM_DAILY_LIMIT', 'INSTAGRAM_INTERVAL_MINUTES',
        'INSTAGRAM_PROXY'
    }

    content = f"""# ==========================================
# TelePoster Pro - Konfiguratsiya fayli (.env)
# ==========================================

# 1. Telegram Bot Sozlamalari
BOT_TOKEN={data.get('BOT_TOKEN', '')}
CHANNEL_ID={data.get('CHANNEL_ID', '@kino_goldiz')}
ADMIN_ID={data.get('ADMIN_ID', '0')}

# 2. Ishlash Rejimi ("REVIEW" yoki "AUTO")
POST_MODE={data.get('POST_MODE', 'REVIEW')}

# 3. AI Matn Generator (Google Gemini API)
GEMINI_API_KEY={data.get('GEMINI_API_KEY', '')}

# 4. Scraper & Scheduler Sozlamalari
SCRAPE_INTERVAL_MINUTES={data.get('SCRAPE_INTERVAL_MINUTES', '180')}
DAILY_POST_LIMIT={data.get('DAILY_POST_LIMIT', '6')}
ACTIVE_HOURS_START={data.get('ACTIVE_HOURS_START', '9')}
ACTIVE_HOURS_END={data.get('ACTIVE_HOURS_END', '23')}
CONTENT_TYPE={data.get('CONTENT_TYPE', 'MIXED')}
SEARCH_KEYWORDS={data.get('SEARCH_KEYWORDS', 'uzbek tilida tarjima kinolar premyera,yangi jangari kino toliq,uzbek kino premyera toliq,kino parchalari shorts')}

# 5. Video Ishlov (Watermark va yuklab olish)
ALLOW_VIDEO_DOWNLOAD={data.get('ALLOW_VIDEO_DOWNLOAD', 'true')}
WATERMARK_TEXT={data.get('WATERMARK_TEXT', data.get('CHANNEL_ID', '@kino_goldiz'))}
ENABLE_WATERMARK={data.get('ENABLE_WATERMARK', 'true')}

# 6. TMDB API (Rasmiy afisha, reyting va treylerlar)
TMDB_API_KEY={data.get('TMDB_API_KEY', '')}

# 7. Instagram Sozlamalari (Reels Cross-posting)
INSTAGRAM_ENABLED={data.get('INSTAGRAM_ENABLED', 'false')}
INSTAGRAM_USERNAME={data.get('INSTAGRAM_USERNAME', '')}
INSTAGRAM_PASSWORD={data.get('INSTAGRAM_PASSWORD', '')}
INSTAGRAM_SESSION_ID={data.get('INSTAGRAM_SESSION_ID', '')}
INSTAGRAM_AUTO_POST={data.get('INSTAGRAM_AUTO_POST', 'false')}
INSTAGRAM_DAILY_LIMIT={data.get('INSTAGRAM_DAILY_LIMIT', '5')}
INSTAGRAM_INTERVAL_MINUTES={data.get('INSTAGRAM_INTERVAL_MINUTES', '120')}
INSTAGRAM_PROXY={data.get('INSTAGRAM_PROXY', '')}
"""
    # Agar boshqa qo'shimcha kalitlar bo'lsa, ularni ham saqlab qolish
    extra_lines = []
    for k, v in data.items():
        if k not in known_keys and v:
            extra_lines.append(f"{k}={v}")

    if extra_lines:
        content += "\n# Qo'shimcha parametrlar\n" + "\n".join(extra_lines) + "\n"

    ENV_PATH.write_text(content.strip() + "\n", encoding="utf-8")


def main():
    print("=" * 65)
    print("       🚀 TelePoster Pro - Sozlash Ustasi (Setup Wizard)")
    print("=" * 65)
    print("\nMavjud sozlamalar o'qilmoqda. Qiymatni o'zgartirmaslik uchun [Enter] bosing.\n")

    current = parse_env()

    # 1. BOT_TOKEN
    old_token = current.get("BOT_TOKEN", "")
    token_display = f" [{old_token[:10]}...]" if old_token and not old_token.startswith("YOUR_") else ""
    token_input = input(f"1. Telegram Bot Token (@BotFather orqali){token_display}: ").strip()
    if token_input:
        current["BOT_TOKEN"] = token_input

    # 2. CHANNEL_ID
    old_channel = current.get("CHANNEL_ID", "@kino_goldiz")
    channel_input = input(f"2. Telegram Kanalingiz [{old_channel}]: ").strip()
    if channel_input:
        if not channel_input.startswith("@") and not channel_input.startswith("-100"):
            channel_input = "@" + channel_input
        current["CHANNEL_ID"] = channel_input

    # 3. ADMIN_ID
    old_admin = current.get("ADMIN_ID", "0")
    admin_input = input(f"3. Shaxsiy Telegram ID raqamingiz (@userinfobot) [{old_admin}]: ").strip()
    if admin_input:
        current["ADMIN_ID"] = admin_input

    # 4. POST_MODE
    old_mode = current.get("POST_MODE", "REVIEW")
    print(f"\n4. Ishlash rejimi (hozir: {old_mode}):")
    print("   1 - REVIEW (Tavsiya etiladi: Post avval sizga keladi, tasdiqlasangiz kanalga chiqadi)")
    print("   2 - AUTO (To'g'ridan-to'g'ri kanalga avto-post)")
    mode_input = input("   Tanlang (1 yoki 2) [Enter = hozirgisi]: ").strip()
    if mode_input == "2":
        current["POST_MODE"] = "AUTO"
    elif mode_input == "1":
        current["POST_MODE"] = "REVIEW"

    # 5. CONTENT_TYPE
    old_ctype = current.get("CONTENT_TYPE", "MIXED")
    print(f"\n5. Qanday kontent chiqarilsin? (hozir: {old_ctype}):")
    print("   1 - MIXED (To'liq kinolar va Shorts navbatma-navbat)")
    print("   2 - MOVIES (Faqat to'liq kinolar)")
    print("   3 - SHORTS (Faqat qisqa videolar)")
    ctype_input = input("   Tanlang (1, 2 yoki 3) [Enter = hozirgisi]: ").strip()
    if ctype_input == "2":
        current["CONTENT_TYPE"] = "MOVIES"
    elif ctype_input == "3":
        current["CONTENT_TYPE"] = "SHORTS"
    elif ctype_input == "1":
        current["CONTENT_TYPE"] = "MIXED"

    # 6. DAILY_POST_LIMIT
    old_limit = current.get("DAILY_POST_LIMIT", "6")
    limit_input = input(f"\n6. Kunlik nechta post chiqarilsin? [{old_limit}]: ").strip()
    if limit_input and limit_input.isdigit():
        current["DAILY_POST_LIMIT"] = limit_input

    # 7. SCRAPE_INTERVAL_MINUTES
    old_interval = current.get("SCRAPE_INTERVAL_MINUTES", "180")
    interval_input = input(f"7. Postlar oralig'i (daqiqalarda) [{old_interval}]: ").strip()
    if interval_input and interval_input.isdigit():
        current["SCRAPE_INTERVAL_MINUTES"] = interval_input

    # 8. ACTIVE_HOURS
    old_start = current.get("ACTIVE_HOURS_START", "9")
    old_end = current.get("ACTIVE_HOURS_END", "23")
    print(f"\n8. Faol soatlar oralig'i (hozir: {old_start}:00 dan {old_end}:00 gacha):")
    h_start = input(f"   Boshlanish soati (masalan, 9) [{old_start}]: ").strip()
    h_end = input(f"   Tugash soati (masalan, 23) [{old_end}]: ").strip()
    if h_start and h_start.isdigit():
        current["ACTIVE_HOURS_START"] = h_start
    if h_end and h_end.isdigit():
        current["ACTIVE_HOURS_END"] = h_end

    # 9. GEMINI_API_KEY
    old_gemini = current.get("GEMINI_API_KEY", "")
    gem_display = f" [{old_gemini[:8]}...]" if old_gemini and not old_gemini.startswith("YOUR_") else " [Bo'sh]"
    gem_input = input(f"\n9. Google Gemini API Kaliti{gem_display}: ").strip()
    if gem_input:
        current["GEMINI_API_KEY"] = gem_input

    # 10. Watermark
    default_wm = current.get("CHANNEL_ID", "@kino_goldiz")
    old_wm = current.get("WATERMARK_TEXT", default_wm)
    wm_input = input(f"\n10. Video ustidagi Watermark matni [{old_wm}]: ").strip()
    if wm_input:
        current["WATERMARK_TEXT"] = wm_input

    save_env(current)
    print("\n" + "=" * 65)
    print("✅ Barcha sozlamalar .env fayliga xavfsiz saqlandi!")
    print("Endi botni Ish stolidagi 'Ishga_Tushirish.bat' orqali ishga tushirishingiz mumkin.")
    print("=" * 65 + "\n")


if __name__ == "__main__":
    main()
