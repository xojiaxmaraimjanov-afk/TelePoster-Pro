"""
TelePoster Pro - Video Qidiruv va Yuklab Olish Moduli (yt-dlp)
YouTube Shorts, TikTok va Instagram Reels bilan ishlaydi
"""
import os
import re
import random
import asyncio
import logging
from pathlib import Path
from typing import Optional, List, Dict, Any
import yt_dlp

from config.settings import TEMP_DIR, CLIPS_DIR

logger = logging.getLogger("TelePoster.Scraper")

# Multfilm, bema'ni va nomutanosib kontentlar qora ro'yxati
CARTOON_BLACKLIST = [
    "multik", "multfilm", "мультфильм", "мультик", "leopold", "леопольд",
    "masha", "маша", "bolalar", "animatsiya", "animation", "cartoon",
    "bog'cha", "bogcha", "ertaklar", "ertak", "qo'shiq", "qoshiq", "song",
    "klip 202", "клип", "prikol", "прикол", "doraemon", "tom va jerri", "tom and jerry",
    "skazka", "сказка", "bobo", "chaqaloq", "kichkintoy", "disney junior",
    "disney channel", "peppa", "smeshariki", "fikisiki", "smesharik", "alisa",
    "prostokvashino", "nu pogodi", "ну погоди", "unutilgan multfilm", "anime"
]


def clean_movie_title(raw_title: str) -> str:
    """Kino sarlavhasidan emojilar, qavslar, kodlar va shovqin so'zlarni tozalab, sof nomni ajratadi"""
    if not raw_title:
        return ""
    # 0. Qavs ichidagilarni olib tashlash: (o'zbek film), [HD], {2021}
    t = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", raw_title)
    # 1. Hashtaglarni butunlay tozalash (#kino, #tarjimakino)
    t = re.sub(r"#\S+", " ", t)
    # 2. Boshidagi emojilar va ajratuvchilar (masalan: 🎬: Red)
    t = re.sub(r"^[^\w\s]*:\s*", " ", t)
    # 3. KOD: 123 kabi yozuvlar
    t = re.sub(r"(?i)\bkod\s*:\s*\d+\b", " ", t)
    # 4. Maxsus belgilarni tozalash
    t = re.sub(r"[^\w\s\-\'\`’]", " ", t, flags=re.UNICODE)
    
    # 5. Doimiy shovqin so'zlar
    noise_patterns = [
        r"(?i)\bo[\'`’\s]?zbek\s+tilida\b",
        r"(?i)\buzbek\s+tilida\b",
        r"(?i)\bo[\'`’\s]?zbekcha\b",
        r"(?i)\buzbekcha\b",
        r"(?i)\bo[\'`’\s]?zbek\s+t\b",
        r"(?i)\buzbek\s+t\b",
        r"(?i)\bo[\'`’\s]?zbek\b",
        r"(?i)\buzbek\b",
        r"(?i)\btarjima\s+kino(lar)?\b",
        r"(?i)\btarjima\s+film(lar)?\b",
        r"(?i)\btarjima\s+ki\b",
        r"(?i)\btarjima\b",
        r"(?i)\bjahon\s+kinosi\b",
        r"(?i)\bjahon\s+kinolari\b",
        r"(?i)\byangi\s+premyera\b",
        r"(?i)\bpremyera\b",
        r"(?i)\bpremera\b",
        r"(?i)\bto[\'`’\s]?liq\s+kino\b",
        r"(?i)\bto[\'`’\s]?liq\b",
        r"(?i)\bjangari\s+boyevik\b",
        r"(?i)\bjangari\s+boevik\b",
        r"(?i)\bsuper\s+boevik\b",
        r"(?i)\bsuper\s+boyevik\b",
        r"(?i)\bbadiiy\s+film\b",
        r"(?i)\bfull\s*hd\b",
        r"(?i)\bhd\s*1080p?\b",
        r"(?i)\b720p\b",
        r"(?i)\bshorts?\b",
        r"(?i)\bkinolar\b",
        r"(?i)\bfilmlar\b",
        r"(?i)\bhaqida\b",
    ]
    for np in noise_patterns:
        t = re.sub(np, " ", t)

    # Yillar (masalan: 2018, 2020, 2025)
    t = re.sub(r"\b(19\d\d|20[0-3]\d)\b", " ", t)
    # Boshida yoki oxirida qolgan kino/film so'zlarini tozalash
    t = re.sub(r"(?i)^\s*(?:kino|film)\s+", "", t)
    t = re.sub(r"(?i)\s+(?:kino|film)\s*$", "", t)
    t = re.sub(r"[\-\_\:\/\|\\]+", " ", t)
    clean = " ".join(t.split()).strip()
    return clean or raw_title.strip()


