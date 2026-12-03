"""
TelePoster Pro - Asosiy Ishga Tushiruvchi Fayl (Main Entrypoint)
Telegram Bot + Auto-Poster Scheduler + Core Engine
"""
import os
import sys
import time
import asyncio
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from aiohttp import web

# Windows konsolida UTF-8 (emojilar) xatosiz chiqishi uchun
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from aiogram import Bot, Dispatcher
from aiogram.enums import ParseMode
from aiogram.types import ErrorEvent
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession

from config.settings import settings, TEMP_DIR
from core.database import db_manager
from core.processor import processor
from core.youtube_client import youtube_manager
from handlers.admin import router as admin_router, get_cached_tg_members, spawn_bg_task
from handlers.scheduler import AutoPosterScheduler

# 1. Log fayllari papkasi
LOGS_DIR = settings.BASE_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)
log_file_path = LOGS_DIR / "bot.log"

# 2. Logging sozlamalari (Konsol + Aylanma fayl)
formatter = logging.Formatter(
    fmt="%(asctime)s | %(levelname)-7s | %(name)s : %(message)s",
    datefmt="%H:%M:%S"
)

console_handler = logging.StreamHandler(sys.stdout)
console_handler.setFormatter(formatter)

file_handler = RotatingFileHandler(
    filename=str(log_file_path),
    maxBytes=5 * 1024 * 1024,  # 5 MB
    backupCount=3,
    encoding="utf-8"
)
file_handler.setFormatter(formatter)

logging.basicConfig(
    level=logging.INFO,
    handlers=[console_handler, file_handler]
)
logger = logging.getLogger("TelePoster.Main")


def print_banner():
    """Konsolga chiroyli boshlang'ich banner chiqarish"""
    banner = r"""
  _____     _       ____            _              ____            
 |_   _|___| | ___ |  _ \ ___  ___| |_ ___ _ __  |  _ \ _ __ ___  
   | | / _ \ |/ _ \| |_) / _ \/ __| __/ _ \ '__| | |_) | '__/ _ \ 
   | ||  __/ |  __/|  __/ (_) \__ \ ||  __/ |    |  __/| | | (_) |
   |_| \___|_|\___||_|   \___/|___/\__\___|_|    |_|   |_|  \___/ 
                                            Version 1.1.0 (Pro)
    """
    print(banner)
    print("=" * 65)
    print(f"📌 Loyiha manzili: {settings.BASE_DIR}")
    print(f"📢 Kanal:          {settings.CHANNEL_ID or 'Belgilanmagan'}")
    print(f"⚙️  Rejim:          {settings.POST_MODE} (Review yoki Auto)")
    print(f"🎯 Kunlik norma:   {settings.DAILY_POST_LIMIT} ta post")
    print(f"⏱  Oraliq vaqt:    Har {settings.SCRAPE_INTERVAL_MINUTES} daqiqada")
    print(f"⏰ Faol soatlar:   {settings.ACTIVE_HOURS_START:02d}:00 dan {settings.ACTIVE_HOURS_END:02d}:00 gacha")
    print(f"🎬 Watermark:      {'Yoqilgan' if settings.ENABLE_WATERMARK else 'Oʻchirilgan'}")
    print(f"🛠  FFmpeg holati:  {'Mavjud ✅' if processor.is_ffmpeg_installed() else 'Topilmadi ⚠️ (oddiy rejim)'}")
    print("=" * 65)


def prevent_sleep():
    """Windows qulflanganda (Win+L) yoki ekrani o'chganda tizim uyquga ketishining oldini oladi"""
    if sys.platform == "win32":
        try:
            import ctypes
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            ES_AWAYMODE_REQUIRED = 0x00000040
            ctypes.windll.kernel32.SetThreadExecutionState(
                ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED
            )
            logger.info("Windows Uyquga ketmaslik (Anti-Sleep / Win+L qulfda ishlash) faollashtirildi.")
        except Exception as e:
            logger.warning(f"Anti-sleep sozlamasida xatolik: {e}")


async def start_health_server(port: int, started_at: float, health_state: dict) -> web.AppRunner:
    """Bulutli serverlar (Render/Koyeb/HF) uchun yengil HTTP healthcheck serveri"""
    app = web.Application()

    async def handle_health(request: web.Request) -> web.Response:
        return web.json_response({
            "status": "ok",
            "service": "teleposter-pro",
            "bot_ready": health_state.get("bot_ready", False),
            "bot_username": health_state.get("bot_username", ""),
            "uptime_seconds": int(time.time() - started_at),
        })

    app.router.add_get("/", handle_health)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/status", handle_health)

    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=port)
    await site.start()
    logger.info(f"HTTP Healthcheck server ishga tushdi: http://0.0.0.0:{port}/health")
    return runner


