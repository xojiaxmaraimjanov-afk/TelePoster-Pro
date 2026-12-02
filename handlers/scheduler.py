"""
TelePoster Pro - Vaqt Bo'yicha Avtomatik Analiz va Joylash (Scheduler)
Bosqich 6 va 8 talablari:
1. Yagona asinxron pipeline: processing -> (scrape -> ai -> process) -> tg_posted -> ig_posted -> done
2. Har bir platforma holati alohida (tg_posted, ig_posted), xatoda adminga Telegram orqali xabar
3. finally blokida to'liq xavfsiz tozalash (cleanup)
4. APScheduler: AsyncIOScheduler(timezone="Asia/Tashkent"), max_instances=1, coalesce=True
"""
import logging
import asyncio
from datetime import datetime
from typing import Optional
from aiogram import Bot
from aiogram.types import FSInputFile, InlineKeyboardMarkup, InlineKeyboardButton
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from config.settings import settings
from core.database import db_manager
from core.scraper import scraper
from core.processor import processor
from core.ai_generator import ai_caption_engine
from core.instagram_client import instagram_manager
from core.youtube_client import youtube_manager
from handlers.admin import get_review_keyboard

logger = logging.getLogger("TelePoster.Scheduler")

global_scheduler_instance: Optional["AutoPosterScheduler"] = None


