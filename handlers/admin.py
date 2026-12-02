"""
TelePoster Pro - Telegram Admin Paneli va Moderatsiya Boshqaruvi
2 ta asosiy funksiya: Qisqa videolar (Shorts) va To'liq kinolar (Full Movies)
"""
import os
import re
import time
import asyncio
import logging
from pathlib import Path
from datetime import datetime
from typing import Optional, Tuple, Dict, Any, List

logger = logging.getLogger(__name__)
from aiogram import Router, F, Bot
from aiogram.filters import Command
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    FSInputFile
)

from config.settings import settings, TEMP_DIR
from core.database import db_manager, format_admin_expiration
from core.processor import processor
from core.scraper import scraper
from core.ai_generator import ai_caption_engine
from core.instagram_client import instagram_manager
from core.youtube_client import youtube_manager
from core.ai_youtube_strategist import youtube_ai

router = Router()


active_admin_ids: set = set()
expired_admin_ids: set = set()
super_admin_awaiting_add_id: set = set()
super_admin_awaiting_custom_duration: dict = {}  # {super_admin_id: target_admin_id}
admin_awaiting_ai_command: set = set()
admin_awaiting_ai_video_query: set = set()
subscribers_awaiting_movie_request: set = set()
ai_video_pending_cache: dict = {}  # {vid: {"path": path, "caption": caption, "title": title, "url": url, "request_id": id}}
_bg_tasks: set = set()
_sub_cache: Dict[int, Tuple[float, bool]] = {}
_tg_members_cache: Optional[Tuple[float, int]] = None
_tg_members_refresh_task: Optional[asyncio.Task] = None


def spawn_bg_task(coro) -> asyncio.Task:
    """Og'ir media/API jarayonlarini fonda ishga tushirish (handlerlarni bloklamasdan)."""
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)

    def _on_done(t: asyncio.Task):
        _bg_tasks.discard(t)
        if not t.cancelled():
            exc = t.exception()
            if exc:
                logger.error(f"Fon vazifasida xatolik: {exc}", exc_info=exc)

    task.add_done_callback(_on_done)
    return task


async def safe_answer(query: CallbackQuery, text: Optional[str] = None, show_alert: bool = False):
    """CallbackQuery javobini xavfsiz yuborish (muddati o'tgan tugma xatolarisiz)."""
    try:
        if text is not None:
            await query.answer(text, show_alert=show_alert)
        else:
            await query.answer(show_alert=show_alert)
    except Exception:
        pass


async def safe_edit_text(
    message: Optional[Message],
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    parse_mode: str = "HTML",
    disable_web_page_preview: Optional[bool] = None,
):
    """Xabarni xavfsiz tahrirlash ('message is not modified' xatosini chetlab o'tadi)."""
    if not message:
        return
    kwargs: Dict[str, Any] = {
        "reply_markup": reply_markup,
        "parse_mode": parse_mode,
    }
    if disable_web_page_preview is not None:
        kwargs["disable_web_page_preview"] = disable_web_page_preview
    try:
        await message.edit_text(text, **kwargs)
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e).lower():
            logger.debug(f"safe_edit_text ogohlantirish: {e}")
    except Exception as e:
        logger.debug(f"safe_edit_text xatolik: {e}")


async def fast_cb_edit(
    query: CallbackQuery,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    answer_text: Optional[str] = None,
    show_alert: bool = False,
    parse_mode: str = "HTML",
    disable_web_page_preview: Optional[bool] = None,
):
    """Tugma javobi va xabar tahririni parallel bajarish (2x tezroq UI)."""
    if query.message:
        await asyncio.gather(
            safe_answer(query, answer_text, show_alert=show_alert),
            safe_edit_text(
                query.message,
                text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
                disable_web_page_preview=disable_web_page_preview,
            ),
        )
    else:
        await safe_answer(query, answer_text, show_alert=show_alert)


async def get_cached_tg_members(bot: Bot, force_refresh: bool = False) -> int:
    """Telegram kanal a'zolari sonini SWR kesh orqali tezkor olish."""
    global _tg_members_cache, _tg_members_refresh_task
    now = time.time()
    ch = settings.CHANNEL_ID
    if not force_refresh and _tg_members_cache:
        ts, count = _tg_members_cache
        age = now - ts
        if age < 180:
            return count
        if age < 900:
            if not _tg_members_refresh_task or _tg_members_refresh_task.done():
                async def _bg():
                    global _tg_members_cache
                    try:
                        cnt = await asyncio.wait_for(bot.get_chat_member_count(ch), timeout=10.0)
                        if isinstance(cnt, int):
                            _tg_members_cache = (time.time(), cnt)
                    except Exception:
                        pass

                _tg_members_refresh_task = spawn_bg_task(_bg())
            return count

    try:
        cnt = await asyncio.wait_for(bot.get_chat_member_count(ch), timeout=8.0)
        if isinstance(cnt, int):
            _tg_members_cache = (time.time(), cnt)
            return cnt
    except Exception as e:
        logger.warning(f"Telegram obunachilarini olishda xatolik: {e}")
    return _tg_members_cache[1] if _tg_members_cache else 0


def is_super_admin(user_id: int) -> bool:
    """Foydalanuvchi Super Admin (Bosh Administrator) ekanligini qat'iy tekshirish"""
    return bool(settings.ADMIN_ID and user_id == settings.ADMIN_ID)


def is_admin_user(user_id: int) -> bool:
    """Foydalanuvchi faol bot administratori (Super Admin yoki muddati faol Admin) ekanligini tekshirish"""
    return is_super_admin(user_id) or (user_id in active_admin_ids)


def is_expired_admin(user_id: int) -> bool:
    """Adminlik muddati tugagan foydalanuvchini aniqlash"""
    if is_super_admin(user_id):
        return False
    return user_id in expired_admin_ids


async def refresh_active_admin_ids():
    """Barcha faol va muddati tugagan adminlar ID larini xotiraga yuklash"""
    global active_admin_ids, expired_admin_ids
    try:
        admins = await db_manager.get_all_admins()
        now = datetime.now()
        act = set()
        exp = set()
        for a in admins:
            u_id = int(a["user_id"])
            if settings.ADMIN_ID and u_id == settings.ADMIN_ID:
                act.add(u_id)
                continue
            is_exp = bool(a.get("is_expired", 0) == 1)
            exp_at = a.get("expires_at")
            if exp_at:
                try:
                    exp_dt = datetime.strptime(exp_at, "%Y-%m-%d %H:%M:%S")
                    if now > exp_dt:
                        is_exp = True
                except Exception:
                    pass
            if is_exp:
                exp.add(u_id)
            else:
                act.add(u_id)
        if settings.ADMIN_ID:
            act.add(settings.ADMIN_ID)
        active_admin_ids = act
        expired_admin_ids = exp
    except Exception as e:
        logger.error(f"refresh_active_admin_ids xatolik: {e}")
        if settings.ADMIN_ID:
            active_admin_ids = {settings.ADMIN_ID}


async def check_user_subscription(bot: Bot, user_id: int) -> bool:
    """Foydalanuvchi majburiy kanallarga a'zo ekanligini tekshiradi (tezkor kesh bilan)"""
    if is_admin_user(user_id):
        return True
    now = time.time()
    cached = _sub_cache.get(user_id)
    if cached:
        ts, ok = cached
        ttl = 180.0 if ok else 15.0
        if (now - ts) < ttl:
            return ok
    ch = settings.CHANNEL_ID or "@kino_goldiz"
    try:
        member = await asyncio.wait_for(bot.get_chat_member(chat_id=ch, user_id=user_id), timeout=5.0)
        is_sub = member.status in ("creator", "administrator", "member")
    except Exception:
        is_sub = True
    _sub_cache[user_id] = (now, is_sub)
    if len(_sub_cache) > 5000:
        _sub_cache.clear()
    return is_sub


def get_subscription_gate_text() -> str:
    """Majburiy obuna matni"""
    return (
        "🛑 <b>DIQQAT! BOTDAN FOYDALANISH UCHUN RASMIY KANALLARIMIZGA OBUNA BO'LING!</b>\n\n"
        "Barcha premyera jahon kinolarini topish, tomosha qilish va qisqa lavhalarni yuklab olish uchun "
        "quyidagi rasmiy sahifalarimizga a'zo bo'lishingiz shart:\n\n"
        "1️⃣ <b>Telegram:</b> @kino_goldiz (Kino kanali)\n"
        "2️⃣ <b>Instagram:</b> @kinogoldus (Reels va qiziq joylar)\n"
        "3️⃣ <b>YouTube:</b> Kinogolduz (@kino_goldiz)\n\n"
        "<i>Kanallarga a'zo bo'lgach, pastdagi <b>'✅ Obunani tekshirish'</b> tugmasini bosing!</i>"
    )


def get_subscription_gate_keyboard() -> InlineKeyboardMarkup:
    """Majburiy obuna tugmalari"""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 1. Telegram kanalimiz", url="https://t.me/kino_goldiz")],
        [InlineKeyboardButton(text="📸 2. Instagram sahifamiz", url="https://instagram.com/kinogoldus")],
        [InlineKeyboardButton(text="🔴 3. YouTube kanalimiz", url="https://youtube.com/@kino_goldiz")],
        [InlineKeyboardButton(text="✅ Obunani tekshirish", callback_data="check_subscription_status")]
    ])


def get_subscriber_keyboard() -> ReplyKeyboardMarkup:
    """Obunachilar uchun qulay menyu tugmalari"""
    keyboard = [
        [
            KeyboardButton(text="🔍 Kino qidirish"),
            KeyboardButton(text="🎬 AI Kino Buyurtma"),
        ],
        [
            KeyboardButton(text="🔥 So'nggi kinolar"),
            KeyboardButton(text="💎 Premium VIP"),
        ],
        [
            KeyboardButton(text="📊 Mening hisobim"),
            KeyboardButton(text="ℹ️ Bot haqida"),
        ],
        [
            KeyboardButton(text="🌐 Bizning tarmoqlar"),
        ]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


@router.callback_query.outer_middleware()
async def admin_callback_middleware(handler, event: CallbackQuery, data: dict):
    """Admin tugmalarini himoyalash, ommaviy obunachi tugmalariga ruxsat berish"""
    public_prefixes = ("check_subscription_status", "user_", "sub_", "client_")
    if event.data and any(event.data.startswith(p) for p in public_prefixes):
        return await handler(event, data)

    # Super Admin yoki ruxsat berilgan faol adminlar
    if not is_admin_user(event.from_user.id):
        await event.answer("⛔️ Kechirasiz, bu amal faqat bot administratori uchun!", show_alert=True)
        return
    return await handler(event, data)


async def get_next_post_info() -> tuple[str, str]:
    """Qaytuvchi qiymat: (next_time_str, next_type_str)"""
    from handlers.scheduler import global_scheduler_instance
    next_time_str = "Tez orada"
    if global_scheduler_instance and global_scheduler_instance.scheduler.get_job("auto_post_cycle"):
        job = global_scheduler_instance.scheduler.get_job("auto_post_cycle")
        if job and job.next_run_time:
            next_time_str = job.next_run_time.strftime("%H:%M")

    stats = await db_manager.get_today_stats()
    if settings.CONTENT_TYPE == "MOVIES":
        next_type = "🎥 To'liq kino"
    elif settings.CONTENT_TYPE == "SHORTS":
        next_type = "🎬 Qisqa video (Shorts)"
    else:
        next_type = "🎥 To'liq kino" if stats["movies_today"] <= stats["shorts_today"] else "🎬 Qisqa video (Shorts)"

    return next_time_str, next_type


def get_admin_keyboard(next_time: str = "", user_id: int = 0) -> ReplyKeyboardMarkup:
    """Admin uchun qulay pastki menyu tugmalari"""
    keyboard = [
        [
            KeyboardButton(text="🎬 Qisqa video (Shorts)"),
            KeyboardButton(text="🎥 To'liq kino"),
        ],
        [
            KeyboardButton(text="🔍 Kino qidirish"),
            KeyboardButton(text="🤖 AI Video Joylash"),
        ],
        [
            KeyboardButton(text="📸 Instagram"),
            KeyboardButton(text="🔴 YouTube"),
        ],
        [
            KeyboardButton(text="🧠 AI Boshqaruvchi & Strateg"),
            KeyboardButton(text="📅 Cron Reja"),
        ],
        [
            KeyboardButton(text="📊 Statistika"),
        ]
    ]
    if user_id and is_super_admin(user_id):
        keyboard[-1].append(KeyboardButton(text="👑 Adminlar boshqaruvi"))
        keyboard.append([KeyboardButton(text="⚙️ Sozlamalar")])
    else:
        keyboard[-1].append(KeyboardButton(text="⏳ Keyingi video"))
        keyboard.append([KeyboardButton(text="⚙️ Sozlamalar")])
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_review_keyboard(video_id: str, watch_url: str = "") -> InlineKeyboardMarkup:
    """Admin uchun tasdiqlash / rad etish tugmalari"""
    buttons = []
    if watch_url:
        buttons.append([InlineKeyboardButton(text="▶️ Filmni to'liq ko'rish (Havola)", url=watch_url)])
    buttons.append([
        InlineKeyboardButton(text="✅ Kanalga chiqarish", callback_data=f"approve:{video_id}"),
        InlineKeyboardButton(text="❌ Rad etish", callback_data=f"reject:{video_id}")
    ])
    buttons.append([
        InlineKeyboardButton(text="🔄 AI Matnni yangilash", callback_data=f"regen:{video_id}")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def is_movie_trigger(message: Message) -> bool:
    """To'liq kino buyrug'ini aniqlash (turli yozilish shakllarini qo'llab-quvvatlaydi)"""
    if not message.text:
        return False
    t = message.text.lower().strip()
    return (
        t in ("🎥 to'liq kino", "to'liq kino", "toliq kino", "to‘liq kino", "kino", "to'liq", "toliq", "film")
        or t.startswith("/post_movie")
        or t.startswith("/kino")
        or "to'liq kino" in t
        or "toliq kino" in t
    )


def is_shorts_trigger(message: Message) -> bool:
    """Qisqa video buyrug'ini aniqlash"""
    if not message.text:
        return False
    t = message.text.lower().strip()
    return (
        t in ("🎬 qisqa video (shorts)", "qisqa video", "shorts", "qisqa", "video")
        or t.startswith("/post_short")
        or t.startswith("/post_now")
        or t.startswith("/shorts")
        or "qisqa video" in t
    )


@router.message(Command("start"))
async def cmd_start(message: Message):
    """Bot boshlang'ich buyrug'i (Admin va Obunachilar uchun alohida)"""
    if not settings.ADMIN_ID or settings.ADMIN_ID == 0:
        settings.update_env_variable("ADMIN_ID", str(message.from_user.id))
        settings.ADMIN_ID = message.from_user.id
        await message.answer(
            f"🎉 <b>Tabriklaymiz!</b> Siz TelePoster Pro botining asosiy <b>Administratori</b> sifatida biriktirildingiz! (ID: <code>{message.from_user.id}</code>)",
            parse_mode="HTML"
        )
    elif not is_admin_user(message.from_user.id):
        # Muddati tugagan admin bo'lsa darhol ogohlantiramiz
        if is_expired_admin(message.from_user.id):
            adm = await db_manager.get_admin(message.from_user.id)
            exp_info = format_admin_expiration(adm) if adm else {}
            await message.answer(
                f"⚠️ <b>HURMATLI ADMINISTRATOR!</b>\n\n"
                f"Sizning <b>TelePoster Pro</b> platformasidagi adminlik muddatingiz tugagan (<code>{exp_info.get('expires_display', '')}</code>).\n"
                f"Barcha administratorlik huquqlari vaqtincha to'xtatilgan.\n\n"
                f"Adminlik muddatini qayta faollashtirish yoki uzaytirish uchun Bosh Administratorga murojaat qiling:\n"
                f"👉 <b>Bosh Administrator:</b> @xojiaxmad_01",
                reply_markup=get_subscriber_keyboard(),
                parse_mode="HTML"
            )
            return

        # 1. Foydalanuvchini ro'yxatga olish
        await db_manager.get_or_create_user(
            message.from_user.id,
            message.from_user.username or "",
            message.from_user.full_name or ""
        )

        # 2. Majburiy obunani tekshirish
        is_sub = await check_user_subscription(message.bot, message.from_user.id)
        if not is_sub:
            await message.answer(
                get_subscription_gate_text(),
                reply_markup=get_subscription_gate_keyboard(),
                parse_mode="HTML"
            )
            return

        # Obunachilar uchun qulay interaktiv menyu
        recent_movies = await db_manager.get_recent_movies(limit=5)
        recent_text = ""
        if recent_movies:
            recent_text = "\n\n🔥 <b>Eng so'nggi qo'shilgan kinolar:</b>\n"
            for m in recent_movies:
                recent_text += f"• 🔢 <code>{m['movie_code']}</code> — <b>{m['title'][:40]}</b>\n"

        can_search, used, max_lim = await db_manager.check_user_limits(message.from_user.id)
        limit_text = f"💡 <b>Bugungi bepul limitingiz:</b> {max_lim - used}/{max_lim} ta qidiruv qoldi."

        await message.answer(
            f"👋 <b>Assalomu alaykum, {message.from_user.first_name}!</b>\n\n"
            "🎬 <b>TelePoster Pro & Kino Gold rasmiy tizimiga xush kelibsiz!</b>\n\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "ℹ️ <b>BOT VA LOYIHA HAQIDA:</b>\n"
            "• <b>Loyiha:</b> TelePoster Pro (Kino Gold platformasi)\n"
            "• <b>Asoschi va Rahbar:</b> 👑 <b>Kino Gold & Xojiaxmad</b>\n"
            "• <b>Sun'iy intellekt (AI):</b> Google Gemini AI integratsiyasi\n"
            f"• <b>Rasmiy Telegram kanal:</b> {settings.CHANNEL_ID}\n"
            "• <b>Instagram Reels:</b> @kinogoldus\n"
            "• <b>YouTube Shorts:</b> @kino_goldiz\n\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "🎯 <b>BOT NIMA ISH QILADI?</b>\n"
            "1️⃣ <b>Filmlar qidiruvi:</b> Dunyoning eng sara tarjima kinolari va yangi premyeralarini bir zumda topib beradi.\n"
            "2️⃣ <b>Kino kodlari tizimi:</b> Instagram va YouTube'dagi qisqa videolarimizdagi har bir kino kodini botga yozsangiz, to'liq filmni va uning maxsus lavhasini chiqarib beradi.\n"
            "3️⃣ <b>Maxsus video lavhalar:</b> Har bir filmning eng hayajonli treyleri yoki epizodini tayyorlab beradi.\n\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "🍿 <b>SIZ NIMA QILISHINGIZ KERAK?</b>\n"
            "👉 <b>1-usul:</b> Kino kodini yozib yuboring (Masalan: <code>101</code>, <code>105</code>, <code>112</code>)\n"
            "👉 <b>2-usul:</b> Film nomini yozing (Masalan: <i>Forsaj, Avatar, Gladiator, Vikinglar</i>)\n"
            "👉 <b>3-usul:</b> Pastdagi <b>'🔥 So'nggi kinolar'</b> tugmasini bosib yangi filmlarni ko'ring.\n"
            f"{recent_text}\n"
            f"{limit_text}\n\n"
            "💎 <i>Cheksiz qidirish va VIP imkoniyatlar uchun '💎 Premium VIP' tugmasini bosing.</i>",
            reply_markup=get_subscriber_keyboard(),
            parse_mode="HTML"
        )
        return

    channel_status = (
        f"✅ {settings.CHANNEL_ID}" 
        if settings.CHANNEL_ID and settings.CHANNEL_ID != "@your_channel_username" 
        else "⚠️ Belgilanmagan (Sozlash: <code>/set_channel @kanal_nomi</code>)"
    )

    daily_str = "♾ Cheksiz" if settings.is_unlimited() else f"{settings.DAILY_POST_LIMIT} ta"
    hours_str = "🌟 24/7" if settings.is_24_7() else f"{settings.ACTIVE_HOURS_START:02d}:00-{settings.ACTIVE_HOURS_END:02d}:00"
    if settings.CONTENT_TYPE == "MOVIES":
        content_str = "🎥 Faqat To'liq kinolar"
    elif settings.CONTENT_TYPE == "SHORTS":
        content_str = "🎬 Faqat Shorts"
    else:
        content_str = "🔄 Ikkalasi (Kino + Shorts)"

    next_time_str, next_type = await get_next_post_info()

    role_str = "👑 Super Admin (Bosh Administrator)" if is_super_admin(message.from_user.id) else "👤 Administrator"

    text = (
        "🤖 <b>TelePoster Pro - Boshqaruv Markazi</b>\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "ℹ️ <b>TIZIM VA LOYIHA HAQIDA:</b>\n"
        "• <b>Platforma:</b> TelePoster Pro — Ko'p tarmoqli avtomatlashtirilgan kino media ekotizimi\n"
        f"• <b>Asoschi va Super Admin:</b> 👑 <b>Kino Gold / Xojiaxmad</b> (<b>{getattr(settings, 'ADMIN_USERNAME', '@xojiaxmad_01')}</b> | ID: <code>{settings.ADMIN_ID}</code>)\n"
        f"• <b>Sizning maqomingiz:</b> <b>{role_str}</b>\n"
        "• <b>Sun'iy intellekt (AI):</b> Google Gemini AI (3.8 / 3.5 Flash) — <i>Ulangan va faol ✅</i>\n"
        "• <b>Ulangan tarmoqlar:</b>\n"
        f"  📢 Telegram: <b>{settings.CHANNEL_ID}</b>\n"
        "  📸 Instagram: <b>@kinogoldus</b> (Avto-Reels)\n"
        "  🔴 YouTube: <b>@kino_goldiz</b> (Avto-Shorts)\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "⚡️ <b>BOT NIMALAR QILA OLADI? (IMKONIYATLARI):</b>\n"
        f"1️⃣ <b>3 tomonlama Cross-Posting:</b> Bitta film yoki video Telegram ({settings.CHANNEL_ID}), Instagram Reels (@kinogoldus) va YouTube Shorts (@kino_goldiz) tarmoqlariga unikal kod bilan bir vaqtda chiqadi.\n"
        "2️⃣ <b>Google Gemini AI Strateg:</b> Har bir film qancha ko'rish va obunachi to'plashi mumkinligini tahlil qiladi, chuqur sabab-oqibat xulosalar chiqaradi va viral xeshteglar yasaydi.\n"
        "3️⃣ <b>🤖 AI Video Joylash & Obunachi Buyurtmasi:</b> Admin bitta so'z yoki havola orqali istalgan videoni AI orqali topib kanalga chiqarishi, obunachilar esa o'zlari xohlagan filmlarni bot orqali buyurtma qilishi mumkin.\n"
        "4️⃣ <b>👑 Super Admin, RBAC va Muddatlar:</b> Jamoa adminlarini qo'shish, muddat belgilash (30 kun, 6 oy, 1 yil yoki cheksiz) va huquqlarini (Super Admin yoki Oddiy Admin) avtomatik nazorat qilish.\n"
        "5️⃣ <b>24/7 Avtomatlashtirilgan reja:</b> Windows uyqu holatida ham cheksiz post chiqarish (Anti-Sleep tizimi) va har 24 soatda barcha platformalar bo'yicha to'liq hisobot berish.\n"
        f"6️⃣ <b>Video Protsessor:</b> Videolarni 9:16 vertikal formatga keltirish va {settings.WATERMARK_TEXT} watermark tamg'asini avtomatik bosish.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "📊 <b>HOZIRGI TIZIM VA AVTO-POST HOLATI:</b>\n"
        f"• ⏳ <b>Keyingi post chiqishi:</b> Soat <b>{next_time_str} da</b> ({next_type})\n"
        f"• 📢 <b>Kanal:</b> {channel_status}\n"
        f"• 🎯 <b>Kunlik norma:</b> {daily_str} (Har {settings.SCRAPE_INTERVAL_MINUTES} daq)\n"
        f"• 🎞 <b>Kontent:</b> {content_str}\n"
        f"• ⚙️ <b>Moderatsiya rejimi:</b> {settings.POST_MODE}\n"
        f"• 🎬 <b>Watermark:</b> {'Yoqilgan ✅' if settings.ENABLE_WATERMARK else 'Oʻchirilgan ❌'}\n"
        f"• 🛠 <b>FFmpeg:</b> {'Mavjud ✅' if processor.is_ffmpeg_installed() else 'Topilmadi ⚠️'}\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "🛠 <b>SIZ NIMA QILISHINGIZ MUMKIN?</b>\n"
        "Pastdagi menyu tugmalari orqali kerakli bo'limni tanlang:\n"
        "• 🤖 <b>AI Video Joylash</b> — Xohlagan kino yoki videoni AI orqali topib, 1-klikda chiqarish\n"
        "• 🎬 <b>Qisqa video (Shorts)</b> — Qiziqarli kino parchalarini chiqarish\n"
        "• 🎥 <b>To'liq kino</b> — Yangi film premyerasi afishasi va anonsi\n"
        "• 🔍 <b>Kino qidirish</b> — Yangi kinoni topib tarmoqlarga chiqarish\n"
        "• 🧠 <b>AI Boshqaruvchi & Strateg</b> — AI tahlil, YouTube + TG o'sish quvuri va buyruqlarni o'ylab bajarish\n"
        "• 👑 <b>Adminlar boshqaruvi</b> — Jamoa adminlarini qo'shish, muddat va ruxsatlarini boshqarish\n"
        "• 📅 <b>Cron Reja</b> — Avtomatik e'lonlar jadvali va oraliq vaqt sozlamalari\n"
        "• ⚙️ <b>Sozlamalar</b> — Telegram, Instagram va YouTube sozlamalarini bir joydan boshqarish\n"
        "• 📊 <b>Statistika</b> — Barcha tarmoqlar bo'yicha umumiy hisobot"
    )
    await message.answer(text, reply_markup=get_admin_keyboard(next_time_str, user_id=message.from_user.id), parse_mode="HTML")


@router.message(is_shorts_trigger)
async def handle_post_short(message: Message, bot: Bot):
    """1-FUNKSIYA: Qisqa videolar (Shorts / Treylerlar) chiqarish"""
    if not is_admin_user(message.from_user.id):
        return
    if not await db_manager.has_admin_permission(message.from_user.id, "can_post_shorts"):
        await message.answer("⛔️ <b>Sizga Shorts/Reels yuklashga ruxsat berilmagan!</b>\n<i>Ruxsat olish uchun Super Adminga murojaat qiling.</i>", parse_mode="HTML")
        return

    args = message.text.split(maxsplit=1) if message.text else []
    custom_target = args[1] if len(args) > 1 and not args[0].startswith("🎬") else None

    wait_msg = await message.answer("🔍 Qisqa video (Shorts) qidirilmoqda, iltimos kuting...")

    try:
        video_data = None
        if custom_target and ("http://" in custom_target or "https://" in custom_target):
            info = await scraper.extract_info(custom_target)
            if info:
                video_data = info
        else:
            video_data = await scraper.find_best_analyzed_short()

        if not video_data:
            await wait_msg.edit_text("❌ Yangi qisqa video topilmadi (barchasi avval yuklangan bo'lishi mumkin).")
            return

        video_id = video_data["video_id"]

        # 1 & 2. Yuklab olish + Gemini AI matnini bir vaqtda tayyorlash (Parallel)
        await wait_msg.edit_text(
            f"📥 Video topildi: <b>{video_data['title']}</b>\n"
            "⚡️ Yuklab olinmoqda va Gemini AI matn yozmoqda...",
            parse_mode="HTML"
        )
        downloaded_path, caption = await asyncio.gather(
            scraper.download_video(video_data["url"], video_id),
            ai_caption_engine.generate_caption(video_data["title"], platform="YouTube Shorts")
        )
        if not downloaded_path or not downloaded_path.exists():
            await wait_msg.edit_text("❌ Videoni yuklab olishda xatolik yuz berdi.")
            return

        # 3. Watermark
        await wait_msg.edit_text("🎬 Videoga watermark urilmoqda...")
        final_video_path = await processor.add_watermark(downloaded_path)

        # 4. Bazaga kiritish
        await db_manager.add_video(
            video_id=video_id,
            platform="shorts",
            title=video_data["title"],
            original_url=video_data["url"],
            caption=caption,
            status="pending_review" if settings.POST_MODE == "REVIEW" else "posted"
        )

        await wait_msg.delete()

        # 5. Yuborish
        video_input = FSInputFile(str(final_video_path))
        review_text = (
            f"🎬 <b>QISQA VIDEO (MODERATSIYA)</b>\n\n"
            f"📌 <b>Asl sarlavha:</b> {video_data['title']}\n"
            f"🔗 <b>Manba:</b> {video_data['url']}\n\n"
            f"<b>AI Matni:</b>\n{caption}"
        )

        if settings.POST_MODE == "REVIEW":
            try:
                await bot.send_video(
                    chat_id=message.chat.id,
                    video=video_input,
                    caption=review_text,
                    reply_markup=get_review_keyboard(video_id),
                    parse_mode="HTML"
                )
            except Exception:
                await bot.send_video(
                    chat_id=message.chat.id,
                    video=video_input,
                    caption=review_text,
                    reply_markup=get_review_keyboard(video_id),
                    parse_mode=None
                )
        else:
            try:
                ch_msg = await bot.send_video(
                    chat_id=settings.CHANNEL_ID,
                    video=video_input,
                    caption=caption,
                    parse_mode="HTML"
                )
            except Exception:
                ch_msg = await bot.send_video(
                    chat_id=settings.CHANNEL_ID,
                    video=video_input,
                    caption=caption,
                    parse_mode=None
                )
            await db_manager.update_status(video_id, status="posted", channel_message_id=ch_msg.message_id)
            processor.cleanup_file(final_video_path)
            await message.answer(f"✅ Qisqa video {settings.CHANNEL_ID} kanaliga joylandi!")

    except Exception as e:
        await message.answer(f"❌ Xatolik yuz berdi: {e}")


@router.message(is_movie_trigger)
async def handle_post_movie(message: Message, bot: Bot):
    """2-FUNKSIYA: To'liq kinolar (Full Movies) premyerasi"""
    if not is_admin_user(message.from_user.id):
        return
    if not await db_manager.has_admin_permission(message.from_user.id, "can_post_movie"):
        await message.answer("⛔️ <b>Sizga To'liq kino chiqarishga ruxsat berilmagan!</b>\n<i>Ruxsat olish uchun Super Adminga murojaat qiling.</i>", parse_mode="HTML")
        return

    args = message.text.split(maxsplit=1) if message.text else []
    custom_target = args[1] if len(args) > 1 and not (args[0].startswith("🎥") or args[0].lower() in ("kino", "toliq", "to'liq")) else None

    wait_msg = await message.answer("🍿 To'liq kino qidirilmoqda va afisha tayyorlanmoqda, kuting...")

    try:
        movie_data = None
        if custom_target and ("http://" in custom_target or "https://" in custom_target):
            info = await scraper.extract_info(custom_target)
            if info:
                movie_data = {
                    "video_id": info["video_id"],
                    "title": info["title"],
                    "url": info["url"],
                    "duration": info.get("duration", 0),
                    "duration_str": scraper.format_duration(info.get("duration", 0)),
                    "thumbnail": info.get("thumbnail") or f"https://i.ytimg.com/vi/{info['video_id']}/maxresdefault.jpg",
                    "platform": "full_movie"
                }
        else:
            from core.tmdb_client import tmdb_client
            if tmdb_client.is_configured:
                tmdb_movie = await tmdb_client.get_popular_movie()
                if tmdb_movie and not await db_manager.is_duplicate(tmdb_movie["video_id"]):
                    movie_data = tmdb_movie
            if not movie_data:
                movie_data = await scraper.find_best_analyzed_movie()

        if not movie_data:
            await wait_msg.edit_text("❌ Yangi to'liq kino topilmadi.")
            return

        video_id = movie_data["video_id"]
        movie_code = await db_manager.get_next_movie_code()

        await wait_msg.edit_text(
            f"🎬 Film topildi: <b>{movie_data['title']}</b>\n"
            f"🔢 Kino kodi: <code>{movie_code}</code>\n"
            f"⚡️ Poster va Gemini AI anonsi parallel tayyorlanmoqda...",
            parse_mode="HTML"
        )

        # 1 & 2. Afisha + Gemini AI anonsini parallel tayyorlash
        poster_path, caption = await asyncio.gather(
            scraper.download_thumbnail(movie_data.get("thumbnail") or movie_data.get("poster_url", ""), video_id),
            ai_caption_engine.generate_movie_caption(
                movie_title=movie_data["title"],
                duration_str=movie_data.get("duration_str", ""),
                movie_url=movie_data["url"],
                genres=movie_data.get("genres", ""),
                rating=movie_data.get("rating", 0.0),
                overview=movie_data.get("overview", ""),
                release_date=movie_data.get("release_date", ""),
                movie_code=movie_code
            )
        )

        # 3. Bazaga kiritish (posts va videos)
        await db_manager.add_post(
            source_id=video_id,
            title=movie_data["title"],
            status="processing" if settings.POST_MODE == "REVIEW" else "done",
            tg_posted=1 if settings.POST_MODE != "REVIEW" else 0,
            movie_code=movie_code
        )
        await db_manager.add_video(
            video_id=video_id,
            platform=movie_data.get("platform", "full_movie"),
            title=movie_data["title"],
            original_url=movie_data["url"],
            caption=caption,
            status="pending_review" if settings.POST_MODE == "REVIEW" else "posted"
        )

        await wait_msg.delete()

        # 4. REVIEW yoki AUTO rejimida yuborish
        keyboard = get_review_keyboard(video_id, watch_url=movie_data["url"])
        dur_text = movie_data.get("duration_str", "Noma'lum")
        review_text = (
            f"🍿 <b>TO'LIQ KINO ANOSI (MODERATSIYA)</b>\n\n"
            f"📌 <b>Asl sarlavha:</b> {movie_data['title']}\n"
            f"🔢 <b>Kino kodi:</b> <code>{movie_code}</code>\n"
            f"⏱ <b>Davomiyligi:</b> {dur_text}\n\n"
            f"<b>AI Matni:</b>\n{caption}"
        )

        btn_label = "▶️ Rasmiy treylerni ko'rish" if movie_data.get("platform") == "tmdb" else "▶️ Filmni to'liq tomosha qilish"

        if poster_path and poster_path.exists():
            photo_input = FSInputFile(str(poster_path))
            if settings.POST_MODE == "REVIEW":
                try:
                    await bot.send_photo(
                        chat_id=message.chat.id,
                        photo=photo_input,
                        caption=review_text,
                        reply_markup=keyboard,
                        parse_mode="HTML"
                    )
                except Exception:
                    await bot.send_photo(
                        chat_id=message.chat.id,
                        photo=photo_input,
                        caption=review_text,
                        reply_markup=keyboard,
                        parse_mode=None
                    )
            else:
                channel_markup = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text=btn_label, url=movie_data["url"])]
                ])
                try:
                    sent_msg = await bot.send_photo(
                        chat_id=settings.CHANNEL_ID,
                        photo=photo_input,
                        caption=caption,
                        reply_markup=channel_markup,
                        parse_mode="HTML"
                    )
                except Exception:
                    sent_msg = await bot.send_photo(
                        chat_id=settings.CHANNEL_ID,
                        photo=photo_input,
                        caption=caption,
                        reply_markup=channel_markup,
                        parse_mode=None
                    )
                await db_manager.update_status(video_id, status="posted", channel_message_id=sent_msg.message_id)
                processor.cleanup_file(poster_path)

                await message.answer(
                    f"✅ <b>To'liq kino afishasi {settings.CHANNEL_ID} kanaliga joylandi!</b>\n"
                    f"🔢 <b>Kino kodi:</b> <code>{movie_code}</code>",
                    parse_mode="HTML"
                )

                # Instagram Reels ga treylerni fonda yuklash (admin interfeysini bloklamasdan)
                if settings.INSTAGRAM_ENABLED:
                    ig_status_msg = await message.answer(
                        f"📸 <b>Instagram (fonda):</b> '{movie_data['title']}' uchun treyler Reels ga tayyorlanmoqda...",
                        parse_mode="HTML"
                    )

                    async def _bg_movie_reel():
                        clip_path = None
                        try:
                            clip_path = await scraper.get_movie_trailer_or_clip(movie_data["title"], movie_data["url"], video_id)
                            if clip_path and clip_path.exists():
                                wm_text = f"KOD: {movie_code} | @kino_goldiz"
                                ig_caption = ai_caption_engine.generate_movie_reel_caption(movie_data["title"], movie_code=movie_code)
                                ig_ok, ig_res = await instagram_manager.upload_reel(
                                    clip_path,
                                    caption=ig_caption,
                                    watermark_text=wm_text
                                )
                                if ig_ok:
                                    await db_manager.update_post(source_id=video_id, ig_posted=1, ig_media_id=str(ig_res))
                                    await safe_edit_text(ig_status_msg, f"✅ <b>Instagram Reels muvaffaqiyatli joylandi:</b>\n{ig_res}")
                                else:
                                    await safe_edit_text(ig_status_msg, f"⚠️ Instagram Reels yuklanmadi: {ig_res}", parse_mode=None)
                            else:
                                await safe_edit_text(ig_status_msg, f"⚠️ '{movie_data['title']}' uchun treyler topilmadi.", parse_mode="HTML")
                        except Exception as ig_err:
                            await safe_edit_text(ig_status_msg, f"⚠️ Instagram xatosi: <code>{ig_err}</code>", parse_mode="HTML")
                        finally:
                            if clip_path:
                                processor.cleanup_file(clip_path)

                    spawn_bg_task(_bg_movie_reel())
        else:
            try:
                await bot.send_message(
                    chat_id=message.chat.id if settings.POST_MODE == "REVIEW" else settings.CHANNEL_ID,
                    text=review_text,
                    reply_markup=keyboard,
                    parse_mode="HTML"
                )
            except Exception:
                await bot.send_message(
                    chat_id=message.chat.id if settings.POST_MODE == "REVIEW" else settings.CHANNEL_ID,
                    text=review_text,
                    reply_markup=keyboard,
                    parse_mode=None
                )

    except Exception as e:
        await message.answer(f"❌ Xatolik yuz berdi: {e}")