async def main():
    """Asosiy asinxron ishga tushirish funksiyasi"""
    started_at = time.time()
    health_state = {"bot_ready": False, "bot_username": ""}
    health_runner: web.AppRunner | None = None

    print_banner()
    prevent_sleep()

    # 1. Sozlamalarni tekshirish
    errors = settings.validate()
    if errors:
        print("\n⚠️ DIQQAT! .env faylida quyidagi kamchiliklar aniqlandi:")
        for err in errors:
            print(f"   ❌ {err}")
        print("\nIltimos, loyiha papkasidagi '.env' faylini to'ldiring va qaytadan ishga tushiring.\n")
        if not settings.BOT_TOKEN or settings.BOT_TOKEN.startswith("YOUR_"):
            sys.exit(0)

    # 2. Ma'lumotlar bazasini ishga tushirish
    logger.info("Ma'lumotlar bazasi initsializatsiya qilinmoqda...")
    await db_manager.init_db()

    # 2.1. Adminlar keshini yangilash
    from handlers.admin import refresh_active_admin_ids
    await refresh_active_admin_ids()

    # 2.2. Agar bulutli muhit PORT bergan bo'lsa (Render/Koyeb/HF), HTTP healthcheck serverini yoqish
    port_raw = os.getenv("PORT", "").strip()
    if port_raw.isdigit() and int(port_raw) > 0:
        try:
            health_runner = await start_health_server(int(port_raw), started_at, health_state)
        except Exception as health_err:
            logger.warning(f"HTTP Healthcheck serverni ochishda xatolik: {health_err}")

    # 3. Temp papkasidagi eski qoldiqlarni xavfsiz tozalash
    try:
        for item in TEMP_DIR.glob("*"):
            if item.is_file() and item.name != ".gitkeep":
                try:
                    item.unlink(missing_ok=True)
                except Exception:
                    pass
    except Exception as cleanup_err:
        logger.warning(f"Vaqtinchalik fayllarni tozalashda ogohlantirish: {cleanup_err}")

    # 4. Bot (tezroq session va keng timeout) va Dispatcher yaratish
    session = AiohttpSession(timeout=60)
    try:
        bot = Bot(
            token=settings.BOT_TOKEN,
            session=session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML)
        )
    except Exception as tok_err:
        logger.error(
            f"❌ BOT_TOKEN yaroqsiz ({tok_err})! Render -> Environment bo'limida BOT_TOKEN qiymatini "
            f"faqat '123456789:ABC...' shaklida to'g'ri kiriting (hozirgi uzunligi: {len(settings.BOT_TOKEN)})."
        )
        await session.close()
        if health_runner is not None:
            await health_runner.cleanup()
        await db_manager.close()
        sys.exit(1)
    dp = Dispatcher()

    @dp.errors()
    async def global_error_handler(event: ErrorEvent):
        exc = event.exception
        if isinstance(exc, TelegramBadRequest) and "message is not modified" in str(exc).lower():
            return True
        if isinstance(exc, TelegramNetworkError):
            logger.warning(f"Telegram tarmoq xatosi (internet uzilishi/timeout): {exc}")
            return True
        logger.error(f"Update qayta ishlashda kutilmagan xatolik: {exc}", exc_info=exc)
        return True

    # 5. Token va ulanishni tekshirish (qayta urinish bilan)
    me = None
    for attempt in range(1, 6):
        try:
            me = await bot.get_me()
            health_state["bot_ready"] = True
            health_state["bot_username"] = f"@{me.username}" if me.username else str(me.id)
            logger.info(f"✅ Botga muvaffaqiyatli ulandi: @{me.username} (ID: {me.id})")
            break
        except Exception as e:
            logger.warning(f"Telegram API ulanishda urinish {attempt}/5 xatolik: {e}")
            if attempt == 5:
                logger.error(f"❌ Telegram Bot tokeni yaroqsiz yoki internet mavjud emas: {e}")
                await bot.session.close()
                sys.exit(0)
            await asyncio.sleep(2)

    # 6. Eski kutilayotgan webhook va xabarlarni tozalash
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        logger.info("Eski kutilayotgan yangilanishlar tozalandi (drop_pending_updates=True).")
    except Exception as e:
        logger.warning(f"Webhook tozalashda xatolik: {e}")

    # 7. Routerlarni ulash
    dp.include_router(admin_router)

    # 8. Rejalashtiruvchini (Scheduler) ishga tushirish
    scheduler_service = AutoPosterScheduler(bot)
    scheduler_service.start()

    # 9. Keshlarni fonda ilitish (YouTube/Telegram menyular birinchi bosishdayoq tezkor ishlashi uchun)
    async def _warmup_caches():
        try:
            await asyncio.gather(
                get_cached_tg_members(bot),
                youtube_manager.get_channel_info(),
                return_exceptions=True,
            )
            logger.info("Fonda keshlar muvaffaqiyatli ilitildi (TG + YT).")
        except Exception as warm_err:
            logger.debug(f"Warmup ogohlantirish: {warm_err}")

    spawn_bg_task(_warmup_caches())

    logger.info("TelePoster Pro to'liq ishga tushdi va xabarlarni kutmoqda...")

    try:
        await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
    finally:
        logger.info("Tizim to'xtatilmoqda...")
        scheduler_service.stop()
        if health_runner is not None:
            await health_runner.cleanup()
        await bot.session.close()
        await db_manager.close()
        logger.info("Bot to'xtatildi.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        print("\n[TelePoster Pro] Dastur to'xtatildi.")
        sys.exit(0)
