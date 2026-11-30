"""
TelePoster Pro - Kinolar va Seriallar Uchun Heshteglar va Viral Algoritm Moduli
Instagram Reels va YouTube Shorts uchun rekka chiqaruvchi heshteglar klasteri
"""
import random
from typing import List

# Kino kanali uchun ixtisoslashgan heshteglar banki
DEFAULT_HASHTAGS = {
    "movies": [
        "#kino", "#premyera", "#tarjimakino", "#kinolar", "#filmlar",
        "#kino2026", "#yangi_kino", "#uzbekcha_kino", "#kino_vaqti"
    ],
    "action": [
        "#jangari", "#boyevik", "#jangarikino", "#qasos", "#triller",
        "#kriminal", "#janglar", "#sarguzasht"
    ],
    "comedy": [
        "#komediya", "#kulgu", "#kulgili", "#hazil", "#hangoma",
        "#komediyakino", "#kayfiyat", "#quvnoq"
    ],
    "drama": [
        "#drama", "#hayotiy", "#hissiyot", "#muhabbat", "#taqdir",
        "#melodrama", "#haqiqat", "#ibratli"
    ],
    "thriller": [
        "#triller", "#detektiv", "#sirli", "#dahshat", "#qorquv",
        "#psixologik", "#kutilmagan", "#mistika"
    ],
    "animation": [
        "#multfilm", "#animatsiya", "#bolalaruchun", "#sarguzashtmultfilm",
        "#multiklar", "#oila_davrasida"
    ],
    "horror": [
        "#dahshat", "#qorqinchli", "#mistika", "#dahshatlikino",
        "#vampir", "#ruhlar"
    ],
    "uzbekkino": [
        "#uzbekkino", "#milliykino", "#uzbekfilm", "#toshkentkino",
        "#uzbekaktrisalari", "#uzbekserial"
    ],
    "premyera": [
        "#premyera", "#eksklyuziv", "#topkino", "#tavsiya",
        "#mustwatch", "#kinoteatr", "#kinotop"
    ],
    "general": [
        "#kino", "#filmlar", "#kinopremyera", "#uzbekistan",
        "#tarjimakinolar", "#kino_goldiz", "#topfilmlar"
    ]
}

# Instagram Reels Rekka (Explore/FYP) chiqaruvchi doimiy va dinamik heshteglar
INSTAGRAM_REELS_CORE_TAGS = [
    "#reels", "#reelsuzb", "#reelsinstagram", "#rek", "#fyp", "#viral",
    "#trend", "#trending", "#explore", "#explorepage", "#topkino",
    "#kino", "#tarjimakino", "#uzbekkino", "#kinolar", "#premyera",
    "#filmlar", "#kino2026", "#uzbekistan", "#tashkent", "#hollywood",
    "#action", "#kinoman", "#kinogold", "#kino_goldiz", "#uzbekcha"
]

# YouTube Shorts Rekka chiqaruvchi heshteglar
YOUTUBE_SHORTS_CORE_TAGS = [
    "#shorts", "#viral", "#trend", "#rek", "#fyp", "#kino", "#tarjimakino",
    "#uzbekkino", "#uzbekcha", "#premyera", "#kino2026", "#jahonkinosi",
    "#kinogold", "#kinogolduz", "#action", "#hollywood", "#top", "#cinema"
]

# YouTube Data API video teglari (Keyword tags)
YOUTUBE_SEARCH_TAGS = [
    "shorts", "viral shorts", "trending shorts", "kino", "tarjima kino",
    "tarjima kinolar", "uzbek kino", "uzbekcha kino", "jahon kinosi",
    "jangari kino", "premyera 2026", "kino kodlari", "kinogold", "kinogolduz",
    "kino goldiz", "eng qiziq joyi", "kino lavha", "kino sahnasi", "rek",
    "top kino", "hollywood", "film", "movie scenes", "action scene", "fyp"
]

