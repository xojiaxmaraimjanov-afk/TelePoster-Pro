"""
TelePoster Pro - Mukammal AI Kinotanqidchi va Matn Generatori (Gemini 2.5 Flash)
Bosqich 4 talablari: Telegram (1024 belgigacha), Instagram (2200 belgigacha) chegaralari va xavfsiz zaxira matnlari
"""
import os
import re
import asyncio
import logging
from typing import Optional, Dict, Any
from config.settings import settings
from config.hashtags import get_random_hashtags

logger = logging.getLogger("TelePoster.AI")

try:
    from google import genai
    HAS_GENAI = True
except ImportError:
    HAS_GENAI = False


def trim_caption(text: str, max_length: int = 1024) -> str:
    """
    Matnni belgilangan belgilar sonigacha xavfsiz qisqartiradi:
    So'zlarni o'rtasidan bo'lmaydi va ochilgan barcha HTML teglarini xavfsiz yopadi.
    """
    if len(text) <= max_length:
        return text

    truncated = text[:max_length - 4]
    last_space = max(truncated.rfind(" "), truncated.rfind("\n"))
    if last_space > 0:
        truncated = truncated[:last_space]

    # Agar ochilayotgan teg o'rtasida qirqilgan bo'lsa (masalan: '<b' yoki '<cod')
    last_lt = truncated.rfind("<")
    last_gt = truncated.rfind(">")
    if last_lt > last_gt:
        truncated = truncated[:last_lt].rstrip()

    truncated += "..."

    # Barcha Telegram HTML teglarini stek (stack) orqali tekshirish va to'g'ri yopish
    tag_pattern = re.compile(r"</?([a-zA-Z0-9_-]+)(?:\s+[^>]*)?>")
    stack = []
    for match in tag_pattern.finditer(truncated):
        full_tag = match.group(0)
        tag_name = match.group(1).lower()
        if full_tag.startswith("</"):
            if stack and stack[-1] == tag_name:
                stack.pop()
        elif not full_tag.endswith("/>"):
            stack.append(tag_name)

    # Ochiq qolgan teglarni teskari tartibda to'liq yopish
    while stack:
        tag_to_close = stack.pop()
        truncated += f"</{tag_to_close}>"

    return truncated


