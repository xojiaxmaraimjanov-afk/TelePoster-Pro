"""
TelePoster Pro - YouTube Data API v3 Shorts Avto-Yuklovchi Moduli
YouTube Shorts'ni avtomatlashtirish, SEO va Rekka chiqarish tizimi
"""
import os
import json
import time
import logging
import asyncio
from pathlib import Path
from typing import Optional, Tuple, Dict, Any, List

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from config.settings import settings, STORAGE_DIR

logger = logging.getLogger("TelePoster.YouTube")

# YouTube API ruxsatlari (Video yuklash va boshqarish)
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]


class YouTubeManager:
    """YouTube Data API v3 orqali Shorts yuklash va kanalni boshqarish klassi"""

    def __init__(self):
        self.credentials_file = STORAGE_DIR / "client_secrets.json"
        self.token_file = STORAGE_DIR / "youtube_token.json"
        self._service = None
        self._channel_info_cache: Optional[Tuple[bool, Dict[str, Any]]] = None
        self._channel_info_cache_ts: float = 0.0
        self._refresh_task: Optional[asyncio.Task] = None
        self._restore_json_from_env()

    def _restore_json_from_env(self):
        """Bulutli serverda (Render/Docker) env o'zgaruvchilaridan YouTube JSON fayllarini tiklash"""
        STORAGE_DIR.mkdir(parents=True, exist_ok=True)
        for env_key, target_path in (
            ("YOUTUBE_CLIENT_SECRETS_JSON", self.credentials_file),
            ("YOUTUBE_TOKEN_JSON", self.token_file),
        ):
            raw_json = os.getenv(env_key, "").strip()
            if raw_json and not target_path.exists():
                try:
                    json.loads(raw_json)
                    target_path.write_text(raw_json, encoding="utf-8")
                    logger.info(f"YouTube: {target_path.name} muhit o'zgaruvchisidan tiklandi.")
                except Exception as e:
                    logger.warning(f"YouTube {env_key} JSON formatida xato: {e}")

    def is_configured(self) -> bool:
        """Kanal ulanganligini tekshirish (token mavjudligi)"""
        return self.token_file.exists() or self.credentials_file.exists()

    def has_token(self) -> bool:
        """Avtorizatsiya qilingan token mavjudmi"""
        return self.token_file.exists()

    def get_credentials(self) -> Optional[Credentials]:
        """Saqlangan yoki yangilangan Google Credentials olish"""
        creds = None
        if self.token_file.exists():
            try:
                creds = Credentials.from_authorized_user_file(str(self.token_file), SCOPES)
            except Exception as e:
                logger.warning(f"YouTube token o'qishda xatolik: {e}")

        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                with open(self.token_file, "w") as token:
                    token.write(creds.to_json())
                logger.info("YouTube token avtomatik yangilandi (refresh).")
            except Exception as e:
                logger.error(f"YouTube tokenni yangilashda xato: {e}")
                creds = None

        return creds

    def get_service(self):
        """YouTube API servisini olish"""
        if self._service is None:
            creds = self.get_credentials()
            if creds:
                self._service = build("youtube", "v3", credentials=creds, cache_discovery=False)
        return self._service

    def start_auth_flow(self) -> Tuple[bool, str]:
        """
        Brauzerda OAuth2 orqali bir martalik avtorizatsiyadan o'tish
        Kinogolduz (@kino_goldiz) kanalini ulash
        """
        if not self.credentials_file.exists():
            return False, (
                "❌ <code>storage/client_secrets.json</code> fayli topilmadi!\n\n"
                "Iltimos, Google Cloud Console'dan yuklab olingan client_secrets.json faylini "
                "botning <code>storage/</code> papkasiga joylashtiring."
            )

        try:
            flow = InstalledAppFlow.from_client_secrets_file(str(self.credentials_file), SCOPES)
            creds = flow.run_local_server(port=8088, prompt="consent", access_type="offline")
            with open(self.token_file, "w") as token:
                token.write(creds.to_json())

            self._service = build("youtube", "v3", credentials=creds)
            return True, "✅ YouTube kanalingiz (Kinogolduz) muvaffaqiyatli ulandi va doimiy token saqlandi!"
        except Exception as e:
            logger.error(f"YouTube auth flow xatosi: {e}")
            return False, f"Ulanishda xatolik yuz berdi: {e}"

    def generate_auth_url(self, port: int = 8088) -> Tuple[Optional[str], Optional[InstalledAppFlow]]:
        """OAuth avtorizatsiya havolasini generatsiya qilish"""
        if not self.credentials_file.exists():
            return None, None
        try:
            flow = InstalledAppFlow.from_client_secrets_file(str(self.credentials_file), SCOPES)
            flow.redirect_uri = f"http://localhost:{port}/"
            auth_url, _ = flow.authorization_url(prompt="consent", access_type="offline")
            return auth_url, flow
        except Exception as e:
            logger.error(f"Auth URL generatsiyasida xato: {e}")
            return None, None

    def logout(self):
        """YouTube sessiyasini tozalash"""
        if self.token_file.exists():
            try:
                self.token_file.unlink()
            except Exception:
                pass
        self._service = None
        self._channel_info_cache = None
        self._channel_info_cache_ts = 0.0
        logger.info("YouTube sessiyasi tozalandi.")

    def _sync_get_channel_info(self) -> Tuple[bool, Dict[str, Any]]:
        """Kanal haqida ma'lumot olish"""
        service = self.get_service()
        if not service:
            return False, {"error": "YouTube ulanmagan"}
        try:
            req = service.channels().list(part="snippet,statistics", mine=True)
            res = req.execute()
            items = res.get("items", [])
            if items:
                snippet = items[0].get("snippet", {})
                stats = items[0].get("statistics", {})
                return True, {
                    "title": snippet.get("title", "Kinogolduz"),
                    "custom_url": snippet.get("customUrl", "@kino_goldiz"),
                    "subscribers": stats.get("subscriberCount", "0"),
                    "video_count": stats.get("videoCount", "0"),
                    "view_count": stats.get("viewCount", "0")
                }
            return False, {"error": "Kanal topilmadi"}
        except Exception as e:
            return False, {"error": str(e)}

    def _trigger_bg_refresh(self):
        """Eskirgan kanal keshini fonda (SWR) yangilab qo'yish."""
        if self._refresh_task and not self._refresh_task.done():
            return

        async def _bg():
            try:
                loop = asyncio.get_running_loop()
                res = await asyncio.wait_for(
                    loop.run_in_executor(None, self._sync_get_channel_info),
                    timeout=15.0,
                )
                if res and res[0]:
                    self._channel_info_cache = res
                    self._channel_info_cache_ts = time.time()
            except Exception as e:
                logger.debug(f"YouTube fonda kesh yangilash xatosi: {e}")

        self._refresh_task = asyncio.create_task(_bg())

    async def get_channel_info(self, force_refresh: bool = False) -> Tuple[bool, Dict[str, Any]]:
        """Asinxron kanal ma'lumotlarini olish (SWR kesh va timeout bilan)"""
        now = time.time()
        if not force_refresh and self._channel_info_cache:
            age = now - self._channel_info_cache_ts
            ttl = 180 if self._channel_info_cache[0] else 60
            if age < ttl:
                return self._channel_info_cache
            if age < 900 and self._channel_info_cache[0]:
                self._trigger_bg_refresh()
                return self._channel_info_cache

        loop = asyncio.get_running_loop()
        try:
            res = await asyncio.wait_for(
                loop.run_in_executor(None, self._sync_get_channel_info),
                timeout=10.0,
            )
        except asyncio.TimeoutError:
            if not force_refresh and self._channel_info_cache and self._channel_info_cache[0]:
                return self._channel_info_cache
            res = (False, {"error": "YouTube serveridan javob kechikdi (timeout). Keyinroq urinib ko'ring."})

        self._channel_info_cache = res
        self._channel_info_cache_ts = time.time()
        return res

    def _sync_upload_short(
        self,
        video_path: Path,
        title: str,
        movie_code: Optional[int] = None,
        movie_title: Optional[str] = None
    ) -> Tuple[bool, str]:
        """
        Sinxron ravishda YouTube Shorts yuklash va SEO parametrlarini sozlash
        """
        service = self.get_service()
        if not service:
            return False, "YouTube API ga ulanmagan (token mavjud emas)."

        if not video_path.exists():
            return False, f"Video fayl topilmadi: {video_path}"

        # 1. SEO va Rekka chiqaruvchi Sarlavha (High CTR Hook)
        from core.scraper import clean_movie_title
        from config.hashtags import (
            get_viral_short_title_hook,
            get_viral_youtube_hashtags,
            get_viral_youtube_tags_list
        )
        raw_name = movie_title or title
        clean_title = clean_movie_title(raw_name) or raw_name.split("(")[0].split("|")[0].strip()
        code_str = f"(KOD: {movie_code})" if movie_code else ""
        hook = get_viral_short_title_hook()
        short_title = f"{hook} | {clean_title} {code_str} #shorts #kino #rek".strip()
        if len(short_title) > 95:
            short_title = f"{clean_title} {code_str} #shorts #kino #rek"[:95]

        # 2. Rekka chiqaruvchi Tavsif va Teglar (Trafikni Telegramga yo'naltirish)
        yt_hashtags = get_viral_youtube_hashtags(count=16)
        description = (
            f"🎬 Film: {clean_title}\n"
            f"🔢 KINO KODI: {movie_code or 101}\n\n"
            f"🍿 Ushbu to'liq filmni Telegram kanalimizda tomosha qiling:\n"
            f"👉 https://t.me/kino_goldiz\n"
            f"👉 https://t.me/kino_goldiz\n\n"
            f"Kanalimizga obuna bo'ling va eng sara jahon kinolarini birinchilardan bo'lib ko'ring!\n"
            f"💬 Ushbu sahna haqidagi fikringizni izohlarda yozib qoldiring! 👇\n\n"
            f"{yt_hashtags}"
        )

        tags = get_viral_youtube_tags_list(clean_title)

        body = {
            "snippet": {
                "title": short_title,
                "description": description,
                "tags": tags,
                "categoryId": "1"  # Film & Animation
            },
            "status": {
                "privacyStatus": "public",
                "selfDeclaredMadeForKids": False
            }
        }

        try:
            logger.info(f"YouTube: '{short_title}' Shorts yuklanmoqda ({video_path.name})...")
            media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
            request = service.videos().insert(part="snippet,status", body=body, media_body=media)

            response = None
            while response is None:
                status, response = request.next_chunk()
                if status:
                    logger.info(f"YouTube yuklash jarayoni: {int(status.progress() * 100)}%")

            video_id = response.get("id")
            if video_id:
                short_url = f"https://youtube.com/shorts/{video_id}"
                logger.info(f"✅ YouTube Shorts muvaffaqiyatli yuklandi: {short_url}")
                return True, short_url
            return False, "Video yuklandi, lekin ID qaytarilmadi."

        except Exception as e:
            logger.error(f"YouTube Shorts yuklashda xatolik: {e}")
            return False, str(e)

    async def upload_short(
        self,
        video_path: Path,
        title: str,
        movie_code: Optional[int] = None,
        movie_title: Optional[str] = None
    ) -> Tuple[bool, str]:
        """Asinxron ravishda YouTube Shorts yuklash"""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None,
            self._sync_upload_short,
            video_path,
            title,
            movie_code,
            movie_title
        )


youtube_manager = YouTubeManager()