@router.message(F.text.lower().contains("cron"))
@router.message(Command("cron"))
@router.message(Command("schedule"))
async def cmd_cron_plan(message: Message):
    """Cron reja va kunlik 30 ta post hisoboti"""
    if not is_admin_user(message.from_user.id):
        return
    if not await db_manager.has_admin_permission(message.from_user.id, "can_manage_schedule"):
        await message.answer("⛔️ <b>Sizga Cron va Rejani boshqarishga ruxsat berilmagan!</b>\n<i>Ruxsat olish uchun Super Adminga murojaat qiling.</i>", parse_mode="HTML")
        return

    from handlers.scheduler import global_scheduler_instance
    if global_scheduler_instance:
        text = await global_scheduler_instance.get_cron_status()
    else:
        stats = await db_manager.get_today_stats()
        text = (
            "📅 <b>KUNLIK CRON REJA (KUNIGA 30 TA POST)</b>\n\n"
            f"🎯 <b>Kunlik maqsad:</b> {settings.DAILY_POST_LIMIT} ta\n"
            f"⏱ <b>Interval:</b> Har {settings.SCRAPE_INTERVAL_MINUTES} daqiqada\n\n"
            f"• Bugun joylandi: {stats['total_today']} / {settings.DAILY_POST_LIMIT} ta\n"
            f"• 🎥 To'liq kinolar: {stats['movies_today']} / 15 ta\n"
            f"• 🎬 Shorts: {stats['shorts_today']} / 15 ta"
        )
    await message.answer(text, parse_mode="HTML")


async def generate_multi_platform_report(bot: Bot, is_daily_auto: bool = False, force_refresh: bool = False) -> Tuple[str, InlineKeyboardMarkup]:
    """
    Telegram, YouTube va Instagram bo'yicha 3 ta tarmoqning birlashgan to'liq statistikasi
    va 24 soatlik monitoring hisoboti.
    """
    now = datetime.now()
    today_str = now.strftime("%d.%m.%Y")
    time_str = now.strftime("%H:%M")

    async def _empty_ig():
        return (False, None)

    stats, today_stats, tg_res, yt_res, ig_res, total_users_res = await asyncio.gather(
        db_manager.get_stats(),
        db_manager.get_today_stats(),
        get_cached_tg_members(bot, force_refresh=force_refresh),
        youtube_manager.get_channel_info(force_refresh=force_refresh),
        instagram_manager.get_profile(force_refresh=force_refresh) if settings.INSTAGRAM_ENABLED else _empty_ig(),
        db_manager.get_total_users_count(),
        return_exceptions=True
    )

    if isinstance(stats, Exception):
        stats = {"total_posted": 0, "total_movies": 0, "total_shorts": 0, "today_posted": 0}
    if isinstance(today_stats, Exception):
        today_stats = {"movies_today": 0, "shorts_today": 0, "total_today": 0}

    # 1. Telegram ko'rsatkichlari
    tg_members = tg_res if isinstance(tg_res, int) else 0
    if isinstance(tg_res, Exception):
        logger.warning(f"Telegram obunachilarini olishda xatolik: {tg_res}")

    # 2. YouTube ko'rsatkichlari
    yt_subs = 0
    yt_views = 0
    yt_vids = 0
    yt_title = "Kinogolduz"
    yt_handle = "@kino_goldiz"
    yt_status = "🟢 Ulangan (API)"
    if isinstance(yt_res, Exception):
        logger.warning(f"YouTube ma'lumotlarini olishda xatolik: {yt_res}")
        yt_status = "⚠️ Xatolik"
    else:
        yt_ok, yt_data = yt_res
        if yt_ok and isinstance(yt_data, dict):
            yt_title = yt_data.get("title", yt_title)
            yt_handle = yt_data.get("custom_url", yt_handle) or "@kino_goldiz"
            yt_subs = int(yt_data.get("subscribers", 0))
            yt_views = int(yt_data.get("view_count", 0))
            yt_vids = int(yt_data.get("video_count", 0))
            yt_status = "🟢 Ulangan (Faol)"
        else:
            yt_status = "⚠️ Ulanmagan" if not youtube_manager.has_token() else "⚠️ API cheklovi"

    # 3. Instagram ko'rsatkichlari
    ig_followers = 0
    ig_media = 0
    ig_username = settings.INSTAGRAM_USERNAME or "kinogoldus"
    ig_status = "🟢 Faol" if settings.INSTAGRAM_ENABLED else "🔴 O'chirilgan"
    if settings.INSTAGRAM_ENABLED:
        if isinstance(ig_res, Exception):
            logger.warning(f"Instagram ma'lumotlarini olishda xatolik: {ig_res}")
            ig_status = "⚠️ Xatolik"
        else:
            ig_ok, ig_data = ig_res
            if ig_ok and isinstance(ig_data, dict):
                ig_username = ig_data.get("username", ig_username)
                ig_followers = int(ig_data.get("follower_count", 0))
                ig_media = int(ig_data.get("media_count", 0))
                ig_status = "🟢 Ulangan (Sessiya)"
            else:
                ig_status = "⚠️ Sessiya yangilash kerak"

    # 4. Multi-platform snapshot saqlash va o'sishni hisoblash
    try:
        snap = await db_manager.record_multi_platform_snapshot(
            tg_members=tg_members,
            yt_subs=yt_subs,
            yt_views=yt_views,
            ig_followers=ig_followers,
            ig_media=ig_media
        )
    except Exception as e:
        logger.warning(f"Snapshot saqlashda xatolik: {e}")
        snap = {
            "tg_growth": 0,
            "yt_growth": 0,
            "ig_growth": 0
        }

    tg_growth_val = snap.get("tg_growth", 0)
    yt_growth_val = snap.get("yt_growth", 0)
    ig_growth_val = snap.get("ig_growth", 0)

    tg_growth_str = f"+{tg_growth_val}" if tg_growth_val > 0 else str(tg_growth_val)
    yt_growth_str = f"+{yt_growth_val}" if yt_growth_val > 0 else str(yt_growth_val)
    ig_growth_str = f"+{ig_growth_val}" if ig_growth_val > 0 else str(ig_growth_val)

    # Foydalanuvchilar soni
    total_users = total_users_res if isinstance(total_users_res, int) else 0

    # YouTube 1000 ta obunachi maqsadi (Monetizatsiya sari)
    target_subs = 1000
    sub_progress_pct = min(100.0, round((yt_subs / target_subs) * 100, 1)) if yt_subs > 0 else 0.0

    # Sarlavha
    if is_daily_auto:
        header = (
            "⏰ <b>24 SOATLIK AVTOMATIK HISOBOT (1 SUTKA)</b>\n"
            f"📅 <b>Sana:</b> {today_str} | <b>Vaqt:</b> {time_str}\n"
            "<i>TelePoster Pro barcha platformalardagi 24 soatlik ko'rsatkichlarni taqdim etadi:</i>"
        )
    else:
        header = (
            "📊 <b>TELEPOSTER PRO — 3 TA TARMOQ STATISTIKASI</b>\n"
            f"📅 <b>Holat:</b> {today_str}, {time_str}"
        )

    clean_tg = settings.CHANNEL_ID.lstrip("@")
    tg_section = (
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "📢 <b>1. TELEGRAM KANAL:</b>\n"
        f"• <b>Kanal:</b> <a href=\"https://t.me/{clean_tg}\">{settings.CHANNEL_ID}</a>\n"
        f"• 👥 <b>Jami obunachilar:</b> <b>{tg_members:,} ta</b>\n"
        f"• 📈 <b>Bugungi o'sish:</b> <b>{tg_growth_str} ta yangi a'zo</b>\n"
        f"• 📤 <b>Bugun joylangan postlar:</b> <b>{today_stats['total_today']} / {settings.DAILY_POST_LIMIT} ta</b>\n"
        f"   └ 🎥 Kinolar: <b>{today_stats['movies_today']} ta</b> | 🎬 Shorts: <b>{today_stats['shorts_today']} ta</b>"
    )

    clean_yt = yt_handle.lstrip("@")
    yt_section = (
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "🔴 <b>2. YOUTUBE KANAL:</b>\n"
        f"• <b>Kanal:</b> <a href=\"https://youtube.com/@{clean_yt}\">{yt_title} (@{clean_yt})</a>\n"
        f"• 🔘 <b>Holati:</b> {yt_status}\n"
        f"• 👥 <b>Obunachilar:</b> <b>{yt_subs:,} ta</b> (O'sish: <b>{yt_growth_str} ta</b>)\n"
        f"• 🎯 <b>Monetizatsiya sari (1,000 sub):</b> <b>{yt_subs} / 1,000 ({sub_progress_pct}%)</b>\n"
        f"• 👁 <b>Jami ko'rishlar (Views):</b> <b>{yt_views:,} ta</b>\n"
        f"• 🎬 <b>Kanalda jami videolar:</b> <b>{yt_vids} ta</b>\n"
        f"• 🚀 <b>Bugun yuklangan Shorts:</b> <b>{today_stats.get('yt_today', 0)} ta</b> (Bot orqali jami: {stats.get('yt_posted', 0)} ta)"
    )

    clean_ig = ig_username.lstrip("@")
    ig_section = (
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "📸 <b>3. INSTAGRAM SAHIFA:</b>\n"
        f"• <b>Sahifa:</b> <a href=\"https://instagram.com/{clean_ig}\">@{clean_ig}</a>\n"
        f"• 🔘 <b>Holati:</b> {ig_status}\n"
        f"• 👥 <b>Followerlar:</b> <b>{ig_followers:,} ta</b> (O'sish: <b>{ig_growth_str} ta</b>)\n"
        f"• 🎞 <b>Sahifadagi media/postlar:</b> <b>{ig_media} ta</b>\n"
        f"• 🚀 <b>Bugun yuklangan Reels:</b> <b>{today_stats.get('ig_today', 0)} ta</b> (Bot orqali jami: {stats.get('ig_posted', 0)} ta)"
    )

    all_today_posts = today_stats['total_today'] + today_stats.get('yt_today', 0) + today_stats.get('ig_today', 0)
    summary_section = (
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "📈 <b>UMUMIY NATIJA VA BAZA:</b>\n"
        f"🌐 <b>Bugun 3 ta tarmoqqa jami yuklandi:</b> <b>{all_today_posts} ta kontent</b>\n"
        f"👤 <b>Bot foydalanuvchilari:</b> <b>{total_users:,} ta</b>\n"
        f"🗄 <b>Kino bazasi:</b> <b>{stats['total']} ta kino</b> ({stats['posted']} ta chiqarilgan, {stats['pending']} ta navbatda)\n\n"
        "⏰ <i>Hisobot har 24 soatda (soat 00:00 da) avtomatik yuboriladi.</i>"
    )

    full_text = f"{header}\n\n{tg_section}\n\n{yt_section}\n\n{ig_section}\n\n{summary_section}"

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📢 Telegram", url=f"https://t.me/{clean_tg}"),
            InlineKeyboardButton(text="🔴 YouTube", url=f"https://youtube.com/@{clean_yt}"),
            InlineKeyboardButton(text="📸 Instagram", url=f"https://instagram.com/{clean_ig}")
        ],
        [
            InlineKeyboardButton(text="🔮 AI O'sish Prognozi & Prosmotrlar", callback_data="ai_yt:growth_prediction")
        ],
        [
            InlineKeyboardButton(text="🔄 Yangilash", callback_data="refresh_all_stats"),
            InlineKeyboardButton(text="📅 Reja & Limitlar", callback_data="view_cron_limits")
        ]
    ])

    return full_text, keyboard


@router.message(F.text.lower().in_({
    "📊 statistika", "statistika", "stats", "/stats", "/channel", "/analytics",
    "natija", "natijalar", "hisobot", "/hisobot", "/daily_report"
}))
async def cmd_stats(message: Message, bot: Bot):
    """Postlar va 3 ta Tarmoq (Telegram, YouTube, Instagram) monitoringi statistikasi"""
    if not is_admin_user(message.from_user.id):
        return
    if not await db_manager.has_admin_permission(message.from_user.id, "can_view_stats"):
        await message.answer("⛔️ <b>Sizga Statistika ko'rishga ruxsat berilmagan!</b>\n<i>Ruxsat olish uchun Super Adminga murojaat qiling.</i>", parse_mode="HTML")
        return

    text, markup = await generate_multi_platform_report(bot, is_daily_auto=False)
    await message.answer(text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True)


@router.message(Command("daily_report"))
@router.message(Command("hisobot"))
async def cmd_daily_report_manual(message: Message, bot: Bot):
    """24 soatlik avtomatik hisobotni qo'lda sinash uchun"""
    if not is_admin_user(message.from_user.id):
        return
    text, markup = await generate_multi_platform_report(bot, is_daily_auto=True)
    await message.answer(text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True)


@router.callback_query(F.data == "refresh_all_stats")
async def cb_refresh_all_stats(callback: CallbackQuery, bot: Bot):
    """Statistikani joyida bir bosishda yangilash"""
    if not is_admin_user(callback.from_user.id):
        await safe_answer(callback, "Faqat administrator uchun!", show_alert=True)
        return
    await safe_answer(callback, "Ma'lumotlar yangilanmoqda...")
    text, markup = await generate_multi_platform_report(bot, is_daily_auto=False, force_refresh=True)
    await safe_edit_text(callback.message, text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True)


@router.callback_query(F.data == "view_cron_limits")
async def cb_view_cron_limits(callback: CallbackQuery):
    """Reja va limitlarni ko'rsatish"""
    if not is_admin_user(callback.from_user.id):
        await safe_answer(callback, "Faqat administrator uchun!", show_alert=True)
        return
    txt = (
        "📅 <b>TELEPOSTER PRO — REJA VA LIMITLAR</b>\n\n"
        f"• 📢 <b>Telegram kunlik limit:</b> {settings.DAILY_POST_LIMIT} ta post\n"
        f"• ⏱ <b>Telegram oralig'i:</b> Har {settings.SCRAPE_INTERVAL_MINUTES} daqiqada\n"
        f"• 📸 <b>Instagram kunlik limit:</b> {settings.INSTAGRAM_DAILY_LIMIT} ta Reels\n"
        f"• ⏱ <b>Instagram oralig'i:</b> Har {settings.INSTAGRAM_INTERVAL_MINUTES} daqiqada\n"
        "• 🔴 <b>YouTube Shorts:</b> Har bir Shorts va kino avtomatik chiqadi\n"
        "• ⏰ <b>24 soatlik avto-hisobot:</b> Har kuni soat 00:00 da adminga\n"
    )
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ Statistikaga qaytish", callback_data="refresh_all_stats")]
    ])
    await fast_cb_edit(callback, txt, reply_markup=back_kb)


# =====================================================================
# INSTAGRAM REELS INTEGRATSIYASI VA BOSHQARUV PANELI
# =====================================================================

def get_instagram_dashboard_text() -> str:
    """Instagram boshqaruv paneli matni"""
    status_str = "🟢 Yoqilgan" if settings.INSTAGRAM_ENABLED else "🔴 O'chirilgan"
    acc_str = f"@{settings.INSTAGRAM_USERNAME}" if settings.INSTAGRAM_USERNAME else "⚠️ Belgilanmagan"
    autopost_str = "🟢 Yoqilgan (Shorts avtomatik Reels bo'ladi)" if settings.INSTAGRAM_AUTO_POST else "🔴 O'chirilgan (Faqat qo'lda)"

    interval_hours = settings.INSTAGRAM_INTERVAL_MINUTES // 60
    interval_rem = settings.INSTAGRAM_INTERVAL_MINUTES % 60
    if interval_hours > 0 and interval_rem == 0:
        interval_str = f"Har {interval_hours} soatda ({settings.INSTAGRAM_INTERVAL_MINUTES} daqiqa)"
    elif interval_hours > 0:
        interval_str = f"Har {interval_hours} soat {interval_rem} daqiqada"
    else:
        interval_str = f"Har {settings.INSTAGRAM_INTERVAL_MINUTES} daqiqada"

    daily_str = "♾ Cheksiz" if settings.INSTAGRAM_DAILY_LIMIT >= 999 else f"{settings.INSTAGRAM_DAILY_LIMIT} ta Reels"

    return (
        "📸 <b>INSTAGRAM REELS BOSHQARUV PANELI</b>\n\n"
        f"🔘 <b>Modul holati:</b> <b>{status_str}</b>\n"
        f"👤 <b>Instagram sahifasi:</b> <b>{acc_str}</b>\n"
        f"⚡️ <b>Avto-Reels joylash:</b> <b>{autopost_str}</b>\n\n"
        "⏰ <b>REELS VAQTI VA KUNLIK NORMASI:</b>\n"
        f"🎯 <b>Kunlik nechta:</b> <b>{daily_str}</b>\n"
        f"⏱ <b>Vaqt oralig'i:</b> <b>{interval_str}</b>\n\n"
        "📐 <b>INSTAGRAM REELS FORMAT TALABLARI:</b>\n"
        "• 📱 <b>Format:</b> Vertikal (9:16 o'lchamda, masalan 1080x1920)\n"
        "• ⏱ <b>Davomiyligi:</b> 5 soniyadan 90 soniyagacha\n"
        "• 🎞 <b>Video formati:</b> .mp4 (H.264 video + AAC audio)\n\n"
        "💡 <i>Bot barcha shorts videolarni FFmpeg orqali avtomatik tarzda 9:16 vertikal formatga moslashtirib beradi!</i>\n\n"
        "<i>Quyidagi tugmalar orqali sozlang va <b>✅ Tasdiqlash va Saqlash</b> tugmasini bosing:</i>"
    )


def get_instagram_dashboard_keyboard() -> InlineKeyboardMarkup:
    """Instagram paneli tugmalari"""
    status_btn = "Modul: 🔴 O'chirish" if settings.INSTAGRAM_ENABLED else "Modul: 🟢 Yoqish"
    autopost_btn = "Avto-Reels: 🔴 O'chirish" if settings.INSTAGRAM_AUTO_POST else "Avto-Reels: 🟢 Yoqish"
    daily_btn = f"🎯 Nechta: {settings.INSTAGRAM_DAILY_LIMIT} ta" if settings.INSTAGRAM_DAILY_LIMIT < 999 else "🎯 Nechta: ♾ Cheksiz"
    interval_btn = f"⏱ Oraliq: {settings.INSTAGRAM_INTERVAL_MINUTES} daq"

    buttons = [
        [
            InlineKeyboardButton(text=status_btn, callback_data="ig:toggle_enabled"),
            InlineKeyboardButton(text=autopost_btn, callback_data="ig:toggle_autopost"),
        ],
        [
            InlineKeyboardButton(text=daily_btn, callback_data="ig:daily_menu"),
            InlineKeyboardButton(text=interval_btn, callback_data="ig:interval_menu"),
        ],
        [
            InlineKeyboardButton(text="🔑 Akkauntni ulash (Session ID)", callback_data="ig:setup"),
            InlineKeyboardButton(text="🧪 Ulanishni tekshirish", callback_data="ig:test"),
        ],
        [
            InlineKeyboardButton(text="🚀 Sinab ko'rish (Sinov Reels)", callback_data="ig:test_reel"),
            InlineKeyboardButton(text="🔄 Sinxronlash (TG -> IG)", callback_data="ig:sync_missed"),
        ],
        [
            InlineKeyboardButton(text="ℹ️ Format talablari", callback_data="ig:info"),
            InlineKeyboardButton(text="🚪 Sessiyani tozalash", callback_data="ig:logout"),
        ],
        [
            InlineKeyboardButton(text="✅ Tasdiqlash va Saqlash", callback_data="ig:confirm_save"),
        ],
        [
            InlineKeyboardButton(text="⚙️ Sozlamalar menyusiga qaytish", callback_data="cfg:main"),
            InlineKeyboardButton(text="◀️ Yopish", callback_data="ig:close"),
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_instagram_daily_keyboard() -> InlineKeyboardMarkup:
    """Kunlik nechta Reels chiqishini tanlash"""
    buttons = [
        [
            InlineKeyboardButton(text="3 ta Reels", callback_data="set_ig_daily:3"),
            InlineKeyboardButton(text="5 ta Reels", callback_data="set_ig_daily:5"),
            InlineKeyboardButton(text="10 ta Reels", callback_data="set_ig_daily:10"),
        ],
        [
            InlineKeyboardButton(text="15 ta Reels", callback_data="set_ig_daily:15"),
            InlineKeyboardButton(text="20 ta Reels", callback_data="set_ig_daily:20"),
            InlineKeyboardButton(text="♾ Cheksiz", callback_data="set_ig_daily:9999"),
        ],
        [
            InlineKeyboardButton(text="◀️ Orqaga (Instagram paneli)", callback_data="ig:dashboard"),
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_instagram_interval_keyboard() -> InlineKeyboardMarkup:
    """Reels chiqish oraliq vaqtini tanlash"""
    buttons = [
        [
            InlineKeyboardButton(text="30 daq", callback_data="set_ig_interval:30"),
            InlineKeyboardButton(text="45 daq", callback_data="set_ig_interval:45"),
            InlineKeyboardButton(text="60 daq (1 soat)", callback_data="set_ig_interval:60"),
        ],
        [
            InlineKeyboardButton(text="90 daq (1.5 soat)", callback_data="set_ig_interval:90"),
            InlineKeyboardButton(text="120 daq (2 soat)", callback_data="set_ig_interval:120"),
            InlineKeyboardButton(text="180 daq (3 soat)", callback_data="set_ig_interval:180"),
        ],
        [
            InlineKeyboardButton(text="240 daq (4 soat)", callback_data="set_ig_interval:240"),
            InlineKeyboardButton(text="360 daq (6 soat)", callback_data="set_ig_interval:360"),
        ],
        [
            InlineKeyboardButton(text="◀️ Orqaga (Instagram paneli)", callback_data="ig:dashboard"),
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


@router.callback_query(F.data == "ig:daily_menu")
async def cb_ig_daily_menu(query: CallbackQuery):
    """Kunlik nechta Reels chiqishini tanlash menyusi"""
    await fast_cb_edit(
        query,
        "🎯 <b>KUNLIK INSTAGRAM REELS SONINI TANLANG:</b>\n\n"
        "Bir kunda Instagram akkauntingizga nechta Reels yuklanishini xohlaysiz?",
        reply_markup=get_instagram_daily_keyboard(),
    )


@router.callback_query(F.data.startswith("set_ig_daily:"))
async def cb_set_ig_daily(query: CallbackQuery):
    """Kunlik Reels sonini saqlash"""
    val = query.data.split(":")[1]
    settings.update_env_variable("INSTAGRAM_DAILY_LIMIT", val)
    await fast_cb_edit(
        query,
        get_instagram_dashboard_text(),
        reply_markup=get_instagram_dashboard_keyboard(),
        answer_text=f"Kunlik norma {val} ta deb belgilandi!",
    )


@router.callback_query(F.data == "ig:interval_menu")
async def cb_ig_interval_menu(query: CallbackQuery):
    """Oraliq vaqtni tanlash menyusi"""
    await fast_cb_edit(
        query,
        "⏱ <b>INSTAGRAM REELS ORALIQ VAQTINI TANLANG:</b>\n\n"
        "Har necha soat yoki daqiqada yangi Reels chiqsin?",
        reply_markup=get_instagram_interval_keyboard(),
    )


@router.callback_query(F.data.startswith("set_ig_interval:"))
async def cb_set_ig_interval(query: CallbackQuery):
    """Reels oraliq vaqtini saqlash"""
    val = query.data.split(":")[1]
    settings.update_env_variable("INSTAGRAM_INTERVAL_MINUTES", val)
    await fast_cb_edit(
        query,
        get_instagram_dashboard_text(),
        reply_markup=get_instagram_dashboard_keyboard(),
        answer_text=f"Oraliq vaqt {val} daqiqa deb belgilandi!",
    )


@router.callback_query(F.data == "ig:confirm_save")
async def cb_ig_confirm_save(query: CallbackQuery):
    """Instagram sozlamalarini tasdiqlash va saqlash"""
    status_str = "🟢 Yoqilgan (Faol)" if settings.INSTAGRAM_ENABLED else "🔴 O'chirilgan"
    acc_str = f"@{settings.INSTAGRAM_USERNAME}" if settings.INSTAGRAM_USERNAME else "⚠️ Belgilanmagan"
    autopost_str = "🟢 Yoqilgan (Avtomatik)" if settings.INSTAGRAM_AUTO_POST else "🔴 O'chirilgan (Qo'lda)"
    daily_str = "♾ Cheksiz" if settings.INSTAGRAM_DAILY_LIMIT >= 999 else f"{settings.INSTAGRAM_DAILY_LIMIT} ta Reels"
    interval_str = f"Har {settings.INSTAGRAM_INTERVAL_MINUTES} daqiqada"
    if settings.INSTAGRAM_INTERVAL_MINUTES >= 60:
        h = settings.INSTAGRAM_INTERVAL_MINUTES // 60
        m = settings.INSTAGRAM_INTERVAL_MINUTES % 60
        interval_str = f"Har {h} soatda ({settings.INSTAGRAM_INTERVAL_MINUTES} daqiqa)" if m == 0 else f"Har {h} soat {m} daqiqada"

    confirm_text = (
        "✅ <b>INSTAGRAM SOZLAMALARI TASDIQLANDI VA SAQLANDI!</b>\n\n"
        "Barcha yangi sozlamalar tizim xotirasiga va <code>.env</code> fayliga muvaffaqiyatli yozildi:\n\n"
        f"• 👤 <b>Instagram sahifasi:</b> <b>{acc_str}</b>\n"
        f"• 🔘 <b>Modul holati:</b> <b>{status_str}</b>\n"
        f"• ⚡️ <b>Avto-Reels yuklash:</b> <b>{autopost_str}</b>\n"
        f"• 🎯 <b>Kunlik nechta:</b> <b>{daily_str}</b>\n"
        f"• ⏱ <b>Vaqt oralig'i:</b> <b>{interval_str}</b>\n\n"
        "🎬 <i>Reja bo'yicha tayyorlangan vertikal Shorts videolar o'z vaqtida Instagram Reels'ga yuklanib boradi!</i>"
    )

    if query.message:
        await asyncio.gather(
            safe_answer(query, "✅ Sozlamalar muvaffaqiyatli saqlandi!", show_alert=True),
            query.message.answer(confirm_text, parse_mode="HTML"),
            safe_edit_text(query.message, get_instagram_dashboard_text(), reply_markup=get_instagram_dashboard_keyboard()),
        )
    else:
        await safe_answer(query, "✅ Sozlamalar muvaffaqiyatli saqlandi!", show_alert=True)


@router.message(F.text.func(lambda t: bool(t and ("instagram" in t.lower() or t.lower() in ("reels", "/reels", "📸 instagram")))))
async def cmd_instagram_menu(message: Message):
    """Instagram boshqaruv panelini ochish"""
    if not is_admin_user(message.from_user.id):
        return
    if not await db_manager.has_admin_permission(message.from_user.id, "can_manage_instagram"):
        await message.answer("⛔️ <b>Sizga Instagram boshqaruviga ruxsat berilmagan!</b>\n<i>Ruxsat olish uchun Super Adminga murojaat qiling.</i>", parse_mode="HTML")
        return

    await message.answer(
        get_instagram_dashboard_text(),
        reply_markup=get_instagram_dashboard_keyboard(),
        parse_mode="HTML"
    )


@router.callback_query(F.data == "ig:toggle_enabled")
async def cb_ig_toggle_enabled(query: CallbackQuery):
    """Instagram modulini yoqish yoki o'chirish"""
    new_val = "false" if settings.INSTAGRAM_ENABLED else "true"
    settings.update_env_variable("INSTAGRAM_ENABLED", new_val)
    await fast_cb_edit(
        query,
        get_instagram_dashboard_text(),
        reply_markup=get_instagram_dashboard_keyboard(),
        answer_text="Instagram holati o'zgartirildi!",
    )


@router.callback_query(F.data == "ig:toggle_autopost")
async def cb_ig_toggle_autopost(query: CallbackQuery):
    """Avto-Reels yuklashni yoqish yoki o'chirish"""
    new_val = "false" if settings.INSTAGRAM_AUTO_POST else "true"
    settings.update_env_variable("INSTAGRAM_AUTO_POST", new_val)
    await fast_cb_edit(
        query,
        get_instagram_dashboard_text(),
        reply_markup=get_instagram_dashboard_keyboard(),
        answer_text="Avto-Reels holati o'zgartirildi!",
    )


@router.callback_query(F.data == "ig:info")
async def cb_ig_info(query: CallbackQuery):
    """Reels formati bo'yicha batafsil ma'lumot"""
    info_text = (
        "📐 <b>INSTAGRAM REELS FORMAT TALABLARI:</b>\n\n"
        "1. <b>O'lcham va tomonlar nisbati:</b>\n"
        "   • Asosiy: <b>9:16 vertikal format</b> (masalan: 1080x1920 piksel).\n"
        "   • Agar video boshqa o'lchamda bo'lsa, bot uni FFmpeg orqali avtomatik ravishda 1080x1920 formatiga qora hoshiyalar bilan chiroyli markazlashtiradi.\n\n"
        "2. <b>Davomiyligi:</b>\n"
        "   • Minimum: <b>5 soniya</b>.\n"
        "   • Maksimum: <b>90 soniya</b> (Reels standarti).\n"
        "   • Agar video 90 soniyadan uzun bo'lsa, bot uni avtomatik 90 soniyagacha qisqartiradi.\n\n"
        "3. <b>Kodek va fayl formati:</b>\n"
        "   • Video: <b>MP4 (H.264 kodeki, yuv420p)</b>.\n"
        "   • Ovoz: <b>AAC (128 kbps)</b>.\n"
        "   • Kadr chastotasi: <b>30 fps</b>.\n\n"
        "✅ <i>Barcha ushbu parametrlarni bot o'zi avtomatik boshqaradi!</i>"
    )
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ Orqaga (Instagram paneli)", callback_data="ig:dashboard")]
    ])
    await fast_cb_edit(query, info_text, reply_markup=back_kb)


@router.callback_query(F.data == "ig:dashboard")
async def cb_ig_dashboard(query: CallbackQuery):
    """Instagram boshqaruv paneliga qaytish"""
    await fast_cb_edit(
        query,
        get_instagram_dashboard_text(),
        reply_markup=get_instagram_dashboard_keyboard(),
    )


def extract_instagram_credentials(text: str) -> tuple[Optional[str], Optional[str]]:
    """Matndan Login va Parolni ajratib oladi"""
    import re
    if not text:
        return None, None
    login_match = re.search(r'(?i)(?:login|username|foydalanuvchi)\s*[:=-]?\s*([^\s\n\r]+)', text)
    pass_match = re.search(r'(?i)(?:parol+l*|password)\s*[:=-]?\s*([^\s\n\r]+)', text)
    if login_match and pass_match:
        return login_match.group(1).lstrip('@').strip(), pass_match.group(1).strip()
    return None, None


def extract_session_id(text: str) -> Optional[str]:
    """Matndan Instagram Session ID ni ajratib oladi (har qanday nusxalash shaklida)"""
    import re
    if not text:
        return None
    raw = text.strip()

    # 1. "sessionid: xyz" yoki "session_id=xyz" shaklida
    match = re.search(r'(?i)(?:session_?id|sessionid|session)\s*[:=]\s*([^\s;,\'"]+)', raw)
    if match:
        val = match.group(1).strip().strip('\'"')
        if len(val) >= 20:
            return val

    # 2. Agar butun Cookie qatori berilgan bo'lsa: "...; sessionid=XYZ; ..."
    cookie_match = re.search(r'(?:^|;\s*)sessionid=([^;\s]+)', raw, re.IGNORECASE)
    if cookie_match:
        val = cookie_match.group(1).strip().strip('\'"')
        if len(val) >= 20:
            return val

    # 3. Agar foydalanuvchi "sessionid" prefiksini raqamlarga yopishtirib yozgan bo'lsa:
    # Masalan: "sessionid51924762869%3AQ5JE22..."
    prefix_clean = re.sub(r'^(?:session_?id|session|cookie)\s*[:=-]?\s*', '', raw, flags=re.IGNORECASE).strip('\'" ')
    if len(prefix_clean) >= 25 and ("%3A" in prefix_clean or ":" in prefix_clean) and " " not in prefix_clean and "\n" not in prefix_clean:
        return prefix_clean

    # 4. Agar to'g'ridan-to'g'ri kodning o'zi bo'lsa
    if len(raw) >= 25 and ("%3A" in raw or ":" in raw) and " " not in raw and "\n" not in raw:
        return raw.strip('\'"')

    return None


@router.callback_query(F.data == "ig:setup")
async def cb_ig_setup(query: CallbackQuery):
    """Instagram ma'lumotlarini kiritish yo'riqnomasi"""
    setup_text = (
        "🔑 <b>INSTAGRAM AKKAUNTINI ULASH (ENG OSON VA ISHONCHLI YO'L)</b>\n\n"
        "Instagram (Meta) so'nggi yangilanishlarida barcha bot va norasmiy dasturlarda "
        "parolli kirishni butunlay to'xtatgan (<i>'eski ilova'</i> xatosi).\n\n"
        "⭐️ <b>ENG ISHONCHLI VA 100% ISHLAYDIGAN YECHIM:</b>\n"
        "Brauzerdagi <b>Session ID</b> orqali parolsiz bir zumda ulash!\n"
        "Bu usulda parol so'ramaydi, 2FA kod talab qilinmaydi va bloklanish xavfi bo'lmaydi.\n\n"
        "📋 <b>QANDAY ULASH MUMKIN? (30 soniya):</b>\n"
        "1️⃣ Kompyuterda Chrome, Edge yoki Yandex brauzerida <b>instagram.com</b> ga kiring.\n"
        "2️⃣ Klaviaturada <b>F12</b> tugmasini bosing (yoki sichqoncha o'ng tugmasi ➡️ <i>'Inspect' / 'Просмотреть код'</i>).\n"
        "3️⃣ Yuqoridagi bo'limlardan <b>Application</b> (Firefox'da <b>Storage</b>) ni tanlang.\n"
        "4️⃣ Chap menyudan: <b>Storage ➡️ Cookies ➡️ https://www.instagram.com</b> ni bosing.\n"
        "5️⃣ Ro'yxatdan <b>sessionid</b> qatorini topib, <b>Value</b> ustunidagi qiymatni nusxalang.\n"
        "6️⃣ Nusxalangan kodni ushbu botga oddiy xabar sifatida yuboring!\n\n"
        "📌 <i>Yuborish namunalari:</i>\n"
        "• <code>Sessionid: 77085698421%3AEtYkUv74V9yQ1P...</code>\n"
        "• Yoki shunchaki nusxalangan kodning o'zini yuboring."
    )
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📖 Qadamma-qadam to'liq qo'llanma", callback_data="ig:how_session")],
        [InlineKeyboardButton(text="🧪 Ulanishni tekshirish", callback_data="ig:test")],
        [InlineKeyboardButton(text="◀️ Orqaga", callback_data="ig:dashboard")]
    ])
    if query.message:
        await query.message.edit_text(setup_text, reply_markup=back_kb, parse_mode="HTML")
    await query.answer()


@router.callback_query(F.data == "ig:how_session")
async def cb_ig_how_session(query: CallbackQuery):
    """Batafsil Session ID olish ko'rsatmasi"""
    help_text = (
        "📖 <b>SESSION ID OLISH BO'YICHA TO'LIQ QO'LLANMA:</b>\n\n"
        "<b>Chrome / Edge / Brave / Yandex brauzerlarida:</b>\n"
        "1. Kompyuter brauzerida <a href=\"https://www.instagram.com\">instagram.com</a> ga kiring va profilingiz ochiq ekanligiga ishonch hosil qiling.\n"
        "2. Sahifaning ixtiyoriy bo'sh joyida sichqonchaning o'ng tugmasini bosing va <b>'Inspect' (yoki 'Просмотреть код')</b> ni tanlang (Yoki klaviaturada <b>F12</b> bosing).\n"
        "3. Ochilgan dasturchilar panelining yuqori qismida <b>'Application'</b> (Firefox'da 'Хранилище / Storage') menyusini tanlang. Agar ko'rinmasa, <b>&gt;&gt;</b> belgisini bosing.\n"
        "4. Chap tarafdagi daraxtsimon menyudan <b>Storage ➡️ Cookies ➡️ https://www.instagram.com</b> ustiga bosing.\n"
        "5. O'ng tarafdagi ro'yxatdan <b>'sessionid'</b> nomli qatorni toping.\n"
        "6. <b>Value</b> ustunidagi uzun matn ustiga ikki marta bosing va <b>Ctrl+C</b> orqali nusxalang.\n"
        "7. Nusxalangan kodni ushbu Telegram botga shaxsiy xabar qilib yuboring!\n\n"
        "🔒 <b>Xavfsizlik kafolati:</b> Xabaringiz bot tomonidan qabul qilingan zahoti darhol o'chiriladi va faqat bot serveringizda saqlanadi."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🧪 Ulanishni tekshirish", callback_data="ig:test")],
        [InlineKeyboardButton(text="◀️ Orqaga (Akkauntni ulash)", callback_data="ig:setup")]
    ])
    if query.message:
        await query.message.edit_text(help_text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)
    await query.answer()


@router.message(F.text.func(lambda text: extract_session_id(text) is not None))
async def handle_instagram_session_message(message: Message):
    """Foydalanuvchi Session ID yuborganda qabul qilish va darhol tekshirish"""
    if not is_admin_user(message.from_user.id):
        return

    session_id = extract_session_id(message.text)
    if not session_id:
        return

    # Maxfiylik uchun Session ID xabarini chatdan darhol o'chirish
    try:
        await message.delete()
    except Exception:
        pass

    wait_msg = await message.answer("⏳ <i>Instagram Session ID tekshirilmoqda va sahifa ma'lumotlari yuklanmoqda...</i>", parse_mode="HTML")

    ok, prof, res = await instagram_manager.login_by_sessionid(session_id)
    if ok:
        uname = prof.get("username") or settings.INSTAGRAM_USERNAME or "Instagram sahifangiz"
        fname = prof.get("full_name") or uname
        followers = prof.get("follower_count", 0)
        posts = prof.get("media_count", 0)

        success_text = (
            "🎉 <b>INSTAGRAM MUVAFFAQIYATLI ULANDI!</b>\n\n"
            f"👤 <b>Foydalanuvchi:</b> @{uname}\n"
            f"📛 <b>Ism:</b> {fname}\n"
            f"👥 <b>Obunachilar:</b> <b>{followers:,} ta</b>\n"
            f"🎬 <b>Jami postlar:</b> <b>{posts:,} ta</b>\n"
            "🟢 <b>Modul holati:</b> Faol va tayyor\n"
            "⚡️ <b>Avto-Reels:</b> Yoqilgan\n\n"
            "🚀 <i>Endi Shorts videolaringiz avtomatik tarzda 9:16 vertikal formatda Instagram Reels'ga yuklanib boradi!</i>"
        )
        await wait_msg.edit_text(
            success_text,
            reply_markup=get_instagram_dashboard_keyboard(),
            parse_mode="HTML"
        )
    else:
        error_text = (
            "❌ <b>SESSION ID ORQALI ULANISHDA XATOLIK:</b>\n\n"
            f"<code>{res}</code>\n\n"
            "💡 <b>Tavsiya:</b>\n"
            "1. Brauzerdan chiqib ketmagan (Log out qilmagan) holatda <code>sessionid</code> nusxalanganiga ishonch hosil qiling.\n"
            "2. Nusxalashda boshida yoki oxirida belgilar tushib qolmaganini tekshiring va qaytadan yuboring."
        )
        await wait_msg.edit_text(
            error_text,
            reply_markup=get_instagram_dashboard_keyboard(),
            parse_mode="HTML"
        )


@router.message(F.text.func(lambda text: extract_instagram_credentials(text)[0] is not None))
async def handle_instagram_credentials_message(message: Message):
    """Foydalanuvchi 'Login: ... Parol: ...' shaklida xabar yuborganda qabul qilish"""
    if not is_admin_user(message.from_user.id):
        return

    username, password = extract_instagram_credentials(message.text)
    if not username or not password:
        return

    try:
        await message.delete()
    except Exception:
        pass

    settings.update_env_variable("INSTAGRAM_USERNAME", username)
    settings.update_env_variable("INSTAGRAM_PASSWORD", password)

    help_msg = (
        f"⚠️ <b>@{username} ma'lumotlari saqlandi!</b>\n\n"
        "Biroq Instagram (Meta) parolli kirishni cheklab qo'ygan (eski ilova xatosi).\n\n"
        "⭐️ <b>Muammosiz va 100% ulanish uchun:</b>\n"
        "Brauzeringizdagi <code>sessionid</code> kodini nusxalab botga yuboring:\n"
        "<code>Sessionid: sizning_session_id</code>\n\n"
        "Qo'llanma uchun pastdagi <b>'🔑 Akkauntni ulash'</b> tugmasini bosing."
    )
    await message.answer(
        help_msg,
        reply_markup=get_instagram_dashboard_keyboard(),
        parse_mode="HTML"
    )


@router.message(Command("set_ig"))
async def cmd_set_instagram(message: Message):
    """Instagram login va parolini qabul qilib saqlash (/set_ig login parol)"""
    parts = message.text.strip().split()
    if len(parts) < 3:
        await message.answer(
            "❌ <b>Format:</b> <code>/set_ig &lt;login&gt; &lt;parol&gt;</code>\n\n"
            "💡 Eslatma: Instagram parolli kirishni cheklagan. Yaxshisi botga <code>sessionid</code> yuboring!",
            parse_mode="HTML"
        )
        return

    username = parts[1].lstrip("@").strip()
    password = parts[2].strip()

    try:
        await message.delete()
    except Exception:
        pass

    settings.update_env_variable("INSTAGRAM_USERNAME", username)
    settings.update_env_variable("INSTAGRAM_PASSWORD", password)

    await message.answer(
        f"👤 @{username} saqlandi. To'liq ulanish uchun brauzerdan <b>Session ID</b> yuboring.",
        reply_markup=get_instagram_dashboard_keyboard(),
        parse_mode="HTML"
    )


@router.callback_query(F.data == "ig:test")
async def cb_ig_test(query: CallbackQuery):
    """Instagram akkauntiga ulanishni tekshirish va profil ma'lumotlarini olish"""
    if not instagram_manager.is_configured():
        await query.answer("Avval Instagram akkauntingizni ulang (Session ID yuboring)!", show_alert=True)
        return

    await query.answer("Instagram tekshirilmoqda...")
    if query.message:
        await query.message.edit_text("⏳ Instagram sahifasi tekshirilmoqda, iltimos kuting...")

    ok, data = await instagram_manager.get_profile()
    if ok and isinstance(data, dict):
        uname = data.get('username') or settings.INSTAGRAM_USERNAME or "Instagram"
        fname = data.get('full_name') or uname
        followers = data.get('follower_count', 0)
        following = data.get('following_count', 0)
        media = data.get('media_count', 0)
        is_priv = "Yopiq profil 🔒" if data.get('is_private') else "Ochiq profil 🌐"

        res_text = (
            "✅ <b>INSTAGRAMGA ULANISH MUVAFFAQIYATLI VA FAOLLASHTIRILGAN!</b>\n\n"
            f"👤 <b>Foydalanuvchi:</b> @{uname}\n"
            f"📛 <b>Ism:</b> {fname}\n"
            f"👥 <b>Obunachilar:</b> <b>{followers:,} ta</b>\n"
            f"👣 <b>Obunalar:</b> <b>{following:,} ta</b>\n"
            f"🎬 <b>Jami postlar:</b> <b>{media:,} ta</b>\n"
            f"🔒 <b>Profil holati:</b> {is_priv}\n\n"
            "🚀 <i>Reels yuklash moduli to'liq ishchi holatda! Shorts videolarni kanalga chiqarganingizda Instagram Reels'ga ham avtomatik joylanadi.</i>"
        )
    else:
        res_text = (
            "❌ <b>INSTAGRAMGA ULANISHDA XATOLIK:</b>\n\n"
            f"{data}\n\n"
            "💡 <b>Yechim:</b> Brauzerdan yangi <code>sessionid</code> olib botga yuboring."
        )

    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔑 Akkauntni qayta ulash", callback_data="ig:setup")],
        [InlineKeyboardButton(text="◀️ Instagram paneli", callback_data="ig:dashboard")]
    ])
    if query.message:
        await query.message.edit_text(res_text, reply_markup=back_kb, parse_mode="HTML")


