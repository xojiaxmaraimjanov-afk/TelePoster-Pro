"""
TelePoster Pro - Instagram Reels Integratsiyasi (instagrapi orqali)
Professional Session ID autentifikatsiyasi, profil tekshiruvi va Reels yuklash tizimi
"""
import os
import re
import time
import asyncio
import logging
from pathlib import Path
from typing import Tuple, Optional, Dict, Any

from config.settings import settings
from core.processor import processor

logger = logging.getLogger("TelePoster.Instagram")

try:
    from instagrapi import Client
    from instagrapi.exceptions import (
        BadPassword,
        TwoFactorRequired,
        ChallengeRequired,
        FeedbackRequired,
        LoginRequired,
        RateLimitError,
        ClientNeedsUpgradeError,
    )
    HAS_INSTAGRAPI = True
except ImportError:
    HAS_INSTAGRAPI = False
    logger.warning("instagrapi kutubxonasi o'rnatilmagan. Instagram moduli cheklangan rejimda.")


class InstagramManager:
    """Instagram akkauntiga ulanish va Reels yuklash boshqaruvchisi"""

    def __init__(self):
        self.session_file = settings.INSTAGRAM_SESSION_FILE
        self._client: Optional[Any] = None
        self._logged_in_sessionid: Optional[str] = None
        self._profile_cache: Optional[Tuple[bool, Any]] = None
        self._profile_cache_ts: float = 0.0
        self._refresh_task: Optional[asyncio.Task] = None

    def is_configured(self) -> bool:
        """Kirish ma'lumotlari kiritilganmi?"""
        return bool(
            settings.INSTAGRAM_SESSION_ID
            or self.session_file.exists()
            or (settings.INSTAGRAM_USERNAME and settings.INSTAGRAM_PASSWORD)
        )

    def is_enabled(self) -> bool:
        """Instagram moduli faollashtirilganmi?"""
        return settings.INSTAGRAM_ENABLED and self.is_configured()

    def _get_client(self) -> Any:
        """instagrapi mijozini qaytaradi yoki yaratadi (Proksi bilan)"""
        if not HAS_INSTAGRAPI:
            raise RuntimeError("instagrapi kutubxonasi mavjud emas. pip install instagrapi qiling.")
        if self._client is None:
            cl = Client()
            cl.delay_range = [0.2, 0.8]  # So'rovlar oralig'ini tezkor ushlash
            cl.request_timeout = 30      # Reels yuklashlarda timeout uzilmasligi uchun yetarli vaqt
            if getattr(settings, "INSTAGRAM_PROXY", None):
                try:
                    cl.set_proxy(settings.INSTAGRAM_PROXY)
                    logger.info(f"Instagram: Proksi o'rnatildi -> {settings.INSTAGRAM_PROXY}")
                except Exception as pe:
                    logger.warning(f"Instagram proksini sozlashda xatolik: {pe}")
            self._client = cl
        return self._client

    def _sync_login(self, force: bool = False) -> Tuple[bool, str]:
        """Sinxron login qilish (SessionID, sessiya faylidan)"""
        cl = self._get_client()
        raw_sessionid = settings.INSTAGRAM_SESSION_ID.strip()
        sessionid = re.sub(r'^(?:session_?id|session|cookie)\s*[:=-]?\s*', '', raw_sessionid, flags=re.IGNORECASE).strip('\'" ')
        username = settings.INSTAGRAM_USERNAME
        password = settings.INSTAGRAM_PASSWORD

        # 1. Birinchi navbatda eng ishonchli usul: SessionID orqali ulanish
        if sessionid:
            if not force and self._logged_in_sessionid == sessionid and getattr(cl, "user_id", None):
                active_user = cl.username or username or "Instagram foydalanuvchisi"
                return True, f"@{active_user} sahifasiga muvaffaqiyatli ulandi!"
            try:
                logger.info("Instagram: SessionID orqali ulanish tekshirilmoqda...")
                cl.login_by_sessionid(sessionid)
                self._logged_in_sessionid = sessionid
                self.session_file.parent.mkdir(parents=True, exist_ok=True)
                cl.dump_settings(self.session_file)

                detected_user = cl.username
                if not detected_user and hasattr(cl, "user_id") and cl.user_id:
                    try:
                        uinfo = cl.user_info(cl.user_id)
                        detected_user = uinfo.username
                    except Exception:
                        pass
                if not detected_user:
                    detected_user = username or "Instagram foydalanuvchisi"

                settings.update_env_variable("INSTAGRAM_USERNAME", detected_user)
                logger.info(f"Instagram: SessionID orqali ulandi (@{detected_user}).")
                return True, f"@{detected_user} sahifasiga muvaffaqiyatli ulandi!"
            except Exception as e:
                self._logged_in_sessionid = None
                logger.warning(f"SessionID orqali ulanishda xato: {e}")
                return False, (
                    f"Session ID orqali ulanib bo'lmadi ({e}).\n\n"
                    "💡 Brauzerdagi sessionid muddati o'tgan bo'lishi mumkin. "
                    "Iltimos, instagram.com ga kirib yangi sessionid oling."
                )

        # 2. Mavjud saqlangan sessiya fayli orqali kirish
        if not force and self.session_file.exists():
            try:
                cl.load_settings(self.session_file)
                cl.get_timeline_feed()
                active_user = cl.username or username or "Instagram sahifasi"
                logger.info(f"Instagram: Saqlangan sessiya orqali ulandi (@{active_user}).")
                return True, f"@{active_user} sahifasiga ulanish muvaffaqiyatli!"
            except Exception as e:
                logger.warning(f"Instagram sessiyasi eskirgan: {e}")
                try:
                    self.session_file.unlink()
                except Exception:
                    pass

        # 3. Agar Session ID va saqlangan sessiya bo'lmasa:
        if username and password:
            return False, (
                "⚠️ Instagram (Meta) ilovaning eski versiyasi deb parolli kirishni butunlay to'xtatgan.\n\n"
                "💡 YECHIM: Brauzerdan olingan Session ID orqali parolsiz bir zumda ulanishingiz mumkin!\n\n"
                "Buning uchun botga shunday yuboring:\n"
                "<code>Sessionid: sizning_session_id</code>\n\n"
                "Yoki shunchaki nusxalangan kodni to'g'ridan-to'g'ri yuboring."
            )

        return False, "Instagram ma'lumotlari kiritilmagan. Botga brauzerdagi Session ID ni yuboring."

    async def login(self, force: bool = False) -> Tuple[bool, str]:
        """Asinxron login (event loopni to'xtatmaydi)"""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._sync_login, force)

    def _sync_login_by_sessionid(self, sessionid: str) -> Tuple[bool, Dict[str, Any], str]:
        """Berilgan Session ID orqali bevosita ulanish, ma'lumotlarni olish va saqlash"""
        cl = self._get_client()
        sessionid = re.sub(r'^(?:session_?id|session|cookie)\s*[:=-]?\s*', '', sessionid.strip(), flags=re.IGNORECASE).strip('\'" ')
        try:
            logger.info("Instagram: Yangi SessionID tekshirilmoqda...")
            cl.login_by_sessionid(sessionid)
            self._logged_in_sessionid = sessionid
            self._profile_cache = None
            self._profile_cache_ts = 0.0
            self.session_file.parent.mkdir(parents=True, exist_ok=True)
            cl.dump_settings(self.session_file)

            # Profil ma'lumotlarini olish
            target_username = cl.username or settings.INSTAGRAM_USERNAME
            prof_data = {
                "username": target_username,
                "full_name": "",
                "follower_count": 0,
                "following_count": 0,
                "media_count": 0,
                "is_private": False,
            }

            try:
                if hasattr(cl, "user_id") and cl.user_id:
                    uinfo = cl.user_info(cl.user_id)
                elif target_username:
                    uinfo = cl.user_info_by_username(target_username)
                else:
                    uinfo = None

                if uinfo:
                    target_username = uinfo.username
                    prof_data = {
                        "username": uinfo.username,
                        "full_name": uinfo.full_name or "",
                        "follower_count": uinfo.follower_count or 0,
                        "following_count": uinfo.following_count or 0,
                        "media_count": uinfo.media_count or 0,
                        "is_private": uinfo.is_private,
                    }
            except Exception as e:
                logger.warning(f"Profil ma'lumotlarini to'liq olishda xatolik: {e}")

            if target_username:
                settings.update_env_variable("INSTAGRAM_USERNAME", target_username)
            settings.update_env_variable("INSTAGRAM_SESSION_ID", sessionid)
            settings.update_env_variable("INSTAGRAM_ENABLED", "true")

            return True, prof_data, f"@{target_username} sahifasiga muvaffaqiyatli ulandi!"
        except Exception as e:
            logger.error(f"SessionID orqali ulanishda xato: {e}")
            err_msg = str(e)
            if "Invalid sessionid" in err_msg:
                return False, {}, "Session ID formati noto'g'ri. Iltimos, kod to'liq nusxalanganini tekshiring."
            return False, {}, f"Session ID orqali ulanib bo'lmadi: {e}"

    async def login_by_sessionid(self, sessionid: str) -> Tuple[bool, Dict[str, Any], str]:
        """Asinxron Session ID orqali ulanish"""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._sync_login_by_sessionid, sessionid)

    def _sync_get_profile(self) -> Tuple[bool, Any]:
        """Sinxron profil ma'lumotlarini olish"""
        ok, msg = self._sync_login()
        if not ok:
            return False, msg

        cl = self._get_client()
        try:
            target_user = cl.username or settings.INSTAGRAM_USERNAME
            if hasattr(cl, "user_id") and cl.user_id:
                try:
                    user_info = cl.user_info(cl.user_id)
                except Exception:
                    user_info = cl.user_info_by_username(target_user) if target_user else None
            elif target_user:
                user_info = cl.user_info_by_username(target_user)
            else:
                user_info = None

            if not user_info:
                return True, {
                    "username": target_user or "Instagram",
                    "full_name": target_user or "",
                    "follower_count": 0,
                    "following_count": 0,
                    "media_count": 0,
                    "is_private": False,
                }

            data = {
                "username": user_info.username,
                "full_name": user_info.full_name or "",
                "follower_count": user_info.follower_count or 0,
                "following_count": user_info.following_count or 0,
                "media_count": user_info.media_count or 0,
                "is_private": user_info.is_private,
            }
            return True, data
        except Exception as e:
            if cl.username or settings.INSTAGRAM_USERNAME:
                uname = cl.username or settings.INSTAGRAM_USERNAME
                return True, {
                    "username": uname,
                    "full_name": uname,
                    "follower_count": 0,
                    "following_count": 0,
                    "media_count": 0,
                    "is_private": False,
                }
            return False, f"Profil ma'lumotlarini olishda xatolik: {e}"

    def _trigger_bg_refresh(self):
        """Eskirgan Instagram profil keshini fonda (SWR) yangilab qo'yish."""
        if self._refresh_task and not self._refresh_task.done():
            return

        async def _bg():
            try:
                loop = asyncio.get_running_loop()
                res = await asyncio.wait_for(
                    loop.run_in_executor(None, self._sync_get_profile),
                    timeout=12.0,
                )
                if res and res[0]:
                    self._profile_cache = res
                    self._profile_cache_ts = time.time()
            except Exception as e:
                logger.debug(f"Instagram fonda kesh yangilash xatosi: {e}")

        self._refresh_task = asyncio.create_task(_bg())

    async def get_profile(self, force_refresh: bool = False) -> Tuple[bool, Any]:
        """Asinxron profil ma'lumotlarini olish (SWR kesh va timeout bilan)"""
        now = time.time()
        if not force_refresh and self._profile_cache:
            age = now - self._profile_cache_ts
            ttl = 180 if self._profile_cache[0] else 60
            if age < ttl:
                return self._profile_cache
            if age < 900 and self._profile_cache[0]:
                self._trigger_bg_refresh()
                return self._profile_cache
        loop = asyncio.get_running_loop()
        try:
            res = await asyncio.wait_for(
                loop.run_in_executor(None, self._sync_get_profile),
                timeout=8.0,
            )
        except asyncio.TimeoutError:
            if not force_refresh and self._profile_cache and self._profile_cache[0]:
                return self._profile_cache
            res = (False, "Instagram serveridan javob kechikdi (timeout). Keyinroq urinib ko'ring.")
        self._profile_cache = res
        self._profile_cache_ts = time.time()
        return res

    def _sync_logout(self) -> bool:
        """Sessiyani tozalash"""
        try:
            if self.session_file.exists():
                self.session_file.unlink()
            settings.update_env_variable("INSTAGRAM_SESSION_ID", "")
            self._client = None
            self._logged_in_sessionid = None
            self._profile_cache = None
            self._profile_cache_ts = 0.0
            return True
        except Exception as e:
            logger.error(f"Sessiyani tozalashda xatolik: {e}")
            return False

    async def logout(self) -> bool:
        """Asinxron sessiyani tozalash"""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._sync_logout)

    def _sync_upload_reel(self, prepared_video_path: Path, caption: str) -> Tuple[bool, str]:
        """Sinxron tarzda Reels yuklash (xatolik bo'lsa qayta urinish bilan)"""
        ok, msg = self._sync_login()
        if not ok:
            return False, f"Instagramga kirib bo'lmadi: {msg}"

        cl = self._get_client()
        last_error = ""
        for attempt in range(1, 3):
            try:
                logger.info(f"Instagram: Reels yuklanmoqda ({prepared_video_path.name}, urinish: {attempt}/2)...")
                media = cl.clip_upload(
                    path=prepared_video_path,
                    caption=caption
                )
                media_code = getattr(media, "code", "")
                media_pk = str(getattr(media, "pk", ""))
                media_url = f"https://www.instagram.com/reel/{media_code}/" if media_code else media_pk
                logger.info(f"✅ Instagram Reels muvaffaqiyatli joylandi: {media_url}")
                return True, media_url
            except Exception as e:
                last_error = str(e)
                logger.warning(f"Instagram Reels yuklashda urinish {attempt}/2 muvaffaqiyatsiz: {e}")
                time.sleep(3)

        logger.error(f"❌ Instagram Reels yuklash butunlay to'xtadi: {last_error}")
        return False, last_error

    async def post_reel(self, video_path: Path, caption: str, watermark_text: Optional[str] = None) -> Tuple[bool, str]:
        """
        Videoni Instagram Reels talablariga moslab yuklash.
        Qaytuvchi qiymat: (True, media_url) yoki (False, xatolik_matni)
        """
        if not self.is_enabled():
            return False, "Instagram moduli o'chirilgan yoki sozlanmagan."

        prepared_path = await processor.prepare_reel_video(video_path, watermark_text=watermark_text)
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(None, self._sync_upload_reel, prepared_path, caption)
        finally:
            if prepared_path != video_path:
                processor.cleanup_file(prepared_path)

    async def upload_reel(self, video_path: Path, caption: str, watermark_text: Optional[str] = None) -> Tuple[bool, str]:
        """post_reel metodi uchun qulay sinonim (alias)"""
        return await self.post_reel(video_path, caption, watermark_text=watermark_text)


# Yagona Instagram menejeri nusxasi
instagram_manager = InstagramManager()
