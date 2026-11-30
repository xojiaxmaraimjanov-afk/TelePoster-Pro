"""
TelePoster Pro - Ma'lumotlar Bazasi Moduli (SQLite / aiosqlite)
Bosqich 1 talablariga mos professional schema va holatlar boshqaruvi
"""
import asyncio
import time
import weakref
from contextlib import asynccontextmanager
import aiosqlite
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List, Tuple
from config.settings import DB_PATH, settings


class DatabaseManager:
    """SQLite bilan asinxron ishlovchi professional boshqaruv klassi"""

    def __init__(self, db_path=DB_PATH):
        self.db_path = str(db_path)
        self._loop_conns: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Tuple[aiosqlite.Connection, asyncio.Lock]]" = weakref.WeakKeyDictionary()
        self._perm_cache: Dict[int, Tuple[float, Optional[Dict[str, Any]]]] = {}

    def _invalidate_perm_cache(self, user_id: Optional[int] = None):
        """Admin ruxsatlari keshini tozalash."""
        if user_id is None:
            self._perm_cache.clear()
        else:
            self._perm_cache.pop(user_id, None)

    @asynccontextmanager
    async def _conn(self, row_factory: Any = None):
        """Joriy event-loop uchun doimiy WAL SQLite ulanishini xavfsiz taqdim etadi."""
        loop = asyncio.get_running_loop()
        entry = self._loop_conns.get(loop)
        if entry is None:
            conn = await aiosqlite.connect(self.db_path, timeout=15.0)
            await conn.execute("PRAGMA journal_mode = WAL;")
            await conn.execute("PRAGMA synchronous = NORMAL;")
            await conn.execute("PRAGMA busy_timeout = 5000;")
            await conn.execute("PRAGMA cache_size = -8000;")
            await conn.execute("PRAGMA temp_store = MEMORY;")
            lock = asyncio.Lock()
            self._loop_conns[loop] = (conn, lock)
        else:
            conn, lock = entry

        async with lock:
            conn.row_factory = row_factory
            try:
                yield conn
            finally:
                conn.row_factory = None

    async def close(self):
        """Joriy event-loopdagi ochiq SQLite ulanishini yopadi."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        entry = self._loop_conns.pop(loop, None)
        if entry is not None:
            conn, _ = entry
            try:
                await conn.close()
            except Exception:
                pass

    async def init_db(self):
        """Ma'lumotlar bazasi jadvallarini yaratadi (posts, videos va channel_snapshots)"""
        async with self._conn() as db:
            # 0. Concurrency va Performance sozlamalari (WAL mode, normal sync va timeout)
            await db.execute("PRAGMA journal_mode = WAL;")
            await db.execute("PRAGMA synchronous = NORMAL;")
            await db.execute("PRAGMA busy_timeout = 5000;")

            # 1. Asosiy posts jadvali (Bosqich 1 talabi)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT UNIQUE NOT NULL,
                    title TEXT,
                    status TEXT DEFAULT 'processing',
                    tg_posted INTEGER DEFAULT 0,
                    ig_posted INTEGER DEFAULT 0,
                    ig_media_id TEXT,
                    movie_code INTEGER,
                    error TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Mavjud bazalar uchun ustunlarni avtomatik qo'shish
            async with db.execute("PRAGMA table_info(posts)") as cursor:
                columns = [row[1] for row in await cursor.fetchall()]
                if "movie_code" not in columns:
                    await db.execute("ALTER TABLE posts ADD COLUMN movie_code INTEGER")
                if "yt_posted" not in columns:
                    await db.execute("ALTER TABLE posts ADD COLUMN yt_posted INTEGER DEFAULT 0")
                if "yt_media_id" not in columns:
                    await db.execute("ALTER TABLE posts ADD COLUMN yt_media_id TEXT")

            # 2. To'liq videolar va media metadata jadvali
            await db.execute("""
                CREATE TABLE IF NOT EXISTS videos (
                    video_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    title TEXT,
                    original_url TEXT NOT NULL,
                    caption TEXT,
                    status TEXT DEFAULT 'pending_review',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    posted_at TIMESTAMP,
                    channel_message_id INTEGER
                )
            """)

            # 3. Kanal a'zolari va o'sish monitoringi jadvali (Multi-Platform)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS channel_snapshots (
                    date TEXT PRIMARY KEY,
                    members_count INTEGER NOT NULL,
                    growth INTEGER DEFAULT 0,
                    yt_subscribers INTEGER DEFAULT 0,
                    yt_growth INTEGER DEFAULT 0,
                    yt_views INTEGER DEFAULT 0,
                    ig_followers INTEGER DEFAULT 0,
                    ig_growth INTEGER DEFAULT 0,
                    ig_media_count INTEGER DEFAULT 0,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            async with db.execute("PRAGMA table_info(channel_snapshots)") as cursor:
                snap_cols = [row[1] for row in await cursor.fetchall()]
                if "yt_subscribers" not in snap_cols:
                    await db.execute("ALTER TABLE channel_snapshots ADD COLUMN yt_subscribers INTEGER DEFAULT 0")
                if "yt_growth" not in snap_cols:
                    await db.execute("ALTER TABLE channel_snapshots ADD COLUMN yt_growth INTEGER DEFAULT 0")
                if "yt_views" not in snap_cols:
                    await db.execute("ALTER TABLE channel_snapshots ADD COLUMN yt_views INTEGER DEFAULT 0")
                if "ig_followers" not in snap_cols:
                    await db.execute("ALTER TABLE channel_snapshots ADD COLUMN ig_followers INTEGER DEFAULT 0")
                if "ig_growth" not in snap_cols:
                    await db.execute("ALTER TABLE channel_snapshots ADD COLUMN ig_growth INTEGER DEFAULT 0")
                if "ig_media_count" not in snap_cols:
                    await db.execute("ALTER TABLE channel_snapshots ADD COLUMN ig_media_count INTEGER DEFAULT 0")

            # 4. Foydalanuvchilar va limitlar jadvali
            await db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    full_name TEXT,
                    is_premium INTEGER DEFAULT 0,
                    searches_today INTEGER DEFAULT 0,
                    last_search_date TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # 5. Bot Adminlari va Ruxsatlar jadvali (Super Admin va RBAC tizimi)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS bot_admins (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    full_name TEXT,
                    role TEXT DEFAULT 'admin',
                    can_post_movie INTEGER DEFAULT 1,
                    can_post_shorts INTEGER DEFAULT 1,
                    can_view_stats INTEGER DEFAULT 1,
                    can_manage_schedule INTEGER DEFAULT 0,
                    can_manage_youtube INTEGER DEFAULT 0,
                    can_manage_instagram INTEGER DEFAULT 0,
                    can_use_ai INTEGER DEFAULT 1,
                    can_search_movies INTEGER DEFAULT 1,
                    can_add_admin INTEGER DEFAULT 0,
                    expires_at TEXT,
                    duration_label TEXT DEFAULT 'Umrbod',
                    is_expired INTEGER DEFAULT 0,
                    warned_expiring INTEGER DEFAULT 0,
                    added_by INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Ustunlar mavjud bo'lmasa xavfsiz qo'shish (Schema Migrations)
            for col_sql in [
                "ALTER TABLE bot_admins ADD COLUMN can_add_admin INTEGER DEFAULT 0",
                "ALTER TABLE bot_admins ADD COLUMN expires_at TEXT",
                "ALTER TABLE bot_admins ADD COLUMN duration_label TEXT DEFAULT 'Umrbod'",
                "ALTER TABLE bot_admins ADD COLUMN is_expired INTEGER DEFAULT 0",
                "ALTER TABLE bot_admins ADD COLUMN warned_expiring INTEGER DEFAULT 0"
            ]:
                try:
                    await db.execute(col_sql)
                except Exception:
                    pass

            if settings.ADMIN_ID:
                admin_username = (getattr(settings, "ADMIN_USERNAME", "@xojiaxmad_01") or "@xojiaxmad_01").lstrip("@")
                admin_full_name = "Kino Gold / Xojiaxmad"
                await db.execute("""
                    INSERT INTO bot_admins (
                        user_id, username, full_name, role,
                        can_post_movie, can_post_shorts, can_view_stats,
                        can_manage_schedule, can_manage_youtube, can_manage_instagram,
                        can_use_ai, can_search_movies, can_add_admin,
                        expires_at, duration_label, is_expired
                    )
                    VALUES (?, ?, ?, 'super_admin', 1, 1, 1, 1, 1, 1, 1, 1, 1, NULL, 'Umrbod', 0)
                    ON CONFLICT(user_id) DO UPDATE SET
                        username = excluded.username,
                        full_name = excluded.full_name,
                        role = 'super_admin',
                        can_post_movie = 1, can_post_shorts = 1, can_view_stats = 1,
                        can_manage_schedule = 1, can_manage_youtube = 1, can_manage_instagram = 1,
                        can_use_ai = 1, can_search_movies = 1, can_add_admin = 1,
                        expires_at = NULL, duration_label = 'Umrbod', is_expired = 0
                """, (settings.ADMIN_ID, admin_username, admin_full_name))

            # 6. Foydalanuvchilar buyurtmalari (AI orqali so'ralgan kinolar/videolar)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS movie_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    username TEXT,
                    full_name TEXT,
                    query TEXT,
                    status TEXT DEFAULT 'pending',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # 7. Qidiruv va so'rovlar tezligini oshiruvchi indekslar (High Performance & Unique codes)
            await db.execute("CREATE INDEX IF NOT EXISTS idx_posts_source_id ON posts(source_id)")
            await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_posts_movie_code_unique ON posts(movie_code) WHERE movie_code IS NOT NULL")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_posts_status ON posts(status)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_posts_created_at ON posts(created_at)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_videos_video_id ON videos(video_id)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_videos_posted_at ON videos(posted_at)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_snapshots_date ON channel_snapshots(date)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_users_user_id ON users(user_id)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_admins_user_id ON bot_admins(user_id)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_movie_requests_status ON movie_requests(status)")

            await db.commit()

    async def is_duplicate(self, source_id: str) -> bool:
        """Post yoki video ilgari olinganligini tekshiradi (posts va videos jadvallari bo'yicha)"""
        async with self._conn() as db:
            async with db.execute(
                "SELECT id FROM posts WHERE source_id = ?", (source_id,)
            ) as cursor:
                if await cursor.fetchone():
                    return True

            async with db.execute(
                "SELECT video_id FROM videos WHERE video_id = ?", (source_id,)
            ) as cursor:
                if await cursor.fetchone():
                    return True
        return False

    async def add_post(
        self,
        source_id: str,
        title: str,
        status: str = "processing",
        tg_posted: int = 0,
        ig_posted: int = 0,
        movie_code: Optional[int] = None
    ) -> int:
        """Yangi postni posts jadvaliga kiritadi va uning ID sini qaytaradi"""
        async with self._conn() as db:
            # Race condition oldini olish: agar movie_code band bo'lsa, darhol yangi unikal kod berish
            if movie_code is not None:
                async with db.execute("SELECT id FROM posts WHERE movie_code = ?", (movie_code,)) as check_cur:
                    if await check_cur.fetchone():
                        async with db.execute("SELECT MAX(movie_code) FROM posts WHERE movie_code IS NOT NULL") as max_cur:
                            row = await max_cur.fetchone()
                            movie_code = (int(row[0]) + 1) if (row and row[0]) else 101

            cursor = await db.execute(
                """
                INSERT OR IGNORE INTO posts 
                (source_id, title, status, tg_posted, ig_posted, movie_code, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (source_id, title, status, tg_posted, ig_posted, movie_code, datetime.now().isoformat())
            )
            await db.commit()
            return cursor.lastrowid or 0

    async def get_next_movie_code(self) -> int:
        """Yangi kino uchun unikal tartib kodi beradi (masalan, 101 dan boshlanadi)"""
        async with self._conn() as db:
            async with db.execute("SELECT MAX(movie_code) FROM posts WHERE movie_code IS NOT NULL") as cursor:
                row = await cursor.fetchone()
                if row and row[0]:
                    return int(row[0]) + 1
                return 101

    async def get_movie_by_code(self, code: int) -> Optional[Dict[str, Any]]:
        """Kino kodi orqali filmni bazadan topadi"""
        async with self._conn() as db:
            async with db.execute(
                "SELECT id, source_id, title, movie_code, tg_posted, ig_posted, created_at FROM posts WHERE movie_code = ?",
                (code,)
            ) as cursor:
                row = await cursor.fetchone()
                if row:
                    return {
                        "id": row[0],
                        "source_id": row[1],
                        "title": row[2],
                        "movie_code": row[3],
                        "tg_posted": row[4],
                        "ig_posted": row[5],
                        "created_at": row[6]
                    }
        return None

    async def get_latest_movie_post(self) -> Optional[Dict[str, Any]]:
        """Eng so'nggi kiritilgan kino postini olish"""
        async with self._conn() as db:
            async with db.execute(
                "SELECT id, source_id, title, movie_code, tg_posted, ig_posted, created_at FROM posts WHERE movie_code IS NOT NULL ORDER BY id DESC LIMIT 1"
            ) as cursor:
                row = await cursor.fetchone()
                if row:
                    return {
                        "id": row[0],
                        "source_id": row[1],
                        "title": row[2],
                        "movie_code": row[3],
                        "tg_posted": row[4],
                        "ig_posted": row[5],
                        "created_at": row[6]
                    }
        return None

    async def get_unposted_instagram_posts(self, limit: int = 5) -> list[Dict[str, Any]]:
        """Telegramga chiqqan, lekin Instagramga chiqmay qolgan kinolar ro'yxati"""
        results = []
        async with self._conn() as db:
            async with db.execute(
                """
                SELECT id, source_id, title, movie_code, tg_posted, ig_posted, created_at
                FROM posts
                WHERE tg_posted = 1 AND ig_posted = 0 AND movie_code IS NOT NULL
                ORDER BY id ASC
                LIMIT ?
                """,
                (limit,)
            ) as cursor:
                rows = await cursor.fetchall()
                for row in rows:
                    results.append({
                        "id": row[0],
                        "source_id": row[1],
                        "title": row[2],
                        "movie_code": row[3],
                        "tg_posted": row[4],
                        "ig_posted": row[5],
                        "created_at": row[6]
                    })
        return results

    async def get_recent_movies(self, limit: int = 5) -> list[Dict[str, Any]]:
        """Eng so'nggi kiritilgan kinolar ro'yxatini olish (Obunachilar katalogi uchun)"""
        results = []
        async with self._conn() as db:
            async with db.execute(
                """
                SELECT p.id, p.source_id, p.title, p.movie_code, v.channel_message_id, v.original_url
                FROM posts p
                LEFT JOIN videos v ON p.source_id = v.video_id
                WHERE p.movie_code IS NOT NULL
                ORDER BY p.movie_code DESC
                LIMIT ?
                """,
                (limit,)
            ) as cursor:
                rows = await cursor.fetchall()
                for row in rows:
                    results.append({
                        "id": row[0],
                        "source_id": row[1],
                        "title": row[2] or "Nomsiz film",
                        "movie_code": row[3],
                        "channel_message_id": row[4],
                        "original_url": row[5]
                    })
        return results

    async def update_post(
        self,
        source_id: str,
        status: Optional[str] = None,
        tg_posted: Optional[int] = None,
        ig_posted: Optional[int] = None,
        ig_media_id: Optional[str] = None,
        yt_posted: Optional[int] = None,
        yt_media_id: Optional[str] = None,
        error: Optional[str] = None
    ):
        """Post holatini (tg_posted, ig_posted, yt_posted, error, status) yangilaydi"""
        fields = []
        params = []

        if status is not None:
            fields.append("status = ?")
            params.append(status)
        if tg_posted is not None:
            fields.append("tg_posted = ?")
            params.append(tg_posted)
        if ig_posted is not None:
            fields.append("ig_posted = ?")
            params.append(ig_posted)
        if ig_media_id is not None:
            fields.append("ig_media_id = ?")
            params.append(ig_media_id)
        if yt_posted is not None:
            fields.append("yt_posted = ?")
            params.append(yt_posted)
        if yt_media_id is not None:
            fields.append("yt_media_id = ?")
            params.append(yt_media_id)
        if error is not None:
            fields.append("error = ?")
            params.append(error)

        if not fields:
            return

        params.append(source_id)
        query = f"UPDATE posts SET {', '.join(fields)} WHERE source_id = ?"

        async with self._conn() as db:
            await db.execute(query, tuple(params))
            await db.commit()

    async def get_post(self, source_id: str) -> Optional[Dict[str, Any]]:
        """source_id bo'yicha post ma'lumotlarini olish"""
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute("SELECT * FROM posts WHERE source_id = ?", (source_id,)) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row else None

    # --- Backward compatibility methods (Eski funksiyalar bilan moslik) ---

    async def add_video(
        self,
        video_id: str,
        platform: str,
        title: str,
        original_url: str,
        caption: str = "",
        status: str = "pending_review"
    ):
        """Yangi videoni videos jadvaliga ham, posts jadvaliga ham kiritadi"""
        await self.add_post(
            source_id=video_id,
            title=title,
            status=status,
            tg_posted=1 if status == "posted" else 0
        )
        async with self._conn() as db:
            await db.execute(
                """
                INSERT OR IGNORE INTO videos 
                (video_id, platform, title, original_url, caption, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (video_id, platform, title, original_url, caption, status, datetime.now().isoformat())
            )
            await db.commit()

    async def update_status(
        self,
        video_id: str,
        status: str,
        caption: Optional[str] = None,
        channel_message_id: Optional[int] = None
    ):
        """Videoning holatini yangilaydi (masalan: 'posted', 'rejected')"""
        posted_at = datetime.now().isoformat() if status == "posted" else None
        tg_posted_val = 1 if status == "posted" else 0

        await self.update_post(source_id=video_id, status=status, tg_posted=tg_posted_val)

        async with self._conn() as db:
            if caption and channel_message_id:
                await db.execute(
                    """
                    UPDATE videos 
                    SET status = ?, caption = ?, channel_message_id = ?, posted_at = ?
                    WHERE video_id = ?
                    """,
                    (status, caption, channel_message_id, posted_at, video_id)
                )
            elif caption:
                await db.execute(
                    "UPDATE videos SET status = ?, caption = ?, posted_at = ? WHERE video_id = ?",
                    (status, caption, posted_at, video_id)
                )
            else:
                await db.execute(
                    "UPDATE videos SET status = ?, posted_at = ? WHERE video_id = ?",
                    (status, posted_at, video_id)
                )
            await db.commit()

    async def get_video(self, video_id: str) -> Optional[Dict[str, Any]]:
        """video_id bo'yicha videoni olish"""
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute("SELECT * FROM videos WHERE video_id = ?", (video_id,)) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row else None

    async def get_today_stats(self) -> Dict[str, int]:
        """Bugungi kunda chiqarilgan postlar va kinolar soni (birlashgan tezkor so'rov)"""
        today_like = f"{datetime.now().strftime('%Y-%m-%d')}%"
        async with self._conn() as db:
            async with db.execute(
                """
                SELECT
                    COUNT(*) AS total_today,
                    COALESCE(SUM(CASE WHEN platform IN ('full_movie', 'tmdb') THEN 1 ELSE 0 END), 0) AS movies_today,
                    COALESCE(SUM(CASE WHEN platform = 'shorts' THEN 1 ELSE 0 END), 0) AS shorts_today
                FROM videos
                WHERE status = 'posted' AND (posted_at LIKE ? OR created_at LIKE ?)
                """,
                (today_like, today_like),
            ) as cursor:
                v_row = await cursor.fetchone()
                total_today = (v_row[0] or 0) if v_row else 0
                movies_today = (v_row[1] or 0) if v_row else 0
                shorts_today = (v_row[2] or 0) if v_row else 0

            async with db.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN ig_posted = 1 THEN 1 ELSE 0 END), 0) AS ig_today,
                    COALESCE(SUM(CASE WHEN yt_posted = 1 THEN 1 ELSE 0 END), 0) AS yt_today
                FROM posts
                WHERE created_at LIKE ? AND (ig_posted = 1 OR yt_posted = 1)
                """,
                (today_like,),
            ) as cursor:
                p_row = await cursor.fetchone()
                ig_today = (p_row[0] or 0) if p_row else 0
                yt_today = (p_row[1] or 0) if p_row else 0

        return {
            "total_today": total_today,
            "movies_today": movies_today,
            "shorts_today": shorts_today,
            "ig_today": ig_today,
            "yt_today": yt_today
        }

    async def get_stats(self) -> Dict[str, int]:
        """Barcha vaqt bo'yicha umumiy statistik ma'lumotlar (birlashgan tezkor so'rov)"""
        async with self._conn() as db:
            async with db.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    COALESCE(SUM(CASE WHEN status = 'posted' THEN 1 ELSE 0 END), 0) AS posted,
                    COALESCE(SUM(CASE WHEN status = 'rejected' THEN 1 ELSE 0 END), 0) AS rejected,
                    COALESCE(SUM(CASE WHEN status = 'pending_review' THEN 1 ELSE 0 END), 0) AS pending
                FROM videos
                """
            ) as cursor:
                v_row = await cursor.fetchone()
                total, posted, rejected, pending = [x or 0 for x in v_row] if v_row else [0, 0, 0, 0]

            async with db.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN ig_posted = 1 THEN 1 ELSE 0 END), 0) AS ig_posted,
                    COALESCE(SUM(CASE WHEN yt_posted = 1 THEN 1 ELSE 0 END), 0) AS yt_posted
                FROM posts
                """
            ) as cursor:
                p_row = await cursor.fetchone()
                ig_posted, yt_posted = [x or 0 for x in p_row] if p_row else [0, 0]

        return {
            "total": total,
            "posted": posted,
            "rejected": rejected,
            "pending": pending,
            "ig_posted": ig_posted,
            "yt_posted": yt_posted
        }

    async def record_channel_snapshot(self, members_count: int) -> Dict[str, Any]:
        """Kanal obunachilari sonini kunlik yozib boradi va o'sishni hisoblaydi"""
        today = datetime.now().strftime("%Y-%m-%d")
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute(
                "SELECT members_count FROM channel_snapshots WHERE date < ? ORDER BY date DESC LIMIT 1",
                (today,)
            ) as cursor:
                prev_row = await cursor.fetchone()
                prev_count = prev_row["members_count"] if prev_row else members_count

            growth = members_count - prev_count
            await db.execute(
                """
                INSERT INTO channel_snapshots (date, members_count, growth, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    members_count = excluded.members_count,
                    growth = excluded.members_count - ?,
                    updated_at = excluded.updated_at
                """,
                (today, members_count, growth, datetime.now().isoformat(), prev_count)
            )
            await db.commit()
            return {"date": today, "members": members_count, "growth": growth}

    async def record_multi_platform_snapshot(
        self,
        tg_members: int = 0,
        yt_subs: int = 0,
        yt_views: int = 0,
        ig_followers: int = 0,
        ig_media: int = 0
    ) -> Dict[str, Any]:
        """Telegram, YouTube va Instagram ko'rsatkichlarini kunlik yozib boradi va o'sishni hisoblaydi"""
        today = datetime.now().strftime("%Y-%m-%d")
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute(
                "SELECT * FROM channel_snapshots WHERE date < ? ORDER BY date DESC LIMIT 1",
                (today,)
            ) as cursor:
                prev_row = await cursor.fetchone()

            prev_tg = (prev_row["members_count"] if prev_row and prev_row["members_count"] else tg_members) or tg_members
            prev_yt = (prev_row["yt_subscribers"] if prev_row and "yt_subscribers" in prev_row.keys() and prev_row["yt_subscribers"] else yt_subs) or yt_subs
            prev_ig = (prev_row["ig_followers"] if prev_row and "ig_followers" in prev_row.keys() and prev_row["ig_followers"] else ig_followers) or ig_followers

            tg_growth = tg_members - prev_tg
            yt_growth = yt_subs - prev_yt
            ig_growth = ig_followers - prev_ig

            await db.execute(
                """
                INSERT INTO channel_snapshots (
                    date, members_count, growth,
                    yt_subscribers, yt_growth, yt_views,
                    ig_followers, ig_growth, ig_media_count,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    members_count = excluded.members_count,
                    growth = excluded.members_count - ?,
                    yt_subscribers = excluded.yt_subscribers,
                    yt_growth = excluded.yt_subscribers - ?,
                    yt_views = excluded.yt_views,
                    ig_followers = excluded.ig_followers,
                    ig_growth = excluded.ig_followers - ?,
                    ig_media_count = excluded.ig_media_count,
                    updated_at = excluded.updated_at
                """,
                (
                    today, tg_members, tg_growth,
                    yt_subs, yt_growth, yt_views,
                    ig_followers, ig_growth, ig_media,
                    datetime.now().isoformat(),
                    prev_tg, prev_yt, prev_ig
                )
            )
            await db.commit()
            return {
                "date": today,
                "tg_members": tg_members,
                "tg_growth": tg_growth,
                "yt_subscribers": yt_subs,
                "yt_growth": yt_growth,
                "yt_views": yt_views,
                "ig_followers": ig_followers,
                "ig_growth": ig_growth,
                "ig_media": ig_media
            }

    async def get_channel_analytics(self) -> Dict[str, Any]:
        """Oxirgi kanal ko'rsatkichlarini qaytaradi"""
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute(
                "SELECT * FROM channel_snapshots ORDER BY date DESC LIMIT 1"
            ) as cursor:
                row = await cursor.fetchone()
                if row:
                    return {
                        "date": row["date"],
                        "members": row["members_count"],
                        "growth": row["growth"]
                    }
    async def get_or_create_user(self, user_id: int, username: str = "", full_name: str = "") -> Dict[str, Any]:
        """Foydalanuvchini bazadan olish yoki yangi foydalanuvchi yaratish"""
        today = datetime.now().strftime("%Y-%m-%d")
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as cursor:
                user = await cursor.fetchone()
                if user:
                    if user["last_search_date"] != today:
                        await db.execute(
                            "UPDATE users SET searches_today = 0, last_search_date = ?, username = ?, full_name = ? WHERE user_id = ?",
                            (today, username or user["username"], full_name or user["full_name"], user_id)
                        )
                        await db.commit()
                        async with db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as cur2:
                            return dict(await cur2.fetchone())
                    return dict(user)

            await db.execute(
                """
                INSERT INTO users (user_id, username, full_name, is_premium, searches_today, last_search_date)
                VALUES (?, ?, ?, 0, 0, ?)
                """,
                (user_id, username, full_name, today)
            )
            await db.commit()
            async with db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as cursor:
                return dict(await cursor.fetchone())

    async def get_user_by_username(self, username: str) -> Optional[Dict[str, Any]]:
        """Username orqali foydalanuvchini users yoki bot_admins jadvalidan topish"""
        clean_user = username.replace("@", "").strip().lower()
        if not clean_user:
            return None
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute(
                "SELECT * FROM users WHERE LOWER(username) = ? LIMIT 1",
                (clean_user,)
            ) as cursor:
                row = await cursor.fetchone()
                if row:
                    return dict(row)
            async with db.execute(
                "SELECT * FROM bot_admins WHERE LOWER(username) = ? LIMIT 1",
                (clean_user,)
            ) as cursor:
                row = await cursor.fetchone()
                if row:
                    return dict(row)
        return None

    async def check_user_limits(self, user_id: int, is_admin: bool = False, max_free: int = 3) -> Tuple[bool, int, int]:
        """
        Foydalanuvchi kino qidirish limiti tekshiruvi.
        Admin yoki Premium: LIMITSIZ (True, used, 999999).
        Oddiy foydalanuvchilar: kuniga max_free (3) ta bepul qidiruv.
        Qaytaradi: (mumkinmi, ishlatilgan, cheklov)
        """
        if is_admin:
            return True, 0, 999999

        today = datetime.now().strftime("%Y-%m-%d")
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as cursor:
                row = await cursor.fetchone()
                if not row:
                    now_str = datetime.now().isoformat()
                    await db.execute(
                        "INSERT OR IGNORE INTO users (user_id, username, full_name, last_search_date, created_at) VALUES (?, '', '', ?, ?)",
                        (user_id, today, now_str),
                    )
                    await db.commit()
                    return True, 0, max_free

                if row["is_premium"]:
                    return True, row["searches_today"], 999999

                if row["last_search_date"] != today:
                    await db.execute(
                        "UPDATE users SET searches_today = 0, last_search_date = ? WHERE user_id = ?",
                        (today, user_id)
                    )
                    await db.commit()
                    return True, 0, max_free

                used = row["searches_today"]
                if used >= max_free:
                    return False, used, max_free
                return True, used, max_free

    async def increment_user_search(self, user_id: int):
        """Foydalanuvchining bugungi qidiruvlar sonini 1 taga oshirish"""
        today = datetime.now().strftime("%Y-%m-%d")
        async with self._conn() as db:
            await db.execute(
                """
                UPDATE users 
                SET searches_today = searches_today + 1, last_search_date = ?
                WHERE user_id = ?
                """,
                (today, user_id)
            )
            await db.commit()

    async def set_user_premium(self, user_id: int, is_premium: int = 1) -> bool:
        """Foydalanuvchiga Premium berish yoki olib tashlash"""
        async with self._conn() as db:
            await db.execute("UPDATE users SET is_premium = ? WHERE user_id = ?", (is_premium, user_id))
            await db.commit()
            return True

    async def get_total_users_count(self) -> int:
        """Jami bot foydalanuvchilari soni"""
        async with self._conn() as db:
            async with db.execute("SELECT COUNT(*) FROM users") as cursor:
                row = await cursor.fetchone()
                return row[0] if row else 0

    async def search_movies_in_db(self, query: str) -> List[Dict[str, Any]]:
        """Ichki bazadan film nomi yoki kodi bo'yicha qidirish"""
        query = query.strip()
        async with self._conn(row_factory=aiosqlite.Row) as db:
            results = []
            if query.isdigit():
                code = int(query)
                async with db.execute("SELECT * FROM posts WHERE movie_code = ?", (code,)) as cursor:
                    for row in await cursor.fetchall():
                        results.append(dict(row))
            else:
                like_pattern = f"%{query}%"
                async with db.execute(
                    "SELECT * FROM posts WHERE title LIKE ? ORDER BY id DESC LIMIT 5",
                    (like_pattern,)
                ) as cursor:
                    for row in await cursor.fetchall():
                        results.append(dict(row))
            return results

    # =====================================================================
    # SUPER ADMIN VA RBAC (ROLE-BASED ACCESS CONTROL) METODLARI
    # =====================================================================

    async def get_all_admins(self) -> List[Dict[str, Any]]:
        """Barcha bot adminlari ro'yxatini olish"""
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute(
                "SELECT * FROM bot_admins ORDER BY CASE WHEN role = 'super_admin' THEN 1 ELSE 2 END, created_at ASC"
            ) as cursor:
                return [dict(row) for row in await cursor.fetchall()]

    async def get_admin(self, user_id: int) -> Optional[Dict[str, Any]]:
        """Bitta admin haqida barcha ma'lumotlar va ruxsatlarni olish"""
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute("SELECT * FROM bot_admins WHERE user_id = ?", (user_id,)) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row else None

    async def add_admin(
        self,
        user_id: int,
        username: str = "",
        full_name: str = "",
        role: str = "admin",
        duration_days: Optional[int] = 30,
        added_by: int = 0
    ) -> bool:
        """Yangi admin qo'shish (super_admin yoki admin, odatiy holda 30 kunlik muddat bilan)"""
        if role == "super_admin":
            role_val = "super_admin"
            perms = (1, 1, 1, 1, 1, 1, 1, 1, 1)
        else:
            role_val = "admin"
            perms = (1, 1, 0, 0, 0, 0, 0, 1, 0)

        exp_at = None
        dur_lbl = "Umrbod"
        if duration_days:
            exp_at = (datetime.now() + timedelta(days=duration_days)).strftime("%Y-%m-%d %H:%M:%S")
            dur_lbl = "1 oylik (30 kun)" if duration_days == 30 else f"{duration_days} kunlik"

        async with self._conn() as db:
            await db.execute(
                """
                INSERT INTO bot_admins (
                    user_id, username, full_name, role,
                    can_post_movie, can_post_shorts, can_view_stats,
                    can_manage_schedule, can_manage_youtube, can_manage_instagram,
                    can_use_ai, can_search_movies, can_add_admin,
                    expires_at, duration_label, is_expired, warned_expiring, added_by
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = excluded.username,
                    full_name = excluded.full_name,
                    role = excluded.role,
                    can_post_movie = excluded.can_post_movie,
                    can_post_shorts = excluded.can_post_shorts,
                    can_view_stats = excluded.can_view_stats,
                    can_manage_schedule = excluded.can_manage_schedule,
                    can_manage_youtube = excluded.can_manage_youtube,
                    can_manage_instagram = excluded.can_manage_instagram,
                    can_use_ai = excluded.can_use_ai,
                    can_search_movies = excluded.can_search_movies,
                    can_add_admin = excluded.can_add_admin
                """,
                (user_id, username, full_name, role_val, *perms, exp_at, dur_lbl, added_by)
            )
            await db.commit()
            self._invalidate_perm_cache(user_id)
            return True

    async def set_admin_duration(
        self,
        user_id: int,
        days: Optional[int] = None,
        hours: Optional[int] = None,
        unlimited: bool = False,
        label: str = ""
    ) -> tuple[bool, str]:
        """Admin uchun muddat (30 kun, 180 kun, 365 kun yoki maxsus kun/soat) belgilash va uzaytirish"""
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute("SELECT * FROM bot_admins WHERE user_id = ?", (user_id,)) as cursor:
                row = await cursor.fetchone()
                if not row:
                    return False, "Admin topilmadi"

            if unlimited:
                await db.execute("""
                    UPDATE bot_admins SET
                        expires_at = NULL,
                        duration_label = 'Umrbod',
                        is_expired = 0,
                        warned_expiring = 0
                    WHERE user_id = ?
                """, (user_id,))
                await db.commit()
                self._invalidate_perm_cache(user_id)
                return True, "Umrbod (Cheksiz)"

            now = datetime.now()
            # Agar oldingi muddati hali tugamagan bo'lsa, o'shandan davom ettirish (uzaytirish)
            base_dt = now
            if row["expires_at"] and row["is_expired"] != 1:
                try:
                    curr_exp = datetime.strptime(row["expires_at"], "%Y-%m-%d %H:%M:%S")
                    if curr_exp > now:
                        base_dt = curr_exp
                except Exception:
                    base_dt = now

            delta = timedelta(days=days or 0, hours=hours or 0)
            new_exp = base_dt + delta
            new_exp_str = new_exp.strftime("%Y-%m-%d %H:%M:%S")

            if not label:
                if days == 30:
                    label = "1 oylik (30 kun)"
                elif days == 180:
                    label = "6 oylik (180 kun)"
                elif days == 365:
                    label = "1 yillik (365 kun)"
                elif days:
                    label = f"{days} kunlik"
                elif hours:
                    label = f"{hours} soatlik"
                else:
                    label = "Maxsus muddat"

            await db.execute("""
                UPDATE bot_admins SET
                    expires_at = ?,
                    duration_label = ?,
                    is_expired = 0,
                    warned_expiring = 0
                WHERE user_id = ?
            """, (new_exp_str, label, user_id))
            await db.commit()
            self._invalidate_perm_cache(user_id)
            return True, new_exp_str

    async def expire_admin_now(self, user_id: int) -> bool:
        """Adminlik muddatini zudlik bilan to'xtatish (muzlatish)"""
        now_str = (datetime.now() - timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
        async with self._conn() as db:
            await db.execute("""
                UPDATE bot_admins SET
                    expires_at = ?,
                    duration_label = 'Muddati toxtatilgan',
                    is_expired = 1
                WHERE user_id = ?
            """, (now_str, user_id))
            await db.commit()
            self._invalidate_perm_cache(user_id)
            return True

    async def get_expired_admins_to_process(self) -> list[Dict[str, Any]]:
        """Muddati tugagan, lekin hali is_expired=1 belgilanmagan adminlarni topish"""
        results = []
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute(
                """
                SELECT * FROM bot_admins
                WHERE expires_at IS NOT NULL
                  AND expires_at <= ?
                  AND (is_expired = 0 OR is_expired IS NULL)
                  AND role != 'super_admin'
                """,
                (now_str,)
            ) as cursor:
                rows = await cursor.fetchall()
                for r in rows:
                    results.append(dict(r))
        return results

    async def mark_admin_as_expired(self, user_id: int) -> bool:
        """Adminni muddati tugagan deb belgilash"""
        async with self._conn() as db:
            await db.execute("UPDATE bot_admins SET is_expired = 1 WHERE user_id = ?", (user_id,))
            await db.commit()
            self._invalidate_perm_cache(user_id)
            return True

    async def get_admins_nearing_expiration(self, hours_threshold: int = 24) -> list[Dict[str, Any]]:
        """Muddati tugashiga 24 soatdan kam qolgan adminlarni topish"""
        results = []
        now = datetime.now()
        threshold_dt = now + timedelta(hours=hours_threshold)
        now_str = now.strftime("%Y-%m-%d %H:%M:%S")
        thresh_str = threshold_dt.strftime("%Y-%m-%d %H:%M:%S")
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute(
                """
                SELECT * FROM bot_admins
                WHERE expires_at IS NOT NULL
                  AND expires_at > ?
                  AND expires_at <= ?
                  AND (is_expired = 0 OR is_expired IS NULL)
                  AND (warned_expiring = 0 OR warned_expiring IS NULL)
                  AND role != 'super_admin'
                """,
                (now_str, thresh_str)
            ) as cursor:
                rows = await cursor.fetchall()
                for r in rows:
                    results.append(dict(r))
        return results

    async def mark_admin_warned(self, user_id: int) -> bool:
        """Adminga 24 soatlik ogohlantirish yuborilganini belgilash"""
        async with self._conn() as db:
            await db.execute("UPDATE bot_admins SET warned_expiring = 1 WHERE user_id = ?", (user_id,))
            await db.commit()
            return True

    async def set_admin_role_preset(self, user_id: int, role_type: str) -> bool:
        """Adminni Super Admin (to'liq dostup) yoki Oddiy Admin (faqat kino va taklif) qilish"""
        if role_type == "super_admin":
            role = "super_admin"
            # To'liq dostup: 9 ta huquqning barchasi 1
            perms = (1, 1, 1, 1, 1, 1, 1, 1, 1)
        else:
            role = "admin"
            # Oddiy admin: faqat to'liq kino (1), shorts (1), kino qidiruv/taklif (1). Qolganlari 0.
            perms = (1, 1, 0, 0, 0, 0, 0, 1, 0)

        async with self._conn() as db:
            await db.execute("""
                UPDATE bot_admins SET
                    role = ?,
                    can_post_movie = ?,
                    can_post_shorts = ?,
                    can_view_stats = ?,
                    can_manage_schedule = ?,
                    can_manage_youtube = ?,
                    can_manage_instagram = ?,
                    can_use_ai = ?,
                    can_search_movies = ?,
                    can_add_admin = ?
                WHERE user_id = ?
            """, (role, *perms, user_id))
            await db.commit()
            self._invalidate_perm_cache(user_id)
            return True

    async def toggle_admin_permission(self, user_id: int, perm_name: str) -> Optional[int]:
        """Adminning biror ruxsatini yoqish/o'chirish (toggle)"""
        allowed_perms = {
            "can_post_movie", "can_post_shorts", "can_view_stats",
            "can_manage_schedule", "can_manage_youtube", "can_manage_instagram",
            "can_use_ai", "can_search_movies", "can_add_admin"
        }
        if perm_name not in allowed_perms:
            return None

        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute("SELECT * FROM bot_admins WHERE user_id = ?", (user_id,)) as cursor:
                row = await cursor.fetchone()
                if not row or row["role"] == "super_admin":
                    return None
                current_val = row[perm_name]
                new_val = 0 if current_val else 1

            await db.execute(
                f"UPDATE bot_admins SET {perm_name} = ? WHERE user_id = ?",
                (new_val, user_id)
            )
            await db.commit()
            self._invalidate_perm_cache(user_id)
            return new_val

    async def remove_admin(self, user_id: int) -> bool:
        """Adminni o'chirish (Super Admin o'chirilmaydi)"""
        async with self._conn() as db:
            cursor = await db.execute(
                "DELETE FROM bot_admins WHERE user_id = ? AND role != 'super_admin'",
                (user_id,)
            )
            await db.commit()
            removed = cursor.rowcount > 0
            if removed:
                self._invalidate_perm_cache(user_id)
            return removed

    async def has_admin_permission(self, user_id: int, perm_name: str) -> bool:
        """Admin ushbu ruxsatga egami yoki yo'qligini tekshirish (30s kesh va muddat tekshiruvi bilan)"""
        if settings.ADMIN_ID and user_id == settings.ADMIN_ID:
            return True

        now_ts = time.time()
        cached = self._perm_cache.get(user_id)
        if cached and (now_ts - cached[0]) < 30.0:
            row_dict = cached[1]
        else:
            async with self._conn(row_factory=aiosqlite.Row) as db:
                async with db.execute("SELECT * FROM bot_admins WHERE user_id = ?", (user_id,)) as cursor:
                    row = await cursor.fetchone()
                    row_dict = dict(row) if row else None
            self._perm_cache[user_id] = (now_ts, row_dict)

        if not row_dict:
            return False

        # 1. Muddat tekshiruvi: Agar muddati o'tgan bo'lsa, barcha huquqlar to'xtatiladi
        if row_dict.get("is_expired") == 1:
            return False

        exp_at_raw = row_dict.get("expires_at")
        if exp_at_raw:
            try:
                exp_dt = datetime.strptime(exp_at_raw, "%Y-%m-%d %H:%M:%S")
                if datetime.now() > exp_dt:
                    async with self._conn() as db:
                        await db.execute("UPDATE bot_admins SET is_expired = 1 WHERE user_id = ?", (user_id,))
                        await db.commit()
                    row_dict["is_expired"] = 1
                    self._invalidate_perm_cache(user_id)
                    return False
            except Exception:
                pass

        # 2. Agar muddati faol bo'lsa:
        if row_dict.get("role") == "super_admin":
            return True
        return bool(row_dict.get(perm_name, False))

    async def add_movie_request(self, user_id: int, username: str, full_name: str, query: str) -> int:
        """Foydalanuvchi buyurtmasini saqlash"""
        async with self._conn() as db:
            cursor = await db.execute(
                """
                INSERT INTO movie_requests (user_id, username, full_name, query, status)
                VALUES (?, ?, ?, ?, 'pending')
                """,
                (user_id, username, full_name, query)
            )
            await db.commit()
            return cursor.lastrowid

    async def get_movie_request(self, request_id: int) -> Optional[dict]:
        """Buyurtmani ID bo'yicha olish"""
        async with self._conn(row_factory=aiosqlite.Row) as db:
            async with db.execute("SELECT * FROM movie_requests WHERE id = ?", (request_id,)) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row else None

    async def update_movie_request_status(self, request_id: int, status: str) -> bool:
        """Buyurtma holatini yangilash (pending, processing, posted, rejected)"""
        async with self._conn() as db:
            await db.execute(
                "UPDATE movie_requests SET status = ? WHERE id = ?",
                (status, request_id)
            )
            await db.commit()
            return True


def format_admin_expiration(admin_row: dict) -> dict:
    """Adminning qolgan vaqti, holati va belgilarini hisoblash (O'zbek tilida)"""
    expires_at = admin_row.get("expires_at")
    is_expired = admin_row.get("is_expired", 0) == 1
    duration_label = admin_row.get("duration_label") or "Umrbod"

    if not expires_at:
        return {
            "is_unlimited": True,
            "is_expired": False,
            "status_badge": "🟢 Faol (♾ Umrbod)",
            "remaining_str": "♾ Umrbod (Cheksiz muddat)",
            "expires_display": "Belgilanmagan (Umrbod)",
            "duration_label": duration_label,
            "short_badge": "♾ Umrbod"
        }

    try:
        exp_dt = datetime.strptime(expires_at, "%Y-%m-%d %H:%M:%S")
    except Exception:
        try:
            exp_dt = datetime.fromisoformat(expires_at)
        except Exception:
            return {
                "is_unlimited": True,
                "is_expired": False,
                "status_badge": "🟢 Faol (♾ Umrbod)",
                "remaining_str": "Cheksiz",
                "expires_display": "—",
                "duration_label": duration_label,
                "short_badge": "♾ Umrbod"
            }

    now = datetime.now()
    diff = exp_dt - now
    display_date = exp_dt.strftime("%d.%m.%Y, %H:%M")

    if is_expired or diff.total_seconds() <= 0:
        return {
            "is_unlimited": False,
            "is_expired": True,
            "status_badge": "🔴 Muddati tugagan (To'xtatilgan)",
            "remaining_str": "Muddati tugagan",
            "expires_display": f"{display_date} (Tugagan)",
            "duration_label": duration_label,
            "short_badge": "🔴 Tugagan"
        }

    total_seconds = int(diff.total_seconds())
    days = total_seconds // 86400
    hours = (total_seconds % 86400) // 3600
    minutes = (total_seconds % 3600) // 60

    if days > 0:
        rem_str = f"{days} kun, {hours} soat qoldi"
        badge = f"🟢 Faol ({days} kun qoldi)"
        short_b = f"🟢 {days} kun qoldi"
    elif hours > 0:
        rem_str = f"{hours} soat, {minutes} daqiqa qoldi"
        badge = f"🟡 Tugash arafasida ({hours} soat qoldi)"
        short_b = f"🟡 {hours} soat qoldi"
    else:
        rem_str = f"{minutes} daqiqa qoldi"
        badge = f"🔴 Tugash arafasida ({minutes} daqiqa qoldi)"
        short_b = f"🔴 {minutes} daqiqa qoldi"

    return {
        "is_unlimited": False,
        "is_expired": False,
        "status_badge": badge,
        "remaining_str": rem_str,
        "expires_display": display_date,
        "duration_label": duration_label,
        "short_badge": short_b
    }


db_manager = DatabaseManager()