@router.callback_query(F.data == "ig:test_reel")
async def cb_ig_test_reel(query: CallbackQuery, bot: Bot):
    """Instagram Reels yuklashni kinoning rasmiy lavhasi/treyleri bilan amalda sinab ko'rish (fonda)"""
    if not instagram_manager.is_configured():
        await safe_answer(query, "Avval Instagram akkauntingizni ulang (Session ID yuboring)!", show_alert=True)
        return
    if not query.message:
        await safe_answer(query)
        return

    _, status_msg = await asyncio.gather(
        safe_answer(query, "Kino treyleri tahlil qilinmoqda..."),
        query.message.answer(
            "⏳ <b>INSTAGRAM REELS SINOV POSTI TAYYORLANMOQDA (fonda)...</b>\n\n"
            "1️⃣ Kanalga qo'yilgan kino treyleri/lavhasi olinmoqda...\n"
            "2️⃣ 9:16 vertikal HD format va Kino Kodi suv belgisi qo'yilmoqda...\n"
            "3️⃣ @kinogoldus sahifasiga Reels sifatida yuklanmoqda...\n\n"
            "<i>Paneldan bemalol foydalanishingiz mumkin, tayyor bo'lgach shu xabar yangilanadi.</i>",
            parse_mode="HTML",
        ),
    )

    async def _run_ig_test_reel():
        clip_path = None
        try:
            movie_title = None
            movie_code = 101

            latest_post = await db_manager.get_latest_movie_post()
            if latest_post:
                movie_title = latest_post["title"]
                movie_code = latest_post.get("movie_code") or 101
                vid_id = latest_post.get("source_id", "")
                await safe_edit_text(
                    status_msg,
                    f"📥 <b>Kino treyleri topildi:</b> {movie_title}\n"
                    f"🔢 <b>Kino kodi:</b> <code>{movie_code}</code>\n"
                    "Reels formatiga keltirilmoqda...",
                )
                clip_path = await scraper.get_movie_trailer_or_clip(movie_title, video_id=vid_id)

            if not clip_path:
                movie_data = await scraper.get_latest_movie()
                if movie_data:
                    movie_title = movie_data["title"]
                    movie_code = await db_manager.get_next_movie_code()
                    vid_id = movie_data.get("id") or movie_data.get("video_id", "")
                    await safe_edit_text(
                        status_msg,
                        f"📥 <b>Premyera topildi:</b> {movie_title}\n"
                        f"🔢 <b>Kino kodi:</b> <code>{movie_code}</code>\n"
                        "Treyleri yuklanmoqda...",
                    )
                    clip_path = await scraper.get_movie_trailer_or_clip(movie_title, movie_data.get("url", ""), vid_id)

            if not clip_path or not clip_path.exists():
                short = await scraper.get_latest_short()
                if short:
                    movie_title = short["title"]
                    vid_id = short.get("id") or short.get("video_id")
                    clip_path = await scraper.download_video(short["url"], vid_id)

            if not clip_path or not clip_path.exists():
                await safe_edit_text(status_msg, "❌ Sinov uchun video topilmadi. Qaytadan urinib ko'ring.")
                return

            wm_text = f"KOD: {movie_code} | @kino_goldiz"
            ig_caption = ai_caption_engine.generate_movie_reel_caption(movie_title, movie_code=movie_code)

            await safe_edit_text(
                status_msg,
                f"🚀 <b>@{settings.INSTAGRAM_USERNAME} sahifasiga Reels yuklanmoqda...</b>\n"
                f"🎬 <b>Film:</b> {movie_title}\n"
                f"🏷 <b>Suv belgisi:</b> <code>{wm_text}</code>\n"
                "<i>(Video qayta ishlanib Instagramga yuborilmoqda...)</i>",
            )

            ok, res = await instagram_manager.upload_reel(
                clip_path,
                caption=ig_caption,
                watermark_text=wm_text,
            )

            if ok:
                reel_url = res if res.startswith("http") else f"https://www.instagram.com/reel/{res}/"
                success_text = (
                    "🎉 <b>SINAB KO'RISH MUVAFFAQIYATLI YAKUNLANDI!</b>\n\n"
                    f"🎬 <b>Film:</b> {movie_title}\n"
                    f"🔢 <b>Kino kodi:</b> <code>{movie_code}</code>\n"
                    f"🔗 <b>Instagram havolasi:</b> <a href=\"{reel_url}\">{reel_url}</a>\n"
                    f"👤 <b>Sahifa:</b> @{settings.INSTAGRAM_USERNAME}\n\n"
                    "✅ <i>Film lavhasi va kino kodi Instagram Reels'ga muvaffaqiyatli joylandi!</i>"
                )
                back_kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="▶️ Reelsni ko'rish", url=reel_url)],
                    [InlineKeyboardButton(text="◀️ Instagram paneli", callback_data="ig:dashboard")],
                ])
                await safe_edit_text(status_msg, success_text, reply_markup=back_kb, disable_web_page_preview=False)
            else:
                fail_text = (
                    "❌ <b>INSTAGRAMGA REELS YUKLASHDA XATOLIK:</b>\n\n"
                    f"<code>{res}</code>\n\n"
                    "💡 <i>Iltimos, Session ID eskirib qolmaganini tekshiring yoki yangi Session ID yuboring.</i>"
                )
                back_kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🔑 Qayta sozlash", callback_data="ig:setup")],
                    [InlineKeyboardButton(text="◀️ Instagram paneli", callback_data="ig:dashboard")],
                ])
                await safe_edit_text(status_msg, fail_text, reply_markup=back_kb)

        except Exception as e:
            logger.error(f"Sinov Reels jarayonida kutilmagan xatolik: {e}", exc_info=True)
            await safe_edit_text(status_msg, f"❌ Kutilmagan xatolik yuz berdi: <code>{e}</code>")
        finally:
            if clip_path:
                processor.cleanup_file(clip_path)

    spawn_bg_task(_run_ig_test_reel())


@router.callback_query(F.data == "ig:sync_missed")
async def cb_ig_sync_missed(query: CallbackQuery, bot: Bot):
    """Telegramga chiqqan, lekin Instagramga chiqmay qolgan kinolarni sinxronlash (fonda)"""
    if not instagram_manager.is_configured():
        await safe_answer(query, "Avval Instagram akkauntingizni ulang (Session ID yuboring)!", show_alert=True)
        return

    unposted = await db_manager.get_unposted_instagram_posts(limit=1)
    if not unposted:
        await safe_answer(query, "✅ Barcha kinolar allaqachon Instagram bilan to'liq sinxronlangan! Qolib ketgan kino yo'q.", show_alert=True)
        return
    if not query.message:
        await safe_answer(query)
        return

    post = unposted[0]
    movie_title = post["title"]
    movie_code = post.get("movie_code", 101)
    vid_id = post.get("source_id", "")

    _, status_msg = await asyncio.gather(
        safe_answer(query, f"Sinxronlash boshlandi: Kod {movie_code}"),
        query.message.answer(
            f"🔄 <b>SINXRONLASH BOSHLANDI (TG ➡️ IG, fonda):</b>\n\n"
            f"🎬 <b>Film:</b> {movie_title}\n"
            f"🔢 <b>Kino kodi:</b> <code>{movie_code}</code>\n\n"
            "1️⃣ Rasmiy treyler yuklanmoqda...\n"
            "2️⃣ 9:16 format va Kod suv belgisi tushirilmoqda...\n"
            "3️⃣ @kinogoldus ga Reels joylanmoqda...",
            parse_mode="HTML",
        ),
    )

    async def _run_ig_sync():
        clip_path = None
        try:
            clip_path = await scraper.get_movie_trailer_or_clip(movie_title, video_id=vid_id)
            if not clip_path or not clip_path.exists():
                await safe_edit_text(status_msg, f"❌ <b>{movie_title}</b> uchun treyler topilmadi. Keyingi urinishda qayta tekshiriladi.")
                return

            wm_text = f"KOD: {movie_code} | @kino_goldiz"
            ig_caption = ai_caption_engine.generate_movie_reel_caption(movie_title, movie_code=movie_code)

            ok, res = await instagram_manager.upload_reel(
                clip_path,
                caption=ig_caption,
                watermark_text=wm_text,
            )

            if ok:
                await db_manager.update_post(source_id=vid_id, ig_posted=1, ig_media_id=str(res))
                reel_url = res if res.startswith("http") else f"https://www.instagram.com/reel/{res}/"
                await safe_edit_text(
                    status_msg,
                    f"🎉 <b>KINO INSTAGRAMGA MUVAFFAQIYATLI SINXRONLANDI!</b>\n\n"
                    f"🎬 <b>Film:</b> {movie_title}\n"
                    f"🔢 <b>Kino kodi:</b> <code>{movie_code}</code>\n"
                    f"🔗 <b>Instagram Reels:</b> <a href=\"{reel_url}\">{reel_url}</a>\n"
                    f"👤 <b>Profil:</b> @{settings.INSTAGRAM_USERNAME}\n\n"
                    "<i>Telegram va Instagram to'liq tenglashdi ✅</i>",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="▶️ Reelsni ko'rish", url=reel_url)],
                        [InlineKeyboardButton(text="◀️ Instagram paneli", callback_data="ig:dashboard")],
                    ]),
                )
            else:
                await safe_edit_text(status_msg, f"❌ <b>Instagramga yuklashda xatolik:</b>\n<code>{res}</code>")
        except Exception as e:
            logger.error(f"Sinxronlashda xatolik: {e}", exc_info=True)
            await safe_edit_text(status_msg, f"❌ Xatolik yuz berdi: <code>{e}</code>")
        finally:
            if clip_path:
                processor.cleanup_file(clip_path)

    spawn_bg_task(_run_ig_sync())


@router.callback_query(F.data == "ig:logout")
async def cb_ig_logout(query: CallbackQuery):
    """Instagram sessiyasini tozalash"""
    await instagram_manager.logout()
    settings.update_env_variable("INSTAGRAM_ENABLED", "false")
    await query.answer("✅ Instagram sessiyasi tozalandi va xotiradan o'chirildi.", show_alert=True)
    if query.message:
        await query.message.edit_text(
            get_instagram_dashboard_text(),
            reply_markup=get_instagram_dashboard_keyboard(),
            parse_mode="HTML"
        )


@router.callback_query(F.data == "ig:close")
async def cb_ig_close(query: CallbackQuery):
    """Instagram oynasini yopish"""
    if query.message:
        await query.message.delete()
    await query.answer("Menyu yopildi.")


# =====================================================================
# YOUTUBE SHORTS BOSHQARUV PANELI VA HANDLERLARI
# =====================================================================

def get_youtube_dashboard_text() -> str:
    """YouTube boshqaruv paneli matni"""
    status_str = "🟢 Yoqilgan" if settings.YOUTUBE_ENABLED else "🔴 O'chirilgan"
    autopost_str = "🟢 Yoqilgan (Shorts avtomatik chiqadi)" if settings.YOUTUBE_AUTO_POST else "🔴 O'chirilgan"
    
    auth_status = "✅ Ulangan (Doimiy token mavjud)" if youtube_manager.has_token() else "⚠️ Ulanmagan (Google ruxsati kutilmoqda)"
    channel_name = f"@{settings.YOUTUBE_CHANNEL_NAME}" if settings.YOUTUBE_CHANNEL_NAME else "Kinogolduz (@kino_goldiz)"

    return (
        "🔴 <b>YOUTUBE SHORTS BOSHQARUV PANELI</b>\n\n"
        f"📺 <b>YouTube kanali:</b> <b>{channel_name}</b>\n"
        f"🔐 <b>Ulanish holati:</b> <b>{auth_status}</b>\n"
        f"⚙️ <b>Modul holati:</b> <b>{status_str}</b>\n"
        f"🚀 <b>Avto-Shorts joylash:</b> <b>{autopost_str}</b>\n\n"
        "📈 <b>SHORTS REKKA CHIQARISH VA SEO:</b>\n"
        "• <b>Format:</b> 9:16 Vertikal (1080x1920 HD)\n"
        "• <b>Vaqti:</b> 15-30 soniya (Looping va 100%+ Retention)\n"
        "• <b>Suv belgisi:</b> <code>KOD: 109 | @kino_goldiz</code>\n"
        "• <b>Teglar:</b> <code>#shorts #kino #tarjimakino #rek</code>\n"
        "• <b>Trafik:</b> Tavsifda Telegram kanalingiz havolasi joylanadi!\n\n"
        "<i>Quyidagi tugmalardan birini tanlang:</i>"
    )


def get_youtube_dashboard_keyboard() -> InlineKeyboardMarkup:
    """YouTube paneli tugmalari"""
    status_btn = "Modul: 🔴 O'chirish" if settings.YOUTUBE_ENABLED else "Modul: 🟢 Yoqish"
    autopost_btn = "Avto-Shorts: 🔴 O'chirish" if settings.YOUTUBE_AUTO_POST else "Avto-Shorts: 🟢 Yoqish"

    buttons = [
        [
            InlineKeyboardButton(text=status_btn, callback_data="yt:toggle_enabled"),
            InlineKeyboardButton(text=autopost_btn, callback_data="yt:toggle_autopost"),
        ],
        [
            InlineKeyboardButton(text="🔗 Kanalni ulash (Google OAuth)", callback_data="yt:auth"),
            InlineKeyboardButton(text="🧪 Ulanishni tekshirish", callback_data="yt:test"),
        ],
        [
            InlineKeyboardButton(text="🚀 Sinab ko'rish (Sinov Shorts)", callback_data="yt:test_short"),
            InlineKeyboardButton(text="📊 Kanal statistikasi", callback_data="yt:stats"),
        ],
        [
            InlineKeyboardButton(text="🚪 Sessiyani tozalash", callback_data="yt:logout"),
            InlineKeyboardButton(text="⚙️ Sozlamalarga qaytish", callback_data="cfg:main"),
        ],
        [
            InlineKeyboardButton(text="◀️ Bosh menyuga qaytish", callback_data="yt:close"),
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


@router.message(F.text.func(lambda t: bool(t and ("youtube" in t.lower() or "yutub" in t.lower() or t.lower() in ("🔴 youtube", "/youtube")))))
async def cmd_youtube_menu(message: Message):
    """YouTube boshqaruv panelini ochish"""
    if not is_admin_user(message.from_user.id):
        return
    if not await db_manager.has_admin_permission(message.from_user.id, "can_manage_youtube"):
        await message.answer("⛔️ <b>Sizga YouTube boshqaruviga ruxsat berilmagan!</b>\n<i>Ruxsat olish uchun Super Adminga murojaat qiling.</i>", parse_mode="HTML")
        return
    await message.answer(
        get_youtube_dashboard_text(),
        reply_markup=get_youtube_dashboard_keyboard(),
        parse_mode="HTML"
    )


@router.callback_query(F.data == "yt:dashboard")
async def cb_yt_dashboard(query: CallbackQuery):
    """YouTube asosiy paneliga qaytish"""
    await fast_cb_edit(
        query,
        get_youtube_dashboard_text(),
        reply_markup=get_youtube_dashboard_keyboard(),
    )


@router.callback_query(F.data == "yt:toggle_enabled")
async def cb_yt_toggle_enabled(query: CallbackQuery):
    """YouTube modulini yoqish/o'chirish"""
    new_val = not settings.YOUTUBE_ENABLED
    settings.update_env_variable("YOUTUBE_ENABLED", "true" if new_val else "false")
    holat = "yoqildi ✅" if new_val else "o'chirildi 🔴"
    await fast_cb_edit(
        query,
        get_youtube_dashboard_text(),
        reply_markup=get_youtube_dashboard_keyboard(),
        answer_text=f"YouTube moduli {holat}",
    )


@router.callback_query(F.data == "yt:toggle_autopost")
async def cb_yt_toggle_autopost(query: CallbackQuery):
    """Avto-Shorts joylashni yoqish/o'chirish"""
    new_val = not settings.YOUTUBE_AUTO_POST
    settings.update_env_variable("YOUTUBE_AUTO_POST", "true" if new_val else "false")
    holat = "yoqildi ✅" if new_val else "o'chirildi 🔴"
    await fast_cb_edit(
        query,
        get_youtube_dashboard_text(),
        reply_markup=get_youtube_dashboard_keyboard(),
        answer_text=f"Avto-Shorts {holat}",
    )


@router.callback_query(F.data == "yt:test")
@router.callback_query(F.data == "yt:stats")
async def cb_yt_test(query: CallbackQuery):
    """YouTube kanali ulanishini va statistikasini tekshirish"""
    if not youtube_manager.has_token():
        await safe_answer(query, "Avval 'Kanalni ulash' tugmasi orqali ruxsat bering!", show_alert=True)
        return

    await fast_cb_edit(
        query,
        "⏳ <i>YouTube Kinogolduz kanali tahlil qilinmoqda, iltimos kuting...</i>",
        answer_text="Kanal ma'lumotlari tekshirilmoqda...",
    )

    ok, data = await youtube_manager.get_channel_info(force_refresh=(query.data == "yt:stats"))
    if ok:
        title = data.get("title", "Kinogolduz")
        custom_url = data.get("custom_url", "@kino_goldiz")
        subs = data.get("subscribers", "0")
        videos = data.get("video_count", "0")
        views = data.get("view_count", "0")

        res_text = (
            "✅ <b>YOUTUBE KANALI ULANISHI MUVAFFAQIYATLI!</b>\n\n"
            f"📺 <b>Kanal nomi:</b> <b>{title}</b>\n"
            f"🔗 <b>Kanal havolasi:</b> <b>{custom_url}</b>\n"
            f"👥 <b>Obunachilar soni:</b> <b>{int(subs):,} ta</b>\n"
            f"🎬 <b>Jami videolar:</b> <b>{int(videos):,} ta</b>\n"
            f"👁 <b>Jami ko'rishlar:</b> <b>{int(views):,} marta</b>\n\n"
            "🚀 <i>Kanal to'liq ulangan va yangi kinolarni avtomatik Shorts qilib joylashga 100% tayyor!</i>"
        )
    else:
        err = data.get("error", "Noma'lum xatolik")
        res_text = (
            "⚠️ <b>YOUTUBE KANALINI TEKSHIRISHDA XATOLIK:</b>\n\n"
            f"<code>{err}</code>\n\n"
            "💡 <i>Iltimos, qaytadan 'Kanalni ulash' tugmasini bosing.</i>"
        )

    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ YouTube paneli", callback_data="yt:dashboard")]
    ])
    await safe_edit_text(query.message, res_text, reply_markup=back_kb)


@router.callback_query(F.data == "yt:auth")
async def cb_yt_auth(query: CallbackQuery):
    """Google OAuth2 orqali kanalga ruxsat berish havolasini olish"""
    if not youtube_manager.credentials_file.exists():
        await query.answer("client_secrets.json topilmadi!", show_alert=True)
        return

    auth_url, _ = youtube_manager.generate_auth_url(port=8088)
    if not auth_url:
        await query.answer("Havola yaratishda xatolik yuz berdi.", show_alert=True)
        return

    auth_text = (
        "🔐 <b>YOUTUBE (KINOGOLDUZ) KANALINI ULASH</b>\n\n"
        "Kanalingizga rasmiy va xavfsiz ulanish uchun quyidagi ko'k tugmani bosing va Google hisobingiz bilan tasdiqlang:\n\n"
        "1️⃣ Pastdagi <b>'🌐 Kinogolduz kanaliga ruxsat berish'</b> tugmasini bosing.\n"
        "2️⃣ Rasmda ko'rsatgan <b>Kinogolduz</b> kanalingiz turgan Google akkauntni tanlang.\n"
        "3️⃣ Agar <i>'Приложение не проверено'</i> desa, <b>'Дополнительно' ➡️ 'Перейти на страницу TelePoster'</b> ni bosing.\n"
        "4️⃣ Ruxsatlarga galochka qo'yib, <b>'Разрешить / Allow'</b> ni bosing!\n\n"
        "<i>Shundan so'ng kanal avtomatik ulanadi.</i>"
    )

    auth_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🌐 Kinogolduz kanaliga ruxsat berish", url=auth_url)],
        [InlineKeyboardButton(text="✅ Uladim (Tekshirish)", callback_data="yt:test")],
        [InlineKeyboardButton(text="◀️ Orqaga", callback_data="yt:dashboard")]
    ])
    await query.message.edit_text(auth_text, reply_markup=auth_kb, parse_mode="HTML")
    await query.answer()


@router.callback_query(F.data == "yt:test_short")
async def cb_yt_test_short(query: CallbackQuery, bot: Bot):
    """YouTube Shorts yuklashni kinoning rasmiy lavhasi/treyleri bilan amalda sinab ko'rish (fonda)"""
    if not youtube_manager.has_token():
        await safe_answer(query, "Avval YouTube kanalingizni ulang!", show_alert=True)
        return
    if not query.message:
        await safe_answer(query)
        return

    _, status_msg = await asyncio.gather(
        safe_answer(query, "Kino lavhasi tahlil qilinmoqda..."),
        query.message.answer(
            "⏳ <b>YOUTUBE SHORTS SINOV POSTI TAYYORLANMOQDA (fonda)...</b>\n\n"
            "1️⃣ Eng sara kino lavhasi / treyleri olinmoqda...\n"
            "2️⃣ 9:16 vertikal HD format va 'KOD: ... | @kino_goldiz' suv belgisi tushirilmoqda...\n"
            "3️⃣ Kinogolduz kanaliga Shorts sifatida yuklanmoqda...\n\n"
            "<i>Paneldan bemalol foydalanishingiz mumkin, natija shu yerda chiqadi.</i>",
            parse_mode="HTML",
        ),
    )

    async def _run_yt_test():
        clip_path = None
        try:
            movie_title = None
            movie_code = 101

            latest_post = await db_manager.get_latest_movie_post()
            if latest_post:
                movie_title = latest_post["title"]
                movie_code = latest_post.get("movie_code") or 101
                vid_id = latest_post.get("source_id", "")
                clip_path = await scraper.get_movie_trailer_or_clip(movie_title, video_id=vid_id)

            if not clip_path:
                movie_data = await scraper.get_latest_movie()
                if movie_data:
                    movie_title = movie_data["title"]
                    movie_code = await db_manager.get_next_movie_code()
                    vid_id = movie_data.get("id") or movie_data.get("video_id", "")
                    clip_path = await scraper.get_movie_trailer_or_clip(movie_title, movie_data.get("url", ""), vid_id)

            if not clip_path or not clip_path.exists():
                await safe_edit_text(status_msg, "❌ Sinov uchun video topilmadi. Qaytadan urinib ko'ring.")
                return

            await safe_edit_text(
                status_msg,
                f"🚀 <b>YouTube Kinogolduz kanaliga Shorts yuklanmoqda...</b>\n"
                f"🎬 <b>Film:</b> {movie_title}\n"
                f"🔢 <b>Kino kodi:</b> <code>{movie_code}</code>\n"
                "<i>(Video qayta ishlanib YouTubega yuklanmoqda...)</i>",
            )

            ok, res = await youtube_manager.upload_short(
                clip_path,
                title=movie_title,
                movie_code=movie_code,
                movie_title=movie_title,
            )

            if ok:
                success_text = (
                    "🎉 <b>YOUTUBE SHORTS MUVAFFAQIYATLI YUKLANDI!</b>\n\n"
                    f"🎬 <b>Film:</b> {movie_title}\n"
                    f"🔢 <b>Kino kodi:</b> <code>{movie_code}</code>\n"
                    f"🔗 <b>YouTube Shorts havolasi:</b> <a href=\"{res}\">{res}</a>\n"
                    "👤 <b>Kanal:</b> Kinogolduz (@kino_goldiz)\n\n"
                    "✅ <i>Shorts kodi, tavsifida Telegram havolasi va #shorts #rek teglari bilan chiqdi!</i>"
                )
                back_kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="▶️ Shortsni ko'rish", url=res)],
                    [InlineKeyboardButton(text="◀️ YouTube paneli", callback_data="yt:dashboard")],
                ])
                await safe_edit_text(status_msg, success_text, reply_markup=back_kb, disable_web_page_preview=False)
            else:
                fail_text = (
                    "❌ <b>YOUTUBEGA SHORTS YUKLASHDA XATOLIK:</b>\n\n"
                    f"<code>{res}</code>\n\n"
                    "💡 <i>Iltimos, qaytadan 'Kanalni ulash' tugmasini bosing.</i>"
                )
                back_kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🔗 Qayta ulash", callback_data="yt:auth")],
                    [InlineKeyboardButton(text="◀️ YouTube paneli", callback_data="yt:dashboard")],
                ])
                await safe_edit_text(status_msg, fail_text, reply_markup=back_kb)

        except Exception as e:
            logger.error(f"Sinov Shorts jarayonida xatolik: {e}", exc_info=True)
            await safe_edit_text(status_msg, f"❌ Kutilmagan xatolik yuz berdi: <code>{e}</code>")
        finally:
            if clip_path:
                processor.cleanup_file(clip_path)

    spawn_bg_task(_run_yt_test())


