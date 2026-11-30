"""
TelePoster Pro - TMDB API Klienti
Kinolarning rasmiy afishalari, reytingi, tavsifi va rasmiy treylerlarini olish
"""
import logging
import aiohttp
from typing import Optional, Dict, Any, List
from pathlib import Path
from config.settings import settings

logger = logging.getLogger("TelePoster.TMDB")


class TMDBClient:
    """The Movie Database (TMDB) bilan asinxron ishlovchi mijoz"""
    BASE_URL = "https://api.themoviedb.org/3"
    IMAGE_BASE_URL = "https://image.tmdb.org/t/p/w780"

    def __init__(self):
        pass

    @property
    def api_key(self) -> str:
        return settings.TMDB_API_KEY

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and len(self.api_key) > 10)

    async def get_popular_movie(self) -> Optional[Dict[str, Any]]:
        """Trenddagi yoki eng ommabop yangi filmlarni oladi"""
        if not self.is_configured:
            return None

        url = f"{self.BASE_URL}/trending/movie/week?api_key={self.api_key}&language=ru-RU"
        timeout = aiohttp.ClientTimeout(total=10)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json()
                    results = data.get("results", [])
                    if not results:
                        return None

                    for movie in results[:10]:
                        movie_id = movie.get("id")
                        details = await self.get_movie_details(movie_id, session)
                        if details and details.get("poster_url"):
                            return details
        except Exception as e:
            logger.warning(f"TMDB ma'lumotlarini olishda xatolik: {e}")
        return None

    async def get_movie_details(self, movie_id: int, session: Optional[aiohttp.ClientSession] = None) -> Optional[Dict[str, Any]]:
        """Filmning to'liq tafsilotlari va treylerini oladi"""
        url = f"{self.BASE_URL}/movie/{movie_id}?api_key={self.api_key}&language=ru-RU&append_to_response=videos"
        own_session = False
        if session is None:
            session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
            own_session = True

        try:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()

                # Rasmiy treyler qidirish
                trailer_url = None
                videos = data.get("videos", {}).get("results", [])
                for v in videos:
                    if v.get("site") == "YouTube" and v.get("type") in ("Trailer", "Teaser"):
                        trailer_url = f"https://www.youtube.com/watch?v={v.get('key')}"
                        break

                poster_path = data.get("poster_path")
                poster_url = f"{self.IMAGE_BASE_URL}{poster_path}" if poster_path else ""

                genres = [g.get("name") for g in data.get("genres", []) if g.get("name")]
                genre_str = ", ".join(genres) if genres else "Kino"

                runtime = data.get("runtime", 0)
                duration_str = f"{runtime // 60} soat {runtime % 60} daq" if runtime else "Noma'lum"

                return {
                    "video_id": f"tmdb_{movie_id}",
                    "title": data.get("title") or data.get("original_title", ""),
                    "original_title": data.get("original_title", ""),
                    "overview": data.get("overview", ""),
                    "url": trailer_url or f"https://www.themoviedb.org/movie/{movie_id}",
                    "trailer_url": trailer_url,
                    "poster_url": poster_url,
                    "thumbnail": poster_url,
                    "rating": round(data.get("vote_average", 0), 1),
                    "release_date": data.get("release_date", ""),
                    "genres": genre_str,
                    "duration_str": duration_str,
                    "platform": "tmdb"
                }
        except Exception as e:
            logger.warning(f"TMDB film tafsilotlarida xatolik: {e}")
            return None
        finally:
            if own_session:
                await session.close()


tmdb_client = TMDBClient()