class AutoPosterScheduler:
    """Professional rejalashtiruvchi va post oqimi (State Machine Pipeline)"""

    def __init__(self, bot: Bot):
        self.bot = bot
        # Bosqich 8: Toshkent vaqt mintaqasi bilan initsializatsiya
        self.scheduler = AsyncIOScheduler(timezone="Asia/Tashkent")
        global global_scheduler_instance
        global_scheduler_instance = self

    async def get_cron_status(self) -> str:
        """Joriy Cron reja va bugungi statistika ma'lumotlari"""
        stats = await db_manager.get_today_stats()
        job = self.scheduler.get_job("auto_post_cycle")
        next_time_str = "Tez orada"
        if job and job.next_run_time:
            next_time_str = job.next_run_time.strftime("%H:%M")

        target_str = "♾ Cheksiz (Limit yo'q)" if settings.is_unlimited() else f"{settings.DAILY_POST_LIMIT} ta post"
        total = stats["total_today"]
        movies = stats["movies_today"]
        shorts = stats["shorts_today"]
        ig_count = stats.get("ig_today", 0)

        if settings.CONTENT_TYPE == "MOVIES":
            content_name = "🎥 Faqat To'liq kinolar"
            next_mode = "🎥 To'liq kino"
        elif settings.CONTENT_TYPE == "SHORTS":
            content_name = "🎬 Faqat Qisqa videolar (Shorts)"
            next_mode = "🎬 Qisqa video (Shorts)"
        else:
            content_name = "🔄 Ikkalasi aralash (To'liq kino + Shorts)"
            next_mode = "🎥 To'liq kino" if movies <= shorts else "🎬 Qisqa video (Shorts)"

        hours_str = (
            "🌟 24/7 (Tun-u kun to'xtovsiz)" 
            if settings.is_24_7()
            else f"{settings.ACTIVE_HOURS_START:02d}:00 dan {settings.ACTIVE_HOURS_END:02d}:00 gacha"
        )

        today_progress = (
            f"<b>{total} ta</b> (Cheksiz norma)" 
            if settings.is_unlimited() 
            else f"<b>{total} / {settings.DAILY_POST_LIMIT}</b> ta"
        )

        analytics = await db_manager.get_channel_analytics()
        growth_str = f"+{analytics['growth']}" if analytics['growth'] > 0 else str(analytics['growth'])
        members_line = f"👥 <b>Kanal obunachilari:</b> {analytics['members']} ta ({growth_str} bugun)\n" if analytics['members'] > 0 else ""

        return (
            "📅 <b>KUNLIK CRON REJA VA SOZLAMALAR</b>\n\n"
            f"🎯 <b>Kunlik norma:</b> {target_str}\n"
            f"🎞 <b>Tanlangan kontent:</b> {content_name}\n"
            f"⏱ <b>Oraliq vaqt:</b> Har {settings.SCRAPE_INTERVAL_MINUTES} daqiqada\n"
            f"⏰ <b>Faol vaqt oralig'i:</b> {hours_str}\n"
            f"⏳ <b>Keyingi post vaqti:</b> Soat {next_time_str}\n"
            f"🔄 <b>Navbatdagi post:</b> {next_mode}\n\n"
            f"{members_line}"
            "<b>📊 BUGUNGI NATIJA:</b>\n"
            f"• Telegram: {today_progress} (Kinolar: {movies}, Shorts: {shorts})\n"
            f"• Instagram Reels: <b>{ig_count} ta</b>\n\n"
            f"📢 <b>Kanal:</b> {settings.CHANNEL_ID}\n"
            f"⚙️ <b>Rejim:</b> {settings.POST_MODE}"
        )

    def update_daily_limit(self, limit: int):
        """Kunlik postlar soni normasini yangilash"""
        settings.update_env_variable("DAILY_POST_LIMIT", str(limit))
        settings.DAILY_POST_LIMIT = limit
        logger.info(f"Kunlik post normasi yangilandi: {limit} ta")

    def update_content_type(self, content_type: str):
        """Kontent turini yangilash (MIXED, MOVIES, SHORTS)"""
        clean_type = content_type.upper().strip()
        settings.update_env_variable("CONTENT_TYPE", clean_type)
        settings.CONTENT_TYPE = clean_type
        logger.info(f"Kontent turi yangilandi: {clean_type}")

    def update_interval(self, minutes: int):
        """Intervalni dinamik yangilash va qayta rejalashtirish"""
        settings.update_env_variable("SCRAPE_INTERVAL_MINUTES", str(minutes))
        settings.SCRAPE_INTERVAL_MINUTES = minutes
        if self.scheduler.running:
            try:
                self.scheduler.reschedule_job(
                    "auto_post_cycle",
                    trigger="interval",
                    minutes=minutes
                )
                logger.info(f"Yangi interval o'rnatildi: Har {minutes} daqiqada")
            except Exception as e:
                logger.warning(f"Intervalni reschedule qilishda xato, qayta qo'shilmoqda: {e}")
                self.scheduler.add_job(
                    self.run_auto_cycle,
                    trigger="interval",
                    minutes=minutes,
                    id="auto_post_cycle",
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True
                )

    def update_active_hours(self, start_h: int, end_h: int):
        """Faol soatlar oralig'ini yangilash"""
        settings.update_env_variable("ACTIVE_HOURS_START", str(start_h))
        settings.update_env_variable("ACTIVE_HOURS_END", str(end_h))
        settings.ACTIVE_HOURS_START = start_h
        settings.ACTIVE_HOURS_END = end_h
        logger.info(f"Faol soatlar yangilandi: {start_h}:00 dan {end_h}:00 gacha")

    async def _notify_admin_error(self, title: str, error_msg: str):
        """Xatolik yuz berganda adminga Telegram orqali bildirishnoma yuborish"""
        if not settings.ADMIN_ID:
            return
        try:
            text = (
                f"⚠️ <b>AUTO-POSTER OGOHLANTIRISHI:</b>\n\n"
                f"📌 <b>Post:</b> {title[:60]}\n"
                f"❌ <b>Xatolik tafsiloti:</b>\n<code>{error_msg[:300]}</code>\n\n"
                "<i>Tizim ishni davom ettirmoqda.</i>"
            )
            await self.bot.send_message(chat_id=settings.ADMIN_ID, text=text, parse_mode="HTML")
        except Exception as e:
            logger.warning(f"Adminga xato xabarini yuborishda muammo: {e}")

    async def run_auto_cycle(self):
        """
        Asosiy avtomatik post sikli (State Machine Pipeline):
        processing -> (scrape -> ai -> process) -> tg_posted -> ig_posted -> done
        """
        now = datetime.now()
        current_hour = now.hour

        # 1. Faol soatlar oralig'ini tekshirish
        if not settings.is_24_7():
            if not (settings.ACTIVE_HOURS_START <= current_hour < settings.ACTIVE_HOURS_END):
                logger.info(f"Hozir reja vaqti emas ({current_hour}:00). Faol vaqt: {settings.ACTIVE_HOURS_START}:00-{settings.ACTIVE_HOURS_END}:00.")
                return

        # 2. Kunlik limit tekshiruvi
        stats = await db_manager.get_today_stats()
        if not settings.is_unlimited() and stats["total_today"] >= settings.DAILY_POST_LIMIT:
            logger.info(f"Bugungi kunlik post limiti bajarildi ({stats['total_today']}/{settings.DAILY_POST_LIMIT} ta).")
            return

        # 3. Kontent turiga qarab yo'naltirish
        if settings.CONTENT_TYPE == "MOVIES":
            await self._run_movie_cycle(stats)
        elif settings.CONTENT_TYPE == "SHORTS":
            await self._run_shorts_cycle(stats)
        else:
            # MIXED: qaysi biri kam bo'lsa, shuni navbat bilan chiqarish
            if stats["movies_today"] <= stats["shorts_today"]:
                await self._run_movie_cycle(stats)
            else:
                await self._run_shorts_cycle(stats)

    async def _run_movie_cycle(self, stats: dict):
        """To'liq film / premyera sikli: Telegram kanal + Instagram Reels (Kino kodi bilan sinxron)"""
        logger.info("🎬 Cron Sikl: Yangi kino tahlili boshlandi...")
        movie = None
        poster_path = None
        clip_path = None
        video_id = ""
        movie_code = None

        try:
            # TMDB yoki YouTube orqali eng sara yangi premyerani qidirish
            movie = await scraper.get_latest_movie(use_tmdb=bool(settings.TMDB_API_KEY))
            if not movie:
                logger.info("Yangi kino topilmadi.")
                return

            video_id = movie.get("id") or movie.get("video_id", "")
            if await db_manager.is_duplicate(video_id):
                logger.info(f"Film allaqachon mavjud ({video_id}), o'tkazib yuborildi.")
                return

            # Yangi unikal kino kodi (masalan, 101, 102...)
            movie_code = await db_manager.get_next_movie_code()

            # Pipeline holati: processing
            await db_manager.add_post(
                source_id=video_id,
                title=movie["title"],
                status="processing",
                movie_code=movie_code
            )

            # Afisha yuklab olish
            poster_url = movie.get("thumbnail") or movie.get("poster_url", "")
            poster_path = await scraper.download_thumbnail(poster_url, video_id)

            # AI tavsifi yaratish (kino kodi bilan)
            caption = await ai_caption_engine.generate_movie_caption(
                movie_title=movie["title"],
                duration_str=movie.get("duration_str", ""),
                movie_url=movie["url"],
                genres=movie.get("genres", ""),
                rating=movie.get("rating", 0.0),
                overview=movie.get("overview", ""),
                release_date=movie.get("release_date", ""),
                movie_code=movie_code
            )

            # Review yoki Auto rejim
            if settings.POST_MODE == "AUTO":
                btn_title = "▶️ Rasmiy treylerni tomosha qilish" if movie.get("platform") == "tmdb" else "▶️ Filmni to'liq tomosha qilish"
                channel_markup = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text=btn_title, url=movie["url"])]
                ])

                sent_msg = None
                if poster_path and poster_path.exists():
                    sent_msg = await self.bot.send_photo(
                        chat_id=settings.CHANNEL_ID,
                        photo=FSInputFile(str(poster_path)),
                        caption=caption,
                        reply_markup=channel_markup,
                        parse_mode="HTML"
                    )

                # Pipeline holati: done (Telegram)
                await db_manager.update_post(source_id=video_id, status="done", tg_posted=1)
                await db_manager.update_status(
                    video_id=video_id,
                    status="posted",
                    channel_message_id=sent_msg.message_id if sent_msg else None
                )

                # Instagram Reels ga aynan shu kinoning treyleri va kodi bilan joylash
                ig_info_str = ""
                if settings.INSTAGRAM_ENABLED:
                    try:
                        logger.info(f"Instagram: '{movie['title']}' uchun treyler yuklanmoqda...")
                        clip_path = await scraper.get_movie_trailer_or_clip(movie["title"], movie["url"], video_id)
                        if clip_path and clip_path.exists():
                            wm_text = f"KOD: {movie_code} | @kino_goldiz"
                            ig_caption = ai_caption_engine.generate_movie_reel_caption(movie["title"], movie_code=movie_code)
                            logger.info(f"Instagram: Reels yuklanmoqda (Watermark: '{wm_text}')...")
                            ig_ok, ig_res = await instagram_manager.upload_reel(
                                clip_path,
                                caption=ig_caption,
                                watermark_text=wm_text
                            )
                            if ig_ok:
                                await db_manager.update_post(source_id=video_id, ig_posted=1, ig_media_id=str(ig_res))
                                ig_info_str = f"\n📸 <b>Instagram Reels:</b> Joylandi ({ig_res})"
                            else:
                                ig_info_str = f"\n⚠️ <b>Instagram:</b> {ig_res}"
                    except Exception as ig_err:
                        logger.warning(f"Instagramga video joylashda xatolik: {ig_err}")
                        ig_info_str = f"\n⚠️ <b>Instagram Reels xatosi:</b> {ig_err}"

                # YouTube Shorts ga aynan shu lavhani avtomatik yuklash
                yt_info_str = ""
                if youtube_manager.has_token():
                    try:
                        logger.info(f"YouTube: '{movie['title']}' Shorts yuklanmoqda...")
                        clip_for_yt = clip_path if (clip_path and clip_path.exists()) else await scraper.get_movie_trailer_or_clip(movie["title"], movie["url"], video_id)
                        if clip_for_yt and clip_for_yt.exists():
                            yt_ok, yt_res = await youtube_manager.upload_short(
                                clip_for_yt,
                                title=movie["title"],
                                movie_code=movie_code,
                                movie_title=movie["title"]
                            )
                            if yt_ok:
                                await db_manager.update_post(source_id=video_id, yt_posted=1, yt_media_id=str(yt_res))
                                yt_info_str = f"\n🔴 <b>YouTube Shorts:</b> <a href=\"{yt_res}\">{yt_res}</a>"
                            else:
                                yt_info_str = f"\n⚠️ <b>YouTube xatosi:</b> {yt_res}"
                    except Exception as yt_err:
                        logger.warning(f"YouTube Shorts yuklashda xatolik: {yt_err}")
                        yt_info_str = f"\n⚠️ <b>YouTube Shorts xatosi:</b> {yt_err}"

                if settings.ADMIN_ID:
                    views = f"{movie.get('view_count', 0):,}"
                    cur_num = stats["total_today"] + 1
                    report = (
                        f"🚀 <b>CRON REJA: YANGI KINO JOYLANDI!</b> (#{cur_num})\n\n"
                        f"🎬 <b>Film:</b> {movie['title']}\n"
                        f"🔢 <b>Kino kodi:</b> <code>{movie_code}</code>\n"
                        f"👁 <b>Ko'rishlar:</b> {views} ta\n"
                        f"📢 <b>Telegram:</b> {settings.CHANNEL_ID}{ig_info_str}{yt_info_str}\n\n"
                        f"<i>Keyingi post {settings.SCRAPE_INTERVAL_MINUTES} daqiqadan so'ng.</i>"
                    )
                    await self.bot.send_message(chat_id=settings.ADMIN_ID, text=report, parse_mode="HTML")
            else:
                # REVIEW rejimi: adminga tasdiqlash uchun yuborish
                keyboard = get_review_keyboard(video_id, watch_url=movie["url"])
                dur_text = movie.get("duration_str", "Noma'lum")
                review_text = (
                    f"⏰ <b>CRON REJA: TO'LIQ KINO (MODERATSIYA)</b>\n\n"
                    f"📌 <b>Asl sarlavha:</b> {movie['title']}\n"
                    f"🔢 <b>Kino kodi:</b> <code>{movie_code}</code>\n"
                    f"⏱ <b>Davomiyligi:</b> {dur_text}\n\n"
                    f"<b>AI Matni:</b>\n{caption}"
                )
                if poster_path and poster_path.exists():
                    await self.bot.send_photo(
                        chat_id=settings.ADMIN_ID,
                        photo=FSInputFile(str(poster_path)),
                        caption=review_text,
                        reply_markup=keyboard,
                        parse_mode="HTML"
                    )

        except Exception as e:
            err_str = str(e)
            logger.error(f"Kino siklida xatolik: {e}", exc_info=True)
            if video_id:
                await db_manager.update_post(source_id=video_id, status="failed", error=err_str)
            title_str = movie["title"] if movie else "To'liq kino"
            await self._notify_admin_error(title_str, err_str)

        finally:
            # Bosqich 2 & 6: finally blokida tozalash
            if poster_path:
                processor.cleanup_file(poster_path)
            if clip_path:
                processor.cleanup_file(clip_path)

    async def _run_shorts_cycle(self, stats: dict):
        """
        Qisqa video (Shorts / Reels) sikli:
        processing -> (scrape -> ai -> process) -> tg_posted -> ig_posted -> done
        """
        logger.info("🎬 Cron Sikl: Qisqa video (Shorts) tahlili boshlandi...")
        short = None
        final_video_path = None
        video_id = ""

        try:
            short = await scraper.get_latest_short()
            if not short:
                logger.info("Yangi shorts topilmadi.")
                return

            video_id = short.get("id") or short.get("video_id", "")
            if await db_manager.is_duplicate(video_id):
                logger.info(f"Shorts allaqachon mavjud ({video_id}), o'tkazib yuborildi.")
                return

            # 1. Pipeline: processing
            await db_manager.add_post(source_id=video_id, title=short["title"], status="processing")

            if not settings.ALLOW_VIDEO_DOWNLOAD:
                logger.info("ALLOW_VIDEO_DOWNLOAD=false: Shorts video yuklab olish o'chirilgan.")
                return

            # 2. Videoni yuklab olish va watermark qo'yish
            downloaded_path = await scraper.download_video(short["url"], video_id)
            if not downloaded_path or not downloaded_path.exists():
                raise RuntimeError(f"Video yuklab olinmadi: {short['url']}")

            caption = await ai_caption_engine.generate_caption(short["title"], platform="YouTube Shorts")
            final_video_path = await processor.add_watermark(downloaded_path)

            video_input = FSInputFile(str(final_video_path))
            tg_ok = False
            ig_ok = False
            ig_result_info = ""

            if settings.POST_MODE == "AUTO":
                # 3. Telegram kanalga chiqarish -> tg_posted
                try:
                    sent_msg = await self.bot.send_video(
                        chat_id=settings.CHANNEL_ID,
                        video=video_input,
                        caption=caption,
                        parse_mode="HTML"
                    )
                    tg_ok = True
                    await db_manager.update_post(source_id=video_id, status="tg_posted", tg_posted=1)
                    await db_manager.update_status(
                        video_id=video_id,
                        status="posted",
                        channel_message_id=sent_msg.message_id
                    )
                except Exception as tg_err:
                    logger.error(f"Telegramga video yuborishda xatolik: {tg_err}")
                    await db_manager.update_post(source_id=video_id, status="failed", error=f"TG: {tg_err}")
                    await self._notify_admin_error(short["title"], f"Telegram: {tg_err}")

                # 4. Instagram Reels ga yuklash -> ig_posted
                if settings.INSTAGRAM_ENABLED and settings.INSTAGRAM_AUTO_POST:
                    try:
                        ig_caption = ai_caption_engine.prepare_instagram_caption(caption)
                        ok, res = await instagram_manager.post_reel(final_video_path, ig_caption)
                        if ok:
                            ig_ok = True
                            await db_manager.update_post(
                                source_id=video_id,
                                ig_posted=1,
                                ig_media_id=res
                            )
                            ig_result_info = f"\n📸 <b>Instagram Reels:</b> {res}"
                        else:
                            await db_manager.update_post(source_id=video_id, error=f"IG: {res}")
                            ig_result_info = f"\n⚠️ <b>Instagram Reels xatosi:</b> {res}"
                            await self._notify_admin_error(short["title"], f"Instagram: {res}")
                    except Exception as ig_err:
                        logger.error(f"Instagram yuklashda kutilmagan xato: {ig_err}")
                        await db_manager.update_post(source_id=video_id, error=f"IG: {ig_err}")
                        await self._notify_admin_error(short["title"], f"Instagram: {ig_err}")

                # 4.5. YouTube Shorts ga ham chiqarish
                yt_result_info = ""
                if youtube_manager.has_token() and settings.YOUTUBE_AUTO_POST:
                    try:
                        logger.info(f"YouTube Shorts: '{short['title']}' yuklanmoqda...")
                        yt_ok, yt_res = await youtube_manager.upload_short(
                            final_video_path,
                            title=short["title"],
                            movie_title=short["title"]
                        )
                        if yt_ok:
                            await db_manager.update_post(source_id=video_id, yt_posted=1, yt_media_id=str(yt_res))
                            yt_result_info = f"\n🔴 <b>YouTube Shorts:</b> <a href=\"{yt_res}\">{yt_res}</a>"
                        else:
                            yt_result_info = f"\n⚠️ <b>YouTube Shorts xatosi:</b> {yt_res}"
                    except Exception as yt_err:
                        logger.warning(f"YouTube Shorts yuklashda xatolik: {yt_err}")
                        yt_result_info = f"\n⚠️ <b>YouTube Shorts xatosi:</b> {yt_err}"

                # 5. Yakuniy holat: done
                final_status = "done" if tg_ok else "failed"
                await db_manager.update_post(source_id=video_id, status=final_status)

                # Adminga Cron hisoboti
                if settings.ADMIN_ID and tg_ok:
                    cur_num = stats["total_today"] + 1
                    report = (
                        f"🚀 <b>CRON REJA: YANGI QISQA VIDEO JOYLANDI!</b> (#{cur_num})\n\n"
                        f"🎬 <b>Video:</b> {short['title']}\n"
                        f"👁 <b>Ko'rishlar:</b> {short.get('view_count', 0):,} ta\n"
                        f"📢 <b>Kanal:</b> {settings.CHANNEL_ID}{ig_result_info}{yt_result_info}\n\n"
                        f"<i>Keyingi post {settings.SCRAPE_INTERVAL_MINUTES} daqiqadan so'ng.</i>"
                    )
                    await self.bot.send_message(chat_id=settings.ADMIN_ID, text=report, parse_mode="HTML")

            else:
                # REVIEW rejimi: Adminga tasdiqlash uchun yuborish
                review_text = (
                    f"⏰ <b>CRON REJA: QISQA VIDEO (MODERATSIYA)</b>\n\n"
                    f"📌 <b>Asl sarlavha:</b> {short['title']}\n"
                    f"👁 <b>Ko'rishlar:</b> {short.get('view_count', 0):,} ta\n\n"
                    f"<b>AI Matni:</b>\n{caption}"
                )
                await self.bot.send_video(
                    chat_id=settings.ADMIN_ID,
                    video=video_input,
                    caption=review_text,
                    reply_markup=get_review_keyboard(video_id),
                    parse_mode="HTML"
                )

        except Exception as e:
            err_str = str(e)
            logger.error(f"Shorts siklida xatolik: {e}", exc_info=True)
            if video_id:
                await db_manager.update_post(source_id=video_id, status="failed", error=err_str)
            title_str = short["title"] if short else "Qisqa video"
            await self._notify_admin_error(title_str, err_str)

        finally:
            # Bosqich 2 & 6: Har qanday holatda ham diskni tozalash
            if final_video_path:
                processor.cleanup_file(final_video_path)

    async def send_daily_summary_report(self):
        """Har 1 sutka (24 soat) to'lganda adminga Telegram, YouTube va Instagram bo'yicha to'liq hisobot yuboradi"""
        if not settings.ADMIN_ID:
            return
        try:
            logger.info("📅 24 soatlik kunlik avtomatik hisobot tayyorlanmoqda...")
            from handlers.admin import generate_multi_platform_report
            text, markup = await generate_multi_platform_report(self.bot, is_daily_auto=True)
            await self.bot.send_message(
                chat_id=settings.ADMIN_ID,
                text=text,
                reply_markup=markup,
                parse_mode="HTML",
                disable_web_page_preview=True
            )
            logger.info("✅ 24 soatlik kunlik hisobot adminga yuborildi.")
        except Exception as e:
            logger.error(f"Kunlik avtomatik hisobot yuborishda xato: {e}")

    async def check_admin_expirations(self):
        """Adminlarning obuna/adminlik muddati tugaganini tekshirish va avtomatik huquqlarni to'xtatish"""
        try:
            from handlers.admin import refresh_active_admin_ids
            expired_admins = await db_manager.get_expired_admins_to_process()
            for adm in expired_admins:
                u_id = adm["user_id"]
                name = adm.get("full_name") or adm.get("username") or f"Admin {u_id}"
                username = f"@{adm['username']}" if adm.get("username") else "mavjud emas"
                exp_at = adm.get("expires_at", "Noma'lum")

                await db_manager.mark_admin_as_expired(u_id)

                # 1. Super Adminga xabarnoma
                if settings.ADMIN_ID:
                    try:
                        await self.bot.send_message(
                            settings.ADMIN_ID,
                            f"⚠️ <b>ADMINLIK MUDDATI TUGADI!</b>\n\n"
                            f"👤 <b>Admin:</b> {name}\n"
                            f"🆔 <b>Telegram ID:</b> <code>{u_id}</code>\n"
                            f"🔗 <b>Username:</b> {username}\n"
                            f"📅 <b>Tugagan vaqt:</b> <code>{exp_at}</code>\n\n"
                            f"🛑 <i>Ushbu adminning botdagi barcha huquqlari avtomatik to'xtatildi.</i>",
                            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                                [InlineKeyboardButton(text="⚙️ Muddatni uzaytirish / Sozlash", callback_data=f"adm:edit:{u_id}")]
                            ]),
                            parse_mode="HTML"
                        )
                    except Exception as e:
                        logger.warning(f"Super adminga muddat tugash xabari yuborilmadi: {e}")

                # 2. Adminga xabarnoma
                try:
                    await self.bot.send_message(
                        u_id,
                        f"⚠️ <b>HURMATLI ADMINISTRATOR!</b>\n\n"
                        f"Sizning <b>TelePoster Pro</b> platformasidagi adminlik muddatingiz tugadi (<code>{exp_at}</code>).\n\n"
                        f"🛑 <i>Botdagi barcha administratorlik huquqlaringiz vaqtincha to'xtatildi.</i>\n\n"
                        f"Adminlikni qayta faollashtirish yoki uzaytirish uchun Bosh Administratorga murojaat qiling:\n"
                        f"👉 <b>Bosh Administrator:</b> @xojiaxmad_01",
                        parse_mode="HTML"
                    )
                except Exception as e:
                    logger.debug(f"Adminga ({u_id}) muddat tugash xabari yuborilmadi: {e}")

            # 3. 24 soatdan kam vaqt qolgan adminlarni ogohlantirish
            nearing_admins = await db_manager.get_admins_nearing_expiration(hours_threshold=24)
            for adm in nearing_admins:
                u_id = adm["user_id"]
                name = adm.get("full_name") or adm.get("username") or f"Admin {u_id}"
                exp_at = adm.get("expires_at", "")
                await db_manager.mark_admin_warned(u_id)
                try:
                    await self.bot.send_message(
                        u_id,
                        f"⏳ <b>DIQQAT: ADMINLIK MUDDATI TUGAMOQDA!</b>\n\n"
                        f"Hurmatli {name}! Sizning botdagi administratorlik muddatingiz tugashiga <b>24 soatdan kam vaqt</b> qoldi.\n"
                        f"📅 <b>Tugash vaqti:</b> <code>{exp_at}</code>\n\n"
                        f"Adminlik to'xtab qolmasligi uchun muddatni vaqtida uzaytirishingizni tavsiya qilamiz:\n"
                        f"👉 <b>Bosh Administrator:</b> @xojiaxmad_01",
                        parse_mode="HTML"
                    )
                except Exception as e:
                    logger.debug(f"Adminga ({u_id}) 24 soatlik ogohlantirish yuborilmadi: {e}")

            if expired_admins:
                await refresh_active_admin_ids()

        except Exception as e:
            logger.error(f"check_admin_expirations xatolik: {e}")

    def start(self):
        """Scheduler'ni ishga tushiradi (Bosqich 8: max_instances=1, coalesce=True)"""
        minutes = max(1, settings.SCRAPE_INTERVAL_MINUTES)
        self.scheduler.add_job(
            self.run_auto_cycle,
            trigger="interval",
            minutes=minutes,
            id="auto_post_cycle",
            replace_existing=True,
            max_instances=1,
            coalesce=True
        )

        # Har 1 sutka (24 soat) to'lganda (har kuni soat 00:00 da) avtomatik 3 ta tarmoq hisobotini adminga yuborish
        self.scheduler.add_job(
            self.send_daily_summary_report,
            trigger="cron",
            hour=0,
            minute=0,
            id="daily_summary_report",
            replace_existing=True,
            max_instances=1,
            coalesce=True
        )

        # Har 5 daqiqada adminlarning obuna muddati tugaganini tekshirish va avto-to'xtatish
        self.scheduler.add_job(
            self.check_admin_expirations,
            trigger="interval",
            minutes=5,
            id="admin_expirations_check",
            replace_existing=True,
            max_instances=1,
            coalesce=True
        )

        self.scheduler.start()
        logger.info(f"Cron Plan ishga tushdi: Kuniga {settings.DAILY_POST_LIMIT} ta post (Har {minutes} daqiqada navbatma-navbat) | Admin muddatlari tekshiruvi (Har 5 daq)")

    def stop(self):
        """Scheduler'ni to'xtatadi"""
        if self.scheduler.running:
            self.scheduler.shutdown()
            logger.info("Scheduler to'xtatildi.")