@router.callback_query(F.data == "yt:logout")
async def cb_yt_logout(query: CallbackQuery):
    """YouTube sessiyasini tozalash"""
    youtube_manager.logout()
    settings.update_env_variable("YOUTUBE_ENABLED", "false")
    await query.answer("✅ YouTube sessiyasi tozalandi.", show_alert=True)
    if query.message:
        await query.message.edit_text(
            get_youtube_dashboard_text(),
            reply_markup=get_youtube_dashboard_keyboard(),
            parse_mode="HTML"
        )


@router.callback_query(F.data == "yt:close")
async def cb_yt_close(query: CallbackQuery):
    """YouTube oynasini yopish"""
    if query.message:
        await query.message.delete()
    await query.answer("Menyu yopildi.")


# =====================================================================
# YOUTUBE VA TELEGRAM AI BOSHQARUVCHI & STRATEG PANELI
# =====================================================================

def get_youtube_ai_keyboard() -> InlineKeyboardMarkup:
    """YouTube va Telegram AI Boshqaruvchi & Strateg paneli"""
    autopilot_btn = "🧠 AI Avtopilot: 🟢 FAOL" if youtube_ai.is_autopilot_enabled() else "🧠 AI Avtopilot: 🔴 O'chirilgan"
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=autopilot_btn, callback_data="ai:toggle_autopilot"),
        ],
        [
            InlineKeyboardButton(text="🔮 \"Agar shunday qilsak...\" (Simulyatsiya)", callback_data="ai:scenarios"),
        ],
        [
            InlineKeyboardButton(text="🚀 Telegram + YouTube O'sish Quvuri (Funnel)", callback_data="ai:synergy"),
        ],
        [
            InlineKeyboardButton(text="🔥 Bugungi Top-3 Viral Film (AI Tanlovi)", callback_data="ai:top_viral"),
        ],
        [
            InlineKeyboardButton(text="📊 Qaysi video qancha ko'riladi & Obunachilar", callback_data="ai_yt:growth_prediction")
        ],
        [
            InlineKeyboardButton(text="⏳ 4,000 Soat Ko'rish", callback_data="ai_yt:4000_hours"),
            InlineKeyboardButton(text="📈 1,000 Obunachi", callback_data="ai_yt:1000_subs")
        ],
        [
            InlineKeyboardButton(text="🚀 10M Shorts Rek", callback_data="ai_yt:10m_shorts"),
            InlineKeyboardButton(text="🎬 1 Soatlik Video", callback_data="ai_yt:long_video")
        ],
        [
            InlineKeyboardButton(text="📝 Viral Ssenariylar", callback_data="ai_yt:shorts_scripts"),
            InlineKeyboardButton(text="💬 AIga buyruq berish (O'ylab bajaradi)", callback_data="ai:cmd_prompt")
        ],
        [
            InlineKeyboardButton(text="⚙️ Sozlamalar", callback_data="cfg:main"),
            InlineKeyboardButton(text="✖️ Yopish", callback_data="cfg:close")
        ]
    ])


@router.callback_query(F.data == "ai:toggle_autopilot")
async def cb_ai_toggle_autopilot(query: CallbackQuery):
    """AI Avtopilotni yoqish yoki o'chirish"""
    new_state = youtube_ai.toggle_autopilot()
    status_str = "yoqildi va kanallarni o'zi o'ylab yuritishni boshladi ✅" if new_state else "o'chirildi 🔴"
    text = await youtube_ai.get_monetization_dashboard_text()
    await fast_cb_edit(
        query,
        text,
        reply_markup=get_youtube_ai_keyboard(),
        answer_text=f"AI Avtopilot {status_str}",
        show_alert=True,
    )


@router.callback_query(F.data == "ai:scenarios")
async def cb_ai_scenarios(query: CallbackQuery):
    """'Agar shunday qilsak nima bo'ladi?' simulyatsiya menyusi"""
    text = (
        "🔮 <b>AI SIMULYATSIYASI: 'AGAR SHUNDAY QILSAK NIMA BO'LADI?'</b>\n\n"
        "Sun'iy intellekt har bir ssenariyni auditoriya psixologiyasi va YouTube/Telegram algoritmlari "
        "asosida tahlil qilib, kutilayotgan prosmotrlar, obunachilar va sabab-oqibatni hisoblab beradi.\n\n"
        "<i>Quyidagi tayyor ssenariylardan birini tanlang yoki o'zingizning savolingizni yozib yuboring:</i>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📊 1. Kuniga 5 ta Shorts + 2 ta Kino chiqarsak-chi?", callback_data="ai:sim:post_volume"),
        ],
        [
            InlineKeyboardButton(text="🪝 2. Cliffhanger qo'yib, Telegramga yo'naltirsak-chi?", callback_data="ai:sim:cliffhanger"),
        ],
        [
            InlineKeyboardButton(text="⏰ 3. Faqat 18:00 - 22:00 da 3 ta premyera qo'ysak-chi?", callback_data="ai:sim:timing"),
        ],
        [
            InlineKeyboardButton(text="✍️ O'z savolimni yozaman", callback_data="ai:sim:custom_prompt"),
        ],
        [
            InlineKeyboardButton(text="◀️ AI Strateg Bosh Menyusi", callback_data="ai_yt:dashboard"),
        ]
    ])
    await fast_cb_edit(query, text, reply_markup=kb)


@router.callback_query(F.data.startswith("ai:sim:"))
async def cb_ai_simulate_scenario(query: CallbackQuery):
    scenario_key = query.data.split(":")[2]

    if scenario_key == "custom_prompt":
        admin_awaiting_ai_command.add(query.from_user.id)
        await query.answer()
        await query.message.answer(
            "✍️ <b>AIga o'z savolingizni yoki 'Agar shunday qilsak...' g'oyangizni yozing:</b>\n\n"
            "Masalan:\n"
            "• <i>'Agar faqat dahshatli kinolarni joylasak, prosmotr ko'payadimi?'</i>\n"
            "• <i>'Telegram kanalimizga 10,000 odam yig'ish uchun kuniga nima qilishimiz kerak?'</i>\n\n"
            "AI barchasini tahlil qilib, sabab va oqibatlari bilan hisoblab beradi!",
            parse_mode="HTML"
        )
        return

    scenarios_map = {
        "post_volume": "Kuniga 5 ta qisqa Shorts video va 2 ta to'liq film chiqarsak, prosmotr va obunachilar o'sishi qanday bo'ladi?",
        "cliffhanger": "Har bir Shorts videoni eng hayajonli joyida to'xtatib (cliffhanger), to'liq filmni ko'rish uchun kodi bilan Telegram kanalga yo'naltirsak, natija qanday bo'ladi?",
        "timing": "Videolarni kun bo'yi emas, faqat kechki eng qizg'in soatlarda (18:00 dan 22:00 gacha) 3 ta premyera tarzida chiqarsak nima bo'ladi?",
    }
    scenario_text = scenarios_map.get(scenario_key, "Ko'proq video joylash strategiyasi")

    await query.answer("AI chuqur hisoblamoqda...", show_alert=False)
    wait_m = await query.message.answer(
        f"🔮 <i>Sun'iy intellekt ssenariyni o'ylab ko'rmoqda:</i>\n<b>'{scenario_text}'</b>\n\n<i>Algoritmlar va auditoriya konversiyasi hisoblanmoqda...</i>",
        parse_mode="HTML"
    )
    res_text = await youtube_ai.simulate_cause_and_effect(scenario_text)
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Boshqa ssenariylar", callback_data="ai:scenarios")],
        [InlineKeyboardButton(text="◀️ AI Strateg Bosh Menyusi", callback_data="ai_yt:dashboard")]
    ])
    await wait_m.edit_text(res_text, reply_markup=back_kb, parse_mode="HTML", disable_web_page_preview=True)


@router.callback_query(F.data == "ai:synergy")
async def cb_ai_synergy(query: CallbackQuery):
    """Telegram va YouTube birgalikda o'sish rejasi"""
    await query.answer("O'sish rejasi shakllantirilmoqda...", show_alert=False)
    wait_m = await query.message.answer(
        "🚀 <i>AI Telegram va YouTube kanallarining o'zaro quvur (Funnel) strategiyasini tuzmoqda...</i>",
        parse_mode="HTML"
    )
    plan_text = await youtube_ai.generate_telegram_youtube_synergy_plan()
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ AI Strateg Bosh Menyusi", callback_data="ai_yt:dashboard")]
    ])
    await wait_m.edit_text(plan_text, reply_markup=back_kb, parse_mode="HTML", disable_web_page_preview=True)


@router.callback_query(F.data == "ai:top_viral")
async def cb_ai_top_viral(query: CallbackQuery):
    """Bugungi top-3 viral film tavsiyasi"""
    recs = youtube_ai.get_top_viral_movies_recommendations()
    text = (
        "🔥 <b>BUGUNGI TOP-3 VIRAL FILM TAVSIYASI (AI HISOBLASHI)</b>\n\n"
        "AI YouTube va Telegram algoritmlarini tahlil qilib, aynan bugun eng yuqori "
        "ko'rishlar va obunachilar olib keluvchi 3 ta filmni aniqladi:\n\n"
    )
    kb_rows = []
    for idx, r in enumerate(recs, 1):
        text += (
            f"<b>{idx}. 🎬 {r['title']}</b> ({r['genre']})\n"
            f"   ├ 👁 <b>Kutilayotgan prosmotr:</b> {r['predicted_views']}\n"
            f"   ├ 👥 <b>Kutilayotgan yangi obunachilar:</b> {r['predicted_subs']}\n"
            f"   ├ 🪝 <b>Ilmoq (Hook):</b> <i>\"{r['hook']}\"</i>\n"
            f"   └ 🔢 <b>Tavsiya kodi:</b> <code>{r['code']}</code>\n\n"
        )
        kb_rows.append([
            InlineKeyboardButton(text=f"🚀 {idx}. '{r['title'][:20]}'ni chiqarish", callback_data=f"ai:post_rec:{idx-1}")
        ])

    text += "<i>Istalgan filmni bir bosishda kanal va Shorts'ga tayyorlash uchun pastdagi tugmani bosing:</i>"
    kb_rows.append([InlineKeyboardButton(text="◀️ AI Strateg Bosh Menyusi", callback_data="ai_yt:dashboard")])

    await fast_cb_edit(query, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))


@router.callback_query(F.data.startswith("ai:post_rec:"))
async def cb_ai_post_rec(query: CallbackQuery):
    """AI tavsiya qilgan filmni bir bosishda qidirib kanalga chiqarishga tayyorlash (fonda)"""
    idx_str = query.data.split(":")[2]
    recs = youtube_ai.get_top_viral_movies_recommendations()
    try:
        idx = int(idx_str)
        selected = recs[idx]
    except Exception:
        await safe_answer(query, "Xatolik!", show_alert=True)
        return
    if not query.message:
        await safe_answer(query)
        return

    _, wait_msg = await asyncio.gather(
        safe_answer(query, f"'{selected['title']}' tayyorlanmoqda..."),
        query.message.answer(
            f"🔍 AI tanlagan <b>'{selected['title']}'</b> filmining video lavhasi fonda tayyorlanmoqda...",
            parse_mode="HTML",
        ),
    )

    async def _run_ai_rec():
        clip_path = None
        try:
            found = await scraper.search_movie_for_admin(selected["search_query"])
            if not found:
                found = await scraper.search_movie_for_admin(selected["title"])

            if not found:
                await safe_edit_text(
                    wait_msg,
                    f"⚠️ '{selected['title']}' bo'yicha video topilmadi. Boshqa filmni tanlab ko'ring.",
                )
                return

            vid_id = found["video_id"]
            searched_movies_cache[vid_id] = found

            action_markup = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🚀 Kanal, Instagram va YouTubega chiqarish", callback_data=f"post_found_movie:{vid_id}")],
                [InlineKeyboardButton(text="◀️ Boshqa viral kinolar", callback_data="ai:top_viral")],
            ])

            summary_text = (
                f"🎬 <b>AI TAVSIYA QILGAN VIRAL FILM TAYYOR!</b>\n\n"
                f"📌 <b>Nomi:</b> {found['title']}\n"
                f"⏱ <b>Davomiyligi:</b> {found['duration_str']}\n"
                f"👁 <b>Kutilayotgan prosmotr:</b> <b>{selected['predicted_views']} ta</b>\n"
                f"👥 <b>Kutilayotgan yangi a'zolar:</b> <b>{selected['predicted_subs']} ta</b>\n"
                f"🪝 <b>AI Hook:</b> <i>'{selected['hook']}'</i>\n\n"
                "<i>'Kanal, Instagram va YouTubega chiqarish' tugmasini bossangiz, bot darhol Telegram, Instagram Reels va YouTube Shorts'ga joylaydi!</i>"
            )

            clip_path = await scraper.get_movie_trailer_or_clip(found["title"], found.get("url", ""), vid_id)
            if clip_path and clip_path.exists():
                await wait_msg.delete()
                await query.message.answer_video(
                    video=FSInputFile(str(clip_path)),
                    caption=summary_text,
                    reply_markup=action_markup,
                    parse_mode="HTML",
                )
            else:
                await safe_edit_text(wait_msg, summary_text, reply_markup=action_markup)
        except Exception as e:
            logger.error(f"AI post rec xatosi: {e}")
            await safe_edit_text(wait_msg, f"❌ Xatolik yuz berdi: <code>{e}</code>")
        finally:
            if clip_path:
                processor.cleanup_file(clip_path)

    spawn_bg_task(_run_ai_rec())


@router.callback_query(F.data == "ai:cmd_prompt")
async def cb_ai_cmd_prompt(query: CallbackQuery):
    """AIga erkin buyruq berish kutish holati"""
    admin_awaiting_ai_command.add(query.from_user.id)
    text = (
        "💬 <b>AI GA BUYRUQ BERISH (O'YLAB BAJARADI)</b>\n\n"
        "Menga istalgan savol, buyruq yoki strategik topshiriq yozib yuboring!\n\n"
        "Masalan:\n"
        "• <i>'Telegram kanalimda 10 mingta obunachi yig'ishimiz kerak, reja tuz'</i>\n"
        "• <i>'Bugun qaysi 3 ta kinoni qo'ysak rekka chiqadi?'</i>\n"
        "• <i>'Shorts ko'rishlarini 100K dan oshirish sirlarini ayt'</i>\n"
        "• <i>'Jon Uik 4 filmini tayyorlab ber va unga viral xeshteglar yoz'</i>\n\n"
        "AI barchasini algoritmlar va sabab-oqibat tamoyili asosida chuqur o'ylab, aniq qadamlar bilan bajaradi.\n\n"
        "<i>Chatga xabaringizni yozib yuboring:</i>"
    )
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ Bekor qilish", callback_data="ai_yt:dashboard")]
    ])
    try:
        await query.message.edit_text(text, reply_markup=back_kb, parse_mode="HTML")
    except Exception:
        pass
    await query.answer()


@router.callback_query(F.data == "ai_yt:growth_prediction")
async def cb_ai_yt_growth_prediction(query: CallbackQuery):
    """AI tahlili: qaysi video qancha prosmotr va obunachi olib keladi"""
    await query.answer("AI tahlil qilmoqda, kuting...", show_alert=False)
    if query.message:
        wait_m = await query.message.answer(
            "🔮 <i>Sun'iy intellekt (Gemini) kanalingiz ko'rsatkichlari, auditoriya va algoritmlarni tahlil qilib, qaysi video qancha prosmotr va obunachi olib kelishini hisoblamoqda...</i>",
            parse_mode="HTML"
        )
        analysis_text = await youtube_ai.generate_ai_prediction_and_growth_analysis()
        back_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Qayta hisoblash", callback_data="ai_yt:growth_prediction")],
            [InlineKeyboardButton(text="◀️ AI Strateg Paneli", callback_data="ai_yt:dashboard")]
        ])
        await wait_m.edit_text(analysis_text, reply_markup=back_kb, parse_mode="HTML", disable_web_page_preview=True)


@router.message(F.text.func(lambda t: bool(t and any(k in t.lower() for k in [
    "tahlil", "prognoz", "bashorat", "qaysi video", "prosmotr", "obunachi qoshiladi",
    "/prognoz", "/tahlil", "/predict"
]))))
async def cmd_ai_prediction_direct(message: Message):
    """Admin 'qaysi video qancha prosmotr va obunachi olib keladi' deb so'raganda to'g'ridan-to'g'ri AI tahlili"""
    if not is_admin_user(message.from_user.id):
        return

    wait_m = await message.answer(
        "🔮 <i>Sun'iy intellekt (Gemini) kanalingiz ko'rsatkichlari va algoritmlarni tahlil qilib, qaysi video qancha prosmotr va obunachi olib kelishini hisoblamoqda...</i>",
        parse_mode="HTML"
    )
    analysis_text = await youtube_ai.generate_ai_prediction_and_growth_analysis()
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Yangilash / Qayta hisoblash", callback_data="ai_yt:growth_prediction")],
        [InlineKeyboardButton(text="🧠 Boshqa AI Strategiyalari", callback_data="ai_yt:dashboard")]
    ])
    await wait_m.edit_text(analysis_text, reply_markup=back_kb, parse_mode="HTML", disable_web_page_preview=True)


@router.message(F.text.func(lambda t: bool(
    t and
    not (t.strip().lower().startswith(("/ai ", "ai ", "ai:", "ai,"))) and
    (
        t.strip().lower() in ("/ai", "/strateg", "ai", "strateg") or
        any(k in t.lower() for k in ["ai boshqaruvchi", "ai strateg", "youtube ai strateg", "ai maslahat", "ai avtopilot"])
    )
)))
async def cmd_ai_youtube_strategist(message: Message):
    """YouTube AI Strategist menyusini ochish"""
    if not is_admin_user(message.from_user.id):
        await message.answer("⚠️ <b>AI Assistent faqat Bot Administratsiyasi va Premium foydalanuvchilar uchun!</b>\n\nObuna bo'lish: /premium", parse_mode="HTML")
        return
    if not await db_manager.has_admin_permission(message.from_user.id, "can_use_ai"):
        await message.answer("⛔️ <b>Sizga AI Strateg imkoniyatlaridan foydalanishga ruxsat berilmagan!</b>\n<i>Ruxsat olish uchun Super Adminga murojaat qiling.</i>", parse_mode="HTML")
        return
    text = await youtube_ai.get_monetization_dashboard_text()
    await message.answer(text, reply_markup=get_youtube_ai_keyboard(), parse_mode="HTML")


@router.callback_query(F.data == "ai_yt:dashboard")
async def cb_ai_yt_dashboard(query: CallbackQuery):
    """AI Strategist bosh menyusiga qaytish"""
    text = await youtube_ai.get_monetization_dashboard_text()
    await fast_cb_edit(query, text, reply_markup=get_youtube_ai_keyboard())


@router.callback_query(F.data == "ai_yt:4000_hours")
async def cb_ai_yt_4000_hours(query: CallbackQuery):
    """4000 soat ko'rish strategiyasi"""
    text = await youtube_ai.get_4000_hours_strategy()
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎬 1 Soatlik Video Loyihasi", callback_data="ai_yt:long_video")],
        [InlineKeyboardButton(text="◀️ AI Strateg Paneli", callback_data="ai_yt:dashboard")]
    ])
    await fast_cb_edit(query, text, reply_markup=back_kb)


@router.callback_query(F.data == "ai_yt:1000_subs")
async def cb_ai_yt_1000_subs(query: CallbackQuery):
    """1000 obunachi funneli"""
    text = await youtube_ai.get_1000_subs_strategy()
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Shorts Ssenariylari", callback_data="ai_yt:shorts_scripts")],
        [InlineKeyboardButton(text="◀️ AI Strateg Paneli", callback_data="ai_yt:dashboard")]
    ])
    await fast_cb_edit(query, text, reply_markup=back_kb)


@router.callback_query(F.data == "ai_yt:10m_shorts")
async def cb_ai_yt_10m_shorts(query: CallbackQuery):
    """10M Shorts algoritmi"""
    text = await youtube_ai.get_10m_shorts_strategy()
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 5 Ta Viral Ssenariy", callback_data="ai_yt:shorts_scripts")],
        [InlineKeyboardButton(text="◀️ AI Strateg Paneli", callback_data="ai_yt:dashboard")]
    ])
    await fast_cb_edit(query, text, reply_markup=back_kb)


@router.callback_query(F.data == "ai_yt:long_video")
async def cb_ai_yt_long_video(query: CallbackQuery):
    """4000 soat uchun 1-2 soatlik video loyihasi"""
    long_video_text = (
        "🎬 <b>4,000 SOAT KO'RISH UCHUN TAYYOR 1 SOATLIK VIDEO LOYIHASI</b>\n\n"
        "📌 <b>Sarlavha (SEO Hook):</b>\n"
        "<code>UZBEK TILIDA ENG SARA 5 TA PREMYERA KINO (To'liq formatda bir nafasda)</code>\n\n"
        "📝 <b>Struktura va Reja:</b>\n"
        "• <b>0:00 - 0:15:</b> Kuchli kirish: <i>'Ushbu 5 ta filmni ko'rmasdan turib uxlashga yotmang! Birinchisi sizni hayratda qoldiradi!'</i>\n"
        "• <b>0:15 - 15:00:</b> 1-Kino: Gladiator 2 (Eng sara jang sahnasi va syujeti)\n"
        "• <b>15:00 - 30:00:</b> 2-Kino: Avatar 2 (Suv yo'li epik lavhalar)\n"
        "• <b>30:00 - 45:00:</b> 3-Kino: Forsaj 10 (Ekshn va poyga)\n"
        "• <b>45:00 - 60:00:</b> 4-Kino: Jon Uik 4 (Dahshatli janglar)\n\n"
        "🎯 <b>Nega bu ishlaydi:</b>\n"
        "Bunday to'plamlar kechki payt tomoshabinlar tomonidan to'liq ko'riladi. Har bir tomoshabin 40-50 daqiqa ko'rsa, atigi <b>5,000 ta tomosha</b> bilan <b>4,000 soat</b> to'liq yopiladi!\n\n"
        "💡 <i>TelePoster Pro orqali istalgan filmni qidirib, lavhalarini tayyorlab olishingiz mumkin.</i>"
    )
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ AI Strateg Paneli", callback_data="ai_yt:dashboard")]
    ])
    await fast_cb_edit(query, long_video_text, reply_markup=back_kb)


@router.callback_query(F.data == "ai_yt:shorts_scripts")
async def cb_ai_yt_shorts_scripts(query: CallbackQuery):
    """5 ta viral Shorts ssenariysi"""
    scripts_text = (
        "📝 <b>REKKA CHIQARUVCHI 5 TA VIRAL SHORTS SSENARIYSI</b>\n\n"
        "🔥 <b>1-Ssenariy: 'Oxirgi soniyadagi xiyonat'</b>\n"
        "• <b>0-2 sek:</b> Qahramon qurol o'qtalgan holda: <i>'Sen meni alday olmaysan!'</i> (Katta sariq yozuv)\n"
        "• <b>2-16 sek:</b> Eng tez va shiddatli jang lavhasi\n"
        "• <b>17-20 sek (Cliffhanger):</b> Portlash yuz berishi arafasida kadr muzlaydi: <i>'Kino kodi: 109 | Telegram: @kino_goldiz'</i>\n\n"
        "🔥 <b>2-Ssenariy: 'Hech kim kutmagan qutqaruv'</b>\n"
        "• <b>0-3 sek:</b> Qora ekranda yozuv: <i>'Bu film sizning dunyoqarashingizni o'zgartiradi...'</i>\n"
        "• <b>3-18 sek:</b> Emotsional, hayajonli musiqa fonida qahramonning qahramonligi\n"
        "• <b>18-20 sek:</b> <i>'To'liq filmni kanalimizdan topasiz (KOD: 110)'</i>\n\n"
        "🔥 <b>3-Ssenariy: 'Milyard Dollarlik qasos'</b>\n"
        "• Poyga va portlashlar, 100%+ Loop ulanishi bilan.\n\n"
        "💡 <i>Ushbu videolarni yuklash uchun bitta tugma bilan '🚀 Sinab ko'rish' yoki '🔍 Kino qidirish' dan foydalaning!</i>"
    )
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ AI Strateg Paneli", callback_data="ai_yt:dashboard")]
    ])
    await fast_cb_edit(query, scripts_text, reply_markup=back_kb)


@router.callback_query(F.data == "ai_yt:prompt_guide")
async def cb_ai_yt_prompt_guide(query: CallbackQuery):
    """AI ga topshiriq berish yo'riqnomasi"""
    guide_text = (
        "💬 <b>AI GA TOPSHIRIQ BERISH YO'RIQNOMASI</b>\n\n"
        "Siz YouTube AI assistentiga istalgan topshiriqni quyidagi formatda berishingiz mumkin:\n\n"
        "1️⃣ <code>/ai 4000 soat ko'rish uchun yangi 3 ta video mavzusi ber</code>\n"
        "2️⃣ <code>/ai Obunachilarni 1000 taga chiqarish uchun ssenariy yoz</code>\n"
        "3️⃣ <code>/ai Gladiator 2 filmi uchun rekka chiqadigan sarlavha va tavsif ber</code>\n"
        "4️⃣ <code>/set_gemini KALIT</code> — Google AI Gemini 2.5 Flash bilan cheksiz jonli rejimni yoqish.\n\n"
        "<i>Shunchaki chatga <code>/ai topshirig'ingiz</code> deb yozib yuboring!</i>"
    )
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ AI Strateg Paneli", callback_data="ai_yt:dashboard")]
    ])
    if query.message:
        await query.message.edit_text(guide_text, reply_markup=back_kb, parse_mode="HTML")
    await query.answer()


@router.message(Command("ai"))
async def cmd_ai_custom_task(message: Message):
    """Admin erkin AI topshiriq berishi"""
    if not is_admin_user(message.from_user.id):
        await message.answer("⚠️ <b>AI Assistent faqat Bot Administratsiyasi va Premium foydalanuvchilar uchun!</b>\n\nObuna bo'lish: /premium", parse_mode="HTML")
        return

    text = message.text or ""
    task = re.sub(r"^/ai\s*", "", text).strip()
    if not task:
        await cmd_ai_youtube_strategist(message)
        return

    wait_msg = await message.answer(
        f"🧠 <i>Sun'iy intellekt buyruqni chuqur o'ylab tahlil qilmoqda:</i>\n"
        f"<b>'{task[:90]}...'</b>\n\n"
        "<i>Algoritmlar, sabab-oqibat va amaliy harakatlar hisoblanmoqda...</i>",
        parse_mode="HTML"
    )
    resp = await youtube_ai.think_and_execute_admin_command(task)
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💬 Yangi buyruq berish", callback_data="ai:cmd_prompt")],
        [InlineKeyboardButton(text="🔮 \"Agar shunday qilsak...\"", callback_data="ai:scenarios")],
        [InlineKeyboardButton(text="◀️ AI Boshqaruv Paneli", callback_data="ai_yt:dashboard")]
    ])
    await wait_msg.edit_text(resp, reply_markup=back_kb, parse_mode="HTML", disable_web_page_preview=True)


@router.message(Command("set_gemini"))
async def cmd_set_gemini(message: Message):
    """Gemini API kalitini kiritish/yangilash"""
    if not is_admin_user(message.from_user.id):
        return
    text = (message.text or "").strip()
    key = re.sub(r"^/set_gemini\s*", "", text).strip()
    if not key:
        await message.answer(
            "🔑 <b>Gemini API kalitini kiritish uchun:</b>\n\n"
            "<code>/set_gemini AIzaSy...</code> deb yuboring.\n\n"
            "💡 Kalitni Google AI Studio (aistudio.google.com) yoki Google Cloud'dan bepul olishingiz mumkin.",
            parse_mode="HTML"
        )
        return

    youtube_ai.update_api_key(key)
    await message.answer("✅ <b>Gemini 2.5 Flash API kaliti muvaffaqiyatli saqlandi va faollashtirildi!</b>", parse_mode="HTML")


@router.message(Command("premium"))
async def cmd_admin_grant_premium(message: Message):
    """Adminga foydalanuvchiga premium berish yoki oddiy foydalanuvchiga premium ma'lumot berish"""
    if is_admin_user(message.from_user.id):
        text = (message.text or "").strip()
        parts = text.split()
        if len(parts) >= 2 and parts[1].isdigit():
            target_uid = int(parts[1])
            await db_manager.set_user_premium(target_uid, 1)
            await message.answer(f"✅ Foydalanuvchiga (ID: <code>{target_uid}</code>) <b>Premium VIP</b> muvaffaqiyatli berildi!", parse_mode="HTML")
            return
        else:
            await message.answer(
                "👑 <b>Foydalanuvchiga Premium berish (Admin):</b>\n\n"
                "Format: <code>/premium USER_ID</code>\n\n"
                "Masalan: <code>/premium 123456789</code>",
                parse_mode="HTML"
            )
            return

    # Oddiy foydalanuvchi /premium yuborsa
    admin_contact = getattr(settings, "ADMIN_USERNAME", "@xojiaxmad_01") or "@xojiaxmad_01"
    admin_clean = admin_contact.replace("@", "").strip()
    await message.answer(
        "💎 <b>TELEPOSTER PRO PREMIUM VIP OBUNA</b>\n\n"
        "Premium obuna bilan siz quyidagi barcha imtiyozlarga ega bo'lasiz:\n"
        "✅ Cheksiz kino qidirish (kunlik 3 ta limit yo'qoladi)\n"
        "✅ Barcha jahon premyera filmlarining maxsus lavhalari\n"
        "✅ HD formatdagi lavhalarni tezkor yuklab olish\n"
        "✅ Reklamasiz va navbatsiz VIP qidiruv\n\n"
        "💎 <b>TAVSIYA QILINADIGAN TARIFLAR:</b>\n"
        "• <b>1 oylik:</b> 15 000 so‘m\n"
        "• <b>6 oylik:</b> 75 000 so‘m\n"
        "• <b>1 yillik:</b> 120 000 so‘m\n\n"
        "💳 <b>Obunani faollashtirish uchun adminga yozing:</b>\n"
        f"👉 Administrator: {admin_contact}\n"
        f"💡 Sizning ID raqamingiz: <code>{message.from_user.id}</code> (Adminga yuboring)",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"💬 Adminga yozish ({admin_contact})", url=f"https://t.me/{admin_clean}")]
        ]),
        parse_mode="HTML"
    )


@router.callback_query(F.data == "check_subscription_status")
async def cb_check_subscription_status(query: CallbackQuery, bot: Bot):
    """Obunani qayta tekshirish tugmasi"""
    _sub_cache.pop(query.from_user.id, None)
    is_sub = await check_user_subscription(bot, query.from_user.id)
    if is_sub:
        await query.answer("✅ Obunangiz tasdiqlandi! Rahmat!", show_alert=True)
        recent_movies = await db_manager.get_recent_movies(limit=5)
        recent_text = ""
        if recent_movies:
            recent_text = "\n\n🔥 <b>Eng so'nggi qo'shilgan kinolar:</b>\n"
            for m in recent_movies:
                recent_text += f"• 🔢 <code>{m['movie_code']}</code> — <b>{m['title'][:40]}</b>\n"

        can_search, used, max_lim = await db_manager.check_user_limits(query.from_user.id)
        limit_text = f"💡 <b>Bugungi bepul limitingiz:</b> {max_lim - used}/{max_lim} ta qidiruv qoldi."

        welcome_text = (
            f"🎉 <b>Assalomu alaykum, {query.from_user.first_name}!</b>\n\n"
            f"Obunangiz muvaffaqiyatli tasdiqlandi. Barcha kinolar bazasi ochildi!\n\n"
            f"🍿 <b>Kino topish uchun:</b>\n"
            f"• Film nomini yozing (masalan: <i>Avatar, Forsaj, Gladiator</i>)\n"
            f"• Yoki kino kodini yozing (masalan: <code>101</code>){recent_text}\n\n"
            f"{limit_text}\n"
            f"💎 <i>Cheksiz qidirish va VIP imkoniyatlar uchun '💎 Premium VIP' tugmasini bosing.</i>"
        )
        if query.message:
            await query.message.answer(welcome_text, reply_markup=get_subscriber_keyboard(), parse_mode="HTML")
            try:
                await query.message.delete()
            except Exception:
                pass
    else:
        await query.answer(
            "❌ Siz hali @kino_goldiz kanalimizga a'zo bo'lmadingiz!\n\nIltimos, avval kanalga obuna bo'lib, so'ngra tekshiring.",
            show_alert=True
        )


@router.callback_query(F.data == "user_premium_info")
async def cb_user_premium_info(query: CallbackQuery):
    """Foydalanuvchi Premium VIP ma'lumotlarini olish"""
    await query.answer()
    admin_contact = getattr(settings, "ADMIN_USERNAME", "@xojiaxmad_01") or "@xojiaxmad_01"
    admin_clean = admin_contact.replace("@", "").strip()
    prem_text = (
        "💎 <b>TELEPOSTER PRO PREMIUM VIP OBUNA</b>\n\n"
        "Premium obuna bilan siz quyidagi barcha imtiyozlarga ega bo'lasiz:\n"
        "✅ Cheksiz kino qidirish (kunlik 3 ta limit yo'qoladi)\n"
        "✅ Barcha jahon premyera filmlarining maxsus lavhalari\n"
        "✅ HD formatdagi lavhalarni tezkor yuklab olish\n"
        "✅ Reklamasiz va navbatsiz VIP qidiruv\n\n"
        "💎 <b>TAVSIYA QILINADIGAN TARIFLAR:</b>\n"
        "• <b>1 oylik:</b> 15 000 so‘m\n"
        "• <b>6 oylik:</b> 75 000 so‘m\n"
        "• <b>1 yillik:</b> 120 000 so‘m\n\n"
        "💳 <b>Obunani faollashtirish uchun adminga yozing:</b>\n"
        f"👉 Administrator: {admin_contact}\n"
        f"💡 Sizning ID raqamingiz: <code>{query.from_user.id}</code> (Adminga yuboring)"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💬 Adminga yozish ({admin_contact})", url=f"https://t.me/{admin_clean}")]
    ])
    if query.message:
        await query.message.answer(prem_text, reply_markup=kb, parse_mode="HTML")