# Ko'p ko'rishlar (High CTR & Retention) yig'uvchi jalb qiluvchi sarlavhalar (Hooks)
VIRAL_HOOKS = [
    "Oxirigacha ko'ring! 😱 Bu kutilmagan burilishni hech kim kutmagandi...",
    "Bu sahna daxshat! 🔥 Adrenalin va hayrat lahzasi...",
    "Haqiqiy erkaklar kinosi! 💥 10 yillik qasos lahzasi...",
    "Yuragingiz dosh bera oladimi? 🤯 Ushbu lavha millionlab ko'rildi!",
    "Kutilmagan yakun! ⚡️ Qahramon bu holatdan qanday qutuladi?",
    "Kinoning eng hayajonli va qiziq joyi! 🍿 Tomosha qiling...",
    "Ushbu kinoni ko'rmagan bo'lsangiz ko'p narsa yo'qotibsiz! 🔥",
    "Dunyodagi eng xavfli qamoqxona sahnasi! 💥 Daxshat..."
]

VIRAL_SHORT_TITLE_HOOKS = [
    "😱 BU SAHNA DAXSHAT!",
    "🔥 OXIRIGACHA KO'RING!",
    "💥 KUTILMAGAN BURILISH!",
    "🤯 HAQIQIY ADRENALIN!",
    "⚡️ ENG ZO'R QASOS SAHNASI!",
    "🍿 ENG QIZIQ JOYI!",
    "🚀 10 MILLIONLIK SAHNA!"
]


def get_viral_hook() -> str:
    """Instagram Reels uchun diqqatni tortuvchi kirish sarlavhasi (Hook)"""
    return random.choice(VIRAL_HOOKS)


def get_viral_short_title_hook() -> str:
    """YouTube Shorts sarlavhasi uchun yuqori CTR li hook"""
    return random.choice(VIRAL_SHORT_TITLE_HOOKS)


def get_viral_instagram_hashtags(genre: str = "", count: int = 22) -> str:
    """Instagram Reels uchun algoritmni harakatga keltiruvchi heshteglar to'plami"""
    base = list(INSTAGRAM_REELS_CORE_TAGS)
    if genre and genre.lower() in DEFAULT_HASHTAGS:
        base.extend(DEFAULT_HASHTAGS[genre.lower()])
    
    unique_tags = list(dict.fromkeys(base))
    selected = unique_tags[:count]
    return " ".join(selected)


def get_viral_youtube_hashtags(genre: str = "", count: int = 15) -> str:
    """YouTube Shorts tavsifi uchun viral heshteglar klasteri"""
    base = list(YOUTUBE_SHORTS_CORE_TAGS)
    if genre and genre.lower() in DEFAULT_HASHTAGS:
        base.extend(DEFAULT_HASHTAGS[genre.lower()])
    
    unique_tags = list(dict.fromkeys(base))
    selected = unique_tags[:count]
    return " ".join(selected)


def get_viral_youtube_tags_list(movie_title: str = "") -> List[str]:
    """YouTube Data API uchun qidiruv teglari ro'yxati (SEO)"""
    tags = list(YOUTUBE_SEARCH_TAGS)
    if movie_title:
        clean = movie_title.lower().replace("🎬", "").replace(":", "").strip()
        tags.insert(0, clean)
        tags.insert(1, f"{clean} kino")
        tags.insert(2, f"{clean} uzbek tilida")
    return tags[:25]


def format_call_to_action(channel: str = "") -> str:
    """Kanalga a'zo bo'lish havolasini formatlaydi (ikkita @@ bo'lib qolmasligi uchun)"""
    clean_channel = channel.lstrip("@").strip() if channel else "kino_goldiz"
    return f"\n📢 @{clean_channel} kanaliga a'zo bo'ling!\n❤️ Do'stlaringiz bilan ulashing!\n"


def get_random_hashtags(category: str = "movies", count: int = 5) -> str:
    """Belgilangan kategoriya bo'yicha heshteglarni qaytaradi"""
    tags = DEFAULT_HASHTAGS.get(category, DEFAULT_HASHTAGS.get("movies", []))
    general_tags = DEFAULT_HASHTAGS.get("general", [])

    combined = list(set(tags + general_tags))
    selected = random.sample(combined, min(count, len(combined)))
    return " ".join(selected)