def is_cartoon_or_unrelated(title: str, desc: str = "") -> bool:
    """Multik yoki bema'ni bolalar kontentlarini aniqlash"""
    cand = f"{title} {desc}".lower()
    return any(kw in cand for kw in CARTOON_BLACKLIST)


def title_matches_movie(candidate_title: str, clean_name: str) -> bool:
    """Nomzod video sarlavhasi qidirilayotgan film nomiga mos kelishini tekshirish"""
    c_lower = candidate_title.lower()
    name_clean = clean_name.lower().strip()
    if not name_clean:
        return True

    words = [w for w in re.split(r"\W+", name_clean) if len(w) >= 2]
    if not words:
        return True

    # Qisqa nomlar uchun (masalan: Red, Tor, 1917) aniq so'z chegarasi
    if len(name_clean) <= 4:
        pattern = rf"\b{re.escape(name_clean)}\b"
        return bool(re.search(pattern, c_lower))

    # Ko'p so'zli nomlar uchun kamida 1 ta asosiy so'z bo'lishi shart
    matches = sum(1 for w in words if w in c_lower)
    return matches >= 1


class VideoScraper:
    """yt-dlp orqali videolarni qidirish va yuklab olish klassi"""

    def __init__(self, output_dir: Path = TEMP_DIR, clips_dir: Path = CLIPS_DIR):
        self.output_dir = output_dir
        self.clips_dir = clips_dir
        self.clips_dir.mkdir(parents=True, exist_ok=True)

    def _get_ydl_search_options(self) -> dict:
        """Qidiruv uchun yt-dlp parametrlari"""
        return {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "skip_download": True,
            "socket_timeout": 8,
            "extractor_args": {
                "youtube": {
                    "player_client": ["android", "ios", "web_creator"]
                }
            }
        }

    def _get_ydl_download_options(self, target_filepath: str) -> dict:
        """Yuklab olish uchun yt-dlp parametrlari (Telegramga mos MP4)"""
        opts = {
            "format": "bestvideo[ext=mp4][height<=720]+bestaudio[ext=m4a]/best[ext=mp4][height<=720]/best[ext=mp4]/best",
            "outtmpl": target_filepath,
            "quiet": True,
            "no_warnings": True,
            "merge_output_format": "mp4",
            "socket_timeout": 15,
            "concurrent_fragment_downloads": 4,
            "retries": 2,
            "fragment_retries": 2,
            # Telegram uchun maksimal hajm ~50MB chegarasi
            "max_filesize": 50 * 1024 * 1024,
            "extractor_args": {
                "youtube": {
                    "player_client": ["android", "ios", "web_creator"]
                }
            }
        }
        try:
            import imageio_ffmpeg
            exe = imageio_ffmpeg.get_ffmpeg_exe()
            if exe:
                opts["ffmpeg_location"] = exe
        except Exception:
            pass
        return opts

    @staticmethod
    def format_duration(seconds: int) -> str:
        """Soniyani '1 soat 45 daqiqa' ko'rinishiga o'tkazadi"""
        if not seconds:
            return "Noma'lum"
        hours = seconds // 3600
        minutes = (seconds % 3600) // 60
        secs = seconds % 60
        if hours > 0:
            return f"{hours} soat {minutes} daqiqa"
        elif minutes > 0:
            return f"{minutes} daqiqa {secs} soniya"
        else:
            return f"{secs} soniya"

    async def find_best_analyzed_movie(self, query: str = None) -> Optional[Dict[str, Any]]:
        """
        Eng mashhur, ko'p ko'rilgan va yangi to'liq filmni qidirib, analiz qilib eng yaxshisini tanlaydi
        """
        loop = asyncio.get_running_loop()
        if query:
            search_terms = [query, f"{query} uzbek tilida to'liq kino"]
        else:
            search_terms = [
                "jahon kinolari uzbek tilida tarjima to'liq",
                "tarjima kinolar jahon kinosi jangari fantastika to'liq",
                "premyera tarjima kinolar uzbek tilida to'liq",
                "hollywood tarjima kinolar uzbek tilida to'liq",
            ]

        def _analyze():
            candidates = []
            with yt_dlp.YoutubeDL(self._get_ydl_search_options()) as ydl:
                for term in search_terms:
                    try:
                        info = ydl.extract_info(f"ytsearch8:{term}", download=False)
                        for entry in info.get("entries", []):
                            if not entry:
                                continue
                            vid_id = entry.get("id")
                            if not vid_id:
                                continue
                            duration = entry.get("duration", 0) or 0
                            # 30 daqiqadan 3.5 soatgacha bo'lgan to'liq filmlar
                            if duration < 1800 or duration > 13000:
                                continue
                            title = entry.get("title", "")
                            # Spam va Multik filtri (faqat haqiqiy filmlar)
                            if is_cartoon_or_unrelated(title):
                                continue
                            if any(w in title.lower() for w in ["reklama", "obuna bo'ling", "18+", "erotik"]):
                                continue

                            view_count = entry.get("view_count", 0) or 0
                            candidates.append({
                                "video_id": vid_id,
                                "title": title,
                                "url": f"https://www.youtube.com/watch?v={vid_id}",
                                "duration": duration,
                                "duration_str": self.format_duration(duration),
                                "view_count": view_count,
                                "thumbnail": f"https://i.ytimg.com/vi/{vid_id}/maxresdefault.jpg",
                                "platform": "full_movie",
                            })
                    except Exception as e:
                        print(f"[Analyze Movie Error]: {e}")
                    if len(candidates) >= 5:
                        break

            # Ko'rishlar soni bo'yicha eng yuqorisini saralash (Eng mashhurlari)
            candidates.sort(key=lambda x: x["view_count"], reverse=True)
            return candidates

        all_candidates = await loop.run_in_executor(None, _analyze)
        from core.database import db_manager
        for movie in all_candidates:
            if not await db_manager.is_duplicate(movie["video_id"]):
                return movie
        return None

    async def find_best_analyzed_short(self, query: str = None) -> Optional[Dict[str, Any]]:
        """
        Eng qiziqarli, ko'p ko'rilgan va trenddagi qisqa videoni analiz qilib tanlaydi
        """
        import random
        loop = asyncio.get_running_loop()

        default_terms = [
            "kino eng qiziq joyi shorts",
            "kino daxshat sahna shorts",
            "jangari kino eng zo'r joyi shorts",
            "kino qasos sahnasi shorts",
            "kino kutilmagan burilish shorts",
            "tarjima kino qiziq kadr shorts",
            "yangi premyera kino shorts",
            "adrenalin kino sahna shorts",
            "kino kulgili sahna shorts",
            "kino eng zo'r joyi shorts",
            "kino jang lavhasi shorts",
            "hollywood kino qiziq joyi shorts"
        ]

        if query:
            search_terms = [query]
        else:
            search_terms = list(default_terms)
            random.shuffle(search_terms)

        def _analyze_shorts():
            candidates = []
            with yt_dlp.YoutubeDL(self._get_ydl_search_options()) as ydl:
                for term in search_terms[:3]:
                    try:
                        info = ydl.extract_info(f"ytsearch12:{term}", download=False)
                        for entry in info.get("entries", []):
                            if not entry:
                                continue
                            vid_id = entry.get("id")
                            if not vid_id:
                                continue
                            duration = entry.get("duration", 0) or 0
                            if duration < 10 or duration > 95:
                                continue
                            title = entry.get("title", "")
                            # Multik va bema'ni bolalar kontentlarini o'tkazib yuborish
                            if is_cartoon_or_unrelated(title):
                                continue
                            view_count = entry.get("view_count", 0) or 0
                            candidates.append({
                                "video_id": vid_id,
                                "id": vid_id,
                                "title": title,
                                "url": f"https://www.youtube.com/watch?v={vid_id}",
                                "duration": duration,
                                "view_count": view_count,
                                "thumbnail": f"https://i.ytimg.com/vi/{vid_id}/hqdefault.jpg",
                                "platform": "shorts"
                            })
                    except Exception as e:
                        logger.warning(f"Shorts qidirishda xato ({term}): {e}")
                    if len(candidates) >= 6:
                        break
            candidates.sort(key=lambda x: x["view_count"], reverse=True)
            return candidates

        all_candidates = await loop.run_in_executor(None, _analyze_shorts)
        from core.database import db_manager
        for short in all_candidates:
            if not await db_manager.is_duplicate(short["video_id"]):
                return short
        return None

    async def get_latest_movie(self, use_tmdb: bool = False) -> Optional[Dict[str, Any]]:
        """To'liq film / premyera ma'lumotlarini olish (scheduler va admin uchun)"""
        movie_data = None
        if use_tmdb:
            try:
                from core.tmdb_client import tmdb_client
                from core.database import db_manager
                if tmdb_client.is_configured:
                    tmdb_movie = await tmdb_client.get_popular_movie()
                    if tmdb_movie:
                        m_id = tmdb_movie.get("video_id") or tmdb_movie.get("id", "")
                        if not await db_manager.is_duplicate(m_id):
                            movie_data = tmdb_movie
            except Exception as e:
                logger.warning(f"TMDB dan film olishda xatolik: {e}")

        if not movie_data:
            movie_data = await self.find_best_analyzed_movie()

        if movie_data:
            vid_id = movie_data.get("video_id") or movie_data.get("id", "")
            movie_data["id"] = vid_id
            movie_data["video_id"] = vid_id
            if "thumbnail" not in movie_data and "poster_url" in movie_data:
                movie_data["thumbnail"] = movie_data["poster_url"]

        return movie_data

    async def get_latest_short(self, query: str = None) -> Optional[Dict[str, Any]]:
        """Qisqa video (Shorts) ma'lumotlarini olish (scheduler va admin uchun)"""
        short_data = await self.find_best_analyzed_short(query)
        if short_data:
            vid_id = short_data.get("video_id") or short_data.get("id", "")
            short_data["id"] = vid_id
            short_data["video_id"] = vid_id
            if "thumbnail" not in short_data:
                short_data["thumbnail"] = f"https://i.ytimg.com/vi/{vid_id}/hqdefault.jpg"
        return short_data

    async def search_full_movies(self, query: str = "toliq kino uzbek tilida", max_results: int = 5) -> List[Dict[str, Any]]:
        """
        To'liq filmlar (20 daqiqadan ortiq) qidiruvi
        """
        loop = asyncio.get_running_loop()
        clean_query = query if "kino" in query.lower() else f"{query} to'liq kino uzbek tilida"
        search_query = f"ytsearch{max_results + 3}:{clean_query}"

        def _search():
            results = []
            with yt_dlp.YoutubeDL(self._get_ydl_search_options()) as ydl:
                try:
                    info = ydl.extract_info(search_query, download=False)
                    if "entries" in info:
                        for entry in info["entries"]:
                            if not entry:
                                continue
                            vid_id = entry.get("id")
                            if not vid_id:
                                continue

                            duration = entry.get("duration", 0) or 0
                            # To'liq filmlar odatda kamida 20 daqiqa (1200 soniya) bo'ladi
                            if duration < 1200:
                                continue

                            title = entry.get("title", "To'liq Kino")
                            if is_cartoon_or_unrelated(title):
                                continue

                            thumb = entry.get("thumbnail") or f"https://i.ytimg.com/vi/{vid_id}/maxresdefault.jpg"
                            results.append({
                                "video_id": vid_id,
                                "title": title,
                                "url": entry.get("url") or f"https://www.youtube.com/watch?v={vid_id}",
                                "duration": duration,
                                "duration_str": self.format_duration(duration),
                                "thumbnail": thumb,
                                "platform": "full_movie",
                            })
                            if len(results) >= max_results:
                                break
                except Exception as e:
                    print(f"[Scraper Error] Filmlarni qidirishda xatolik: {e}")
            return results

        return await loop.run_in_executor(None, _search)

    async def download_thumbnail(self, thumb_url: str, video_id: str) -> Optional[Path]:
        """Kino posteri (HD) yuklab oladi (Asinxron aiohttp yordamida)"""
        import aiohttp
        poster_path = self.output_dir / f"{video_id}_poster.jpg"

        if poster_path.exists() and poster_path.stat().st_size > 5000:
            return poster_path

        urls = []
        if thumb_url:
            urls.append(thumb_url)
        urls.extend([
            f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg",
            f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        ])

        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        timeout = aiohttp.ClientTimeout(total=10)

        try:
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                for u in urls:
                    try:
                        async with session.get(u) as response:
                            if response.status == 200:
                                content = await response.read()
                                if len(content) > 5000:
                                    poster_path.write_bytes(content)
                                    return poster_path
                    except Exception:
                        continue
        except Exception as e:
            logger.warning(f"Poster yuklashda xatolik: {e}")
        return None

    async def search_youtube_shorts(self, query: str, max_results: int = 5) -> List[Dict[str, Any]]:
        """
        YouTube'dan kalit so'z bo'yicha Shorts videolarni qidiradi
        """
        loop = asyncio.get_running_loop()
        search_query = f"ytsearch{max_results}:{query} #shorts"

        def _search():
            results = []
            with yt_dlp.YoutubeDL(self._get_ydl_search_options()) as ydl:
                try:
                    info = ydl.extract_info(search_query, download=False)
                    if "entries" in info:
                        for entry in info["entries"]:
                            if not entry:
                                continue
                            
                            duration = entry.get("duration", 0) or 0
                            # Shorts odatda 5 soniyadan 90 soniyagacha bo'ladi
                            if duration > 95:
                                continue

                            results.append({
                                "video_id": entry.get("id"),
                                "title": entry.get("title", "No Title"),
                                "url": entry.get("url") or f"https://www.youtube.com/watch?v={entry.get('id')}",
                                "duration": duration,
                                "platform": "youtube_shorts",
                            })
                except Exception as e:
                    print(f"[Scraper Error] Qidiruvda xatolik: {e}")
            return results

        return await loop.run_in_executor(None, _search)

    async def extract_info(self, url: str) -> Optional[Dict[str, Any]]:
        """
        To'g'ridan-to'g'ri berilgan havola (YouTube, TikTok, Instagram) ma'lumotlarini ajratib oladi
        """
        loop = asyncio.get_running_loop()

        def _extract():
            with yt_dlp.YoutubeDL(self._get_ydl_search_options()) as ydl:
                try:
                    info = ydl.extract_info(url, download=False)
                    if info:
                        return {
                            "video_id": str(info.get("id")),
                            "title": info.get("title", "Video"),
                            "url": url,
                            "duration": info.get("duration", 0) or 0,
                            "platform": info.get("extractor_key", "web").lower(),
                        }
                except Exception as e:
                    print(f"[Scraper Error] URL ma'lumotini olishda xatolik: {e}")
            return None

        return await loop.run_in_executor(None, _extract)

    async def download_video(self, url: str, video_id: str) -> Optional[Path]:
        """
        Videoni yuklab olib, temp papkasiga .mp4 fayl sifatida saqlaydi
        """
        loop = asyncio.get_running_loop()
        target_path = self.output_dir / f"{video_id}.mp4"

        # Agar allaqachon yuklangan bo'lsa
        if target_path.exists() and target_path.stat().st_size > 0:
            return target_path

        def _download():
            # Vaqtinchalik fayl formati
            template = str(self.output_dir / f"{video_id}.%(ext)s")
            opts = self._get_ydl_download_options(template)
            with yt_dlp.YoutubeDL(opts) as ydl:
                try:
                    ydl.download([url])
                    if target_path.exists():
                        return target_path
                    # Agar boshqa formatda tushgan bo'lsa (masalan mkv, webm)
                    valid_exts = {".mp4", ".mkv", ".webm", ".mov"}
                    for file in self.output_dir.glob(f"{video_id}.*"):
                        if file.is_file() and file.suffix.lower() in valid_exts:
                            if not file.name.endswith(".part") and not file.name.endswith(".ytdl") and file.stat().st_size > 100000:
                                return file
                except Exception as e:
                    print(f"[Download Error] Videoni yuklab olishda xatolik: {e}")
            return None

        return await loop.run_in_executor(None, _download)

    async def search_movie_for_admin(self, query: str) -> Optional[Dict[str, Any]]:
        """Admin tomonidan qidirilgan aniq filmni topib berish (Jahon kinolari va premyeralar)"""
        loop = asyncio.get_running_loop()
        clean_q = query.strip()
        search_terms = [
            f"{clean_q} to'liq kino uzbek tilida",
            f"{clean_q} kino",
            clean_q
        ]

        def _search():
            with yt_dlp.YoutubeDL(self._get_ydl_search_options()) as ydl:
                for term in search_terms:
                    try:
                        info = ydl.extract_info(f"ytsearch5:{term}", download=False)
                        entries = info.get("entries", [])
                        # Avval kamida 20 daqiqalik to'liq filmlarni qidiramiz
                        for entry in entries:
                            if not entry:
                                continue
                            title = entry.get("title", clean_q)
                            if is_cartoon_or_unrelated(title):
                                continue
                            vid_id = entry.get("id")
                            dur = entry.get("duration", 0) or 0
                            if vid_id and dur >= 1200:
                                return {
                                    "video_id": vid_id,
                                    "title": title,
                                    "url": f"https://www.youtube.com/watch?v={vid_id}",
                                    "duration": dur,
                                    "duration_str": self.format_duration(dur),
                                    "view_count": entry.get("view_count", 0) or 0,
                                    "thumbnail": entry.get("thumbnail") or f"https://i.ytimg.com/vi/{vid_id}/maxresdefault.jpg",
                                    "platform": "full_movie"
                                }
                        # Agar 20 daqiqalik bo'lmasa, eng yaxshi mos kelganini olamiz
                        for entry in entries:
                            if not entry:
                                continue
                            title = entry.get("title", clean_q)
                            if is_cartoon_or_unrelated(title):
                                continue
                            vid_id = entry.get("id")
                            dur = entry.get("duration", 0) or 0
                            if vid_id and dur > 60:
                                return {
                                    "video_id": vid_id,
                                    "title": title,
                                    "url": f"https://www.youtube.com/watch?v={vid_id}",
                                    "duration": dur,
                                    "duration_str": self.format_duration(dur),
                                    "view_count": entry.get("view_count", 0) or 0,
                                    "thumbnail": entry.get("thumbnail") or f"https://i.ytimg.com/vi/{vid_id}/maxresdefault.jpg",
                                    "platform": "full_movie"
                                }
                    except Exception as e:
                        logger.warning(f"Admin kino qidiruvida xato ({term}): {e}")
            return None

        return await loop.run_in_executor(None, _search)

    async def get_movie_trailer_or_clip(self, movie_title: str, movie_url: str = "", video_id: str = "") -> Optional[Path]:
        """
        Kino uchun rasmiy treyler yoki jang/kadr lavhasini yuklab oladi.
        Multfilmlar, bema'ni yoki nomutanosib videolar QAT'IY taqiqlangan!
        Doimiy kesh papkasi (clips_dir) orqali saqlanadi.
        """
        loop = asyncio.get_running_loop()
        vid_key = video_id or "movie_clip"
        target_path = self.clips_dir / f"clip_{vid_key}.mp4"

        # 1. Keshda mavjudligini tekshirish (Tezkor 0.5s javob berish uchun)
        if target_path.exists() and target_path.stat().st_size > 100000:
            return target_path

        # Temp papkada ham tekshirish (agar avval u yerga saqlangan bo'lsa)
        temp_target = self.output_dir / f"clip_{vid_key}.mp4"
        if temp_target.exists() and temp_target.stat().st_size > 100000:
            return temp_target

        clean_title = clean_movie_title(movie_title)
        logger.info(f"Treyler qidirilmoqda: Original='{movie_title}' -> Tozalangan='{clean_title}'")

        search_queries = [
            f"{clean_title} eng qiziq joyi",
            f"{clean_title} official trailer",
            f"{clean_title} rasmiy treyler uzbek tilida",
            f"{clean_title} movie trailer",
            f"{clean_title} best action scene"
        ]

        def _find_and_download_trailer():
            candidate_urls = []
            with yt_dlp.YoutubeDL(self._get_ydl_search_options()) as ydl:
                for q in search_queries:
                    try:
                        info = ydl.extract_info(f"ytsearch3:{q}", download=False)
                        for entry in info.get("entries", []):
                            if not entry:
                                continue
                            dur = entry.get("duration", 0) or 0
                            # 15 soniyadan 240 soniyagacha bo'lgan treyler / lavha
                            if not (15 <= dur <= 240):
                                continue

                            t_title = entry.get("title", "")
                            # 1. MULTIK VA BEMA'NI VIDEOLARNI QAT'IY BLOKLASH
                            if is_cartoon_or_unrelated(t_title):
                                logger.info(f"Bloklandi (Multik/Nomaqbul): '{t_title}'")
                                continue

                            # 2. FILM NOMI BILAN MOS KELISHINI TEKSHIRISH
                            if not title_matches_movie(t_title, clean_title):
                                continue

                            t_url = entry.get("url") or f"https://www.youtube.com/watch?v={entry.get('id')}"
                            if not any(c[0] == t_url for c in candidate_urls):
                                # Treyler yoki jang sahnalariga va yuqori ko'rishlar soniga ustunlik berish
                                score = 10
                                if any(k in t_title.lower() for k in ["trailer", "treyler", "rasmiy", "official"]):
                                    score += 25
                                if any(k in t_title.lower() for k in ["eng qiziq", "jang", "action", "fight", "sahna", "scene"]):
                                    score += 20
                                v_count = entry.get("view_count", 0) or 0
                                score += min(int(v_count / 10000), 40)
                                candidate_urls.append((t_url, t_title, dur, score))
                    except Exception as e:
                        logger.debug(f"Search query xatosi ({q}): {e}")

                    if len(candidate_urls) >= 2:
                        break

            if not candidate_urls:
                logger.warning(f"'{clean_title}' uchun mos keluvchi treyler topilmadi. Multik yuklanmaydi!")
                return None

            # Eng yuqori ballga ega bo'lganini birinchi o'ringa qo'yish
            candidate_urls.sort(key=lambda x: x[3], reverse=True)

            template = str(self.clips_dir / f"clip_{vid_key}.%(ext)s")
            opts = self._get_ydl_download_options(template)
            with yt_dlp.YoutubeDL(opts) as ydl:
                for dl_url, dl_title, dl_dur, _ in candidate_urls:
                    try:
                        logger.info(f"Haqiqiy treyler yuklanmoqda ({dl_dur}s): {dl_title} -> {dl_url}")
                        ydl.download([dl_url])
                        if target_path.exists() and target_path.stat().st_size > 100000:
                            return target_path
                        valid_exts = {".mp4", ".mkv", ".webm", ".mov"}
                        for file in self.clips_dir.glob(f"clip_{vid_key}.*"):
                            if file.is_file() and file.suffix.lower() in valid_exts:
                                if not file.name.endswith(".part") and not file.name.endswith(".ytdl") and file.stat().st_size > 100000:
                                    return file
                    except Exception as e:
                        logger.warning(f"Nomzod treylerni yuklashda xatolik ({dl_url}): {e}")
            return None

        return await loop.run_in_executor(None, _find_and_download_trailer)


scraper = VideoScraper()