async def get_settings_text(next_info: Optional[tuple[str, str]] = None) -> str:
    """Multi-platforma sozlamalar paneli matni (Telegram, Instagram, YouTube)"""
    next_time_str, next_type = next_info or await get_next_post_info()
    hours_str = (
        "🌟 24/7 (Doimiy to'xtovsiz)" 
        if settings.is_24_7() 
        else f"{settings.ACTIVE_HOURS_START:02d}:00 dan {settings.ACTIVE_HOURS_END:02d}:00 gacha"
    )
    daily_str = "♾ Cheksiz (Limit yo'q)" if settings.is_unlimited() else f"{settings.DAILY_POST_LIMIT} ta"

    if settings.CONTENT_TYPE == "MOVIES":
        content_str = "🎥 Faqat To'liq kinolar"
    elif settings.CONTENT_TYPE == "SHORTS":
        content_str = "🎬 Faqat Qisqa videolar (Shorts)"
    else:
        content_str = "🔄 Ikkalasi aralash (To'liq kino + Shorts)"

    tg_mode_str = "🟢 AUTO (To'g'ridan-to'g'ri kanalga)" if settings.POST_MODE == "AUTO" else "🟡 REVIEW (Moderatsiya)"

    # Instagram sozlamalari holati
    ig_status = "🟢 Yoqilgan" if settings.INSTAGRAM_ENABLED else "🔴 O'chirilgan"
    ig_auto = "🟢 Faol (Shorts -> Reels)" if settings.INSTAGRAM_AUTO_POST else "⚪️ Qo'lda"
    ig_acc = f"@{settings.INSTAGRAM_USERNAME}" if settings.INSTAGRAM_USERNAME else "⚠️ Belgilanmagan"
    ig_session = "Faol ✅" if settings.INSTAGRAM_SESSION_ID else "Kirilmagan ⚠️"

    # YouTube sozlamalari holati
    yt_status = "🟢 Yoqilgan" if settings.YOUTUBE_ENABLED else "🔴 O'chirilgan"
    yt_auto = "🟢 Faol (Shorts -> YouTube)" if settings.YOUTUBE_AUTO_POST else "⚪️ Qo'lda"
    yt_channel = f"@{settings.YOUTUBE_CHANNEL_NAME}" if settings.YOUTUBE_CHANNEL_NAME else "Kinogolduz (@kino_goldiz)"
    yt_token = "Ulangan ✅" if youtube_manager.has_token() else "Ulanmagan ⚠️"

    return (
        "⚙️ <b>MULTI-PLATFORMA SOZLAMALARI VA BOSHQARUV PANELI</b>\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "📢 <b>1. TELEGRAM KANAL SOZLAMALARI:</b>\n"
        f"• <b>Kanal:</b> {settings.CHANNEL_ID}\n"
        f"• <b>Ishlash rejimi:</b> {tg_mode_str}\n"
        f"• <b>Tanlangan kontent:</b> <b>{content_str}</b>\n"
        f"• <b>Kunlik norma:</b> <b>{daily_str}</b>\n"
        f"• <b>Oraliq interval:</b> Har <b>{settings.SCRAPE_INTERVAL_MINUTES} daqiqada</b>\n"
        f"• <b>Joylash vaqti:</b> <b>{hours_str}</b>\n"
        f"• <b>Watermark:</b> {settings.WATERMARK_TEXT}\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "📸 <b>2. INSTAGRAM REELS SOZLAMALARI:</b>\n"
        f"• <b>Instagram sahifasi:</b> <b>{ig_acc}</b>\n"
        f"• <b>Modul holati:</b> <b>{ig_status}</b>\n"
        f"• <b>Avto-Reels yuklash:</b> <b>{ig_auto}</b>\n"
        f"• <b>Oraliq interval:</b> Har {settings.INSTAGRAM_INTERVAL_MINUTES} daqiqada\n"
        f"• <b>Sessiya holati:</b> {ig_session}\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "🔴 <b>3. YOUTUBE SHORTS SOZLAMALARI:</b>\n"
        f"• <b>YouTube kanali:</b> <b>{yt_channel}</b>\n"
        f"• <b>Modul holati:</b> <b>{yt_status}</b>\n"
        f"• <b>Avto-Shorts yuklash:</b> <b>{yt_auto}</b>\n"
        f"• <b>Google OAuth ulanish:</b> {yt_token}\n"
        "• <b>Video formati:</b> 9:16 Vertikal HD (1080x1920)\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"⏳ <b>Keyingi rejalashtirilgan video:</b> Soat <b>{next_time_str} da</b> ({next_type})\n\n"
        "<i>Quyidagi tugmalar orqali Telegram, Instagram yoki YouTube sozlamalariga o'ting va parametrlarni bir bosishda o'zgartiring:</i>"
    )


async def get_settings_keyboard(next_info: Optional[tuple[str, str]] = None) -> InlineKeyboardMarkup:
    """Sozlamalar asosiy menyusi tugmalari (Telegram, Instagram, YouTube)"""
    _ = next_info or await get_next_post_info()
    hours_short = "24/7 (Doimiy)" if settings.is_24_7() else f"{settings.ACTIVE_HOURS_START:02d}:00-{settings.ACTIVE_HOURS_END:02d}:00"
    daily_short = "♾ Cheksiz" if settings.is_unlimited() else f"{settings.DAILY_POST_LIMIT} ta"

    if settings.CONTENT_TYPE == "MOVIES":
        content_short = "🎥 Faqat Kino"
    elif settings.CONTENT_TYPE == "SHORTS":
        content_short = "🎬 Faqat Shorts"
    else:
        content_short = "🔄 Kino+Shorts"

    mode_btn = "Rejim: 🟢 AUTO" if settings.POST_MODE == "AUTO" else "Rejim: 🟡 REVIEW"

    ig_state = "ON ✅" if (settings.INSTAGRAM_ENABLED and settings.INSTAGRAM_AUTO_POST) else "OFF ❌"
    yt_state = "ON ✅" if (settings.YOUTUBE_ENABLED and settings.YOUTUBE_AUTO_POST) else "OFF ❌"

    buttons = [
        # 1-qator: Barcha platformalarga to'liq kirish
        [
            InlineKeyboardButton(text="📢 Telegram", callback_data="cfg:tg_menu"),
            InlineKeyboardButton(text="📸 Instagram sozlamalari", callback_data="cfg:to_instagram"),
            InlineKeyboardButton(text="🔴 YouTube sozlamalari", callback_data="cfg:to_youtube"),
        ],
        # 2-qator: Telegram sozlamalari
        [
            InlineKeyboardButton(text=f"🎯 Nechta: {daily_short}", callback_data="cfg:daily"),
            InlineKeyboardButton(text=f"🎞 Kontent: {content_short}", callback_data="cfg:content"),
        ],
        [
            InlineKeyboardButton(text=f"⏱ Oraliq: {settings.SCRAPE_INTERVAL_MINUTES} daq", callback_data="cfg:interval"),
            InlineKeyboardButton(text=f"⏰ Vaqt: {hours_short}", callback_data="cfg:hours"),
        ],
        [
            InlineKeyboardButton(text=mode_btn, callback_data="cfg:toggle_mode"),
            InlineKeyboardButton(text="📢 Kanal", callback_data="cfg:channel_help"),
        ],
        # 3-qator: Instagram va YouTube tezkor avto-post kalitlari
        [
            InlineKeyboardButton(text=f"📸 Insta Avto-Reels: {ig_state}", callback_data="cfg:toggle_ig_fast"),
            InlineKeyboardButton(text=f"🔴 YT Avto-Shorts: {yt_state}", callback_data="cfg:toggle_yt_fast"),
        ],
        # 4-qator: Keyingi video va yangilash
        [
            InlineKeyboardButton(text="⏳ Keyingi video", callback_data="cfg:show_next_time"),
            InlineKeyboardButton(text="🔄 Yangilash", callback_data="cfg:refresh"),
        ],
        # 5-qator: Tasdiqlash
        [
            InlineKeyboardButton(text="✅ Tasdiqlandi (Rejani ko'rish)", callback_data="cfg:confirm"),
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def get_settings_view() -> tuple[str, InlineKeyboardMarkup]:
    """Sozlamalar matni va tugmalarini bitta jadval so'rovi bilan tayyorlash."""
    next_info = await get_next_post_info()
    return await get_settings_text(next_info), await get_settings_keyboard(next_info)


def get_daily_keyboard() -> InlineKeyboardMarkup:
    """Kunlik postlar sonini tanlash tugmalari"""
    buttons = [
        [
            InlineKeyboardButton(text="10 ta", callback_data="set_daily:10"),
            InlineKeyboardButton(text="20 ta", callback_data="set_daily:20"),
            InlineKeyboardButton(text="30 ta", callback_data="set_daily:30"),
        ],
        [
            InlineKeyboardButton(text="40 ta", callback_data="set_daily:40"),
            InlineKeyboardButton(text="50 ta", callback_data="set_daily:50"),
            InlineKeyboardButton(text="100 ta", callback_data="set_daily:100"),
        ],
        [
            InlineKeyboardButton(text="♾ Cheksiz (Cheklovsiz / No Limit)", callback_data="set_daily:99999"),
        ],
        [
            InlineKeyboardButton(text="◀️ Orqaga", callback_data="cfg:main"),
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_content_type_keyboard() -> InlineKeyboardMarkup:
    """Kontent turini tanlash tugmalari: To'liq kino, Shorts yoki Ikkalasi"""
    buttons = [
        [
            InlineKeyboardButton(
                text="🔄 Ikkalasi aralash (Kino + Shorts)" + (" ✅" if settings.CONTENT_TYPE == "MIXED" else ""),
                callback_data="set_content:MIXED"
            ),
        ],
        [
            InlineKeyboardButton(
                text="🎥 Faqat To'liq kinolar (Premyeralar)" + (" ✅" if settings.CONTENT_TYPE == "MOVIES" else ""),
                callback_data="set_content:MOVIES"
            ),
        ],
        [
            InlineKeyboardButton(
                text="🎬 Faqat Qisqa videolar (Shorts / Reels)" + (" ✅" if settings.CONTENT_TYPE == "SHORTS" else ""),
                callback_data="set_content:SHORTS"
            ),
        ],
        [
            InlineKeyboardButton(text="◀️ Orqaga", callback_data="cfg:main"),
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_interval_keyboard() -> InlineKeyboardMarkup:
    """Vaqt oralig'ini tanlash tugmalari"""
    buttons = [
        [
            InlineKeyboardButton(text="20 daq", callback_data="set_interval:20"),
            InlineKeyboardButton(text="30 daq", callback_data="set_interval:30"),
            InlineKeyboardButton(text="45 daq", callback_data="set_interval:45"),
        ],
        [
            InlineKeyboardButton(text="48 daq (Reja)", callback_data="set_interval:48"),
            InlineKeyboardButton(text="60 daq (1 soat)", callback_data="set_interval:60"),
            InlineKeyboardButton(text="90 daq (1.5 soat)", callback_data="set_interval:90"),
        ],
        [
            InlineKeyboardButton(text="120 daq (2 soat)", callback_data="set_interval:120"),
            InlineKeyboardButton(text="180 daq (3 soat)", callback_data="set_interval:180"),
        ],
        [
            InlineKeyboardButton(text="◀️ Orqaga", callback_data="cfg:main"),
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_hours_keyboard() -> InlineKeyboardMarkup:
    """Qaysi vaqtlarda post joylashni tanlash tugmalari"""
    buttons = [
        [
            InlineKeyboardButton(text="🌟 24/7 (Tun-u kun to'xtovsiz)", callback_data="set_hours:0:24"),
        ],
        [
            InlineKeyboardButton(text="🌙 Tun va Ertalab: 01:00 - 12:00", callback_data="set_hours:1:12"),
        ],
        [
            InlineKeyboardButton(text="☀️ Kunduzi: 08:00 - 23:00", callback_data="set_hours:8:23"),
        ],
        [
            InlineKeyboardButton(text="🌅 Kun davomida: 09:00 - 21:00", callback_data="set_hours:9:21"),
        ],
        [
            InlineKeyboardButton(text="🌆 Kechki vaqt: 14:00 - 01:00", callback_data="set_hours:14:1"),
        ],
        [
            InlineKeyboardButton(text="◀️ Orqaga", callback_data="cfg:main"),
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


@router.message(F.text.lower().contains("keyingi video") | F.text.lower().contains("keyingi vd") | F.text.lower().startswith("⏳"))
async def handle_next_video_query(message: Message):
    """Keyingi video soat nechida chiqishini ko'rsatish"""
    if not is_admin_user(message.from_user.id):
        return

    next_time_str, next_type = await get_next_post_info()
    stats = await db_manager.get_today_stats()

    hours_str = "🌟 24/7 (Tun-u kun doimiy)" if settings.is_24_7() else f"{settings.ACTIVE_HOURS_START:02d}:00 dan {settings.ACTIVE_HOURS_END:02d}:00 gacha"
    daily_str = "♾ Cheksiz" if settings.is_unlimited() else f"{settings.DAILY_POST_LIMIT} ta"

    text = (
        "⏳ <b>KEYINGI VIDEO CHIQISH VAQTI:</b>\n\n"
        f"⏰ <b>Chiqish vaqti:</b> Soat <b>{next_time_str} da</b>\n"
        f"🔄 <b>Navbatdagi kontent:</b> <b>{next_type}</b>\n"
        f"⏱ <b>Oraliq interval:</b> Har <b>{settings.SCRAPE_INTERVAL_MINUTES} daqiqada</b>\n"
        f"⏰ <b>Faol vaqt oralig'i:</b> {hours_str}\n"
        f"🎯 <b>Kunlik norma:</b> {daily_str} (Bugun joylandi: {stats['total_today']} ta)\n"
        f"📢 <b>Kanal:</b> {settings.CHANNEL_ID}\n\n"
        "<i>TelePoster Pro belgilangan vaqtda YouTube'dan avtomatik tahlil qilib kanalga joylaydi!</i>"
    )
    await message.answer(text, reply_markup=get_admin_keyboard(next_time_str, user_id=message.from_user.id), parse_mode="HTML")


@router.message(F.text.lower().in_({"⚙️ sozlamalar", "sozlamalar", "settings", "/settings"}))
async def cmd_settings_info(message: Message):
    """Sozlamalar interaktiv paneli"""
    if not is_admin_user(message.from_user.id):
        return

    await message.answer(await get_settings_text(), reply_markup=await get_settings_keyboard(), parse_mode="HTML")


@router.callback_query(F.data == "cfg:main")
@router.callback_query(F.data == "cfg:refresh")
async def cb_settings_main(query: CallbackQuery):
    """Asosiy sozlamalar paneliga qaytish"""
    text, kb = await get_settings_view()
    await fast_cb_edit(query, text, reply_markup=kb)


@router.callback_query(F.data == "cfg:to_instagram")
async def cb_cfg_to_instagram(query: CallbackQuery):
    """Sozlamalardan to'g'ridan-to'g'ri Instagram sozlamalarini ochish"""
    await fast_cb_edit(
        query,
        get_instagram_dashboard_text(),
        reply_markup=get_instagram_dashboard_keyboard(),
    )


@router.callback_query(F.data == "cfg:to_youtube")
async def cb_cfg_to_youtube(query: CallbackQuery):
    """Sozlamalardan to'g'ridan-to'g'ri YouTube sozlamalarini ochish"""
    await fast_cb_edit(
        query,
        get_youtube_dashboard_text(),
        reply_markup=get_youtube_dashboard_keyboard(),
    )


@router.callback_query(F.data == "cfg:toggle_ig_fast")
async def cb_cfg_toggle_ig_fast(query: CallbackQuery):
    """Asosiy sozlamalar ekranidan Instagram avto-postni tezkor yoqish/o'chirish"""
    new_state = not (settings.INSTAGRAM_ENABLED and settings.INSTAGRAM_AUTO_POST)
    settings.update_env_variable("INSTAGRAM_ENABLED", "true" if new_state else "false")
    settings.update_env_variable("INSTAGRAM_AUTO_POST", "true" if new_state else "false")
    holat = "yoqildi ✅" if new_state else "o'chirildi 🔴"
    text, kb = await get_settings_view()
    await fast_cb_edit(query, text, reply_markup=kb, answer_text=f"Instagram avto-post {holat}")


@router.callback_query(F.data == "cfg:toggle_yt_fast")
async def cb_cfg_toggle_yt_fast(query: CallbackQuery):
    """Asosiy sozlamalar ekranidan YouTube avto-postni tezkor yoqish/o'chirish"""
    new_state = not (settings.YOUTUBE_ENABLED and settings.YOUTUBE_AUTO_POST)
    settings.update_env_variable("YOUTUBE_ENABLED", "true" if new_state else "false")
    settings.update_env_variable("YOUTUBE_AUTO_POST", "true" if new_state else "false")
    holat = "yoqildi ✅" if new_state else "o'chirildi 🔴"
    text, kb = await get_settings_view()
    await fast_cb_edit(query, text, reply_markup=kb, answer_text=f"YouTube avto-post {holat}")


@router.callback_query(F.data == "cfg:tg_menu")
async def cb_cfg_tg_menu(query: CallbackQuery):
    """Telegram kanal sozlamalari haqida ko'rsatma"""
    await query.answer("📢 Telegram sozlamalari (Nechta, Kontent, Oraliq, Vaqt, Rejim, Kanal) quyidagi tugmalar orqali boshqariladi!", show_alert=True)


@router.callback_query(F.data == "cfg:show_next_time")
async def cb_cfg_show_next_time(query: CallbackQuery):
    """Keyingi video vaqtini bosganda ko'rsatish"""
    next_time_str, next_type = await get_next_post_info()
    await query.answer(
        f"⏳ Keyingi video chiqishi:\nSoat {next_time_str} da ({next_type})",
        show_alert=True
    )


@router.callback_query(F.data == "cfg:confirm")
@router.message(F.text.lower().in_({"tasdiqlandi", "tasdiqlash", "tastiqlandi", "tastiqlash", "✅ tasdiqlandi"}))
async def handle_confirm_settings(event):
    """Sozlamalarni tasdiqlash va to'liq reja hisobotini berish"""
    user_id = event.from_user.id if hasattr(event, "from_user") and event.from_user else 0
    if not is_admin_user(user_id):
        return

    message = event.message if isinstance(event, CallbackQuery) else event

    from handlers.scheduler import global_scheduler_instance
    stats = await db_manager.get_today_stats()

    next_time_str = "Tez orada"
    if global_scheduler_instance and global_scheduler_instance.scheduler.get_job("auto_post_cycle"):
        job = global_scheduler_instance.scheduler.get_job("auto_post_cycle")
        if job and job.next_run_time:
            next_time_str = job.next_run_time.strftime("%H:%M")

    hours_str = (
        "🌟 24/7 (Tun-u kun doimiy to'xtovsiz)" 
        if settings.is_24_7() 
        else f"soat {settings.ACTIVE_HOURS_START:02d}:00 dan {settings.ACTIVE_HOURS_END:02d}:00 gacha"
    )

    now_hour = datetime.now().hour
    start_h = settings.ACTIVE_HOURS_START
    end_h = settings.ACTIVE_HOURS_END
    if not settings.is_24_7():
        is_active = (start_h <= now_hour < end_h) if start_h < end_h else (now_hour >= start_h or now_hour < end_h)
    else:
        is_active = True

    status_text = "🟢 FAOL ISHLAMOQDA (Hozir post chiqarish vaqti)" if is_active else f"🟡 TANAFFUS (Bot soat {start_h:02d}:00 da post qilishni boshlaydi)"

    if settings.CONTENT_TYPE == "MOVIES":
        content_desc = "Faqat <b>To'liq kinolar</b> premyerasi (HD afisha + anons + to'liq tomosha havolasi)"
        next_type = "🎥 To'liq kino premyerasi"
    elif settings.CONTENT_TYPE == "SHORTS":
        content_desc = "Faqat <b>Qisqa videolar</b> (Shorts / Reels + Watermark)"
        next_type = "🎬 Qisqa video (Shorts)"
    else:
        content_desc = "<b>To'liq kinolar</b> va <b>Qisqa videolar (Shorts)</b> navbatma-navbat (Aralash)"
        next_type = "🎥 To'liq kino premyerasi" if stats["movies_today"] <= stats["shorts_today"] else "🎬 Qisqa video (Shorts)"

    if settings.is_unlimited():
        daily_text = (
            "• Kunlik norma: <b>♾ Cheksiz (Cheklovsiz, to'xtovsiz yuklanadi)</b>\n"
            f"• Bugun joylangan: <b>{stats['total_today']} ta</b> "
            f"(🎥 {stats['movies_today']} ta kino, 🎬 {stats['shorts_today']} ta shorts)"
        )
    else:
        movies_target = settings.DAILY_POST_LIMIT // 2
        shorts_target = settings.DAILY_POST_LIMIT - movies_target
        daily_text = (
            f"• Kunlik norma: <b>{settings.DAILY_POST_LIMIT} ta post</b>\n"
            f"  (🎥 ~{movies_target} ta To'liq kino + 🎬 ~{shorts_target} ta Shorts)\n"
            f"• Bugun joylangan: <b>{stats['total_today']} / {settings.DAILY_POST_LIMIT} ta</b>"
        )

    report = (
        "✅ <b>SOZLAMALAR MUVAFFAQIYATLI TASDIQLANDI!</b>\n\n"
        "📋 <b>BOTNING ANIQ ISH REJASI:</b>\n\n"
        "1️⃣ <b>Nima ish qiladi?</b>\n"
        f"• YouTube'dagi eng sara va ko'p ko'rilgan kinolarni avtomatik tahlil qiladi.\n"
        f"• {content_desc}ni <b>{settings.CHANNEL_ID}</b> kanaliga avtomatik post qiladi.\n\n"
        "2️⃣ <b>Kuniga nechta kino/post chiqaradi?</b>\n"
        f"{daily_text}\n\n"
        "3️⃣ <b>Qaysi vaqtda (soatlarda) ishlaydi?</b>\n"
        f"• Har kuni <b>{hours_str}</b> oralig'ida faol ishlaydi.\n\n"
        "4️⃣ <b>Postlar har necha daqiqada chiqadi?</b>\n"
        f"• Har <b>{settings.SCRAPE_INTERVAL_MINUTES} daqiqada</b> 1 ta yangi post kanalga joylanadi.\n\n"
        "5️⃣ <b>Keyingi post aniq soat nechida chiqadi?</b>\n"
        f"• ⏰ Aniq vaqti: <b>Soat {next_time_str} da</b>\n"
        f"• 🔄 Navbatdagi kontent: <b>{next_type}</b>\n\n"
        f"🚀 <b>Hozirgi holat:</b> {status_text}"
    )

    confirm_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="⚙️ Sozlamalarni o'zgartirish", callback_data="cfg:main"),
            InlineKeyboardButton(text="📅 Cron Reja", callback_data="cfg:view_cron"),
        ]
    ])

    if isinstance(event, CallbackQuery):
        await event.message.edit_text(report, reply_markup=confirm_keyboard, parse_mode="HTML")
        await event.answer("Sozlamalar saqlandi va tasdiqlandi!")
    else:
        await message.answer(report, reply_markup=confirm_keyboard, parse_mode="HTML")


@router.callback_query(F.data == "cfg:view_cron")
async def cb_view_cron(query: CallbackQuery):
    """Cron holatini ko'rsatish"""
    from handlers.scheduler import global_scheduler_instance
    if global_scheduler_instance:
        text = await global_scheduler_instance.get_cron_status()
    else:
        text = "Cron reja faol."
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ Orqaga", callback_data="cfg:confirm")]
    ])
    await fast_cb_edit(query, text, reply_markup=back_kb)


@router.callback_query(F.data == "cfg:daily")
async def cb_settings_daily(query: CallbackQuery):
    """Kunlik nechta kino/post joylashni tanlash"""
    norma_str = "♾ Cheksiz" if settings.is_unlimited() else f"{settings.DAILY_POST_LIMIT} ta"
    text = (
        "🎯 <b>KUNIGA NECHTA KINO/POST JOYLANISHINI XOHLAYSIZ?</b>\n\n"
        f"Hozirgi norma: <b>{norma_str}</b>\n\n"
        "Quyidagi variantlardan birini tanlang yoki <code>/set_daily &lt;soni&gt;</code> deb yozing:\n"
        "<i>(Cheksiz tanlansa bot sutka davomida to'xtamasdan belgilangan oraliqda post chiqaraveradi)</i>"
    )
    await fast_cb_edit(query, text, reply_markup=get_daily_keyboard())


@router.callback_query(F.data == "cfg:content")
async def cb_settings_content(query: CallbackQuery):
    """Kontent turini tanlash menyusi"""
    text = (
        "🎞 <b>KANALGA QANDAY KONTENT JOYLANISHINI XOHLAYSIZ?</b>\n\n"
        "Quyidagi variantlardan birini tanlang:\n\n"
        "• 🔄 <b>Ikkalasi aralash:</b> To'liq kino va Shorts navbatma-navbat chiqariladi\n"
        "• 🎥 <b>Faqat To'liq kinolar:</b> Faqat to'liq film afishalari va anonslari\n"
        "• 🎬 <b>Faqat Qisqa videolar:</b> Faqat Shorts / Reels lavhalari"
    )
    await fast_cb_edit(query, text, reply_markup=get_content_type_keyboard())


@router.callback_query(F.data.startswith("set_content:"))
async def cb_apply_content(query: CallbackQuery):
    """Kontent turini o'zgartirish va saqlash"""
    c_type = query.data.split(":")[1].upper()
    settings.update_env_variable("CONTENT_TYPE", c_type)
    settings.CONTENT_TYPE = c_type
    from handlers.scheduler import global_scheduler_instance
    if global_scheduler_instance:
        global_scheduler_instance.update_content_type(c_type)

    names = {
        "MIXED": "🔄 Ikkalasi aralash (Kino + Shorts)",
        "MOVIES": "🎥 Faqat To'liq kinolar",
        "SHORTS": "🎬 Faqat Qisqa videolar (Shorts)"
    }
    text, kb = await get_settings_view()
    await fast_cb_edit(
        query,
        text,
        reply_markup=kb,
        answer_text=f"✅ Kontent turi: {names.get(c_type, c_type)}!",
        show_alert=True,
    )


@router.callback_query(F.data == "cfg:interval")
async def cb_settings_interval(query: CallbackQuery):
    """Postlar oraliq vaqtini (interval) tanlash"""
    text = (
        "⏱ <b>POSTLAR HAR NECHTA DAQIQADA KANALGA CHIQARILSIN?</b>\n\n"
        f"Hozirgi interval: <b>Har {settings.SCRAPE_INTERVAL_MINUTES} daqiqada</b>\n\n"
        "Quyidagi variantlardan birini tanlang yoki <code>/set_interval &lt;daqiqa&gt;</code> deb yozing:"
    )
    await fast_cb_edit(query, text, reply_markup=get_interval_keyboard())


@router.callback_query(F.data == "cfg:hours")
async def cb_settings_hours(query: CallbackQuery):
    """Qaysi soatlarda post chiqishini tanlash"""
    hours_str = "🌟 24/7 (Tun-u kun to'xtovsiz)" if settings.is_24_7() else f"{settings.ACTIVE_HOURS_START:02d}:00 dan {settings.ACTIVE_HOURS_END:02d}:00 gacha"
    text = (
        "⏰ <b>KUNNING QAYSI VAQTIDA (SOATLARIDA) POST CHIQARILSIN?</b>\n\n"
        f"Hozirgi faol vaqt: <b>{hours_str}</b>\n\n"
        "<i>(Masalan, '24/7' tanlansa sutka davomida tun-u kun to'xtovsiz ishlaydi)</i>\n"
        "Yoki <code>/set_hours 8 23</code> deb o'zingiz xohlagan soat oralig'ini yozing:"
    )
    await fast_cb_edit(query, text, reply_markup=get_hours_keyboard())


@router.callback_query(F.data == "cfg:toggle_mode")
async def cb_settings_toggle_mode(query: CallbackQuery):
    """AUTO va REVIEW rejimini almashtirish"""
    new_mode = "REVIEW" if settings.POST_MODE == "AUTO" else "AUTO"
    settings.update_env_variable("POST_MODE", new_mode)
    settings.POST_MODE = new_mode
    text, kb = await get_settings_view()
    await fast_cb_edit(
        query,
        text,
        reply_markup=kb,
        answer_text=f"Ishlash rejimi: {new_mode} ga o'zgartirildi!",
        show_alert=True,
    )


@router.callback_query(F.data == "cfg:channel_help")
async def cb_settings_channel_help(query: CallbackQuery):
    """Kanalni o'zgartirish bo'yicha ko'rsatma"""
    await query.answer(
        "Kanalni o'zgartirish uchun chatga /set_channel @kanalingiz deb yozing!",
        show_alert=True
    )


@router.callback_query(F.data.startswith("set_daily:"))
async def cb_apply_daily(query: CallbackQuery):
    """Kunlik sonni qo'llash"""
    val = int(query.data.split(":")[1])
    settings.update_env_variable("DAILY_POST_LIMIT", str(val))
    settings.DAILY_POST_LIMIT = val
    from handlers.scheduler import global_scheduler_instance
    if global_scheduler_instance:
        global_scheduler_instance.update_daily_limit(val)

    msg = "♾ Cheksiz (Limit yo'q)" if settings.is_unlimited() else f"{val} ta"
    text, kb = await get_settings_view()
    await fast_cb_edit(query, text, reply_markup=kb, answer_text=f"✅ Kunlik postlar normasi: {msg}!", show_alert=True)


@router.callback_query(F.data.startswith("set_interval:"))
async def cb_apply_interval(query: CallbackQuery):
    """Intervalni qo'llash"""
    val = int(query.data.split(":")[1])
    settings.update_env_variable("SCRAPE_INTERVAL_MINUTES", str(val))
    settings.SCRAPE_INTERVAL_MINUTES = val
    from handlers.scheduler import global_scheduler_instance
    if global_scheduler_instance:
        global_scheduler_instance.update_interval(val)

    text, kb = await get_settings_view()
    await fast_cb_edit(
        query,
        text,
        reply_markup=kb,
        answer_text=f"✅ Postlar oralig'i har {val} daqiqaga belgilandi!",
        show_alert=True,
    )


@router.callback_query(F.data.startswith("set_hours:"))
async def cb_apply_hours(query: CallbackQuery):
    """Faol soatlarni qo'llash"""
    parts = query.data.split(":")
    start_h = int(parts[1])
    end_h = int(parts[2])
    settings.update_env_variable("ACTIVE_HOURS_START", str(start_h))
    settings.update_env_variable("ACTIVE_HOURS_END", str(end_h))
    settings.ACTIVE_HOURS_START = start_h
    settings.ACTIVE_HOURS_END = end_h
    from handlers.scheduler import global_scheduler_instance
    if global_scheduler_instance:
        global_scheduler_instance.update_active_hours(start_h, end_h)

    msg = "🌟 24/7 (Tun-u kun to'xtovsiz)" if (start_h == 0 and end_h >= 24) else f"{start_h:02d}:00 dan {end_h:02d}:00 gacha"
    text, kb = await get_settings_view()
    await fast_cb_edit(
        query,
        text,
        reply_markup=kb,
        answer_text=f"✅ Faol vaqt oralig'i: {msg}!",
        show_alert=True,
    )


@router.message(Command("set_daily"))
async def cmd_set_daily(message: Message):
    """Kunlik postlar sonini buyruq orqali kiritish"""
    if settings.ADMIN_ID and message.from_user.id != settings.ADMIN_ID:
        return
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        await message.answer(
            "Masalan: <code>/set_daily 30</code> yoki cheksiz qilish uchun: <code>/set_daily cheksiz</code>",
            parse_mode="HTML"
        )
        return
    arg_val = args[1].lower().strip()
    if arg_val in ("cheksiz", "unlimited", "no", "limitless", "0", "9999", "99999"):
        val = 99999
        msg = "♾ <b>Cheksiz (Limit yo'q)</b>"
    elif arg_val.isdigit():
        val = int(arg_val)
        msg = f"<b>{val} ta</b>"
    else:
        await message.answer("Iltimos, son kiriting yoki 'cheksiz' deb yozing.")
        return

    settings.update_env_variable("DAILY_POST_LIMIT", str(val))
    settings.DAILY_POST_LIMIT = val
    from handlers.scheduler import global_scheduler_instance
    if global_scheduler_instance:
        global_scheduler_instance.update_daily_limit(val)
    await message.answer(f"✅ Kunlik postlar normasi {msg} qilib belgilandi!", parse_mode="HTML")


@router.message(Command("set_content"))
async def cmd_set_content(message: Message):
    """Kontent turini buyruq orqali o'zgartirish (mixed, movies, shorts)"""
    if settings.ADMIN_ID and message.from_user.id != settings.ADMIN_ID:
        return
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        await message.answer(
            "Masalan:\n"
            "• <code>/set_content mixed</code> (Kino + Shorts navbatma-navbat)\n"
            "• <code>/set_content movies</code> (Faqat to'liq kinolar)\n"
            "• <code>/set_content shorts</code> (Faqat qisqa videolar)",
            parse_mode="HTML"
        )
        return
    arg_val = args[1].lower().strip()
    if arg_val in ("movies", "movie", "kino", "to'liq", "toliq"):
        c_type = "MOVIES"
        msg = "🎥 <b>Faqat To'liq kinolar (Premyeralar)</b>"
    elif arg_val in ("shorts", "short", "qisqa", "video"):
        c_type = "SHORTS"
        msg = "🎬 <b>Faqat Qisqa videolar (Shorts / Reels)</b>"
    else:
        c_type = "MIXED"
        msg = "🔄 <b>Ikkalasi aralash (To'liq kino + Shorts)</b>"

    settings.update_env_variable("CONTENT_TYPE", c_type)
    settings.CONTENT_TYPE = c_type
    from handlers.scheduler import global_scheduler_instance
    if global_scheduler_instance:
        global_scheduler_instance.update_content_type(c_type)
    await message.answer(f"✅ Kontent turi {msg} qilib belgilandi!", parse_mode="HTML")


@router.message(Command("set_interval"))
async def cmd_set_interval(message: Message):
    """Postlar oraliq vaqtini (interval) buyruq orqali kiritish"""
    if settings.ADMIN_ID and message.from_user.id != settings.ADMIN_ID:
        return
    args = message.text.split(maxsplit=1)
    if len(args) < 2 or not args[1].isdigit():
        await message.answer("Masalan: <code>/set_interval 45</code> (har 45 daqiqada)", parse_mode="HTML")
        return
    val = int(args[1])
    settings.update_env_variable("SCRAPE_INTERVAL_MINUTES", str(val))
    settings.SCRAPE_INTERVAL_MINUTES = val
    from handlers.scheduler import global_scheduler_instance
    if global_scheduler_instance:
        global_scheduler_instance.update_interval(val)
    await message.answer(f"✅ Postlar oralig'i <b>har {val} daqiqada</b> qilib belgilandi!", parse_mode="HTML")


@router.message(Command("set_hours"))
async def cmd_set_hours(message: Message):
    """Qaysi soatlar oralig'ida post chiqishini kiritish"""
    if settings.ADMIN_ID and message.from_user.id != settings.ADMIN_ID:
        return
    import re
    raw = message.text.replace("/set_hours", "").strip()
    if "24/7" in raw or "24" in raw and not any(c.isdigit() for c in raw.replace("24", "")):
        start_h, end_h = 0, 24
    else:
        times = re.findall(r'(\d{1,2})(?::\d{2})?', raw)
        if times and len(times) == 1 and int(times[0]) == 24:
            start_h, end_h = 0, 24
        elif times and len(times) >= 2:
            start_h, end_h = int(times[0]), int(times[1])
        else:
            await message.answer(
                "Masalan: <code>/set_hours 1 12</code> yoki <code>/set_hours 01:00 dan 12:00</code>\n"
                "Yoki tun-u kun 24/7 ishlashi uchun: <code>/set_hours 24/7</code>",
                parse_mode="HTML"
            )
            return

    settings.update_env_variable("ACTIVE_HOURS_START", str(start_h))
    settings.update_env_variable("ACTIVE_HOURS_END", str(end_h))
    settings.ACTIVE_HOURS_START = start_h
    settings.ACTIVE_HOURS_END = end_h
    from handlers.scheduler import global_scheduler_instance
    if global_scheduler_instance:
        global_scheduler_instance.update_active_hours(start_h, end_h)

    msg = "🌟 24/7 (Tun-u kun to'xtovsiz)" if (start_h == 0 and end_h >= 24) else f"{start_h:02d}:00 dan {end_h:02d}:00 gacha"
    await message.answer(f"✅ Faol post chiqarish vaqti: <b>{msg}</b> qilib belgilandi!", parse_mode="HTML")


@router.message(Command("set_channel"))
async def cmd_set_channel(message: Message, bot: Bot):
    """Kanalni sozlash buyrug'i"""
    if settings.ADMIN_ID and message.from_user.id != settings.ADMIN_ID:
        return

    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        await message.answer("Iltimos: <code>/set_channel @kanalingiz</code>", parse_mode="HTML")
        return

    channel = args[1].strip()
    if "t.me/" in channel:
        channel = channel.split("t.me/")[-1].strip("/").strip()
    if channel.startswith("@"):
        channel = channel[1:]
    if not channel.startswith("-100"):
        channel = "@" + channel

    settings.update_env_variable("CHANNEL_ID", channel)
    settings.update_env_variable("WATERMARK_TEXT", channel)
    settings.CHANNEL_ID = channel
    settings.WATERMARK_TEXT = channel

    await message.answer(f"✅ Kanal saqlandi: <b>{channel}</b>", parse_mode="HTML")


@router.message(Command("set_mode"))
async def cmd_set_mode(message: Message):
    """Ishlash rejimini o'zgartirish"""
    if settings.ADMIN_ID and message.from_user.id != settings.ADMIN_ID:
        return

    args = message.text.split(maxsplit=1)
    if len(args) < 2 or args[1].upper() not in ("REVIEW", "AUTO"):
        await message.answer("Tanlang: <code>/set_mode review</code> yoki <code>/set_mode auto</code>", parse_mode="HTML")
        return

    new_mode = args[1].upper().strip()
    settings.update_env_variable("POST_MODE", new_mode)
    settings.POST_MODE = new_mode
    await message.answer(f"✅ Rejim <b>{new_mode}</b> ga o'zgardi!", parse_mode="HTML")


@router.message(Command("set_gemini"))
async def cmd_set_gemini(message: Message):
    """Gemini API kalitini saqlash"""
    if settings.ADMIN_ID and message.from_user.id != settings.ADMIN_ID:
        return

    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        await message.answer("Kiriting: <code>/set_gemini AIzaSy...</code>", parse_mode="HTML")
        return

    api_key = args[1].strip()
    settings.update_env_variable("GEMINI_API_KEY", api_key)
    settings.GEMINI_API_KEY = api_key
    ai_caption_engine.__init__()
    await message.answer("✅ Gemini API yangilandi!", parse_mode="HTML")


@router.message(Command("test_ig"))
async def cmd_test_ig(message: Message):
    """Instagram yuklashni qo'lda sinash (Bosqich 3 talabi)"""
    if settings.ADMIN_ID and message.from_user.id != settings.ADMIN_ID:
        return

    if not settings.INSTAGRAM_ENABLED:
        await message.answer(
            "⚠️ <b>Instagram moduli o'chirilgan!</b>\n\n"
            "Avval 📸 <b>Instagram</b> menyusiga kirib, modulni yoqing.",
            parse_mode="HTML"
        )
        return

    wait_msg = await message.answer("⏳ Instagram ulanishi va sinov yuklashi tekshirilmoqda...")

    # 1. Profil va ulanish holatini tekshirish
    ok_prof, prof_data = await instagram_manager.get_profile()
    if not ok_prof:
        await wait_msg.edit_text(
            f"❌ <b>Instagramga ulanib bo'lmadi:</b>\n\n<code>{prof_data}</code>",
            parse_mode="HTML"
        )
        return

    # 2. Mavjud video fayllardan bittasini topish
    test_video = None
    for f in TEMP_DIR.glob("*.mp4"):
        if f.is_file() and not f.name.startswith("reels_") and not f.name.startswith("wm_"):
            test_video = f
            break

    if test_video and test_video.exists():
        await wait_msg.edit_text(f"📤 Sinov Reels yuklanmoqda ({test_video.name})...")
        caption = "🎬 TelePoster Pro sinov Reels posti! #uzbekkino #shorts #kino #premyera"
        ok_upload, res = await instagram_manager.post_reel(test_video, caption)
        if ok_upload:
            await wait_msg.edit_text(
                f"✅ <b>Instagram Reels muvaffaqiyatli yuklandi!</b>\n\n"
                f"🔗 <b>Havola:</b> {res}\n"
                f"👤 <b>Akkaunt:</b> @{settings.INSTAGRAM_USERNAME}",
                parse_mode="HTML"
            )
        else:
            await wait_msg.edit_text(
                f"❌ <b>Reels yuklashda xatolik:</b>\n\n<code>{res}</code>",
                parse_mode="HTML"
            )
    else:
        await wait_msg.edit_text(
            f"✅ <b>Instagramga ulanish muvaffaqiyatli!</b>\n\n"
            f"👤 <b>Sahifa:</b> @{prof_data.get('username')}\n"
            f"👥 <b>Obunachilar:</b> {prof_data.get('follower_count', 0):,} ta\n\n"
            "<i>Sinov uchun video topilmadi. Avval '🎬 Qisqa video (Shorts)' tugmasini bosing yoki biron video yuboring, so'ng /test_ig ni qayta tering.</i>",
            parse_mode="HTML"
        )


@router.callback_query(F.data.startswith("approve:"))
async def cb_approve(query: CallbackQuery, bot: Bot):
    """Kanalga chiqarishni tasdiqlaganda (Video yoki Poster)"""
    video_id = query.data.split(":")[1]
    video_info = await db_manager.get_video(video_id)

    if not video_info:
        await safe_answer(query, "Ma'lumot topilmadi!", show_alert=True)
        return

    await safe_answer(query, "Kanalga chiqarilmoqda...")

    # Faylni qidirish (video yoki rasm)
    media_file = None
    is_video = False
    for f in TEMP_DIR.glob(f"*{video_id}*"):
        if f.is_file() and f.suffix != ".gitkeep":
            if f.suffix in (".mp4", ".mov", ".mkv"):
                media_file = f
                is_video = True
                break
            elif f.suffix in (".jpg", ".jpeg", ".png", ".webp"):
                media_file = f
                is_video = False

    caption = video_info.get("caption") or (query.message.caption if query.message else "")

    try:
        if is_video and media_file and media_file.exists():
            sent_msg = await bot.send_video(
                chat_id=settings.CHANNEL_ID,
                video=FSInputFile(str(media_file)),
                caption=caption,
                parse_mode="HTML"
            )
        elif media_file and media_file.exists():
            channel_markup = None
            if video_info.get("original_url"):
                channel_markup = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="▶️ Filmni to'liq tomosha qilish", url=video_info["original_url"])]
                ])
            sent_msg = await bot.send_photo(
                chat_id=settings.CHANNEL_ID,
                photo=FSInputFile(str(media_file)),
                caption=caption,
                reply_markup=channel_markup,
                parse_mode="HTML"
            )
        else:
            sent_msg = await bot.send_message(
                chat_id=settings.CHANNEL_ID,
                text=caption,
                parse_mode="HTML"
            )

        await db_manager.update_status(video_id, status="posted", channel_message_id=sent_msg.message_id)

        if query.message:
            try:
                await query.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
            await query.message.answer("✅ <b>Telegram kanalga muvaffaqiyatli joylandi!</b>", parse_mode="HTML")

        if settings.INSTAGRAM_ENABLED:
            ig_status_msg = (
                await query.message.answer("📸 <i>Instagram Reels fonda tayyorlanmoqda va yuklanmoqda...</i>", parse_mode="HTML")
                if query.message else None
            )

            async def _bg_approve_ig():
                clip_path = None
                try:
                    if is_video and media_file and media_file.exists():
                        ig_ok, ig_res = await instagram_manager.upload_reel(media_file, caption)
                        if ig_ok:
                            await db_manager.update_post(source_id=video_id, ig_posted=1, ig_media_id=str(ig_res))
                            await safe_edit_text(ig_status_msg, f"📸 <b>Instagram Reels ga ham joylandi:</b> {ig_res}")
                        else:
                            await safe_edit_text(ig_status_msg, f"⚠️ <b>Instagram Reels yuklanmadi:</b> {ig_res}")
                    elif not is_video:
                        code_match = re.search(r"KINO KODI:\s*(\d+)", caption)
                        movie_code = int(code_match.group(1)) if code_match else await db_manager.get_next_movie_code()
                        title = video_info.get("title", "Film")
                        clip_path = await scraper.get_movie_trailer_or_clip(title, video_info.get("original_url", ""), video_id)
                        if clip_path and clip_path.exists():
                            wm_text = f"KOD: {movie_code} | @kino_goldiz"
                            ig_caption = ai_caption_engine.generate_movie_reel_caption(title, movie_code=movie_code)
                            ig_ok, ig_res = await instagram_manager.upload_reel(
                                clip_path,
                                caption=ig_caption,
                                watermark_text=wm_text
                            )
                            if ig_ok:
                                await db_manager.update_post(source_id=video_id, ig_posted=1, ig_media_id=str(ig_res))
                                await safe_edit_text(
                                    ig_status_msg,
                                    f"📸 <b>Instagram Reels (Treyler KOD: {movie_code}) ga ham joylandi:</b> {ig_res}"
                                )
                            else:
                                await safe_edit_text(ig_status_msg, f"⚠️ <b>Instagram Reels yuklanmadi:</b> {ig_res}")
                        else:
                            await safe_edit_text(ig_status_msg, "⚠️ Instagram Reels uchun treyler topilmadi.")
                except Exception as e:
                    await safe_edit_text(ig_status_msg, f"⚠️ <b>Instagram xatosi:</b> {e}")
                finally:
                    if clip_path:
                        processor.cleanup_file(clip_path)
                    if media_file:
                        processor.cleanup_file(media_file)

            spawn_bg_task(_bg_approve_ig())
        elif media_file:
            processor.cleanup_file(media_file)

    except Exception as e:
        if media_file:
            processor.cleanup_file(media_file)
        if query.message:
            await query.message.answer(f"❌ Kanalga yuborishda xatolik: {e}")