class AICaptionEngine:
    """Gemini AI yordamida professional Telegram va Instagram post matnlarini yaratuvchi klass"""

    def __init__(self):
        self.reinitialize()

    def reinitialize(self):
        """API kaliti o'zgarganda Gemini mijozini qayta yaratadi"""
        self.api_key = settings.GEMINI_API_KEY
        self.client = None
        if self.api_key and HAS_GENAI and self.api_key != "YOUR_GEMINI_API_KEY_HERE":
            try:
                self.client = genai.Client(
                    api_key=self.api_key,
                    http_options={"timeout": 12000}
                )
            except Exception as e:
                logger.warning(f"Gemini client yaratishda xatolik: {e}")

    def _call_gemini_with_fallback(self, prompt: str) -> Optional[str]:
        """Gemini modellarini navbatma-navbat sinab ko'radi (tezkor Flash modellar birinchi)"""
        if not self.client:
            return None
        models_to_try = [
            "gemini-3-flash-preview",
            "gemini-flash-latest",
            "gemini-flash-lite-latest",
            "gemini-3.8-flash",
            "gemini-2.5-flash",
        ]
        for m in models_to_try:
            try:
                response = self.client.models.generate_content(
                    model=m,
                    contents=prompt
                )
                if response and response.text:
                    return response.text.strip()
            except Exception as e:
                logger.warning(f"Gemini ({m}) chaqiruvida xatolik: {e}")
                continue
        return None

    async def generate_caption(self, original_title: str, platform: str = "YouTube Shorts") -> str:
        """
        Qisqa videolar (Shorts / Reels) uchun qiziqarli o'zbekcha post matni.
        Telegram media uchun 1024 belgigacha qisqartiriladi.
        """
        if not self.client:
            return self._generate_fallback_caption(original_title)

        prompt = f"""
Siz professional Telegram kanal administratori va kopiraytersiz.
Quyidagi qisqa video (Shorts) sarlavhasi asosida Telegram auditoriyasi uchun juda qiziqarli, tomosha qilishga undovchi O'ZBEKCHA post matni yozing.

Original sarlavha: "{original_title}"
Kanal: {settings.CHANNEL_ID or '@kino_goldiz'}

TALABLAR (Format):
1. Birinchi qatorda e'tiborni tortuvchi jozibali jumla va emojilar bo'lsin (masalan: 😱 BUNI ALBATTA KO'RING! yoki 🔥 DAXSHATLI KADR!).
2. Asosiy mazmun: 2-3 ta qisqa, qiziqtiruvchi jumla (intriga qoldiring).
3. Do'stlarga ulashish yoki fikr bildirishga undovchi chaqiriq (CTA).
4. Obuna havolasi: 👉 Kanalimiz: {settings.CHANNEL_ID or '@kino_goldiz'}
5. 5-7 ta trenddagi o'zbekcha heshteglar: #shorts #kino #uzbekkino #topkadrlar

DIQQAT: Jami matn uzunligi 900 belgidan oshmasin! Formatlashda faqat Telegram HTML teglaridan (<b>, <i>) foydalaning. Faqat tayyor post matnini qaytaring.
"""
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, self._call_gemini_with_fallback, prompt)
        final_text = result or self._generate_fallback_caption(original_title)
        # Telegram foto/video tavsifi chegarasi: 1024 belgi
        return trim_caption(final_text, max_length=1024)

    async def generate_movie_caption(
        self,
        movie_title: str,
        duration_str: str = "",
        movie_url: str = "",
        genres: str = "",
        rating: float = 0.0,
        overview: str = "",
        release_date: str = "",
        movie_code: Optional[int] = None
    ) -> str:
        """
        To'liq filmlar va premyeralar uchun mukammal kinotanqidchi afisha matni.
        Telegram media uchun 1024 belgigacha qisqartiriladi.
        movie_code berilgan bo'lsa, postda 'KINO KODI: {movie_code}' aks etadi.
        """
        if not self.client:
            return self._generate_fallback_movie_caption(
                movie_title, duration_str, movie_url, genres, rating, overview, release_date, movie_code
            )

        code_line = f"🔢 <b>KINO KODI:</b> <code>{movie_code}</code>\n" if movie_code else ""
        prompt = f"""
Siz professional kinotanqidchi va O'zbekistondagi eng mashhur Telegram kino kanalining bosh kopirayterisiz.
Quyidagi film haqida odamlar darhol ko'rishni xohlaydigan, yuqori sifatli, estetik va emotsional O'ZBEKCHA afisha sharhini tayyorlang.

Film ma'lumotlari:
- Nomi: "{movie_title}"
- Davomiyligi: {duration_str or "To'liq film"}
- Janrlari: {genres or "Jangari / Sarguzasht / Triller"}
- Reyting: {f'{rating} / 10' if rating else 'Yuqori baholangan'}
- Chiqarilgan yili: {release_date[:4] if release_date else 'Yangi premyera'}
- Qisqacha mazmuni: "{overview or ''}"
- Kanal: {settings.CHANNEL_ID or '@kino_goldiz'}
{f'- KINO KODI: {movie_code}' if movie_code else ''}

POSTNING STRUKTURASI:
🍿 <b>{movie_title}</b>

{code_line}🎭 <b>Janri:</b> {genres or 'Jangari / Triller'}
⭐ <b>Reyting:</b> {f'⭐️ {rating}/10' if rating else '⭐️ 8.4/10'}
⏱ <b>Davomiyligi:</b> {duration_str or "To'liq film"}
🌍 <b>Holati:</b> Premyera / O'zbek tilida
🎞 <b>Sifati:</b> Full HD 1080p

📝 <b>Film haqida:</b>
[Film syujetining asosiy intrigasi haqida 2-3 jumla. Spoylersiz, qahramon qanday qiyin vaziyatga tushib qolgani va nima uchun bu filmni ko'rish shart ekanini qiziqarli qilib yozing.]

💡 <i>Tavsiya: Bir nafasda tomosha qilinadi!</i>

👉 <b>Kanalimizga obuna bo'ling:</b> {settings.CHANNEL_ID or '@kino_goldiz'}
🔥 #kino #premyera #tarjimakino #yangikino #filmlar #kinogoldiz

DIQQAT: Jami matn uzunligi 950 belgidan oshmasin! Formatlashda faqat Telegram HTML teglaridan (<b>, <i>, <code>) foydalaning. Faqat tayyor post matnini qaytaring.
"""
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, self._call_gemini_with_fallback, prompt)
        final_text = result or self._generate_fallback_movie_caption(
            movie_title, duration_str, movie_url, genres, rating, overview, release_date, movie_code
        )
        return trim_caption(final_text, max_length=1024)

    def generate_movie_reel_caption(self, movie_title: str, movie_code: Optional[int] = None) -> str:
        """
        Kanalga qo'yilgan to'liq kinoning Instagram Reels lavhasi uchun maxsus viral matn.
        Tomoshabinlarni jalb qiladi, izoh yozishga undaydi va Telegram kanalga kino kodi orqali yo'naltiradi.
        """
        try:
            from core.scraper import clean_movie_title
            clean_title = clean_movie_title(movie_title) or movie_title.split("(")[0].split("|")[0].strip()
        except Exception:
            clean_title = movie_title.split("(")[0].split("|")[0].strip()

        from config.hashtags import get_viral_hook, get_viral_instagram_hashtags

        hook = get_viral_hook()
        hashtags = get_viral_instagram_hashtags(count=22)
        code_str = f"🔢 KINO KODI: [{movie_code}]\n" if movie_code else ""
        tg_ch = settings.CHANNEL_ID or "@kino_goldiz"

        text = (
            f"{hook}\n\n"
            f"🎬 Film: {clean_title}\n"
            f"{code_str}\n"
            f"💬 Ushbu sahna sizga qanday taassurot qoldirdi? Fikringizni izohlarda yozib qoldiring! 👇\n"
            f"❤️ Yoqqan bo'lsa layk bosing va do'stlaringizga ham yuboring!\n\n"
            f"🍿 Filmni to'liq va sifatli holda Telegram kanalimizdan "
            f"{f'[{movie_code}] kodi orqali ' if movie_code else ''}"
            f"tomosha qilishingiz mumkin!\n"
            f"👉 Telegram kanal: {tg_ch}\n"
            f"🔗 Kanal havolasi sahifamiz bosh qismida (Bio) da joylashgan!\n\n"
            f"{hashtags}"
        )
        return trim_caption(text, max_length=2200)

    def prepare_instagram_caption(self, base_caption: str) -> str:
        """
        Telegram post matnini Instagram Reels talablariga moslashtirish:
        HTML teglari olib tashlanadi, viral heshteglar qo'shiladi va 2200 belgigacha ruxsat beriladi.
        """
        clean_text = re.sub(r"<[^>]+>", "", base_caption)
        from config.hashtags import get_viral_instagram_hashtags
        extra_tags = get_viral_instagram_hashtags(count=20)
        if "#reels" not in clean_text.lower():
            clean_text += f"\n\n{extra_tags}"
        return trim_caption(clean_text, max_length=2200)

    def _generate_fallback_caption(self, original_title: str) -> str:
        """AI ishlamagan holat uchun qisqa video shabloni"""
        from config.hashtags import get_viral_hook, get_random_hashtags
        hook = get_viral_hook()
        hashtags = get_random_hashtags(category="action", count=6)
        ch = settings.CHANNEL_ID or "@kino_goldiz"
        text = (
            f"{hook}\n\n"
            f"🎬 <b>{original_title}</b>\n\n"
            f"👀 Kinodan eng sara va qiziqarli lahza!\n"
            f"💬 Sizga yoqdimi? Fikringizni izohlarda yozib qoldiring! 👇\n\n"
            f"👉 <b>Rasmiy kanalimiz:</b> {ch}\n\n"
            f"{hashtags} #shorts #reels #rek #top"
        )
        return trim_caption(text, max_length=1024)

    def _generate_fallback_movie_caption(
        self,
        movie_title: str,
        duration_str: str = "",
        movie_url: str = "",
        genres: str = "",
        rating: float = 0.0,
        overview: str = "",
        release_date: str = "",
        movie_code: Optional[int] = None
    ) -> str:
        """AI ishlamagan holat uchun to'liq kino shabloni"""
        ch = settings.CHANNEL_ID or "@kino_goldiz"
        rate_str = f"⭐️ {rating}/10" if rating else "⭐️ 8.5/10"
        genre_str = genres or "Jangari / Sarguzasht / Tarjima kino"
        dur_str = duration_str or "To'liq film"
        desc = overview if overview else "Ushbu film ajoyib voqealarga boy bo'lib, sizni bir nafasda o'ziga jalb qiladi. Tomosha qilishni albatta tavsiya qilamiz!"
        code_str = f"🔢 <b>KINO KODI:</b> <code>{movie_code}</code>\n" if movie_code else ""

        text = (
            f"🍿 <b>{movie_title}</b>\n\n"
            f"{code_str}"
            f"🎭 <b>Janri:</b> {genre_str}\n"
            f"⭐ <b>Reyting:</b> {rate_str}\n"
            f"⏱ <b>Davomiyligi:</b> {dur_str}\n"
            f"🌍 <b>Holati:</b> Premyera / O'zbek tilida\n"
            f"🎞 <b>Sifati:</b> Full HD formatda\n\n"
            f"📝 <b>Qisqacha mazmuni:</b>\n"
            f"{desc[:300]}\n\n"
            f"👉 <b>Kanalimizga obuna bo'ling:</b> {ch}\n\n"
            f"#kino #premyera #tarjimakino #kinogoldiz #filmlar"
        )
        return trim_caption(text, max_length=1024)


ai_caption_engine = AICaptionEngine()