@router.callback_query(F.data.startswith("reject:"))
async def cb_reject(query: CallbackQuery):
    """Postni rad etish"""
    video_id = query.data.split(":")[1]
    await db_manager.update_status(video_id, status="rejected")

    for f in TEMP_DIR.glob(f"*{video_id}*"):
        processor.cleanup_file(f)

    if query.message:
        await query.message.edit_reply_markup(reply_markup=None)
        await query.message.answer("❌ Ushbu post rad etildi va o'chirildi.")
    await query.answer("Bekor qilindi.")


@router.callback_query(F.data.startswith("regen:"))
async def cb_regenerate(query: CallbackQuery):
    """AI matnini qaytadan generatsiya qilish"""
    video_id = query.data.split(":")[1]
    video_info = await db_manager.get_video(video_id)

    if not video_info:
        await query.answer("Ma'lumot topilmadi!", show_alert=True)
        return

    await query.answer("Yangi AI matn yaratilmoqda...")
    if video_info.get("platform") == "full_movie":
        new_caption = await ai_caption_engine.generate_movie_caption(
            movie_title=video_info["title"],
            movie_url=video_info.get("original_url", "")
        )
    else:
        new_caption = await ai_caption_engine.generate_caption(
            original_title=video_info["title"],
            platform=video_info["platform"]
        )

    await db_manager.update_status(video_id, status="pending_review", caption=new_caption)

    review_text = (
        f"📝 <b>POST MATNI YANGILANDI (AI)</b>\n\n"
        f"📌 <b>Asl sarlavha:</b> {video_info['title']}\n\n"
        f"<b>Yangi AI Matni:</b>\n{new_caption}"
    )

    if query.message:
        await query.message.edit_caption(
            caption=review_text,
            reply_markup=get_review_keyboard(video_id, watch_url=video_info.get("original_url", "")),
            parse_mode="HTML"
        )


@router.message(F.text.regexp(r"(?i)^(?:kino|film|kod|#)?\s*(\d{1,5})$"))
async def handle_movie_code_search(message: Message, bot: Bot):
    """Foydalanuvchi yoki admin kino kodi (masalan: 101, #101, kino 101) yuborganida filmni topib berish va videosini chiqarish"""
    match = re.match(r"(?i)^(?:kino|film|kod|#)?\s*(\d{1,5})$", message.text.strip())
    if not match:
        return
    code = int(match.group(1))

    # Obuna tekshiruvi (Oddiy foydalanuvchilar uchun)
    if not is_admin_user(message.from_user.id):
        user_id = message.from_user.id
        await db_manager.get_or_create_user(user_id, message.from_user.username or "", message.from_user.full_name or "")
        is_sub = await check_user_subscription(message.bot, user_id)
        if not is_sub:
            await message.answer(
                get_subscription_gate_text(),
                reply_markup=get_subscription_gate_keyboard(),
                parse_mode="HTML"
            )
            return

        can_search, used, max_lim = await db_manager.check_user_limits(user_id)
        if not can_search:
            await message.answer(
                f"⚠️ <b>Bugungi bepul limitingiz tugadi ({used}/{max_lim})!</b>\n\n"
                "Kunlik 3 ta bepul qidiruv tugadi. Cheksiz kino qidirish uchun <b>Premium VIP</b> obunaga o'ting!",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="💎 Premium VIP olish", callback_data="user_premium_info")]
                ]),
                parse_mode="HTML"
            )
            return
        await db_manager.increment_user_search(user_id)

    movie = await db_manager.get_movie_by_code(code)
    if not movie:
        await message.answer(
            f"❌ <b>[{code}] raqamli kino bazadan topilmadi!</b>\n\n"
            f"Iltimos, kino kodini to'g'ri kiritganingizni tekshiring yoki {settings.CHANNEL_ID} kanalimizdagi postlarga qarang.",
            parse_mode="HTML"
        )
        return

    wait_msg = await message.answer(f"⏳ <b>[{code}] raqamli kino va uning video lavhasi tayyorlanmoqda...</b>", parse_mode="HTML")

    # To'liq ma'lumotlarni olish
    video_info = await db_manager.get_video(movie["source_id"])
    title = movie.get("title") or (video_info.get("title") if video_info else "Film")
    watch_url = video_info.get("original_url") if video_info else f"https://www.youtube.com/watch?v={movie['source_id']}"

    buttons = []
    ch_clean = settings.CHANNEL_ID.replace("@", "").strip()
    msg_id = video_info.get("channel_message_id") if video_info else None
    if ch_clean and msg_id:
        buttons.append([InlineKeyboardButton(text="🎬 Kanaldagi to'liq filmga o'tish", url=f"https://t.me/{ch_clean}/{msg_id}")])
    elif ch_clean:
        buttons.append([InlineKeyboardButton(text="📢 Rasmiy kino kanalimiz", url=f"https://t.me/{ch_clean}")])

    if watch_url:
        buttons.append([InlineKeyboardButton(text="▶️ Filmni to'liq tomosha qilish", url=watch_url)])

    markup = InlineKeyboardMarkup(inline_keyboard=buttons)

    response_text = (
        f"🎬 <b>{title}</b>\n\n"
        f"🔢 <b>KINO KODI:</b> <code>{code}</code>\n"
        f"📢 <b>Rasmiy kanalimiz:</b> {settings.CHANNEL_ID}\n\n"
        f"🍿 <i>Filmni to'liq ko'rish uchun quyidagi tugmani bosing:</i>"
    )

    clip_path = None
    try:
        clip_path = await scraper.get_movie_trailer_or_clip(title, watch_url, movie.get("source_id", ""))
        if clip_path and clip_path.exists():
            await wait_msg.delete()
            await message.answer_video(
                video=FSInputFile(str(clip_path)),
                caption=response_text,
                reply_markup=markup,
                parse_mode="HTML"
            )
        else:
            await wait_msg.edit_text(response_text, reply_markup=markup, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Video yuborishda xato: {e}")
        await wait_msg.edit_text(response_text, reply_markup=markup, parse_mode="HTML")
    finally:
        if clip_path:
            processor.cleanup_file(clip_path)


searched_movies_cache: Dict[str, Dict[str, Any]] = {}
admin_search_active_users: set = set()


@router.message(F.text.func(lambda t: bool(t and ("kino qidirish" in t.lower() or t.lower() in ("/search", "/kino_qidirish", "🔍 kino qidirish")))))
async def cmd_start_movie_search(message: Message):
    """Kino qidirish rejimini faollashtirish (Admin va barcha foydalanuvchilar uchun)"""
    if not is_admin_user(message.from_user.id):
        user_id = message.from_user.id
        await db_manager.get_or_create_user(user_id, message.from_user.username or "", message.from_user.full_name or "")
        is_sub = await check_user_subscription(message.bot, user_id)
        if not is_sub:
            await message.answer(
                get_subscription_gate_text(),
                reply_markup=get_subscription_gate_keyboard(),
                parse_mode="HTML"
            )
            return

        can_s, used, max_l = await db_manager.check_user_limits(user_id)
        rem = "Cheksiz" if max_l > 100 else f"{max_l - used} ta"
        await message.answer(
            "🔍 <b>KINO VA VIDEO LAVHALAR QIDIRUVI</b>\n\n"
            "Qidirayotgan filmingiz nomini yoki kodini yozib yuboring:\n"
            "• <i>Masalan nom bo'yicha:</i> <code>Avatar</code>, <code>Forsaj</code>, <code>Gladiator</code>, <code>Vikinglar</code>\n"
            "• <i>Yoki kod bo'yicha:</i> <code>101</code>, <code>109</code>, <code>116</code>\n\n"
            "🎬 Bot sizga filmni topadi va uning <b>qiziqarli videosini</b> chiqarib beradi!\n\n"
            f"💡 Bugungi bepul limitingiz: <b>{rem}</b> qoldi.",
            parse_mode="HTML"
        )
        return

    if not await db_manager.has_admin_permission(message.from_user.id, "can_search_movies"):
        await message.answer("⛔️ <b>Sizga kino qidirishga ruxsat berilmagan!</b>\n<i>Ruxsat olish uchun Super Adminga murojaat qiling.</i>", parse_mode="HTML")
        return

    admin_search_active_users.add(message.from_user.id)
    await message.answer(
        "🔍 <b>JAHON KINOLARI VA PREMYERALAR QIDIRUVI (ADMIN)</b>\n\n"
        "Qidirmoqchi bo'lgan filmingiz nomini yozib yuboring:\n"
        "<i>(Masalan: Avatar, Forsaj, Qasoskorlar, Gladiator, O'rgimchak odam, Titanik...)</i>\n\n"
        "⚡️ Bot ushbu filmni internetdan topib, uning videosini va lavhasini chiqarib beradi "
        "hamda bitta tugma bilan <b>Telegram kanal</b>, <b>Instagram Reels</b> va <b>YouTube Shorts</b>ga joylashga tayyorlaydi!",
        parse_mode="HTML"
    )


@router.callback_query(F.data == "search_another_movie")
async def cb_search_another_movie(query: CallbackQuery):
    """Yana boshqa kino qidirish"""
    admin_search_active_users.add(query.from_user.id)
    if query.message:
        await asyncio.gather(
            safe_answer(query),
            query.message.answer(
                "🔍 <b>Yangi film nomini yozing:</b>\n"
                "<i>(Masalan: Interstellar, Forsaj, Qasoskorlar...)</i>",
                parse_mode="HTML"
            ),
        )
    else:
        await safe_answer(query)


@router.callback_query(F.data.startswith("post_found_movie:"))
async def cb_post_found_movie(query: CallbackQuery, bot: Bot):
    """Qidiruvda topilgan filmni Telegram, Instagram va YouTubega fonda parallel chiqarish"""
    video_id = query.data.split(":", 1)[1]
    movie = searched_movies_cache.get(video_id)
    if not movie:
        await safe_answer(query, "Kino ma'lumotlari eskirgan. Qaytadan qidirib ko'ring.", show_alert=True)
        return
    if not query.message:
        await safe_answer(query)
        return

    _, status_msg = await asyncio.gather(
        safe_answer(query, "Kanal, Instagram va YouTubega joylash boshlandi..."),
        query.message.answer(
            f"🚀 <b>'{movie['title']}' KANAL, INSTAGRAM VA YOUTUBEDA JOYLANMOQDA (fonda)...</b>\n\n"
            "1️⃣ Yangi unikal kino kodi generatsiya qilinmoqda...\n"
            "2️⃣ Telegram kanalga afisha va anons joylanmoqda...\n"
            "3️⃣ Instagram Reels va YouTube Shorts parallel tayyorlanadi.\n\n"
            "<i>Paneldan bemalol foydalanishingiz mumkin, tayyor bo'lgach shu xabar yangilanadi.</i>",
            parse_mode="HTML"
        ),
    )

    async def _run_post_found():
        poster_path = None
        clip_path = None
        try:
            # 1 & 2. Kino kodi + afisha yuklash
            poster_url = movie.get("thumbnail") or f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg"
            movie_code, poster_path = await asyncio.gather(
                db_manager.get_next_movie_code(),
                scraper.download_thumbnail(poster_url, video_id),
            )

            # 3. AI tavsifi yaratish
            caption = await ai_caption_engine.generate_movie_caption(
                movie_title=movie["title"],
                duration_str=movie.get("duration_str", ""),
                movie_url=movie["url"],
                genres="Jahon kinosi, Premyera",
                rating=8.5,
                movie_code=movie_code
            )

            # 4. Telegram kanalga post chiqarish
            btn_markup = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="▶️ Filmni to'liq tomosha qilish", url=movie["url"])]
            ])
            sent_msg = None
            if poster_path and poster_path.exists():
                sent_msg = await bot.send_photo(
                    chat_id=settings.CHANNEL_ID,
                    photo=FSInputFile(str(poster_path)),
                    caption=caption,
                    reply_markup=btn_markup,
                    parse_mode="HTML"
                )
            else:
                sent_msg = await bot.send_message(
                    chat_id=settings.CHANNEL_ID,
                    text=caption,
                    reply_markup=btn_markup,
                    parse_mode="HTML"
                )

            await db_manager.add_post(
                source_id=video_id,
                title=movie["title"],
                status="done",
                tg_posted=1,
                movie_code=movie_code
            )
            if sent_msg:
                await db_manager.update_status(video_id=video_id, status="posted", channel_message_id=sent_msg.message_id)

            # 5 & 6. Instagram Reels + YouTube Shorts parallel yuklash
            ig_enabled = settings.INSTAGRAM_ENABLED
            yt_enabled = youtube_manager.has_token()
            ig_info = ""
            yt_info = ""

            if ig_enabled or yt_enabled:
                await safe_edit_text(
                    status_msg,
                    f"✅ <b>Telegram kanalga muvaffaqiyatli joylandi! (KOD: {movie_code})</b>\n\n"
                    "🎬 Endi lavha yuklanib Instagram Reels va YouTube Shorts'ga parallel chiqarilmoqda...",
                )
                clip_path = await scraper.get_movie_trailer_or_clip(movie["title"], movie["url"], video_id)
                if clip_path and clip_path.exists():
                    wm_text = f"KOD: {movie_code} | @kino_goldiz"
                    ig_caption = ai_caption_engine.generate_movie_reel_caption(movie["title"], movie_code=movie_code)

                    async def _do_ig():
                        return await instagram_manager.upload_reel(
                            clip_path,
                            caption=ig_caption,
                            watermark_text=wm_text
                        )

                    async def _do_yt():
                        return await youtube_manager.upload_short(
                            clip_path,
                            title=movie["title"],
                            movie_code=movie_code,
                            movie_title=movie["title"]
                        )

                    tasks = []
                    if ig_enabled:
                        tasks.append(("ig", _do_ig()))
                    if yt_enabled:
                        tasks.append(("yt", _do_yt()))

                    results = await asyncio.gather(*(t[1] for t in tasks), return_exceptions=True)
                    for (kind, _), res in zip(tasks, results):
                        if kind == "ig":
                            if isinstance(res, Exception):
                                ig_info = f"\n⚠️ <b>Instagram Reels xatosi:</b> {res}"
                            else:
                                ig_ok, ig_res = res
                                if ig_ok:
                                    await db_manager.update_post(source_id=video_id, ig_posted=1, ig_media_id=str(ig_res))
                                    reel_url = ig_res if ig_res.startswith("http") else f"https://www.instagram.com/reel/{ig_res}/"
                                    ig_info = f"\n📸 <b>Instagram Reels:</b> <a href=\"{reel_url}\">Reels havolasi</a>"
                                else:
                                    ig_info = f"\n⚠️ <b>Instagram Reels xatosi:</b> {ig_res}"
                        elif kind == "yt":
                            if isinstance(res, Exception):
                                logger.warning(f"YouTube Shorts yuklashda xatolik: {res}")
                                yt_info = f"\n⚠️ <b>YouTube Shorts xatosi:</b> {res}"
                            else:
                                yt_ok, yt_res = res
                                if yt_ok:
                                    yt_info = f"\n🔴 <b>YouTube Shorts:</b> <a href=\"{yt_res}\">{yt_res}</a>"
                                    try:
                                        await db_manager.update_post(source_id=video_id, yt_posted=1, yt_media_id=str(yt_res))
                                    except Exception:
                                        pass
                                else:
                                    yt_info = f"\n⚠️ <b>YouTube Shorts xatosi:</b> {yt_res}"

            network_str = "Telegram, Instagram va YouTube" if (ig_enabled and yt_enabled) else ("Telegram va Instagram" if ig_enabled else ("Telegram va YouTube" if yt_enabled else "Telegram"))
            success_text = (
                "🎉 <b>FILM MUVAFFAQIYATLI CHIQARILDI!</b>\n\n"
                f"🎬 <b>Film:</b> {movie['title']}\n"
                f"🔢 <b>KINO KODI:</b> <code>{movie_code}</code>\n"
                f"📢 <b>Telegram kanal:</b> {settings.CHANNEL_ID}"
                f"{ig_info}"
                f"{yt_info}\n\n"
                f"<i>{network_str} tarmoqlarida ham bir xil kino va bir xil kod bilan chiqdi! ✅</i>"
            )
            await safe_edit_text(status_msg, success_text, disable_web_page_preview=False)

        except Exception as e:
            logger.error(f"Topilgan kinoni joylashda xatolik: {e}", exc_info=True)
            await safe_edit_text(status_msg, f"❌ Xatolik yuz berdi: <code>{e}</code>")
        finally:
            if poster_path:
                processor.cleanup_file(poster_path)
            if clip_path:
                processor.cleanup_file(clip_path)

    spawn_bg_task(_run_post_found())


ADMIN_PERM_TITLES = {
    "can_post_movie": ("🎥 To'liq kino", "To'liq film chiqarish va anons"),
    "can_post_shorts": ("🎬 Shorts/Reels", "Qisqa video (Shorts/Reels) yuklash"),
    "can_view_stats": ("📊 Statistika", "Kanal, Instagram va YouTube statistikasi"),
    "can_manage_schedule": ("📅 Reja/Cron", "Avtomatik e'lonlar jadvali va sozlamalari"),
    "can_manage_youtube": ("🔴 YouTube", "YouTube kanali va Shorts boshqaruvi"),
    "can_manage_instagram": ("📸 Instagram", "Instagram hisobi va Reels boshqaruvi"),
    "can_use_ai": ("🧠 AI Strateg", "Gemini AI tahlil, sarlavha va prognozlar"),
    "can_search_movies": ("🔍 Kino qidirish", "Kino qidirish va bazaga kiritish"),
    "can_add_admin": ("➕ Admin qo'shish", "Yangi adminlarni qo'shish huquqi"),
}


async def get_admins_list_markup() -> tuple[str, InlineKeyboardMarkup]:
    """Super Admin uchun barcha adminlar va ularning huquqlari ro'yxatini shakllantirish (Super Admin o'zini ko'rsatmaydi)"""
    admins = await db_manager.get_all_admins()

    # Super Admin o'zini ro'yxatda ko'rsatmaydi, faqat qo'shilgan adminlarni ko'rsatadi
    other_admins = [a for a in admins if int(a["user_id"]) != int(settings.ADMIN_ID)]

    text = (
        "👑 <b>ADMINLAR BOSHQARUV PANELI</b>\n\n"
        "Hurmatli Bosh Administrator! Bu yerda siz qo'shgan barcha yordamchi administratorlar ro'yxati joylashgan.\n"
        "Ularni 👑 <b>Super Admin</b> (to'liq dostup) yoki 👤 <b>Oddiy Admin</b> (faqat kino va taklif) qilishingiz mumkin:\n\n"
        "👥 <b>Qo'shilgan administratorlar ro'yxati:</b>\n"
    )

    keyboard = []

    if not other_admins:
        text += (
            "\n<i>ℹ️ Hozircha qo'shimcha administratorlar qo'shilmagan.\n"
            "Yangi admin qo'shish uchun pastdagi '➕ Yangi admin qo'shish' tugmasini bosing.</i>\n"
        )
    else:
        for idx, adm in enumerate(other_admins, 1):
            u_id = adm["user_id"]
            role = adm.get("role", "admin")
            name = adm.get("full_name") or adm.get("username") or f"Admin {u_id}"
            username = f"@{adm['username']}" if adm.get("username") else "—"

            if role == "super_admin":
                role_label = "👑 Super Admin (To'liq dostup)"
                role_icon = "👑"
            else:
                role_label = "👤 Oddiy Admin (Faqat kino & taklif)"
                role_icon = "👤"

            exp_info = format_admin_expiration(adm)
            active_perms = sum(1 for k in ADMIN_PERM_TITLES if adm.get(k, 0) == 1)
            perms_text = f"{active_perms}/{len(ADMIN_PERM_TITLES)} ta faol" if not exp_info["is_expired"] else "⛔️ Muzlatilgan (Muddati tugagan)"

            text += (
                f"\n{idx}. {role_icon} <b>{name}</b> ({username})\n"
                f"   ├ 🆔 ID: <code>{u_id}</code>\n"
                f"   ├ 🛡 Roli: <b>{role_label}</b>\n"
                f"   ├ ⏳ Muddat: <b>{exp_info['short_badge']}</b> ({exp_info['remaining_str']})\n"
                f"   └ 🔑 Ruxsatlar: <b>{perms_text}</b>\n"
            )
            keyboard.append([
                InlineKeyboardButton(
                    text=f"⚙️ {name[:14]} ({exp_info['short_badge']}) sozlash",
                    callback_data=f"adm:edit:{u_id}"
                )
            ])

    keyboard.append([
        InlineKeyboardButton(text="➕ Yangi admin qo'shish", callback_data="adm:add"),
        InlineKeyboardButton(text="🔄 Yangilash", callback_data="adm:list")
    ])
    keyboard.append([
        InlineKeyboardButton(text="❌ Yopish", callback_data="adm:close")
    ])

    return text, InlineKeyboardMarkup(inline_keyboard=keyboard)


# Alias xavfsizlik uchun
get_admin_list_markup = get_admins_list_markup


async def get_admin_permissions_markup(target_id: int) -> tuple[str, InlineKeyboardMarkup]:
    """Tanlangan adminning huquqlari va muddatini interaktiv o'zgartirish klaviaturasi"""
    adm = await db_manager.get_admin(target_id)
    if not adm:
        return "❌ <b>Bunday administrator topilmadi!</b>", InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="◀️ Adminlar ro'yxatiga qaytish", callback_data="adm:list")]
        ])

    name = adm.get("full_name") or adm.get("username") or f"Foydalanuvchi {target_id}"
    username = f"@{adm['username']}" if adm.get("username") else "Yo'q"
    role = adm.get("role", "admin")
    created_at = adm.get("created_at", "—")

    # Faqat asosiy Bosh Administrator o'zini sozlamaydi
    if target_id == settings.ADMIN_ID:
        text = (
            f"👑 <b>ASOSIY SUPER ADMIN:</b>\n\n"
            f"👤 <b>Ism:</b> {name}\n"
            f"🆔 <b>ID:</b> <code>{target_id}</code>\n"
            f"🔗 <b>Username:</b> {username}\n\n"
            "🛡 <i>Bu loyihaning yagona asoschisi va bosh egasi. Barcha huquqlar avtomatik tarzda doimiy yoqilgan va muddati cheksiz.</i>"
        )
        return text, InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="◀️ Adminlar ro'yxatiga qaytish", callback_data="adm:list")]
        ])

    exp_info = format_admin_expiration(adm)
    role_str = "👑 Super Admin (To'liq dostup)" if role == "super_admin" else "👤 Oddiy Admin (Faqat kino & taklif)"

    text = (
        f"⚙️ <b>ADMINNI SOZLASH VA HUQUQLAR</b>\n\n"
        f"👤 <b>Admin:</b> {name}\n"
        f"🆔 <b>ID:</b> <code>{target_id}</code>\n"
        f"🔗 <b>Username:</b> {username}\n"
        f"🛡 <b>Hozirgi roli:</b> <b>{role_str}</b>\n"
        f"📅 <b>Qo'shilgan sana:</b> {created_at}\n\n"
        f"⏳ <b>ADMINLIK MUDDATI VA TARIF:</b>\n"
        f"• <b>Holati:</b> {exp_info['status_badge']}\n"
        f"• <b>Tarif turi:</b> <b>{exp_info['duration_label']}</b>\n"
        f"• <b>Qolgan vaqt:</b> <b>{exp_info['remaining_str']}</b>\n"
        f"• <b>Tugash vaqti:</b> <code>{exp_info['expires_display']}</code>\n\n"
        "⚡️ <b>1 bosishda muddat belgilash / uzaytirish:</b>\n"
        "<i>To'lov qilinganda 30 kun, 6 oy yoki 1 yilni tanlang. Kuni tugashi bilan bot uning barcha adminlik huquqlarini o'zi avtomatik to'xtatadi.</i>"
    )

    super_btn_text = "👑 Super Admin (Hozir faol) ✅" if role == "super_admin" else "👑 Super Admin qilish (Polniy dostup)"
    admin_btn_text = "👤 Oddiy Admin (Hozir faol) ✅" if role != "super_admin" else "👤 Oddiy Admin qilish (Faqat kino & taklif)"

    keyboard = [
        # 1. Tezkor rollar
        [
            InlineKeyboardButton(text=super_btn_text, callback_data=f"adm:role:{target_id}:super_admin"),
            InlineKeyboardButton(text=admin_btn_text, callback_data=f"adm:role:{target_id}:admin"),
        ],
        # 2. Muddat tugmalari (User xohlagan: 1 oy, 6 oy, 1 yil, umrbod)
        [
            InlineKeyboardButton(text="⏳ 1 oy (30 kun)", callback_data=f"adm:dur:{target_id}:30"),
            InlineKeyboardButton(text="⏳ 6 oy (180 kun)", callback_data=f"adm:dur:{target_id}:180"),
        ],
        [
            InlineKeyboardButton(text="⏳ 1 yil (365 kun)", callback_data=f"adm:dur:{target_id}:365"),
            InlineKeyboardButton(text="♾ Umrbod (Cheksiz)", callback_data=f"adm:dur:{target_id}:unlimited"),
        ],
        [
            InlineKeyboardButton(text="✍️ Qo'lda kun/soat yozish", callback_data=f"adm:dur_custom:{target_id}"),
            InlineKeyboardButton(text="⏹ Muddatni to'xtatish", callback_data=f"adm:dur:{target_id}:expire"),
        ],
    ]

    for perm_key, (short_title, _) in ADMIN_PERM_TITLES.items():
        is_active = bool(adm.get(perm_key, 0) == 1) and not exp_info["is_expired"]
        icon = "✅" if is_active else "❌"
        btn_text = f"{icon} {short_title}"
        keyboard.append([
            InlineKeyboardButton(
                text=btn_text,
                callback_data=f"adm:tog:{target_id}:{perm_key}"
            )
        ])

    keyboard.append([
        InlineKeyboardButton(text="🗑 Ushbu adminni o'chirish", callback_data=f"adm:del:{target_id}")
    ])
    keyboard.append([
        InlineKeyboardButton(text="◀️ Adminlar ro'yxatiga qaytish", callback_data="adm:list")
    ])

    return text, InlineKeyboardMarkup(inline_keyboard=keyboard)


@router.message(F.text.func(lambda t: bool(t and t.lower().strip() in ("👑 adminlar boshqaruvi", "adminlar boshqaruvi", "adminlar", "/admins", "/adminlar"))))
async def cmd_manage_admins(message: Message):
    """Super Admin uchun adminlarni boshqarish paneli"""
    if not is_super_admin(message.from_user.id):
        await message.answer("⛔️ <b>Ushbu bo'lim faqat Super Admin (Bosh Administrator) uchun ochiq!</b>", parse_mode="HTML")
        return
    text, kb = await get_admins_list_markup()
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "adm:list")
async def cb_adm_list(query: CallbackQuery):
    """Adminlar ro'yxatiga qaytish"""
    if not is_super_admin(query.from_user.id):
        await safe_answer(query, "Faqat Super Admin uchun!", show_alert=True)
        return
    text, kb = await get_admins_list_markup()
    await fast_cb_edit(query, text, reply_markup=kb)


@router.callback_query(F.data == "adm:close")
async def cb_adm_close(query: CallbackQuery):
    """Adminlar panelini yopish"""
    if not is_super_admin(query.from_user.id):
        return
    if query.message:
        await asyncio.gather(
            safe_answer(query, "Yopildi"),
            query.message.delete(),
            return_exceptions=True,
        )
    else:
        await safe_answer(query, "Yopildi")


@router.callback_query(F.data == "adm:add")
async def cb_adm_add_prompt(query: CallbackQuery):
    """Yangi admin qo'shish yo'riqnomasi va kutish holatini yoqish"""
    can_add = is_super_admin(query.from_user.id) or await db_manager.has_admin_permission(query.from_user.id, "can_add_admin")
    if not can_add:
        await safe_answer(query, "Faqat Super Admin yoki admin qo'shish huquqi bor adminlar uchun!", show_alert=True)
        return

    super_admin_awaiting_add_id.add(query.from_user.id)
    text = (
        "➕ <b>YANGI ADMIN QO'SHISH</b>\n\n"
        "Admin qo'shishning 3 xil oson yo'li bor:\n\n"
        "1️⃣ <b>Username yozish:</b>\n"
        "Ushbu chatga uning Telegram username'ini yozib yuboring (masalan: <code>@Abdulaz1z_494</code>)\n"
        "<i>(Foydalanuvchi botga kamida bir marta /start bosgan bo'lishi kerak)</i>\n\n"
        "2️⃣ <b>Xabarni uzatish (Forward):</b>\n"
        "Qo'shmoqchi bo'lgan odamingizdan biror xabarni menga shunchaki <b>Forward (uzatish)</b> qiling!\n\n"
        "3️⃣ <b>ID raqamini yozish:</b>\n"
        "Uning Telegram <b>ID raqamini</b> yozib yuboring (masalan: <code>6690170709</code>)\n"
        "Yoki buyruq shaklida: <code>/add_admin @username Ismi</code>\n\n"
        "<i>Bekor qilish uchun ro'yxatga qaytishingiz mumkin:</i>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ Bekor qilish / Ro'yxatga qaytish", callback_data="adm:list")]
    ])
    await fast_cb_edit(query, text, reply_markup=kb)


@router.callback_query(F.data.startswith("adm:edit:"))
async def cb_adm_edit(query: CallbackQuery):
    """Bitta adminning huquqlarini tahrirlash oynasini ochish"""
    if not is_super_admin(query.from_user.id):
        await safe_answer(query, "Faqat Super Admin uchun!", show_alert=True)
        return
    parts = query.data.split(":")
    if len(parts) < 3:
        return
    try:
        target_id = int(parts[2])
    except ValueError:
        await safe_answer(query, "Noto'g'ri ID!", show_alert=True)
        return
    text, kb = await get_admin_permissions_markup(target_id)
    await fast_cb_edit(query, text, reply_markup=kb)


@router.callback_query(F.data.startswith("adm:role:"))
async def cb_adm_set_role(query: CallbackQuery):
    """Admin rolini tezkor o'zgartirish: Super Admin (to'liq dostup) yoki Oddiy Admin (faqat kino & taklif)"""
    if not is_super_admin(query.from_user.id):
        await query.answer("Faqat Super Admin uchun!", show_alert=True)
        return
    parts = query.data.split(":")
    if len(parts) < 4:
        await query.answer("Xatolik!", show_alert=True)
        return
    try:
        target_id = int(parts[2])
    except ValueError:
        await query.answer("Noto'g'ri ID!", show_alert=True)
        return
    role_type = parts[3]

    if target_id == settings.ADMIN_ID:
        await query.answer("Asosiy Super Admin rolini o'zgartirib bo'lmaydi!", show_alert=True)
        return

    success = await db_manager.set_admin_role_preset(target_id, role_type)
    if not success:
        await query.answer("Xatolik yuz berdi!", show_alert=True)
        return

    await refresh_active_admin_ids()

    if role_type == "super_admin":
        await query.answer("👑 Super Admin qilindi! Barcha huquqlar (to'liq dostup) yoqildi ✅", show_alert=True)
    else:
        await query.answer("👤 Oddiy Admin qilindi! Faqat kino qo'shish va taklif huquqlari saqlandi ✅", show_alert=True)

    text, kb = await get_admin_permissions_markup(target_id)
    try:
        await query.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        pass


@router.callback_query(F.data.startswith("adm:dur:"))
async def cb_adm_set_duration(query: CallbackQuery):
    """Admin muddatini belgilash: 30 kun, 180 kun, 365 kun, cheksiz yoki to'xtatish"""
    if not is_super_admin(query.from_user.id):
        await query.answer("Faqat Super Admin uchun!", show_alert=True)
        return
    parts = query.data.split(":")
    if len(parts) < 4:
        await query.answer("Xatolik!", show_alert=True)
        return
    try:
        target_id = int(parts[2])
    except ValueError:
        await query.answer("Noto'g'ri ID!", show_alert=True)
        return
    action = parts[3]

    if target_id == settings.ADMIN_ID:
        await query.answer("Asosiy Super Admin muddati doim cheksiz!", show_alert=True)
        return

    adm = await db_manager.get_admin(target_id)
    name = adm.get("full_name") or adm.get("username") or f"Admin {target_id}" if adm else f"Admin {target_id}"

    if action == "unlimited":
        await db_manager.set_admin_duration(target_id, unlimited=True)
        await query.answer("♾ Adminlik muddati cheksiz (Umrbod) qilindi!", show_alert=True)
    elif action == "expire":
        await db_manager.expire_admin_now(target_id)
        await query.answer("⏹ Adminlik muddati to'xtatildi (Muddati tugatildi)!", show_alert=True)
        try:
            await query.bot.send_message(
                target_id,
                f"⚠️ <b>HURMATLI ADMINISTRATOR!</b>\n\n"
                f"Sizning <b>TelePoster Pro</b> platformasidagi adminlik muddatingiz to'xtatildi.\n"
                f"Barcha adminlik imkoniyatlari vaqtincha muzlatildi.\n\n"
                f"Qayta faollashtirish uchun Bosh Administratorga murojaat qiling:\n"
                f"👉 @xojiaxmad_01",
                parse_mode="HTML"
            )
        except Exception:
            pass
    elif action in ("30", "180", "365"):
        days = int(action)
        labels = {"30": "1 oylik (30 kun)", "180": "6 oylik (180 kun)", "365": "1 yillik (365 kun)"}
        lbl = labels.get(action, f"{days} kun")
        success, exp_date = await db_manager.set_admin_duration(target_id, days=days, label=lbl)

        display_exp = exp_date[:16]
        await query.answer(f"✅ {name} uchun {lbl} muddat belgilandi!\nTugash sanasi: {display_exp}", show_alert=True)

        try:
            await query.bot.send_message(
                target_id,
                f"🎉 <b>ADMINLIK MUDDATINGIZ UZAYTIRILDI!</b>\n\n"
                f"Hurmatli <b>{name}</b>! Bosh Administrator sizga <b>{lbl}</b> administratorlik muddatini belgiladi.\n\n"
                f"📅 <b>Yangi tugash sanasi:</b> <code>{display_exp}</code>\n"
                f"⚡️ <i>Botdagi barcha huquqlaringiz to'liq faol holatda. Omadli faoliyat tilaymiz! 🚀</i>",
                parse_mode="HTML"
            )
        except Exception:
            pass

    await refresh_active_admin_ids()
    text, kb = await get_admin_permissions_markup(target_id)
    try:
        await query.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        pass


@router.callback_query(F.data.startswith("adm:dur_custom:"))
async def cb_adm_dur_custom(query: CallbackQuery):
    """Admin uchun qo'lda kun yoki soat kiritish so'rovi"""
    if not is_super_admin(query.from_user.id):
        await query.answer("Faqat Super Admin uchun!", show_alert=True)
        return
    parts = query.data.split(":")
    if len(parts) < 3:
        return
    try:
        target_id = int(parts[2])
    except ValueError:
        return

    adm = await db_manager.get_admin(target_id)
    name = adm.get("full_name") or adm.get("username") or f"Admin {target_id}" if adm else f"Admin {target_id}"

    super_admin_awaiting_custom_duration[query.from_user.id] = target_id

    text = (
        f"✍️ <b>{name} (ID: <code>{target_id}</code>) UCHUN MUDDAT KIRITING:</b>\n\n"
        "Quyidagi shakllardan birida chatga yozib yuboring:\n\n"
        "• <b>Kun hisobida:</b> <code>15 kun</code>, <code>45 kun</code>, <code>10</code> yoki <code>60</code>\n"
        "• <b>Oy hisobida:</b> <code>2 oy</code>, <code>3 oy</code>\n"
        "• <b>Soat hisobida:</b> <code>12 soat</code>, <code>24 soat</code>, <code>48 soat</code>\n"
        "• <b>Yil hisobida:</b> <code>2 yil</code>\n\n"
        "<i>Bekor qilish uchun pastdagi tugmani bosing:</i>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ Bekor qilish / Ortga", callback_data=f"adm:edit:{target_id}")]
    ])
    try:
        await query.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        pass
    await query.answer()


@router.callback_query(F.data.startswith("adm:tog:"))
async def cb_adm_toggle(query: CallbackQuery):
    """Admin ruxsatini yoqish/o'chirish (checkbox)"""
    if not is_super_admin(query.from_user.id):
        await query.answer("Faqat Super Admin uchun!", show_alert=True)
        return
    parts = query.data.split(":")
    if len(parts) < 4:
        await query.answer("Xatolik!", show_alert=True)
        return
    try:
        target_id = int(parts[2])
    except ValueError:
        await query.answer("Noto'g'ri ID!", show_alert=True)
        return
    perm_key = parts[3]

    new_val = await db_manager.toggle_admin_permission(target_id, perm_key)
    if new_val is None:
        await query.answer("Ushbu admin huquqini o'zgartirib bo'lmaydi!", show_alert=True)
        return

    perm_title = ADMIN_PERM_TITLES.get(perm_key, (perm_key, perm_key))[0]
    status_str = "yoqildi ✅" if new_val == 1 else "o'chirildi ❌"
    text, kb = await get_admin_permissions_markup(target_id)
    await fast_cb_edit(query, text, reply_markup=kb, answer_text=f"{perm_title}: {status_str}")


@router.callback_query(F.data.startswith("adm:del:"))
async def cb_adm_del_ask(query: CallbackQuery):
    """Adminni o'chirishdan oldin tasdiqlash so'rash"""
    if not is_super_admin(query.from_user.id):
        await safe_answer(query, "Faqat Super Admin uchun!", show_alert=True)
        return
    parts = query.data.split(":")
    if len(parts) < 3:
        return
    try:
        target_id = int(parts[2])
    except ValueError:
        await safe_answer(query, "Noto'g'ri ID!", show_alert=True)
        return
    adm = await db_manager.get_admin(target_id)
    name = adm.get("full_name") or adm.get("username") or f"Admin {target_id}" if adm else f"Admin {target_id}"

    text = (
        f"⚠️ <b>ADMINNI O'CHIRISHNI TASDIQLANG:</b>\n\n"
        f"Haqiqatan ham <b>{name}</b> (ID: <code>{target_id}</code>) ni administratorlikdan olib tashlamoqchimisiz?\n\n"
        f"<i>U botning admin bo'limlariga kirish huquqini yo'qotadi.</i>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Ha, adminlikdan o'chirilsin", callback_data=f"adm:del_confirm:{target_id}")],
        [InlineKeyboardButton(text="◀️ Yo'q, bekor qilish", callback_data=f"adm:edit:{target_id}")]
    ])
    await fast_cb_edit(query, text, reply_markup=kb)


@router.callback_query(F.data.startswith("adm:del_confirm:"))
async def cb_adm_del_confirm(query: CallbackQuery):
    """Adminni o'chirishni tasdiqlash va bazadan olib tashlash"""
    if not is_super_admin(query.from_user.id):
        await safe_answer(query, "Faqat Super Admin uchun!", show_alert=True)
        return
    parts = query.data.split(":")
    if len(parts) < 3:
        return
    try:
        target_id = int(parts[2])
    except ValueError:
        await safe_answer(query, "Noto'g'ri ID!", show_alert=True)
        return

    success = await db_manager.remove_admin(target_id)
    await refresh_active_admin_ids()

    ans = "Admin muvaffaqiyatli o'chirildi! 🗑" if success else "Adminni o'chirib bo'lmadi (yoki u Super Admin)!"
    text, kb = await get_admins_list_markup()
    await fast_cb_edit(query, text, reply_markup=kb, answer_text=ans, show_alert=True)


@router.message(Command("add_admin"))
async def cmd_add_admin_command(message: Message):
    """Super Admin orqali yangi admin qo'shish buyrug'i: /add_admin <id yoki @username> [Ismi]"""
    if not is_super_admin(message.from_user.id):
        return
    parts = (message.text or "").strip().split(maxsplit=2)
    if len(parts) < 2:
        await message.answer(
            "ℹ️ <b>Admin qo'shish formati:</b>\n"
            "<code>/add_admin USER_ID yoki @USERNAME [Ismi]</code>\n\n"
            "Masalan:\n"
            "<code>/add_admin @Abdulaz1z_494 Azizbek</code>\n"
            "<code>/add_admin 6690170709 Azizbek</code>",
            parse_mode="HTML"
        )
        return

    raw_target = parts[1].strip()
    custom_name = parts[2].strip() if len(parts) > 2 else ""

    target_id: Optional[int] = None
    target_username = ""
    target_name = custom_name

    if raw_target.isdigit():
        target_id = int(raw_target)
        u_db = await db_manager.get_or_create_user(target_id)
        target_username = u_db.get("username") or ""
        if not target_name:
            target_name = u_db.get("full_name") or f"Admin {target_id}"
    else:
        clean_user = raw_target.replace("@", "").strip()
        found = await db_manager.get_user_by_username(clean_user)
        if found:
            target_id = int(found["user_id"])
            target_username = found.get("username") or clean_user
            if not target_name:
                target_name = found.get("full_name") or f"Admin @{clean_user}"
        else:
            try:
                chat = await message.bot.get_chat(f"@{clean_user}")
                if chat and chat.id:
                    target_id = chat.id
                    target_username = chat.username or clean_user
                    if not target_name:
                        target_name = chat.full_name or chat.title or f"Admin @{clean_user}"
            except Exception:
                pass

    if not target_id:
        clean_user = raw_target.replace("@", "").strip()
        await message.answer(
            f"❌ <b>'{raw_target}' foydalanuvchisi bot xotirasida topilmadi!</b>\n\n"
            "Foydalanuvchi botga kamida bir marta <b>/start</b> bosgan bo'lishi kerak, yoki uning raqamli ID sini yozing (masalan: <code>/add_admin 6690170709</code>).",
            parse_mode="HTML"
        )
        return

    if is_super_admin(target_id):
        await message.answer("👑 <b>Bu sizning o'z hisobingiz (Super Admin)!</b>", parse_mode="HTML")
        return

    await db_manager.add_admin(
        user_id=target_id,
        username=target_username,
        full_name=target_name or f"Admin {target_id}",
        role="admin",
        added_by=message.from_user.id
    )
    await refresh_active_admin_ids()

    text, kb = await get_admin_permissions_markup(target_id)
    await message.answer(
        f"✅ <b>Admin muvaffaqiyatli qo'shildi!</b>\n\n"
        f"👤 <b>Ism:</b> {target_name}\n"
        f"🆔 <b>ID:</b> <code>{target_id}</code>\n"
        f"🔗 <b>Username:</b> @{target_username if target_username else 'mavjud emas'}\n\n"
        "⚡️ <b>Ushbu adminga darhol rol belgilashingiz mumkin:</b>\n"
        "• 👑 <b>Super Admin:</b> Barcha 9 ta huquq (to'liq dostup, admin qo'shish, AI, statistika)\n"
        "• 👤 <b>Oddiy Admin:</b> Faqat kinolarni qo'shish va odamlarni taklif qilish\n\n"
        f"{text}",
        reply_markup=kb,
        parse_mode="HTML"
    )


@router.message(Command("del_admin"))
async def cmd_del_admin_command(message: Message):
    """Super Admin orqali adminni o'chirish buyrug'i: /del_admin <id>"""
    if not is_super_admin(message.from_user.id):
        return
    parts = (message.text or "").strip().split()
    if len(parts) < 2:
        await message.answer("ℹ️ <b>Format:</b> <code>/del_admin USER_ID</code>", parse_mode="HTML")
        return
    try:
        del_id = int(parts[1])
    except ValueError:
        await message.answer("❌ <b>Xatolik:</b> USER_ID faqat raqamlardan iborat bo'lishi kerak!", parse_mode="HTML")
        return

    success = await db_manager.remove_admin(del_id)
    await refresh_active_admin_ids()
    if success:
        await message.answer(f"✅ Admin <code>{del_id}</code> muvaffaqiyatli o'chirildi! 🗑", parse_mode="HTML")
    else:
        await message.answer(f"❌ Admin <code>{del_id}</code> topilmadi yoki u Super Admin!", parse_mode="HTML")


@router.message(F.func(lambda m: bool(
    m.from_user and is_super_admin(m.from_user.id) and m.from_user.id in super_admin_awaiting_custom_duration
)))
async def handle_super_admin_custom_duration_input(message: Message):
    """Super Admin maxsus muddat (kun/soat/oy) kiritganida"""
    target_id = super_admin_awaiting_custom_duration.pop(message.from_user.id, None)
    if not target_id:
        return

    raw_text = (message.text or "").strip()
    low_text = raw_text.lower()

    if low_text in ("bekor qilish", "cancel", "/cancel", "ortga", "◀️ bekor qilish / ortga"):
        text, kb = await get_admin_permissions_markup(target_id)
        await message.answer(f"🔙 <b>Muddat kiritish bekor qilindi.</b>\n\n{text}", reply_markup=kb, parse_mode="HTML")
        return

    days: Optional[int] = None
    hours: Optional[int] = None
    label: str = ""

    # 1. Soat tahlili (masalan: 12 soat, 24 soat, 12h)
    hour_match = re.search(r"(\d+)\s*(?:soat|h|hour)", low_text)
    if hour_match:
        hours = int(hour_match.group(1))
        label = f"{hours} soatlik"

    # 2. Oy tahlili (masalan: 2 oy, 3 oy, 1 oy)
    month_match = re.search(r"(\d+)\s*(?:oy|month)", low_text)
    if month_match and not hours:
        months = int(month_match.group(1))
        days = months * 30
        label = f"{months} oylik ({days} kun)"

    # 3. Yil tahlili (masalan: 1 yil, 2 yil)
    year_match = re.search(r"(\d+)\s*(?:yil|year)", low_text)
    if year_match and not hours and not days:
        years = int(year_match.group(1))
        days = years * 365
        label = f"{years} yillik ({days} kun)"

    # 4. Kun tahlili yoki oddiy raqam (masalan: 15 kun, 45 kun, yoki shunchaki 15)
    if not hours and not days:
        day_match = re.search(r"(\d+)\s*(?:kun|day)?", low_text)
        if day_match:
            days = int(day_match.group(1))
            label = f"{days} kunlik"

    if not days and not hours:
        super_admin_awaiting_custom_duration[message.from_user.id] = target_id
        await message.answer(
            "⚠️ <b>Noto'g'ri format!</b>\n\n"
            "Iltimos, muddatni quyidagicha yozing:\n"
            "• <code>15 kun</code>\n"
            "• <code>24 soat</code>\n"
            "• <code>2 oy</code>\n\n"
            "Bekor qilish uchun 'Bekor qilish' deb yozing.",
            parse_mode="HTML"
        )
        return

    success, exp_date = await db_manager.set_admin_duration(target_id, days=days, hours=hours, label=label)
    await refresh_active_admin_ids()

    adm = await db_manager.get_admin(target_id)
    name = adm.get("full_name") or adm.get("username") or f"Admin {target_id}" if adm else f"Admin {target_id}"
    display_exp = exp_date[:16]

    # Adminga xabar yuborish
    try:
        await message.bot.send_message(
            target_id,
            f"🎉 <b>ADMINLIK MUDDATINGIZ UZAYTIRILDI!</b>\n\n"
            f"Hurmatli <b>{name}</b>! Bosh Administrator sizga <b>{label}</b> administratorlik muddatini belgiladi.\n\n"
            f"📅 <b>Yangi tugash sanasi:</b> <code>{display_exp}</code>\n"
            f"⚡️ <i>Botdagi barcha huquqlaringiz to'liq faol holatda. Omadli faoliyat tilaymiz! 🚀</i>",
            parse_mode="HTML"
        )
    except Exception:
        pass

    text, kb = await get_admin_permissions_markup(target_id)
    await message.answer(
        f"✅ <b>{name} uchun {label} muddat muvaffaqiyatli belgilandi!</b>\n"
        f"📅 <b>Tugash vaqti:</b> <code>{display_exp}</code>\n\n"
        f"{text}",
        reply_markup=kb,
        parse_mode="HTML"
    )


@router.message(F.func(lambda m: bool(
    m.from_user and is_admin_user(m.from_user.id) and m.from_user.id in super_admin_awaiting_add_id
)))
async def handle_super_admin_add_input(message: Message):
    """Admin yangi admin qo'shish rejimida xabar yuborganida (ID, @username yoki Forward)"""
    can_add = is_super_admin(message.from_user.id) or await db_manager.has_admin_permission(message.from_user.id, "can_add_admin")
    if not can_add:
        super_admin_awaiting_add_id.discard(message.from_user.id)
        await message.answer("⛔️ <b>Sizga yangi admin qo'shishga ruxsat berilmagan!</b>\n<i>Faqat Super Admin yoki maxsus ruxsat berilgan adminlar qo'sha oladi.</i>", parse_mode="HTML")
        return

    raw_text = (message.text or "").strip()
    low_text = raw_text.lower()

    # 1. Bekor qilish yoki asosiy menyu tugmalari bosilgan bo'lsa
    menu_actions = {
        "◀️ bekor qilish / ro'yxatga qaytish": "cancel",
        "bekor qilish": "cancel",
        "👑 adminlar boshqaruvi": "admin_panel",
        "/admin": "admin_panel",
        "⚙️ sozlamalar": "settings",
        "sozlamalar": "settings",
        "settings": "settings",
        "/settings": "settings",
        "🔍 kino qidirish": "search",
        "/search": "search",
        "🧠 ai boshqaruvchi & strateg": "ai",
        "🧠 youtube ai strateg": "ai",
        "/ai": "ai",
        "📊 statistika": "stats",
        "statistika": "stats",
        "/stats": "stats",
        "📅 cron reja": "cron",
        "/cron": "cron",
        "🎬 qisqa video (shorts)": "shorts",
        "🎥 to'liq kino": "movie",
        "📸 instagram": "instagram",
        "🔴 youtube": "youtube",
        "⏳ keyingi video": "next",
        "/start": "start",
    }

    if low_text in menu_actions:
        super_admin_awaiting_add_id.discard(message.from_user.id)
        action = menu_actions[low_text]
        if action == "cancel":
            text, kb = await get_admin_list_markup()
            await message.answer(f"🔙 <b>Admin qo'shish bekor qilindi.</b>\n\n{text}", reply_markup=kb, parse_mode="HTML")
            return
        if action == "admin_panel":
            await cmd_manage_admins(message)
            return
        if action == "settings":
            await cmd_settings_info(message)
            return
        if action == "search":
            await cmd_search_movie(message)
            return
        if action == "ai":
            await cmd_ai_youtube_strategist(message)
            return
        if action == "stats":
            await cmd_stats(message)
            return
        if action == "cron":
            await cmd_cron_schedule(message)
            return
        if action == "shorts":
            await handle_post_short(message, message.bot)
            return
        if action == "movie":
            await handle_post_movie(message, message.bot)
            return
        if action == "instagram":
            await cmd_instagram(message)
            return
        if action == "youtube":
            await cmd_youtube(message)
            return
        if action == "next":
            await cmd_next_video(message)
            return
        if action == "start":
            await cmd_start(message)
            return

    target_id: Optional[int] = None
    target_username: str = ""
    target_name: str = ""

    # 2. Xabar Forward qilingan bo'lsa
    if message.forward_from:
        target_id = message.forward_from.id
        target_username = message.forward_from.username or ""
        target_name = message.forward_from.full_name or f"Admin {target_id}"
    elif message.forward_sender_name:
        await message.answer(
            "⚠️ <b>Ushbu foydalanuvchining shaxsiy sozlamalarida xabarlarni uzatish (Forward) maxfiyligi yoqilgan.</b>\n\n"
            "Telegram uning ID raqamini yashirganligi sababli, iltimos:\n"
            "• Uning Telegram <b>username</b>'ini yozib yuboring (masalan: <code>@username</code>)\n"
            "• Yoki uning raqamli <b>Telegram ID sini</b> yozing (masalan: <code>123456789</code>).\n\n"
            "<i>(Foydalanuvchi botga kamida bir marta /start bosgan bo'lsa, username orqali darhol topiladi!)</i>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="◀️ Bekor qilish / Ro'yxatga qaytish", callback_data="adm:list")]
            ]),
            parse_mode="HTML"
        )
        return

    # 3. Agar to'g'ridan-to'g'ri raqamli ID kiritilgan bo'lsa (masalan: 6690170709 yoki id: 6690170709)
    if not target_id and raw_text:
        digits_only = re.sub(r"\D", "", raw_text)
        if raw_text.strip().isdigit() or (digits_only and 6 <= len(digits_only) <= 12 and "id" in low_text):
            target_id = int(digits_only)
            u_db = await db_manager.get_or_create_user(target_id)
            target_username = (u_db.get("username") or "").strip()
            target_name = (u_db.get("full_name") or f"Admin {target_id}").strip()

    # 4. Agar username kiritilgan bo'lsa (masalan: @Abdulaz1z_494 yoki Abdulaz1z_494)
    if not target_id and raw_text:
        clean_user = raw_text.replace("@", "").strip()
        found_user = await db_manager.get_user_by_username(clean_user)
        if found_user:
            target_id = int(found_user["user_id"])
            target_username = found_user.get("username") or clean_user
            target_name = found_user.get("full_name") or f"Admin @{target_username}"
        else:
            try:
                chat_info = await message.bot.get_chat(f"@{clean_user}")
                if chat_info and chat_info.id:
                    target_id = chat_info.id
                    target_username = chat_info.username or clean_user
                    target_name = chat_info.full_name or chat_info.title or f"Admin @{clean_user}"
            except Exception:
                pass

    # Agar topilmagan bo'lsa
    if not target_id:
        clean_user = raw_text.replace("@", "").strip()
        bot_info = await message.bot.get_me()
        bot_handle = f"@{bot_info.username}" if bot_info.username else "botimiz"
        await message.answer(
            f"⚠️ <b>'@{clean_user}' foydalanuvchisi bot xotirasida topilmadi!</b>\n\n"
            "Telegram xavfsizlik qoidalariga ko'ra, bot username orqali yangi adminni aniqlashi uchun quyidagilardan biri bajarilishi kerak:\n\n"
            f"1️⃣ <b>Foydalanuvchi botga /start bosgan bo'lishi kerak:</b>\n"
            f"Do'stingizga {bot_handle} ga kirib bitta <b>/start</b> bosishini ayting. Shundan so'ng uning username'ini yozsangiz, bot uni darhol topadi!\n\n"
            "2️⃣ <b>Yoki xabarini Forward qiling:</b>\n"
            "Undan kelgan biror xabarni ushbu chatga menga shunchaki uzating (forward qiling).\n\n"
            "3️⃣ <b>Yoki uning raqamli ID sini yozing:</b>\n"
            "Uning Telegram ID raqamini yozib yuboring (masalan: <code>6690170709</code>).\n\n"
            "<i>(Foydalanuvchi o'z ID sini botimizdagi '📊 Mening hisobim' tugmasidan ko'ra oladi)</i>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="◀️ Bekor qilish / Ro'yxatga qaytish", callback_data="adm:list")]
            ]),
            parse_mode="HTML"
        )
        return

    # Super Admin o'zini qo'shishga urinsa
    if is_super_admin(target_id):
        super_admin_awaiting_add_id.discard(message.from_user.id)
        await message.answer("👑 <b>Bu sizning o'z hisobingiz (Super Admin)!</b>\nBarcha huquqlar sizda allaqachon to'liq yoqilgan.", parse_mode="HTML")
        return

    # Foydalanuvchi muvaffaqiyatli aniqlandi - bazaga admin qilib qo'shamiz
    super_admin_awaiting_add_id.discard(message.from_user.id)
    await db_manager.add_admin(
        user_id=target_id,
        username=target_username,
        full_name=target_name,
        role="admin",
        added_by=message.from_user.id
    )
    await refresh_active_admin_ids()

    u_disp = f"@{target_username}" if target_username else "mavjud emas"
    text, kb = await get_admin_permissions_markup(target_id)
    await message.answer(
        f"🎉 <b>YANGI ADMIN MUVAFFAQIYATLI QO'SHILDI!</b>\n\n"
        f"👤 <b>Ism:</b> {target_name}\n"
        f"🆔 <b>Telegram ID:</b> <code>{target_id}</code>\n"
        f"🔗 <b>Username:</b> <b>{u_disp}</b>\n\n"
        "⚡️ <b>Ushbu adminga darhol rol belgilashingiz mumkin:</b>\n"
        "• 👑 <b>Super Admin:</b> Barcha 9 ta huquq (to'liq dostup, admin qo'shish, AI, statistika)\n"
        "• 👤 <b>Oddiy Admin:</b> Faqat kinolarni qo'shish va odamlarni taklif qilish\n\n"
        f"{text}",
        reply_markup=kb,
        parse_mode="HTML"
    )


@router.message(F.text.func(lambda t: bool(t and t.lower().strip() in ("ℹ️ bot haqida", "bot haqida", "/about", "/info"))))
async def cmd_bot_about(message: Message):
    """Bot haqida to'liq ma'lumot (Kim yaratgan, nima qiladi, qanday ishlatiladi)"""
    text = (
        "🤖 <b>TelePoster Pro & Kino Gold Platformasi</b>\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "👑 <b>LOYIHA VA MUALLIF:</b>\n"
        "• <b>Asoschi va Rahbar:</b> 👑 <b>Kino Gold / Xojiaxmad</b>\n"
        "• <b>Loyiha maqsadi:</b> Dunyo va o'zbek kino premyeralarini, qiziqarli videolarni eng qulay formatda yetkazib berish.\n"
        "• <b>Sun'iy intellekt (AI):</b> Google Gemini AI 3.8 Flash integratsiyasi.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "🎯 <b>BOT NIMA ISH QILADI?</b>\n"
        "1️⃣ <b>Aqlli kino qidiruv:</b> Film nomi yoki maxsus kod (masalan: <code>101</code>) orqali to'liq filmni va uning qiziqarli lavhasini bir zumda topib beradi.\n"
        "2️⃣ <b>Multi-Platforma:</b> Telegram kanal (<b>@kino_goldiz</b>), Instagram Reels (<b>@kinogoldus</b>) va YouTube Shorts (<b>@kino_goldiz</b>) tarmoqlariga avtomatik qiziqarli videolar chiqaradi.\n"
        "3️⃣ <b>Maxsus video lavhalar:</b> Har bir filmning eng hayajonli epizodini tayyorlab beradi.\n"
        "4️⃣ <b>🎬 AI Kino Buyurtma:</b> O'zingiz ko'rmoqchi bo'lgan kino yoki videoni buyurtma qiling, AI va administratorlar uni kanalga joylaydi!\n"
        "5️⃣ <b>Doimiy yangilanish:</b> Har kuni sara kinolar bazaga qo'shib boriladi.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "🍿 <b>SIZ NIMA QILISHINGIZ MUMKIN?</b>\n"
        "• Film kodini chatga yozing (masalan: <code>101</code>, <code>105</code>, <code>112</code>)\n"
        "• Film nomini yozing (masalan: <i>Forsaj, Avatar, Gladiator</i>)\n"
        "• <b>'🎬 AI Kino Buyurtma'</b> orqali o'zingiz xohlagan filmni so'rang\n"
        "• <b>'🔥 So'nggi kinolar'</b> tugmasi orqali yangi filmlarni ko'ring\n"
        "• <b>'💎 Premium VIP'</b> orqali kunlik cheklovlarsiz qidiring"
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📢 Telegram Kanal", url="https://t.me/kino_goldiz"),
            InlineKeyboardButton(text="📸 Instagram", url="https://instagram.com/kinogoldus"),
        ],
        [
            InlineKeyboardButton(text="🔴 YouTube Kanal", url="https://youtube.com/@kino_goldiz"),
        ]
    ])
    await message.answer(text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True)


@router.message(F.text.func(lambda t: bool(t and t.lower().strip() in ("🌐 bizning tarmoqlar", "bizning tarmoqlar", "/channels", "/social"))))
async def cmd_our_socials(message: Message):
    """Rasmiy ijtimoiy tarmoqlar havolalari"""
    text = (
        "🌐 <b>KINO GOLD RASMIY SAHIFALARI:</b>\n\n"
        "Bizning barcha tarmoqlarimizga a'zo bo'ling va eng yangi filmlar premyeralarini o'tkazib yubormang:\n\n"
        "📢 <b>Telegram kanal:</b> @kino_goldiz — To'liq kinolar va premyeralar\n"
        "📸 <b>Instagram:</b> @kinogoldus — Eng qiziqarli Reels va lavhalar\n"
        "🔴 <b>YouTube:</b> @kino_goldiz — YouTube Shorts va tizerlar\n\n"
        "<i>Har bir videodagi maxsus kodni ushbu botga yozib, filmni to'liq tomosha qilishingiz mumkin!</i>"
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📢 Telegramga o'tish", url="https://t.me/kino_goldiz"),
            InlineKeyboardButton(text="📸 Instagramga o'tish", url="https://instagram.com/kinogoldus"),
        ],
        [
            InlineKeyboardButton(text="🔴 YouTubega o'tish", url="https://youtube.com/@kino_goldiz"),
        ]
    ])
    await message.answer(text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True)


@router.message(F.func(lambda m: bool(m.from_user and is_admin_user(m.from_user.id) and (
    m.from_user.id in admin_awaiting_ai_command or
    (m.text and (m.text.strip().lower().startswith(("/ai", "ai ", "ai:", "ai,"))))
))))
async def handle_admin_ai_custom_command(message: Message):
    """Admin erkin buyruq yuborganda AI uni chuqur o'ylab, sabab-oqibat bilan tahlil qilib bajaradi"""
    admin_awaiting_ai_command.discard(message.from_user.id)
    raw_text = (message.text or "").strip()
    cmd_text = re.sub(r"^(?:/ai|ai[:,\s]*)\s*", "", raw_text, flags=re.IGNORECASE).strip() or raw_text

    if not await db_manager.has_admin_permission(message.from_user.id, "can_use_ai"):
        await message.answer("⛔️ <b>Sizga AI Strateg imkoniyatlaridan foydalanishga ruxsat berilmagan!</b>\n<i>Ruxsat olish uchun Super Adminga murojaat qiling.</i>", parse_mode="HTML")
        return

    wait_m = await message.answer(
        f"🧠 <i>Sun'iy intellekt buyruqni chuqur o'ylab tahlil qilmoqda:</i>\n"
        f"<b>'{cmd_text[:90]}...'</b>\n\n"
        "<i>Algoritmlar, sabab-oqibat va amaliy harakatlar hisoblanmoqda...</i>",
        parse_mode="HTML"
    )

    ai_result = await youtube_ai.think_and_execute_admin_command(cmd_text)
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💬 Yangi buyruq berish", callback_data="ai:cmd_prompt")],
        [InlineKeyboardButton(text="🔮 \"Agar shunday qilsak...\"", callback_data="ai:scenarios")],
        [InlineKeyboardButton(text="◀️ AI Boshqaruv Paneli", callback_data="ai_yt:dashboard")]
    ])
    await wait_m.edit_text(ai_result, reply_markup=back_kb, parse_mode="HTML", disable_web_page_preview=True)


# =====================================================================
# 🎬 AI KINO BUYURTMA (OBUNACHILAR) VA 🤖 AI VIDEO JOYLASH (ADMINLAR)
# =====================================================================

@router.message(F.text.func(lambda t: bool(t and t.lower().strip() in ("🎬 ai kino buyurtma", "ai kino buyurtma", "kino buyurtma", "/buyurtma", "/order"))))
async def cmd_subscriber_movie_request_prompt(message: Message):
    """Obunachilar uchun AI orqali kino yoki video buyurtma qilish menyusi"""
    subscribers_awaiting_movie_request.add(message.from_user.id)
    await message.answer(
        "🎬 <b>AI KINO VA VIDEO BUYURTMA</b>\n\n"
        "Kanalimizda qaysi kino, multfilm yoki video lavhani ko'rishni xohlaysiz?\n\n"
        "✍️ <i>Kino nomi yoki qisqacha tavsifini yozib yuboring:\n"
        "Masalan: <code>Forsaj 10</code>, <code>Avatar 2 suv osti sahnasi</code>, <code>Sheryurak o'zbek tilida</code></i>\n\n"
        "💡 <i>So'rovingiz avtomatik tarzda Super Adminga va sun'iy intellekt tizimimizga yuboriladi va tez orada kanalga joylanadi!</i>",
        parse_mode="HTML"
    )


@router.message(F.text.func(lambda t: bool(t and t.lower().strip() in ("🤖 ai video joylash", "ai video joylash", "/aipost", "/aivideo", "ai video"))))
async def cmd_admin_ai_video_post_prompt(message: Message):
    """Admin uchun AI orqali video topish, ishlov berish va 1-klikda chiqarish"""
    if not is_admin_user(message.from_user.id):
        return
    admin_awaiting_ai_video_query.add(message.from_user.id)
    await message.answer(
        "🤖 <b>AI VIDEO JOYLASH (Premyera & Shorts)</b>\n\n"
        "Qaysi kino, klip yoki sahna videosini kanalga joylamoqchisiz?\n\n"
        "💡 <b>Xohlagan usulda yozishingiz mumkin:</b>\n"
        "• Kino nomi: <code>Forsaj 10</code> yoki <code>Avatar 2</code>\n"
        "• Sahna yoki janr: <code>Jangari poyga sahnasi</code>\n"
        "• To'g'ridan-to'g'ri YouTube yoki Instagram havolasi\n\n"
        "⚡️ <b>AI tizimi quyidagilarni bajaradi:</b>\n"
        "1️⃣ Eng sifatli videoni qidiradi va yuklaydi\n"
        "2️⃣ Gemini AI orqali virusli sarlavha va heshteglar yozadi\n"
        "3️⃣ Logotip (@kino_goldiz) bilan professional ishlov beradi\n"
        "4️⃣ Sizga ko'rib chiqish va 1-klikda Telegram, Instagram, YouTubega chiqarish tugmalarini beradi!\n\n"
        "✍️ <i>Video nomi yoki mavzusini yuboring:</i>",
        parse_mode="HTML"
    )


async def process_and_preview_ai_video(user_id: int, query_text: str, bot: Bot, reply_to_msg: Message = None, request_id: int = None):
    """AI orqali video topish, yuklash, caption generatsiya qilish, watermark qo'yish va adminga ko'rib chiqishga berish"""
    wait_msg = None
    if reply_to_msg:
        wait_msg = await reply_to_msg.answer("⏳ <b>AI videoni qidirmoqda va tayyorlamoqda...</b> (1-2 daqiqa kuting)", parse_mode="HTML")
    else:
        wait_msg = await bot.send_message(user_id, "⏳ <b>AI videoni qidirmoqda va tayyorlamoqda...</b> (1-2 daqiqa kuting)", parse_mode="HTML")

    try:
        found_item = None
        is_direct_url = bool(re.match(r"^https?://", query_text.strip()))

        if is_direct_url:
            info = await scraper.extract_info(query_text.strip())
            if info:
                found_item = {
                    "video_id": info.get("id") or f"custom_{int(datetime.now().timestamp())}",
                    "title": info.get("title") or "Kino premyera",
                    "url": query_text.strip(),
                    "is_short": True
                }
        else:
            search_results = await scraper.search_youtube_shorts(query_text, max_results=3)
            if search_results:
                found_item = search_results[0]
            else:
                m_found = await scraper.search_movie_for_admin(query_text)
                if m_found:
                    found_item = {
                        "video_id": m_found["video_id"],
                        "title": m_found["title"],
                        "url": m_found.get("url", ""),
                        "is_short": True
                    }

        if not found_item:
            await wait_msg.edit_text(
                f"❌ <b>'{query_text}' bo'yicha mos video topilmadi.</b>\n\n"
                "Iltimos, boshqa film nomi yoki to'g'ridan-to'g'ri YouTube/Instagram havolasini yuboring.",
                parse_mode="HTML"
            )
            return

        vid_id = found_item["video_id"]
        title = found_item["title"]
        url = found_item.get("url") or f"https://www.youtube.com/watch?v={vid_id}"

        await wait_msg.edit_text(
            f"🎬 <b>Video topildi:</b> {title[:50]}\n"
            f"⬇️ <i>Yuklab olinmoqda va Gemini AI matn yozmoqda...</i>",
            parse_mode="HTML"
        )

        raw_video_path, caption = await asyncio.gather(
            scraper.download_video(url, vid_id),
            ai_caption_engine.generate_caption(original_title=title, platform="Telegram"),
            return_exceptions=True
        )
        if isinstance(raw_video_path, Exception) or not raw_video_path or not os.path.exists(str(raw_video_path)):
            await wait_msg.edit_text("❌ Videoni yuklab olishda xatolik yuz berdi. Boshqa video kiritib ko'ring.", parse_mode="HTML")
            return

        if isinstance(caption, Exception) or not caption:
            caption = f"🎬 <b>{title}</b>\n\n🍿 Eng sara kinolar va qiziqarli lavhalar bizning kanalda!\n\n👉 {settings.CHANNEL_ID}"

        final_video_path = str(raw_video_path)
        if getattr(settings, "ENABLE_WATERMARK", True):
            try:
                processed_path = await processor.add_watermark(Path(raw_video_path), watermark_text=settings.WATERMARK_TEXT)
                if processed_path and os.path.exists(str(processed_path)):
                    final_video_path = str(processed_path)
            except Exception as pe:
                logger.warning(f"Watermark qo'yishda ogohlantirish: {pe}")

        ai_vid_key = f"ai_{int(datetime.now().timestamp())}_{vid_id[:8]}"
        ai_video_pending_cache[ai_vid_key] = {
            "path": final_video_path,
            "caption": caption,
            "title": title,
            "url": url,
            "request_id": request_id
        }

        try:
            await db_manager.add_video(
                video_id=ai_vid_key,
                platform="ai_video",
                title=title,
                original_url=url,
                caption=caption,
                status="ai_preview"
            )
        except Exception as de:
            logger.warning(f"AI video DB saqlashda: {de}")

        keyboard = [
            [InlineKeyboardButton(text="📢 Telegram kanalga chiqarish (@kino_goldiz)", callback_data=f"ai_pub:tg:{ai_vid_key}")],
            [
                InlineKeyboardButton(text="📸 Instagram Reels", callback_data=f"ai_pub:ig:{ai_vid_key}"),
                InlineKeyboardButton(text="🔴 YouTube Shorts", callback_data=f"ai_pub:yt:{ai_vid_key}")
            ],
            [InlineKeyboardButton(text="🗑 Bekor qilish / O'chirish", callback_data=f"ai_pub:del:{ai_vid_key}")]
        ]

        await wait_msg.delete()
        video_input = FSInputFile(final_video_path)
        preview_caption = (
            f"🤖 <b>AI TAYYORLAGAN VIDEO PREMYERA:</b>\n\n"
            f"{caption}\n\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💡 <i>Quyidagi tugmalar orqali ushbu videoni bir zumda Telegram, Instagram yoki YouTubega chiqarishingiz mumkin:</i>"
        )
        if len(preview_caption) > 1024:
            preview_caption = preview_caption[:1020] + "..."

        await bot.send_video(
            chat_id=user_id,
            video=video_input,
            caption=preview_caption,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard),
            parse_mode="HTML"
        )

        if request_id:
            await db_manager.update_movie_request_status(request_id, "ready_for_review")

    except Exception as e:
        logger.error(f"process_and_preview_ai_video da xato: {e}")
        try:
            await wait_msg.edit_text(f"❌ Xatolik yuz berdi: {e}")
        except Exception:
            pass


@router.callback_query(F.data.startswith("ai_req:"))
async def handle_ai_request_callbacks(query: CallbackQuery, bot: Bot):
    """Obunachi buyurtmasi bo'yicha admin amallari"""
    parts = query.data.split(":")
    action = parts[1]
    req_id = int(parts[2])

    if not is_admin_user(query.from_user.id):
        await query.answer("Faqat adminlar uchun!", show_alert=True)
        return

    req = await db_manager.get_movie_request(req_id)
    if not req:
        await query.answer("Buyurtma topilmadi!", show_alert=True)
        return

    if action == "reject":
        await db_manager.update_movie_request_status(req_id, "rejected")
        await query.message.edit_text(
            f"❌ <b>Buyurtma rad etildi:</b>\n\n"
            f"🎬 Film: <b>{req['query']}</b>\n"
            f"👤 Foydalanuvchi: {req['full_name']} (@{req['username']})",
            parse_mode="HTML"
        )
        await query.answer("Buyurtma rad etildi.")
        return

    if action == "run":
        await asyncio.gather(
            safe_answer(query, "AI qidiruvi fonda boshlandi..."),
            query.message.edit_reply_markup(reply_markup=None) if query.message else asyncio.sleep(0),
            return_exceptions=True,
        )
        spawn_bg_task(
            process_and_preview_ai_video(
                user_id=query.from_user.id,
                query_text=req["query"],
                bot=bot,
                reply_to_msg=query.message,
                request_id=req_id
            )
        )


@router.callback_query(F.data.startswith("ai_pub:"))
async def handle_ai_publish_callbacks(query: CallbackQuery, bot: Bot):
    """AI videoni kanallarga 1-klikda fonda chiqarish"""
    parts = query.data.split(":")
    target_platform = parts[1]
    ai_vid_key = parts[2]

    if not is_admin_user(query.from_user.id):
        await safe_answer(query, "Faqat adminlar uchun!", show_alert=True)
        return

    item = ai_video_pending_cache.get(ai_vid_key)
    if not item or not os.path.exists(item["path"]):
        await safe_answer(query, "⚠️ Video fayli topilmadi yoki eskirgan!", show_alert=True)
        return

    video_path = item["path"]
    caption = item["caption"]
    title = item["title"]

    if target_platform == "del":
        ai_video_pending_cache.pop(ai_vid_key, None)
        if query.message:
            await asyncio.gather(
                safe_answer(query, "O'chirildi va bekor qilindi."),
                query.message.delete(),
                return_exceptions=True,
            )
        else:
            await safe_answer(query, "O'chirildi va bekor qilindi.")
        return

    if not query.message:
        await safe_answer(query)
        return

    if target_platform == "tg":
        _, status_m = await asyncio.gather(
            safe_answer(query, "Telegram kanalga chiqarilmoqda..."),
            query.message.reply("📤 <i>Video Telegram kanalga yuklanmoqda (fonda)...</i>", parse_mode="HTML"),
        )

        async def _pub_tg():
            try:
                video_input = FSInputFile(video_path)
                ch_msg = await bot.send_video(
                    chat_id=settings.CHANNEL_ID,
                    video=video_input,
                    caption=caption,
                    parse_mode="HTML"
                )
                await db_manager.update_status(ai_vid_key, status="posted", channel_message_id=ch_msg.message_id)
                if item.get("request_id"):
                    await db_manager.update_movie_request_status(item["request_id"], "posted")
                await safe_edit_text(status_m, f"✅ <b>Video muvaffaqiyatli {settings.CHANNEL_ID} kanaliga joylandi!</b>")
            except Exception as e:
                await safe_edit_text(status_m, f"❌ Telegramga yuklashda xato: <code>{e}</code>")

        spawn_bg_task(_pub_tg())

    elif target_platform == "ig":
        if not getattr(settings, "INSTAGRAM_ENABLED", False):
            await asyncio.gather(
                safe_answer(query),
                query.message.reply("ℹ️ Instagram tizimi .env sozlamalarida faollashtirilmagan (INSTAGRAM_ENABLED=false)."),
            )
            return
        _, status_m = await asyncio.gather(
            safe_answer(query, "Instagramga yuklanmoqda..."),
            query.message.reply("📸 <i>Video Instagram Reels'ga tayyorlanib yuklanmoqda (fonda)...</i>", parse_mode="HTML"),
        )

        async def _pub_ig():
            try:
                success, msg = await instagram_manager.upload_reel(video_path=Path(video_path), caption=caption)
                if success:
                    await safe_edit_text(status_m, f"✅ <b>Video muvaffaqiyatli Instagram Reels'ga joylandi!</b>\n{msg}")
                else:
                    await safe_edit_text(status_m, f"⚠️ Instagram xabari: <code>{msg}</code>")
            except Exception as e:
                await safe_edit_text(status_m, f"❌ Instagramga yuklashda xatolik: <code>{e}</code>")

        spawn_bg_task(_pub_ig())

    elif target_platform == "yt":
        if not getattr(settings, "YOUTUBE_ENABLED", False):
            await asyncio.gather(
                safe_answer(query),
                query.message.reply("ℹ️ YouTube tizimi sozlamalarda o'chirilgan."),
            )
            return
        _, status_m = await asyncio.gather(
            safe_answer(query, "YouTubega yuklanmoqda..."),
            query.message.reply("🔴 <i>Video YouTube Shorts'ga yuklanmoqda (fonda)...</i>", parse_mode="HTML"),
        )

        async def _pub_yt():
            try:
                success, msg = await youtube_manager.upload_short(video_path=Path(video_path), title=title)
                if success:
                    await safe_edit_text(status_m, f"✅ <b>Video muvaffaqiyatli YouTube Shorts'ga joylandi!</b>\n{msg}")
                else:
                    await safe_edit_text(status_m, f"⚠️ YouTube xabari: <code>{msg}</code>")
            except Exception as e:
                await safe_edit_text(status_m, f"❌ YouTubega yuklashda xatolik: <code>{e}</code>")

        spawn_bg_task(_pub_yt())


@router.message(F.photo | F.document.func(lambda d: bool(d and d.mime_type and d.mime_type.startswith("image/"))))
async def handle_photo_message(message: Message, bot: Bot):
    """Admin yuborgan rasm va skrinshotlarni Gemini Vision orqali chuqur tahlil qilish"""
    user_id = message.from_user.id
    if not is_admin_user(user_id):
        await message.answer("ℹ️ Rasmli AI tahlil imkoniyati faqat bot administratorlari uchun ochiq.")
        return

    wait_msg = await message.answer(
        "🧠 <b>Rasm qabul qilindi!</b>\n"
        "⚡️ <i>Google Gemini Vision sun'iy intellekti skrinshotni o'qib, chuqur tahlil qilmoqda...</i>",
        parse_mode="HTML"
    )

    async def _bg_analyze_photo():
        try:
            if message.photo:
                photo_obj = message.photo[-1]
                file_info = await bot.get_file(photo_obj.file_id)
                mime = "image/jpeg"
            else:
                doc_obj = message.document
                file_info = await bot.get_file(doc_obj.file_id)
                mime = doc_obj.mime_type or "image/png"

            downloaded = await bot.download_file(file_info.file_path)
            if hasattr(downloaded, "getvalue"):
                img_bytes = downloaded.getvalue()
            elif hasattr(downloaded, "read"):
                downloaded.seek(0)
                img_bytes = downloaded.read()
            else:
                img_bytes = bytes(downloaded)

            user_caption = (message.caption or "").strip()
            analysis = await youtube_ai.analyze_image_or_screenshot(
                image_bytes=img_bytes,
                user_query=user_caption,
                mime_type=mime
            )

            full_text = (
                "📊 <b>GOOGLE GEMINI AI — SKRINSHOT TAHLILI:</b>\n\n"
                f"{analysis}"
            )

            back_kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="◀️ AI Strateg Bosh Menyusi", callback_data="ai_yt:dashboard")]
            ])

            if len(full_text) <= 4000:
                await safe_edit_text(wait_msg, full_text, reply_markup=back_kb, parse_mode="HTML")
            else:
                chunks = [full_text[i:i+3800] for i in range(0, len(full_text), 3800)]
                await safe_edit_text(wait_msg, chunks[0], parse_mode="HTML")
                for idx, chunk in enumerate(chunks[1:], 1):
                    kb = back_kb if idx == len(chunks) - 1 else None
                    await message.answer(chunk, reply_markup=kb, parse_mode="HTML")
        except Exception as e:
            logger.error(f"Rasm tahlilida xatolik: {e}", exc_info=True)
            await safe_edit_text(wait_msg, f"❌ Rasmni tahlil qilishda xatolik yuz berdi: <code>{e}</code>")

    spawn_bg_task(_bg_analyze_photo())


@router.message()
async def handle_unknown_message(message: Message):
    """Noma'lum xabarlar yoki kino qidiruv so'rovlarini qabul qilish"""
    user_id = message.from_user.id
    text = (message.text or "").strip()

    # 1. ODDIY OBUNACHILAR VA FOYDALANUVCHILAR UCHUN
    if not is_admin_user(user_id):
        await db_manager.get_or_create_user(
            user_id,
            message.from_user.username or "",
            message.from_user.full_name or ""
        )

        # Majburiy obunani tekshirish
        is_sub = await check_user_subscription(message.bot, user_id)
        if not is_sub:
            await message.answer(
                get_subscription_gate_text(),
                reply_markup=get_subscription_gate_keyboard(),
                parse_mode="HTML"
            )
            return

        # Obunachi AI kino buyurtma qilayotgan bo'lsa
        if user_id in subscribers_awaiting_movie_request:
            subscribers_awaiting_movie_request.discard(user_id)
            user_q = text.strip()
            req_id = await db_manager.add_movie_request(
                user_id=user_id,
                username=message.from_user.username or "",
                full_name=message.from_user.full_name or "Obunachi",
                query=user_q
            )
            await message.answer(
                f"✅ <b>Buyurtmangiz qabul qilindi!</b>\n\n"
                f"🎬 So'ralgan film: <b>{user_q}</b>\n\n"
                f"💡 <i>Super Admin va AI tizimimiz uni tez orada tayyorlab, @kino_goldiz kanaliga chiqaradi. Biz bilan qoling!</i>",
                parse_mode="HTML"
            )
            if settings.ADMIN_ID:
                notify_text = (
                    "📩 <b>YANGI KINO BUYURTMASI (Kanal a'zosidan)</b>\n\n"
                    f"👤 <b>Foydalanuvchi:</b> {message.from_user.full_name} (@{message.from_user.username or 'mavjud emas'})\n"
                    f"🆔 <b>ID:</b> <code>{user_id}</code>\n"
                    f"🎬 <b>So'ralgan film/video:</b> <b>{user_q}</b>\n\n"
                    "<i>Pastdagi tugmani bosing — AI ushbu videoni avtomatik topadi, logotip qo'yadi va kanalga chiqarishga taqdim etadi:</i>"
                )
                notify_kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🚀 AI orqali kanalga chiqarish", callback_data=f"ai_req:run:{req_id}")],
                    [InlineKeyboardButton(text="❌ Rad etish", callback_data=f"ai_req:reject:{req_id}")]
                ])
                try:
                    await message.bot.send_message(settings.ADMIN_ID, notify_text, reply_markup=notify_kb, parse_mode="HTML")
                except Exception as ne:
                    logger.warning(f"Super adminga xabar yuborishda: {ne}")
            return

        # Maxsus buyruqlar va menyu tugmalari
        if text in ("💎 Premium VIP", "/premium", "premium"):
            admin_contact = getattr(settings, "ADMIN_USERNAME", "@xojiaxmad_01") or "@xojiaxmad_01"
            admin_clean = admin_contact.replace("@", "").strip()
            await message.answer(
                "💎 <b>TELEPOSTER PRO PREMIUM VIP OBUNA</b>\n\n"
                "Premium obuna bilan siz quyidagi barcha imtiyozlarga ega bo'lasiz:\n"
                "✅ Cheksiz kino qidirish (kunlik 3 ta limit yo'qoladi)\n"
                "✅ Barcha jahon premyera filmlarining maxsus lavhalari\n"
                "✅ HD formatdagi lavhalarni tezkor yuklab olish\n"
                "✅ Reklamasiz va navbatsiz VIP qidiruv\n\n"
                "💎 <b>TAVSIYA QILINADIGAN TARIFLAR:</b>\n"
                "• <b>1 oylik:</b> 15 000 so‘m\n"
                "• <b>6 oylik:</b> 75 000 so‘m\n"
                "• <b>1 yillik:</b> 120 000 so‘m\n\n"
                "💳 <b>Obunani faollashtirish uchun adminga yozing:</b>\n"
                f"👉 Administrator: {admin_contact}\n"
                f"💡 Sizning ID raqamingiz: <code>{user_id}</code> (Adminga yuboring)",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text=f"💬 Adminga yozish ({admin_contact})", url=f"https://t.me/{admin_clean}")]
                ]),
                parse_mode="HTML"
            )
            return

        if text in ("📊 Mening hisobim", "/account", "/my"):
            can_s, used, max_l = await db_manager.check_user_limits(user_id)
            u_info = await db_manager.get_or_create_user(user_id)
            status_prem = "💎 Premium VIP (Cheksiz)" if u_info.get("is_premium") else "Oddiy (Bepul)"
            rem = "Cheksiz" if u_info.get("is_premium") else f"{max_l - used} ta"
            await message.answer(
                f"📊 <b>SIZNING HISOBINGIZ:</b>\n\n"
                f"👤 <b>Ism:</b> {message.from_user.full_name}\n"
                f"🆔 <b>Sizning ID:</b> <code>{user_id}</code>\n"
                f"⭐️ <b>Tarif:</b> <b>{status_prem}</b>\n"
                f"🔍 <b>Bugun ishlatilgan:</b> {used} ta\n"
                f"⏳ <b>Qolgan bepul qidiruvlar:</b> <b>{rem}</b>\n\n"
                f"💡 <i>Cheksiz qidirish va VIP lavhalarni ochish uchun '💎 Premium VIP' tugmasini bosing.</i>",
                parse_mode="HTML"
            )
            return

        if text in ("🔥 So'nggi kinolar", "/recent"):
            recent = await db_manager.get_recent_movies(limit=8)
            if not recent:
                await message.answer("Hozircha kinolar ro'yxati bo'sh.", parse_mode="HTML")
                return
            t_recent = "🔥 <b>ENG SO'NGGI QO'SHILGAN KINOLAR:</b>\n\n"
            for m in recent:
                t_recent += f"• 🔢 Kod: <code>{m['movie_code']}</code> — <b>{m['title'][:38]}</b>\n"
            t_recent += "\n💡 <i>Kinoni ko'rish uchun uning kodini chatga yozib yuboring!</i>"
            await message.answer(t_recent, parse_mode="HTML")
            return

        if text in ("🔍 Kino qidirish", "/search"):
            await message.answer(
                "🔍 <b>Qidirayotgan filmingiz nomini yoki kodini yozib yuboring:</b>\n\n"
                "Masalan: <code>Gladiator</code>, <code>Avatar</code>, <code>Forsaj</code> yoki <code>101</code>",
                parse_mode="HTML"
            )
            return

        # Foydalanuvchi kino qidirganda limitni tekshirish
        can_search, used, max_lim = await db_manager.check_user_limits(user_id)
        if not can_search:
            admin_contact = getattr(settings, "ADMIN_USERNAME", "@xojiaxmad_01") or "@xojiaxmad_01"
            admin_clean = admin_contact.replace("@", "").strip()
            await message.answer(
                f"⚠️ <b>Bugungi bepul limitingiz tugadi ({used}/{max_lim})!</b>\n\n"
                "Kunlik bepul 3 ta qidiruvdan to'liq foydalandingiz. "
                "Cheksiz kino qidirish va barcha premyeralardan bahramand bo'lish uchun <b>Premium VIP</b> obunaga o'ting!\n\n"
                "💎 <b>TAVSIYA QILINADIGAN TARIFLAR:</b>\n"
                "• <b>1 oylik:</b> 15 000 so‘m\n"
                "• <b>6 oylik:</b> 75 000 so‘m\n"
                "• <b>1 yillik:</b> 120 000 so‘m\n\n"
                f"💳 Obunani faollashtirish uchun: {admin_contact}",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text=f"💬 Adminga yozish ({admin_contact})", url=f"https://t.me/{admin_clean}")],
                    [InlineKeyboardButton(text="💎 Premium VIP olish", callback_data="user_premium_info")]
                ]),
                parse_mode="HTML"
            )
            return

        # 1. Agar raqam (kino kodi) bo'lsa
        if text.isdigit():
            code = int(text)
            movie = await db_manager.get_movie_by_code(code)
            if movie:
                await db_manager.increment_user_search(user_id)
                ch_clean = settings.CHANNEL_ID.replace("@", "").strip()
                ch_url = f"https://t.me/{ch_clean}" if ch_clean else "https://t.me"
                kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🍿 Filmni Telegram kanalda ko'rish", url=ch_url)]
                ])
                caption_text = (
                    f"🎬 <b>TOPILGAN FILM (KOD: {code}):</b>\n\n"
                    f"📌 <b>Nomi:</b> <b>{movie['title']}</b>\n"
                    f"🔢 <b>Kino kodi:</b> <code>{movie['movie_code']}</code>\n\n"
                    f"🍿 Ushbu to'liq filmni kanalimizdan tomosha qilishingiz mumkin!\n\n"
                    f"💡 <i>Bugungi bepul qidiruvlar: {used + 1}/{max_lim} ta ishlatildi.</i>"
                )
                wait_m = await message.answer(f"⏳ <b>[{code}] raqamli kino va uning videosi tayyorlanmoqda...</b>", parse_mode="HTML")
                try:
                    video_info = await db_manager.get_video(movie["source_id"])
                    w_url = video_info.get("original_url") if video_info else f"https://www.youtube.com/watch?v={movie['source_id']}"
                    clip_p = await scraper.get_movie_trailer_or_clip(movie["title"], w_url, movie.get("source_id", ""))
                    if clip_p and clip_p.exists():
                        await wait_m.delete()
                        await message.answer_video(
                            video=FSInputFile(str(clip_p)),
                            caption=caption_text,
                            reply_markup=kb,
                            parse_mode="HTML"
                        )
                    else:
                        await wait_m.edit_text(caption_text, reply_markup=kb, parse_mode="HTML")
                except Exception as e:
                    logger.error(f"User code video yuborishda xato: {e}")
                    await wait_m.edit_text(caption_text, reply_markup=kb, parse_mode="HTML")
            else:
                await message.answer(
                    f"❌ <code>{code}</code> kodli film topilmadi.\n\n"
                    f"Iltimos, kino kodini to'g'ri kiritganingizni tekshiring yoki nomini yozing.",
                    parse_mode="HTML"
                )
            return

        # 2. Agar matn (kino nomi) bo'lsa
        clean_user_q = re.sub(r"^(?:/search|/kino|kino|film)\s*", "", text, flags=re.IGNORECASE).strip() or text
        if len(clean_user_q) < 2:
            return

        await db_manager.increment_user_search(user_id)
        wait_m = await message.answer(f"⏳ '<b>{clean_user_q}</b>' filmining video lavhasi tayyorlanmoqda, kuting...", parse_mode="HTML")

        # Avval ichki bazadan qidirish
        db_results = await db_manager.search_movies_in_db(clean_user_q)
        ch_clean = settings.CHANNEL_ID.replace("@", "").strip()
        ch_url = f"https://t.me/{ch_clean}" if ch_clean else "https://t.me"

        target_movie = None
        if db_results:
            m = db_results[0]
            target_movie = {
                "title": m["title"],
                "movie_code": m.get("movie_code", "101"),
                "video_id": m.get("source_id", ""),
                "url": f"https://www.youtube.com/watch?v={m.get('source_id', '')}"
            }
        else:
            online_found = await scraper.search_movie_for_admin(clean_user_q)
            if online_found:
                target_movie = online_found

        if target_movie:
            title = target_movie["title"]
            code = target_movie.get("movie_code") or "101"
            vid_id = target_movie.get("video_id", "")
            watch_url = target_movie.get("url", "")

            caption = (
                f"🎬 <b>{title}</b>\n\n"
                f"🔢 <b>KINO KODI:</b> <code>{code}</code>\n"
                f"🍿 <i>Ushbu to'liq filmni Telegram kanalimizda tomosha qilishingiz mumkin!</i>\n\n"
                f"👉 <b>Kanalimiz:</b> {settings.CHANNEL_ID}\n"
                f"💡 <i>Bugungi bepul qidiruvlar: {used + 1}/{max_lim} ta ishlatildi.</i>"
            )
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🍿 Filmni Telegram kanalda ko'rish", url=ch_url)]
            ])

            clip_path = None
            try:
                clip_path = await scraper.get_movie_trailer_or_clip(title, watch_url, vid_id)
                if clip_path and clip_path.exists():
                    await wait_m.delete()
                    await message.answer_video(
                        video=FSInputFile(str(clip_path)),
                        caption=caption,
                        reply_markup=kb,
                        parse_mode="HTML"
                    )
                else:
                    await wait_m.edit_text(caption, reply_markup=kb, parse_mode="HTML")
            except Exception as e:
                logger.error(f"User video qidiruvda xato: {e}")
                await wait_m.edit_text(caption, reply_markup=kb, parse_mode="HTML")
            finally:
                if clip_path:
                    processor.cleanup_file(clip_path)
        else:
            await wait_m.edit_text(
                f"❌ '<b>{clean_user_q}</b>' nomli film topilmadi.\n\n"
                "Nomini to'g'ri yozganingizni tekshiring yoki boshqa kino nomini yozing.",
                parse_mode="HTML"
            )
        return

    # 2. BOT ADMINISTRATORI UCHUN (LIMITSIZ VA AI IMKONIYATLAR)
    if message.from_user and message.from_user.id in super_admin_awaiting_add_id:
        return
    if message.from_user and message.from_user.id in admin_awaiting_ai_command:
        return
    if message.from_user and message.from_user.id in admin_awaiting_ai_video_query:
        admin_awaiting_ai_video_query.discard(message.from_user.id)
        await process_and_preview_ai_video(
            user_id=message.from_user.id,
            query_text=text.strip(),
            bot=message.bot,
            reply_to_msg=message
        )
        return

    is_search = message.from_user.id in admin_search_active_users or text.startswith(("/search", "/kino", "kino ", "film "))
    
    # Agar admin kino qidirayotgan bo'lsa
    if is_search or (len(text) >= 2 and not text.isdigit() and not text.startswith("/")):
        admin_search_active_users.discard(message.from_user.id)
        clean_query = re.sub(r"^(?:/search|/kino|kino|film)\s*", "", text, flags=re.IGNORECASE).strip() or text
        
        wait_msg = await message.answer(f"🔍 '<b>{clean_query}</b>' bo'yicha video va lavha tayyorlanmoqda...", parse_mode="HTML")
        found = await scraper.search_movie_for_admin(clean_query)
        
        if not found:
            await wait_msg.edit_text(
                f"❌ <b>'{clean_query}' nomli film topilmadi.</b>\n\n"
                "Boshqa nom yoki inglizcha/ruscha original nomini yozib ko'ring (masalan: <i>Forsaj 10, Avatar, Gladiator</i>).",
                parse_mode="HTML"
            )
            return

        vid_id = found["video_id"]
        searched_movies_cache[vid_id] = found

        action_markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🚀 Kanal, Instagram va YouTubega chiqarish", callback_data=f"post_found_movie:{vid_id}")],
            [InlineKeyboardButton(text="🔍 Boshqa kino qidirish", callback_data="search_another_movie")]
        ])

        summary_text = (
            f"🎬 <b>TOPILGAN FILM:</b>\n"
            f"📌 <b>Nomi:</b> {found['title']}\n"
            f"⏱ <b>Davomiyligi:</b> {found['duration_str']}\n"
            f"👁 <b>Ko'rishlar soni:</b> {found.get('view_count', 0):,} ta\n"
            f"🔗 <a href=\"{found['url']}\">Filmni ko'rish havolasi</a>\n\n"
            "💡 <i>'Kanal, Instagram va YouTubega chiqarish' tugmasini bossangiz, bot yangi unikal kod beradi, "
            "Telegram kanalga joylaydi, Instagram Reels va YouTube Shorts'ga birdan yuklaydi!</i>"
        )

        clip_path = None
        try:
            clip_path = await scraper.get_movie_trailer_or_clip(found["title"], found.get("url", ""), vid_id)
            if clip_path and clip_path.exists():
                await wait_msg.delete()
                await message.answer_video(
                    video=FSInputFile(str(clip_path)),
                    caption=summary_text,
                    reply_markup=action_markup,
                    parse_mode="HTML"
                )
            else:
                poster_path = await scraper.download_thumbnail(found.get("thumbnail", ""), vid_id)
                if poster_path and poster_path.exists():
                    await wait_msg.delete()
                    await message.answer_photo(
                        photo=FSInputFile(str(poster_path)),
                        caption=summary_text,
                        reply_markup=action_markup,
                        parse_mode="HTML"
                    )
                    processor.cleanup_file(poster_path)
                else:
                    await wait_msg.edit_text(summary_text, reply_markup=action_markup, parse_mode="HTML", disable_web_page_preview=False)
        except Exception as e:
            logger.error(f"Admin video qidiruvda xato: {e}")
            await wait_msg.edit_text(summary_text, reply_markup=action_markup, parse_mode="HTML")
        finally:
            if clip_path:
                processor.cleanup_file(clip_path)
        return

    await message.answer(
        "Quyidagi tugmalardan birini bosing:\n\n"
        "• 🔍 <b>Kino qidirish</b> — Istalgan filmni topib kanal va Instagramga chiqarish\n"
        "• 🧠 <b>YouTube AI Strateg</b> — 4,000 soat va 1,000 obunachi yig'ish strategiyasi\n"
        "• 🔴 <b>YouTube</b> — YouTube Shorts paneli\n"
        "• 🎬 <b>Qisqa video (Shorts)</b> — Qisqa video tayyorlash\n"
        "• 🎥 <b>To'liq kino</b> — Yangi film premyerasi afishasi va anonsi",
        reply_markup=get_admin_keyboard(user_id=message.from_user.id),
        parse_mode="HTML"
    )
