import asyncio
import html
import logging
import re
from contextlib import suppress
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message

import config
import keyboards as kb
from binance_pay import BinanceVerifier
from database import Database
from prosmm import ProSMMClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("king_smm_bot")

db = Database()
provider = ProSMMClient()
binance = BinanceVerifier()
router = Router()


# ==================== FSM States ====================


class OrderFlow(StatesGroup):
    waiting_quantity = State()
    waiting_link = State()
    waiting_comments = State()
    confirm = State()


class DepositFlow(StatesGroup):
    waiting_custom_amount = State()
    waiting_txid = State()
    waiting_direct_txid = State()


class SearchFlow(StatesGroup):
    waiting_query = State()


class TicketFlow(StatesGroup):
    waiting_message = State()


class AdminFlow(StatesGroup):
    waiting_broadcast = State()
    waiting_user_query = State()
    waiting_balance_delta = State()
    waiting_markup = State()
    waiting_min_deposit = State()
    waiting_inr_rate = State()
    waiting_low_balance = State()
    waiting_welcome_photo = State()
    waiting_ticket_reply = State()


# ==================== Helpers ====================


def is_owner(user_id: int, username: str | None = None) -> bool:
    if user_id in config.OWNER_IDS:
        return True
    if username and username.lstrip("@").lower() in config.OWNER_USERNAMES:
        return True
    return False


def esc(text: Any) -> str:
    return html.escape(str(text))


def money(usd_amount: float, currency: str, inr_rate: float, decimals: int = 2) -> str:
    return kb.fmt_price(usd_amount, currency, inr_rate, decimals=decimals)


def normalize_tg_link(raw: str) -> str | None:
    s = raw.strip()
    if s.startswith("@") and len(s) >= 4:
        return f"https://t.me/{s[1:]}"
    if re.match(r"^https?://(t\.me|telegram\.me|telegram\.dog)/.+", s, re.IGNORECASE):
        return s
    if re.match(r"^(t\.me|telegram\.me)/.+", s, re.IGNORECASE):
        return f"https://{s}"
    return None


def deposit_address_for_network(network: str) -> str:
    if network == "TRC20":
        return config.USDT_TRC20_ADDRESS
    if network == "BEP20":
        return config.USDT_BEP20_ADDRESS
    if network == "BINANCE_PAY":
        return config.BINANCE_PAY_ID
    return config.USDT_TRC20_ADDRESS or config.USDT_BEP20_ADDRESS or config.BINANCE_PAY_ID


async def is_channel_member(bot: Bot, user_id: int, username: str | None = None) -> tuple[bool, str, str]:
    """Returns (is_joined, channel_handle, channel_url)."""
    if is_owner(user_id, username):
        return True, "", ""
    settings = await db.get_settings()
    if not settings.get("force_join_enabled", True):
        return True, "", ""
    channel = (settings.get("force_channel") or config.FORCE_JOIN_CHANNEL or "").strip()
    if not channel:
        return True, "", ""
    if not channel.startswith("@") and not channel.lstrip("-").isdigit():
        channel = f"@{channel}"
    url = (
        config.FORCE_JOIN_URL
        if channel.lower() == config.FORCE_JOIN_CHANNEL.lower()
        else f"https://t.me/{channel.lstrip('@')}"
    )
    try:
        member = await bot.get_chat_member(chat_id=channel, user_id=user_id)
        status = str(getattr(member, "status", "")).lower()
        if status in ("member", "administrator", "creator", "owner"):
            return True, channel, url
        if status == "restricted" and getattr(member, "is_member", False):
            return True, channel, url
        return False, channel, url
    except Exception as exc:
        logger.warning("Force-join check failed for %s in %s: %s", user_id, channel, exc)
        return False, channel, url


def force_join_text(channel: str) -> str:
    return (
        f"🔒 <b>Channel Membership Required</b>\n\n"
        f"To use <b>{esc(config.BRAND_NAME)}</b>, please join our official channel <b>{esc(channel)}</b> first, "
        f"then tap <b>I've Joined — Verify</b> below."
    )


async def safe_edit(
    call: CallbackQuery,
    text: str,
    reply_markup=None,
) -> None:
    """Safely edit a text message, or transition cleanly from a welcome photo message to a text menu."""
    if not call.message:
        return
    if call.message.photo:
        with suppress(Exception):
            await call.message.delete()
        await call.message.answer(
            text,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
        return
    try:
        await call.message.edit_text(
            text,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            with suppress(Exception):
                await call.message.answer(
                    text,
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )


async def notify_admins(bot: Bot, text: str, reply_markup=None) -> None:
    targets: set[int] = set(config.OWNER_IDS)
    if config.LOG_CHANNEL_ID:
        targets.add(config.LOG_CHANNEL_ID)
    for chat_id in targets:
        with suppress(Exception):
            await bot.send_message(
                chat_id,
                text,
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )


async def check_access(user_id: int, username: str | None = None) -> tuple[bool, str]:
    if is_owner(user_id, username):
        return True, ""
    settings = await db.get_settings()
    if settings.get("maintenance"):
        return False, f"🛠 <b>{esc(config.BRAND_NAME)} is currently under maintenance.</b> Please try again shortly."
    user = await db.get_user(user_id)
    if user and user.get("banned"):
        return False, "🚫 <b>Your account has been suspended.</b> Contact support for help."
    return True, ""


def home_text(user: dict[str, Any], inr_rate: float) -> str:
    cur = user.get("currency", "USD")
    bal_usd = float(user.get("balance", 0.0))
    if cur == "INR":
        bal_display = f"{money(bal_usd, 'INR', inr_rate, 2)} (<code>${bal_usd:.4f} USDT</code>)"
    else:
        bal_display = f"<code>${bal_usd:.4f} USDT</code>"

    return (
        f"👑 <b>{esc(config.BRAND_NAME)}</b>\n\n"
        f"👋 Welcome, <b>{esc(user.get('full_name') or 'User')}</b>!\n"
        f"💰 <b>Wallet Balance:</b> {bal_display}\n"
        f"📦 <b>Total Orders:</b> <code>{user.get('orders_count', 0)}</code>\n"
        f"💱 <b>Display Currency:</b> <code>{cur}</code> <i>(Payments in USDT only)</i>\n\n"
        f"Browse all Telegram services on <b>{esc(config.BRAND_NAME)}</b>, add USDT automatically via Binance, track orders, or open a support ticket."
    )


async def send_home(
    target: Message | CallbackQuery,
    user: dict[str, Any],
    settings: dict[str, Any],
    is_owner_flag: bool,
) -> None:
    inr_rate = float(settings.get("usd_to_inr", config.DEFAULT_USD_TO_INR))
    cur = user.get("currency", "USD")
    caption = home_text(user, inr_rate)
    markup = kb.main_menu_kb(is_owner=is_owner_flag, currency=cur)
    photo_id = (settings.get("welcome_photo_id") or "").strip()

    if isinstance(target, Message):
        if photo_id:
            try:
                await target.answer_photo(photo=photo_id, caption=caption, reply_markup=markup)
                return
            except Exception as exc:
                logger.warning("Failed to send welcome photo: %s", exc)
        await target.answer(caption, reply_markup=markup)
        return

    # CallbackQuery
    if photo_id:
        if target.message and target.message.photo:
            try:
                await target.message.edit_caption(caption=caption, reply_markup=markup)
                return
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    return
        if target.message:
            with suppress(Exception):
                await target.message.delete()
            try:
                await target.message.answer_photo(photo=photo_id, caption=caption, reply_markup=markup)
                return
            except Exception as exc:
                logger.warning("Failed to send welcome photo: %s", exc)
    await safe_edit(target, caption, markup)


def build_categories_list_text(
    title: str,
    categories: list[dict[str, Any]],
    page: int = 0,
    per_page: int = 8,
) -> str:
    start = page * per_page
    chunk = categories[start : start + per_page]
    total_pages = max(1, (len(categories) + per_page - 1) // per_page)
    lines = [
        f"📂 <b>{esc(title)}</b>",
        f"📄 Page <b>{page + 1}/{total_pages}</b> • Total: <b>{len(categories)}</b> categories\n",
    ]
    for idx, cat in enumerate(chunk):
        num = kb.NUM_EMOJIS[idx] if idx < len(kb.NUM_EMOJIS) else f"{idx + 1}."
        lines.append(f"{num} <b>{esc(cat['name'])}</b> <i>({len(cat['services'])} services)</i>")
    lines.append("\n👇 Tap the matching number button below:")
    return "\n".join(lines)


def build_services_list_text(
    header: str,
    services: list[dict[str, Any]],
    markup: float,
    currency: str,
    inr_rate: float,
    page: int = 0,
    per_page: int = 6,
) -> str:
    start = page * per_page
    chunk = services[start : start + per_page]
    total_pages = max(1, (len(services) + per_page - 1) // per_page)
    lines = [
        f"✈️ <b>{esc(header)}</b>",
        f"📄 Page <b>{page + 1}/{total_pages}</b> • Showing <b>{len(chunk)}</b> of <b>{len(services)}</b> services ({currency})\n",
    ]
    for idx, svc in enumerate(chunk):
        num = kb.NUM_EMOJIS[idx] if idx < len(kb.NUM_EMOJIS) else f"{idx + 1}."
        rate_usd = provider.calc_user_rate(svc["rate"], markup)
        price_str = money(rate_usd, currency, inr_rate, decimals=2 if currency == "INR" else 4)
        lines.append(
            f"{num} <b>#{svc['service']}</b> — {esc(svc['name'])}\n"
            f"    💵 <code>{price_str} / 1k</code>  |  Min: <code>{svc['min']:,}</code> • Max: <code>{svc['max']:,}</code>"
        )
    lines.append("\n👇 Tap the numbered button below to order:")
    return "\n".join(lines)


# ==================== Start, Main Menu & Currency Switcher ====================


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, state: FSMContext) -> None:
    await state.clear()
    u = message.from_user
    if not u:
        return

    ref_id = None
    if command.args and command.args.startswith("ref_"):
        raw_ref = command.args.replace("ref_", "", 1)
        if raw_ref.isdigit():
            ref_id = int(raw_ref)

    user = await db.ensure_user(u.id, u.username, u.full_name, referred_by=ref_id)
    ok, reason = await check_access(u.id, u.username)
    if not ok:
        await message.answer(reason)
        return

    joined, ch, url = await is_channel_member(message.bot, u.id, u.username)
    if not joined:
        await message.answer(force_join_text(ch), reply_markup=kb.force_join_kb(url, ch))
        return

    settings = await db.get_settings()
    await send_home(message, user, settings, is_owner_flag=is_owner(u.id, u.username))


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id, message.from_user.username):
        return
    await state.clear()
    await message.answer(
        f"👑 <b>{esc(config.BRAND_NAME)} — Admin Panel</b>\nSelect an action below:",
        reply_markup=kb.admin_home_kb(),
    )


@router.callback_query(F.data == "noop")
async def cb_noop(call: CallbackQuery) -> None:
    await call.answer()


@router.callback_query(F.data == "fsub:check")
async def cb_fsub_check(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    u = call.from_user
    joined, ch, url = await is_channel_member(bot, u.id, u.username)
    if not joined:
        await call.answer(f"❌ You haven't joined {ch} yet! Join first and try again.", show_alert=True)
        return
    await state.clear()
    user = await db.ensure_user(u.id, u.username, u.full_name)
    settings = await db.get_settings()
    await send_home(call, user, settings, is_owner_flag=is_owner(u.id, u.username))
    await call.answer("✅ Verified! Welcome to KING SMM PANEL!")


@router.callback_query(F.data == "menu:home")
async def cb_home(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await state.clear()
    u = call.from_user
    joined, ch, url = await is_channel_member(bot, u.id, u.username)
    if not joined:
        await safe_edit(call, force_join_text(ch), kb.force_join_kb(url, ch))
        await call.answer()
        return
    user = await db.ensure_user(u.id, u.username, u.full_name)
    settings = await db.get_settings()
    await send_home(call, user, settings, is_owner_flag=is_owner(u.id, u.username))
    await call.answer()


@router.callback_query(F.data == "menu:toggle_currency")
async def cb_toggle_currency(call: CallbackQuery) -> None:
    u = call.from_user
    new_cur = await db.toggle_user_currency(u.id)
    user = await db.ensure_user(u.id, u.username, u.full_name)
    user["currency"] = new_cur
    settings = await db.get_settings()
    await send_home(call, user, settings, is_owner_flag=is_owner(u.id, u.username))
    label = "INR (₹) — display only, payments stay in USDT" if new_cur == "INR" else "USD ($)"
    await call.answer(f"💱 Currency switched to {label}", show_alert=False)


# ==================== Profile & Referrals ====================


@router.callback_query(F.data == "menu:profile")
async def cb_profile(call: CallbackQuery, bot: Bot) -> None:
    u = call.from_user
    user = await db.ensure_user(u.id, u.username, u.full_name)
    settings = await db.get_settings()
    inr_rate = float(settings.get("usd_to_inr", config.DEFAULT_USD_TO_INR))
    cur = user.get("currency", "USD")
    me = await bot.get_me()
    ref_link = f"https://t.me/{me.username}?start=ref_{u.id}"

    bal_s = money(float(user.get("balance", 0.0)), cur, inr_rate, 2 if cur == "INR" else 4)
    dep_s = money(float(user.get("total_deposited", 0.0)), cur, inr_rate, 2)
    sp_s = money(float(user.get("total_spent", 0.0)), cur, inr_rate, 2 if cur == "INR" else 4)
    ref_s = money(float(user.get("referral_earnings", 0.0)), cur, inr_rate, 2 if cur == "INR" else 4)

    text = (
        f"👤 <b>{esc(config.BRAND_NAME)} — Account & Wallet</b>\n\n"
        f"🆔 <b>User ID:</b> <code>{u.id}</code>\n"
        f"💱 <b>Currency:</b> <code>{cur}</code> <i>(1 USD = ₹{inr_rate:.2f})</i>\n"
        f"💰 <b>Balance:</b> <code>{bal_s}</code>\n"
        f"💳 <b>Total Deposited:</b> <code>{dep_s}</code>\n"
        f"🛒 <b>Total Spent:</b> <code>{sp_s}</code>\n"
        f"📦 <b>Orders Placed:</b> <code>{user.get('orders_count', 0)}</code>\n"
        f"🎁 <b>Referral Earnings:</b> <code>{ref_s}</code>\n\n"
        f"🔗 <b>Your Referral Link ({config.REFERRAL_BONUS_PERCENT:.0f}% deposit bonus):</b>\n"
        f"<code>{ref_link}</code>"
    )
    await safe_edit(
        call,
        text,
        kb.kb(
            [
                [kb.btn(f"💱 Switch to {'USD ($)' if cur == 'INR' else 'INR (₹)'}", callback_data="menu:toggle_currency", style=kb.PRIMARY)],
                [kb.btn("🏠 Main Menu", callback_data="menu:home", style=kb.DANGER)],
            ]
        ),
    )
    await call.answer()


# ==================== Support Tickets ====================


@router.callback_query(F.data == "menu:tickets")
async def cb_tickets_start(call: CallbackQuery, state: FSMContext) -> None:
    ok, reason = await check_access(call.from_user.id, call.from_user.username)
    if not ok:
        await call.answer(reason, show_alert=True)
        return
    await state.set_state(TicketFlow.waiting_message)
    await safe_edit(
        call,
        f"🎫 <b>{esc(config.BRAND_NAME)} — Support Ticket</b>\n\n"
        f"Describe your issue (include your Order ID or TXID if applicable) and our team will reply directly here:",
        kb.kb([[kb.btn("❌ Cancel", callback_data="menu:home", style=kb.DANGER)]]),
    )
    await call.answer()


@router.message(TicketFlow.waiting_message)
async def msg_ticket_submit(message: Message, state: FSMContext, bot: Bot) -> None:
    body = (message.text or message.caption or "").strip()
    if len(body) < 3:
        await message.answer("⚠️ Please write a short description of your issue.")
        return
    await state.clear()
    u = message.from_user
    tkt = await db.create_ticket(u.id, body)
    await message.answer(
        f"✅ <b>Ticket #{tkt['ticket_id']} Opened</b>\n\n"
        f"Admin has been notified and will reply here shortly.",
        reply_markup=kb.back_home_kb(),
    )
    await notify_admins(
        bot,
        f"🎫 <b>New Support Ticket #{tkt['ticket_id']}</b>\n"
        f"👤 User: <code>{u.id}</code> (@{esc(u.username or 'none')})\n\n"
        f"💬 {esc(body)}",
        reply_markup=kb.ticket_admin_kb(tkt["ticket_id"], u.id),
    )


@router.callback_query(F.data.startswith("admin:tkt_reply:"))
async def cb_admin_tkt_reply(call: CallbackQuery, state: FSMContext) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    _, _, ticket_id, uid_str = call.data.split(":")
    await state.set_state(AdminFlow.waiting_ticket_reply)
    await state.update_data(ticket_id=ticket_id, target_uid=int(uid_str))
    await call.message.answer(
        f"💬 Send your reply for Ticket <code>#{ticket_id}</code> (User <code>{uid_str}</code>):",
        reply_markup=kb.kb([[kb.btn("❌ Cancel", callback_data="admin:home", style=kb.DANGER)]]),
    )
    await call.answer()


@router.message(AdminFlow.waiting_ticket_reply)
async def msg_admin_tkt_reply(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_owner(message.from_user.id, message.from_user.username):
        return
    data = await state.get_data()
    await state.clear()
    ticket_id = data["ticket_id"]
    target_uid = int(data["target_uid"])
    reply_text = (message.text or "").strip()
    with suppress(Exception):
        await bot.send_message(
            target_uid,
            f"🎫 <b>{esc(config.BRAND_NAME)} Support Reply — Ticket #{ticket_id}</b>\n\n{esc(reply_text)}",
            reply_markup=kb.back_home_kb(),
        )
    await message.answer(f"✅ Reply sent to user <code>{target_uid}</code>.", reply_markup=kb.admin_home_kb())


@router.callback_query(F.data.startswith("admin:tkt_close:"))
async def cb_admin_tkt_close(call: CallbackQuery) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    ticket_id = call.data.split(":")[2]
    await db.close_ticket(ticket_id)
    await safe_edit(call, f"✅ Ticket <code>#{ticket_id}</code> marked as closed.")
    await call.answer("Closed!")


# ==================== Telegram-Only 3-Level Sub-Menus ====================


@router.callback_query(F.data == "menu:categories")
async def cb_groups_menu(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await state.clear()
    u = call.from_user
    ok, reason = await check_access(u.id, u.username)
    if not ok:
        await call.answer(reason, show_alert=True)
        return
    joined, ch, url = await is_channel_member(bot, u.id, u.username)
    if not joined:
        await safe_edit(call, force_join_text(ch), kb.force_join_kb(url, ch))
        await call.answer(f"Join {ch} first!", show_alert=True)
        return

    groups = await provider.get_groups_with_counts()
    all_cats = await provider.get_exact_categories("all")
    if not all_cats:
        await safe_edit(
            call,
            "⚠️ <b>No Telegram services available right now.</b>\n"
            "Please try again shortly or contact support.",
            kb.back_home_kb(),
        )
        await call.answer()
        return

    total_svcs = sum(len(c["services"]) for c in all_cats)
    await safe_edit(
        call,
        f"🛒 <b>{esc(config.BRAND_NAME)} — Telegram Services</b>\n"
        f"Loaded <b>{total_svcs}</b> Telegram services across <b>{len(all_cats)}</b> categories.\n\n"
        f"Choose <b>All Telegram Categories</b> or select a quick group below:",
        kb.groups_kb(groups, total_cats=len(all_cats)),
    )
    await call.answer()


@router.callback_query(F.data.startswith("grp:"))
async def cb_exact_categories_page(call: CallbackQuery) -> None:
    _, group, page_str = call.data.split(":")
    page = max(0, int(page_str))
    cats = await provider.get_exact_categories(group)
    if not cats:
        await call.answer("No categories in this group.", show_alert=True)
        return

    title = (
        f"{config.BRAND_NAME} • All Telegram Categories"
        if group == "all"
        else f"{config.BRAND_NAME} • {group.title()} Categories"
    )
    text = build_categories_list_text(title, cats, page=page, per_page=8)
    await safe_edit(call, text, kb.exact_categories_kb(group, cats, page=page, per_page=8))
    await call.answer()


@router.callback_query(F.data.startswith("ecat:"))
async def cb_category_services_page(call: CallbackQuery) -> None:
    _, cat_idx_str, page_str = call.data.split(":")
    cat_idx, page = int(cat_idx_str), max(0, int(page_str))
    cat = await provider.get_category_by_idx(cat_idx)
    if not cat or not cat["services"]:
        await call.answer("Category unavailable. Try again.", show_alert=True)
        return

    settings = await db.get_settings()
    markup = float(settings.get("markup_percent", config.DEFAULT_MARKUP_PERCENT))
    inr_rate = float(settings.get("usd_to_inr", config.DEFAULT_USD_TO_INR))
    cur = await db.get_user_currency(call.from_user.id)

    text = build_services_list_text(
        cat["name"], cat["services"], markup, cur, inr_rate, page=page, per_page=6
    )
    await safe_edit(
        call,
        text,
        kb.services_page_kb(cat_idx, cat["group"], cat["services"], markup, cur, inr_rate, page=page, per_page=6),
    )
    await call.answer()


@router.callback_query(F.data == "menu:search")
async def cb_search_start(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(SearchFlow.waiting_query)
    await safe_edit(
        call,
        f"🔍 <b>Search {esc(config.BRAND_NAME)} Services</b>\n\n"
        f"Send a keyword (e.g. <code>search ranking</code>, <code>ai reaction</code>, <code>stars</code>, <code>boost</code>, <code>non-drop</code>) "
        f"or a Service ID (e.g. <code>4905</code>):",
        kb.back_home_kb(),
    )
    await call.answer()


@router.message(SearchFlow.waiting_query)
async def msg_search_query(message: Message, state: FSMContext) -> None:
    query = (message.text or "").strip()
    if not query:
        return
    await state.clear()
    matches = await provider.search_services(query)
    if not matches:
        await message.answer(
            f"❌ No Telegram services matched <code>{esc(query)}</code>.",
            reply_markup=kb.back_home_kb(),
        )
        return

    settings = await db.get_settings()
    markup = float(settings.get("markup_percent", config.DEFAULT_MARKUP_PERCENT))
    inr_rate = float(settings.get("usd_to_inr", config.DEFAULT_USD_TO_INR))
    cur = await db.get_user_currency(message.from_user.id)

    top_matches = matches[:8]
    text = build_services_list_text(
        f"Search Results: {query}", top_matches, markup, cur, inr_rate, page=0, per_page=8
    )
    await message.answer(
        text,
        reply_markup=kb.services_page_kb(-1, "all", top_matches, markup, cur, inr_rate, page=0, per_page=8),
    )


@router.callback_query(F.data.startswith("svc:"))
async def cb_service_detail(call: CallbackQuery) -> None:
    service_id = int(call.data.split(":")[1])
    svc = await provider.get_service(service_id)
    if not svc:
        await call.answer("Service not found. Try refreshing.", show_alert=True)
        return

    settings = await db.get_settings()
    markup = float(settings.get("markup_percent", config.DEFAULT_MARKUP_PERCENT))
    inr_rate = float(settings.get("usd_to_inr", config.DEFAULT_USD_TO_INR))
    cur = await db.get_user_currency(call.from_user.id)
    rate_usd = provider.calc_user_rate(svc["rate"], markup)
    price_str = money(rate_usd, cur, inr_rate, decimals=2 if cur == "INR" else 4)
    extra_usd = f" (<code>${rate_usd:.4f} USD</code>)" if cur == "INR" else ""

    refill_badge = "✅ Yes" if svc["refill"] else "❌ No"
    cancel_badge = "✅ Yes" if svc["cancel"] else "❌ No"

    text = (
        f"📌 <b>Service #{svc['service']}</b>\n"
        f"<b>{esc(svc['name'])}</b>\n\n"
        f"📂 <b>Category:</b> {esc(svc['category'])}\n"
        f"🏷 <b>Type:</b> <code>{esc(svc['type'])}</code>\n"
        f"💵 <b>Price:</b> <code>{price_str}</code> per 1,000{extra_usd}\n"
        f"📉 <b>Min Order:</b> <code>{svc['min']:,}</code>\n"
        f"📈 <b>Max Order:</b> <code>{svc['max']:,}</code>\n"
        f"♻️ <b>Refill:</b> {refill_badge}  |  🚫 <b>Cancel:</b> {cancel_badge}\n\n"
        f"Tap <b>Order This Service</b> to choose quantity and link."
    )
    await safe_edit(call, text, kb.service_detail_kb(service_id, svc["cat_idx"]))
    await call.answer()


@router.callback_query(F.data.startswith("order:start:"))
async def cb_order_start(call: CallbackQuery, state: FSMContext) -> None:
    service_id = int(call.data.split(":")[2])
    svc = await provider.get_service(service_id)
    if not svc:
        await call.answer("Service unavailable.", show_alert=True)
        return

    await state.set_state(OrderFlow.waiting_quantity)
    await state.update_data(service_id=service_id, comments=None)

    await safe_edit(
        call,
        f"🔢 <b>Step 1/2 — Select Quantity</b>\n\n"
        f"<b>Service:</b> #{svc['service']} • {esc(svc['name'])}\n"
        f"<b>Allowed Range:</b> <code>{svc['min']:,}</code> to <code>{svc['max']:,}</code>\n\n"
        f"Tap a quick button below or type any custom number:",
        kb.quantity_presets_kb(service_id, svc["min"], svc["max"]),
    )
    await call.answer()


@router.callback_query(F.data.startswith("order:qty:"))
async def cb_order_qty_preset(call: CallbackQuery, state: FSMContext) -> None:
    parts = call.data.split(":")
    service_id, qty = int(parts[2]), int(parts[3])
    svc = await provider.get_service(service_id)
    if not svc:
        await call.answer("Service expired.", show_alert=True)
        return

    await state.update_data(service_id=service_id, quantity=qty)
    await state.set_state(OrderFlow.waiting_link)

    await safe_edit(
        call,
        f"🔗 <b>Step 2/2 — Send Telegram Link</b>\n\n"
        f"<b>Service:</b> #{svc['service']} • {esc(svc['name'])}\n"
        f"<b>Quantity:</b> <code>{qty:,}</code>\n\n"
        f"Send your Telegram channel, group, bot, or post link\n"
        f"(e.g. <code>https://t.me/yourchannel</code>, <code>https://t.me/yourchannel/123</code>, or <code>@yourchannel</code>):",
        kb.kb([[kb.btn("❌ Cancel", callback_data="order:abort", style=kb.DANGER)]]),
    )
    await call.answer()


@router.message(OrderFlow.waiting_quantity)
async def msg_order_custom_qty(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").replace(",", "").strip()
    if not raw.isdigit():
        await message.answer("⚠️ Please enter a valid integer quantity.")
        return

    data = await state.get_data()
    svc = await provider.get_service(int(data["service_id"]))
    if not svc:
        await state.clear()
        await message.answer("❌ Service expired. Please start again.", reply_markup=kb.back_home_kb())
        return

    qty = int(raw)
    if qty < svc["min"] or qty > svc["max"]:
        await message.answer(
            f"⚠️ Quantity must be between <code>{svc['min']:,}</code> and <code>{svc['max']:,}</code>."
        )
        return

    await state.update_data(quantity=qty)
    await state.set_state(OrderFlow.waiting_link)
    await message.answer(
        f"🔗 <b>Step 2/2 — Send Telegram Link</b>\n\n"
        f"<b>Quantity:</b> <code>{qty:,}</code>\n"
        f"Send your Telegram channel/group/bot/post link (e.g. <code>https://t.me/yourchannel</code> or <code>@yourchannel</code>):",
        reply_markup=kb.kb([[kb.btn("❌ Cancel", callback_data="order:abort", style=kb.DANGER)]]),
    )


async def _show_order_confirmation(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    svc = await provider.get_service(int(data["service_id"]))
    qty = int(data["quantity"])
    link = str(data["link"])
    comments = data.get("comments")
    if not svc:
        await state.clear()
        await message.answer("❌ Service expired.", reply_markup=kb.back_home_kb())
        return

    settings = await db.get_settings()
    markup = float(settings.get("markup_percent", config.DEFAULT_MARKUP_PERCENT))
    inr_rate = float(settings.get("usd_to_inr", config.DEFAULT_USD_TO_INR))
    user_cost, base_cost = provider.calc_order_cost(svc["rate"], qty, markup)
    user = await db.ensure_user(message.from_user.id, message.from_user.username, message.from_user.full_name)
    bal = float(user.get("balance", 0.0))
    cur = user.get("currency", "USD")

    cost_s = money(user_cost, cur, inr_rate, 2 if cur == "INR" else 4)
    bal_s = money(bal, cur, inr_rate, 2 if cur == "INR" else 4)

    if bal < user_cost:
        await state.clear()
        shortfall = round(user_cost - bal, 4)
        short_s = money(shortfall, cur, inr_rate, 2 if cur == "INR" else 4)
        await message.answer(
            f"❌ <b>Insufficient Balance</b>\n\n"
            f"💵 <b>Order Cost:</b> <code>{cost_s}</code> (<code>${user_cost:.4f} USDT</code>)\n"
            f"💰 <b>Your Balance:</b> <code>{bal_s}</code>\n"
            f"📉 <b>Needed:</b> <code>{short_s}</code>\n\n"
            f"Tap below to add USDT funds via Binance (minimum <code>$3.00 USDT</code>):",
            reply_markup=kb.kb(
                [
                    [kb.btn("💳 Add Funds (USDT)", callback_data="menu:deposit", style=kb.SUCCESS)],
                    [kb.btn("🏠 Main Menu", callback_data="menu:home", style=kb.PRIMARY)],
                ]
            ),
        )
        return

    await state.update_data(user_cost=user_cost, base_cost=base_cost)
    await state.set_state(OrderFlow.confirm)

    after_s = money(bal - user_cost, cur, inr_rate, 2 if cur == "INR" else 4)
    extra_comments = f"💬 <b>Custom Comments:</b> <code>{len(comments.splitlines())} line(s)</code>\n" if comments else ""
    await message.answer(
        f"🧾 <b>Confirm Your {esc(config.BRAND_NAME)} Order</b>\n\n"
        f"📌 <b>Service:</b> #{svc['service']} • {esc(svc['name'])}\n"
        f"🔗 <b>Link:</b> <code>{esc(link)}</code>\n"
        f"🔢 <b>Quantity:</b> <code>{qty:,}</code>\n"
        f"{extra_comments}"
        f"💵 <b>Total Cost:</b> <code>{cost_s}</code> (<code>${user_cost:.4f} USDT</code>)\n"
        f"💰 <b>Balance After:</b> <code>{after_s}</code>\n\n"
        f"Press <b>Confirm & Execute Order</b> to submit immediately:",
        reply_markup=kb.confirm_order_kb(),
    )


@router.message(OrderFlow.waiting_link)
async def msg_order_link(message: Message, state: FSMContext) -> None:
    link = normalize_tg_link(message.text or "")
    if not link:
        await message.answer(
            "⚠️ Invalid Telegram link. Send a valid <code>https://t.me/...</code> link or <code>@username</code>."
        )
        return

    data = await state.get_data()
    svc = await provider.get_service(int(data["service_id"]))
    await state.update_data(link=link)

    if svc and "custom comment" in svc.get("type", "").lower():
        await state.set_state(OrderFlow.waiting_comments)
        await message.answer(
            "💬 <b>Custom Comments Required</b>\n\n"
            "Send your custom comments — <b>one comment per line</b> (line count will be used as quantity):",
            reply_markup=kb.kb([[kb.btn("❌ Cancel", callback_data="order:abort", style=kb.DANGER)]]),
        )
        return

    await _show_order_confirmation(message, state)


@router.message(OrderFlow.waiting_comments)
async def msg_order_comments(message: Message, state: FSMContext) -> None:
    lines = [ln.strip() for ln in (message.text or "").splitlines() if ln.strip()]
    if not lines:
        await message.answer("⚠️ Send at least one comment line.")
        return
    await state.update_data(comments="\n".join(lines), quantity=len(lines))
    await _show_order_confirmation(message, state)


@router.callback_query(F.data == "order:abort")
async def cb_order_abort(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await safe_edit(call, "❌ Order cancelled.", kb.back_home_kb())
    await call.answer()


@router.callback_query(F.data == "order:confirm", OrderFlow.confirm)
async def cb_order_confirm(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    await state.clear()

    uid = call.from_user.id
    service_id = int(data["service_id"])
    qty = int(data["quantity"])
    link = str(data["link"])
    comments = data.get("comments")
    user_cost = float(data["user_cost"])
    base_cost = float(data["base_cost"])

    svc = await provider.get_service(service_id)
    user = await db.get_user(uid)
    if not svc or not user or float(user.get("balance", 0.0)) < user_cost:
        await safe_edit(call, "❌ Insufficient balance or service unavailable.", kb.back_home_kb())
        await call.answer()
        return

    await db.adjust_balance(uid, -user_cost, is_spend=True)

    await safe_edit(call, f"⏳ <b>Executing your order on {esc(config.BRAND_NAME)}...</b>")
    res = await provider.add_order(
        service_id=service_id,
        link=link,
        quantity=qty,
        comments=comments,
    )

    if not isinstance(res, dict) or "order" not in res:
        await db.adjust_balance(uid, user_cost)
        err = res.get("error", "Order could not be placed right now.") if isinstance(res, dict) else str(res)
        await safe_edit(
            call,
            f"❌ <b>Order Failed (Balance Refunded)</b>\n\n"
            f"Reason: <code>{esc(err)}</code>\n"
            f"💰 <code>${user_cost:.4f} USDT</code> has been returned to your wallet.",
            kb.back_home_kb(),
        )
        await call.answer()
        return

    order_id = int(res["order"])
    await db.create_order(
        order_id=order_id,
        user_id=uid,
        service_id=service_id,
        service_name=svc["name"],
        link=link,
        quantity=qty,
        user_cost=user_cost,
        base_cost=base_cost,
        can_refill=svc["refill"],
        can_cancel=svc["cancel"],
    )

    await safe_edit(
        call,
        f"✅ <b>Order Placed Successfully!</b>\n\n"
        f"🆔 <b>Order ID:</b> <code>#{order_id}</code>\n"
        f"📌 <b>Service:</b> {esc(svc['name'])}\n"
        f"🔗 <b>Link:</b> <code>{esc(link)}</code>\n"
        f"🔢 <b>Quantity:</b> <code>{qty:,}</code>\n"
        f"💵 <b>Charged:</b> <code>${user_cost:.4f} USDT</code>\n"
        f"📊 <b>Status:</b> <code>Pending</code>",
        kb.kb(
            [
                [kb.btn("📦 Track Order", callback_data=f"ord:view:{order_id}", style=kb.PRIMARY)],
                [kb.btn("🛒 Order Another", callback_data="menu:categories", style=kb.SUCCESS)],
                [kb.btn("🏠 Main Menu", callback_data="menu:home", style=kb.DANGER)],
            ]
        ),
    )
    await notify_admins(
        bot,
        f"🛒 <b>New Order #{order_id}</b>\n"
        f"👤 User: <code>{uid}</code> (@{esc(call.from_user.username or 'none')})\n"
        f"📌 Service #{service_id}: {esc(svc['name'])}\n"
        f"🔢 Qty: <code>{qty:,}</code> | Charged: <code>${user_cost:.4f}</code> | Profit: <code>${user_cost - base_cost:.4f}</code>",
    )
    await call.answer("Order executed!")


# ==================== My Orders ====================


@router.callback_query(F.data == "menu:orders")
async def cb_my_orders(call: CallbackQuery) -> None:
    orders = await db.get_user_orders(call.from_user.id, limit=10)
    if not orders:
        await safe_edit(
            call,
            "📦 <b>My Orders</b>\n\nYou haven't placed any orders yet.",
            kb.kb(
                [
                    [kb.btn("🛒 Order Telegram Services", callback_data="menu:categories", style=kb.SUCCESS)],
                    [kb.btn("🏠 Main Menu", callback_data="menu:home", style=kb.PRIMARY)],
                ]
            ),
        )
        await call.answer()
        return

    await safe_edit(
        call,
        f"📦 <b>Your Recent Orders ({len(orders)})</b>\nTap any order to inspect live progress, refill, or cancel:",
        kb.orders_list_kb(orders),
    )
    await call.answer()


@router.callback_query(F.data.startswith("ord:view:") | F.data.startswith("ord:refresh:"))
async def cb_order_view(call: CallbackQuery) -> None:
    action = call.data.split(":")[1]
    order_id = int(call.data.split(":")[2])
    order = await db.get_order(order_id)
    if not order or (order["user_id"] != call.from_user.id and not is_owner(call.from_user.id, call.from_user.username)):
        await call.answer("Order not found.", show_alert=True)
        return

    if action == "refresh":
        live = await provider.get_order_status(order_id)
        if isinstance(live, dict) and "status" in live:
            new_status = str(live["status"])
            remains = int(float(live.get("remains") or 0))
            start_count = int(float(live.get("start_count") or 0))
            await db.update_order_status(order_id, new_status, remains=remains, start_count=start_count)
            order["status"] = new_status
            order["remains"] = remains
            order["start_count"] = start_count

    settings = await db.get_settings()
    inr_rate = float(settings.get("usd_to_inr", config.DEFAULT_USD_TO_INR))
    cur = await db.get_user_currency(call.from_user.id)
    cost_s = money(float(order.get("user_cost", 0.0)), cur, inr_rate, 2 if cur == "INR" else 4)

    text = (
        f"📦 <b>Order #{order['order_id']}</b>\n\n"
        f"📌 <b>Service:</b> {esc(order['service_name'])}\n"
        f"🔗 <b>Link:</b> <code>{esc(order['link'])}</code>\n"
        f"🔢 <b>Quantity:</b> <code>{order['quantity']:,}</code>\n"
        f"📊 <b>Status:</b> <code>{esc(order.get('status', 'Pending'))}</code>\n"
        f"📈 <b>Start Count:</b> <code>{order.get('start_count', 0):,}</code>\n"
        f"⏳ <b>Remains:</b> <code>{order.get('remains', 0):,}</code>\n"
        f"💵 <b>Cost:</b> <code>{cost_s}</code>"
        + ("\n✅ <b>Refunded to Wallet</b>" if order.get("refunded") is True else ("\n⏳ <b>Refund:</b> Pending Admin Review" if str(order.get("status", "")).lower() in ("canceled", "cancelled", "partial") and order.get("refunded") is False else ""))
    )
    await safe_edit(call, text, kb.order_detail_kb(order))
    await call.answer("Updated!" if action == "refresh" else "")


@router.callback_query(F.data.startswith("ord:refill:"))
async def cb_order_refill(call: CallbackQuery) -> None:
    order_id = int(call.data.split(":")[2])
    res = await provider.create_refill(order_id)
    if isinstance(res, dict) and "refill" in res:
        await call.answer(f"♻️ Refill requested! Refill ID: {res['refill']}", show_alert=True)
    else:
        err = res.get("error", "Refill not available yet.") if isinstance(res, dict) else str(res)
        await call.answer(f"⚠️ {err}", show_alert=True)


@router.callback_query(F.data.startswith("ord:cancel:"))
async def cb_order_cancel(call: CallbackQuery) -> None:
    order_id = int(call.data.split(":")[2])
    res = await provider.cancel_order(order_id)
    await call.answer(f"Cancel request sent for #{order_id}. Response: {str(res)[:100]}", show_alert=True)


# ==================== Deposit & Binance Automatic USDT Verification (Min $3.00) ====================


@router.callback_query(F.data == "menu:deposit")
async def cb_deposit_menu(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await state.clear()
    u = call.from_user
    joined, ch, url = await is_channel_member(bot, u.id, u.username)
    if not joined:
        await safe_edit(call, force_join_text(ch), kb.force_join_kb(url, ch))
        await call.answer(f"Join {ch} first!", show_alert=True)
        return

    settings = await db.get_settings()
    min_dep = max(config.HARD_MIN_DEPOSIT_USD, float(settings.get("min_deposit", 3.0)))
    inr_rate = float(settings.get("usd_to_inr", config.DEFAULT_USD_TO_INR))
    cur = await db.get_user_currency(u.id)
    inr_hint = f" (≈ ₹{min_dep * inr_rate:,.0f})" if cur == "INR" else ""
    auto_badge = (
        "🟢 <b>ON (Instant Binance Auto-Verify)</b>"
        if (binance.is_configured and settings.get("auto_verify", True))
        else "🟡 <b>Manual Admin Verification</b>"
    )

    await safe_edit(
        call,
        f"💳 <b>Add Funds — USDT Only (Binance)</b>\n\n"
        f"🤖 <b>Auto-Verification:</b> {auto_badge}\n"
        f"💵 <b>Minimum Deposit:</b> <code>${min_dep:.2f} USDT</code>{inr_hint}\n"
        f"⚠️ <i>All deposits are strictly in USD/USDT via Binance. Deposits below ${min_dep:.2f} USDT are not accepted.</i>\n\n"
        f"Choose your preferred USDT network or Binance Pay below:",
        kb.deposit_network_kb(),
    )
    await call.answer()


@router.callback_query(F.data.startswith("dep:net:"))
async def cb_deposit_network(call: CallbackQuery) -> None:
    network = call.data.split(":")[2]
    settings = await db.get_settings()
    min_dep = max(config.HARD_MIN_DEPOSIT_USD, float(settings.get("min_deposit", 3.0)))
    await safe_edit(
        call,
        f"💳 <b>Deposit USDT via {esc(network)}</b>\n\n"
        f"💵 <b>Minimum Deposit:</b> <code>${min_dep:.2f} USDT</code>\n"
        f"Select how much USDT you want to add:",
        kb.deposit_amount_kb(network, min_deposit=min_dep),
    )
    await call.answer()


@router.callback_query(F.data.startswith("dep:amt:"))
async def cb_deposit_preset_amount(call: CallbackQuery) -> None:
    _, _, network, amt_str = call.data.split(":")
    amt = float(amt_str)
    settings = await db.get_settings()
    min_dep = max(config.HARD_MIN_DEPOSIT_USD, float(settings.get("min_deposit", 3.0)))
    if amt < min_dep:
        await call.answer(f"⚠️ Minimum deposit is ${min_dep:.2f} USDT.", show_alert=True)
        return
    await _send_invoice(call, network, amt)


@router.callback_query(F.data.startswith("dep:custom:"))
async def cb_deposit_custom_start(call: CallbackQuery, state: FSMContext) -> None:
    network = call.data.split(":")[2]
    settings = await db.get_settings()
    min_dep = max(config.HARD_MIN_DEPOSIT_USD, float(settings.get("min_deposit", 3.0)))
    await state.set_state(DepositFlow.waiting_custom_amount)
    await state.update_data(network=network)
    await safe_edit(
        call,
        f"✏️ <b>Enter Deposit Amount in USD/USDT ({esc(network)})</b>\n\n"
        f"Send the USDT amount (strictly <b>${min_dep:.2f} USDT</b> or higher), e.g. <code>5</code> or <code>15</code>:",
        kb.kb([[kb.btn("❌ Cancel", callback_data="menu:deposit", style=kb.DANGER)]]),
    )
    await call.answer()


@router.message(DepositFlow.waiting_custom_amount)
async def msg_deposit_custom_amount(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").replace("$", "").strip()
    try:
        amount = float(raw)
    except ValueError:
        await message.answer("⚠️ Send a valid USDT number (e.g. <code>5</code> or <code>10</code>).")
        return

    settings = await db.get_settings()
    min_dep = max(config.HARD_MIN_DEPOSIT_USD, float(settings.get("min_deposit", 3.0)))
    if amount < min_dep:
        await message.answer(
            f"❌ <b>Minimum deposit is <code>${min_dep:.2f} USDT</code>.</b>\n"
            f"You cannot deposit below <code>${min_dep:.2f} USD</code>. Please enter <code>{min_dep:.0f}</code> or higher:"
        )
        return

    data = await state.get_data()
    network = data.get("network", "TRC20")
    await state.clear()
    await _send_invoice(message, network, amount)


async def _send_invoice(target: CallbackQuery | Message, network: str, base_amount: float) -> None:
    uid = target.from_user.id
    inv = await db.create_invoice(uid, base_amount, network)
    addr = deposit_address_for_network(network)
    label = "Binance Pay ID" if network == "BINANCE_PAY" else f"USDT {network} Address"

    text = (
        f"🧾 <b>USDT Deposit Invoice #{inv['invoice_id']}</b>\n\n"
        f"🌐 <b>Method:</b> <code>{esc(network)}</code>\n"
        f"💵 <b>Send EXACT Amount:</b> <code>{inv['expected_amount']:.2f} USDT</code>\n"
        f"📍 <b>{label}:</b>\n<code>{esc(addr or 'Set address in .env')}</code>\n\n"
        f"⚡ <i>Sending the exact amount (<code>{inv['expected_amount']:.2f} USDT</code>) lets Binance auto-credit your wallet within 30–60 seconds!</i>\n"
        f"⏱ Valid for <b>{config.INVOICE_EXPIRE_MINUTES} minutes</b>. Or tap <b>Submit TXID</b> if you sent a different amount."
    )
    markup = kb.invoice_kb(inv["invoice_id"], addr)
    if isinstance(target, CallbackQuery):
        await safe_edit(target, text, markup)
        await target.answer()
    else:
        await target.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith("dep:cancel:"))
async def cb_deposit_cancel(call: CallbackQuery) -> None:
    invoice_id = call.data.split(":")[2]
    await db.mark_invoice_status(invoice_id, "cancelled")
    await safe_edit(call, f"❌ Invoice <code>{esc(invoice_id)}</code> cancelled.", kb.back_home_kb())
    await call.answer()


@router.callback_query(F.data.startswith("dep:check:"))
async def cb_deposit_check_now(call: CallbackQuery, bot: Bot) -> None:
    invoice_id = call.data.split(":")[2]
    inv = await db.get_invoice(invoice_id)
    if not inv:
        await call.answer("Invoice not found.", show_alert=True)
        return
    if inv["status"] == "paid":
        await call.answer("✅ Already paid and credited!", show_alert=True)
        return
    if not binance.is_configured:
        await call.answer("Tap Submit TXID for quick admin approval.", show_alert=True)
        return

    await call.answer("Checking Binance deposits...")
    matched = await _try_match_single_invoice(bot, inv)
    if not matched:
        await call.message.answer(
            f"⏳ <b>Payment not detected on Binance yet for <code>{inv['expected_amount']:.2f} USDT</code>.</b>\n"
            f"Wait 1–2 minutes for confirmation and tap <b>Check Payment Now</b> again, or submit your TXID."
        )


@router.callback_query(F.data.startswith("dep:submit_tx:"))
async def cb_deposit_submit_tx(call: CallbackQuery, state: FSMContext) -> None:
    invoice_id = call.data.split(":")[2]
    await state.set_state(DepositFlow.waiting_txid)
    await state.update_data(invoice_id=invoice_id)
    await safe_edit(
        call,
        f"🧾 <b>Submit TXID / Binance Pay Order ID</b>\n\n"
        f"Invoice: <code>{esc(invoice_id)}</code>\n"
        f"Paste your Transaction Hash (TXID) or Binance Pay Order ID below. "
        f"I will auto-verify it on Binance immediately (or send it to Admin if manual review is needed):",
        kb.kb([[kb.btn("❌ Cancel", callback_data="menu:home", style=kb.DANGER)]]),
    )
    await call.answer()


@router.callback_query(F.data == "dep:txid_direct")
async def cb_deposit_txid_direct(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(DepositFlow.waiting_direct_txid)
    await safe_edit(
        call,
        "🧾 <b>Instant Binance TXID Verification</b>\n\n"
        "Send your USDT Transaction Hash (TXID) or Binance Pay Order ID below.\n"
        "If confirmed on Binance (minimum <code>$3.00 USDT</code>), your wallet will be credited automatically!",
        kb.kb([[kb.btn("❌ Cancel", callback_data="menu:deposit", style=kb.DANGER)]]),
    )
    await call.answer()


@router.message(DepositFlow.waiting_txid)
@router.message(DepositFlow.waiting_direct_txid)
async def msg_verify_txid(message: Message, state: FSMContext, bot: Bot) -> None:
    tx_id = (message.text or "").strip()
    if len(tx_id) < 6:
        await message.answer("⚠️ Please paste a valid TXID or Binance Pay Order ID.")
        return

    data = await state.get_data()
    invoice_id = data.get("invoice_id", "")
    await state.clear()

    if await db.tx_exists(tx_id):
        await message.answer(
            "⚠️ <b>This TXID has already been used/credited.</b>",
            reply_markup=kb.back_home_kb(),
        )
        return

    settings = await db.get_settings()
    min_dep = max(config.HARD_MIN_DEPOSIT_USD, float(settings.get("min_deposit", 3.0)))

    if binance.is_configured:
        found = await binance.find_by_txid(tx_id)
        if found:
            if float(found["amount"]) < min_dep:
                await message.answer(
                    f"❌ <b>Deposit Below Minimum</b>\n\n"
                    f"Detected <code>${found['amount']:.2f} USDT</code>, which is below the <code>${min_dep:.2f} USDT</code> minimum. "
                    f"Please open a Support Ticket if you need assistance.",
                    reply_markup=kb.back_home_kb(),
                )
                return

            pay = await db.record_verified_payment(
                user_id=message.from_user.id,
                amount=found["amount"],
                tx_id=found["tx_id"],
                network=found["network"],
                method="binance_pay" if found["method"] == "binance_pay" else "binance_auto",
                invoice_id=invoice_id,
            )
            if pay:
                if invoice_id:
                    await db.mark_invoice_status(invoice_id, "paid", tx_id=found["tx_id"])
                user = await db.get_user(message.from_user.id)
                await message.answer(
                    f"✅ <b>USDT Payment Auto-Verified via Binance!</b>\n\n"
                    f"💵 <b>Credited:</b> <code>+${found['amount']:.2f} USDT</code>\n"
                    f"🌐 <b>Network:</b> <code>{esc(found['network'])}</code>\n"
                    f"🧾 <b>TXID:</b> <code>{esc(found['tx_id'])}</code>\n"
                    f"💰 <b>New Balance:</b> <code>${user['balance']:.4f} USDT</code>",
                    reply_markup=kb.main_menu_kb(
                        is_owner=is_owner(message.from_user.id, message.from_user.username),
                        currency=user.get("currency", "USD"),
                    ),
                )
                await notify_admins(
                    bot,
                    f"💚 <b>Auto-Verified USDT Deposit</b>\n"
                    f"👤 User: <code>{message.from_user.id}</code> (@{esc(message.from_user.username or 'none')})\n"
                    f"💵 Amount: <code>${found['amount']:.2f} USDT</code> ({esc(found['network'])})\n"
                    f"🧾 TXID: <code>{esc(found['tx_id'])}</code>",
                )
                return

    inv = await db.get_invoice(invoice_id) if invoice_id else None
    est_amount = float(inv["expected_amount"]) if inv else 0.0
    net = inv["network"] if inv else "USDT"
    req = await db.create_manual_payment_request(
        user_id=message.from_user.id,
        amount=est_amount,
        tx_id=tx_id,
        network=net,
        note=f"Invoice {invoice_id}" if invoice_id else "Direct TXID submission",
    )

    await message.answer(
        f"🕒 <b>Submitted for Admin Payment Verification</b>\n\n"
        f"Binance did not auto-match this TXID yet, so it has been sent to Admin for quick verification.\n"
        f"🆔 <b>Request ID:</b> <code>{req['payment_id']}</code>\n"
        f"🧾 <b>TXID:</b> <code>{esc(tx_id)}</code>",
        reply_markup=kb.back_home_kb(),
    )
    await notify_admins(
        bot,
        f"🔔 <b>Manual Payment Verification Needed</b>\n\n"
        f"🆔 <b>Req ID:</b> <code>{req['payment_id']}</code>\n"
        f"👤 <b>User:</b> <code>{message.from_user.id}</code> (@{esc(message.from_user.username or 'none')})\n"
        f"💵 <b>Expected Amount:</b> <code>${est_amount:.2f} USDT</code> ({esc(net)})\n"
        f"🧾 <b>TXID:</b> <code>{esc(tx_id)}</code>",
        reply_markup=kb.admin_verify_payment_kb(req["payment_id"]),
    )


# ==================== Admin Panel ====================


@router.callback_query(F.data == "admin:home")
async def cb_admin_home(call: CallbackQuery, state: FSMContext) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        await call.answer("Admin only.", show_alert=True)
        return
    await state.clear()
    await safe_edit(
        call,
        f"👑 <b>{esc(config.BRAND_NAME)} — Admin Panel</b>\nManage payments, broadcast, users, and panel settings:",
        kb.admin_home_kb(),
    )
    await call.answer()


@router.callback_query(F.data == "admin:stats")
async def cb_admin_stats(call: CallbackQuery) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    a = await db.get_payment_analytics()
    t, w, m, all_t = a["today"], a["week"], a["month"], a["all_time"]

    text = (
        f"📊 <b>{esc(config.BRAND_NAME)} — Payment Analytics (USDT)</b>\n\n"
        f"📅 <b>Today (Day):</b>\n"
        f"  • Received: <code>${t['total_usdt']:.2f}</code> ({t['pay_count']} deposits | Auto: <code>${t['auto_usdt']:.2f}</code>)\n"
        f"  • Orders: <code>{t['orders']}</code> | Sales: <code>${t['sales']:.2f}</code> | Profit: <code>${t['profit']:.2f}</code>\n\n"
        f"📆 <b>This Week (7 Days):</b>\n"
        f"  • Received: <code>${w['total_usdt']:.2f}</code> ({w['pay_count']} deposits | Auto: <code>${w['auto_usdt']:.2f}</code>)\n"
        f"  • Orders: <code>{w['orders']}</code> | Sales: <code>${w['sales']:.2f}</code> | Profit: <code>${w['profit']:.2f}</code>\n\n"
        f"🗓 <b>This Month (30 Days):</b>\n"
        f"  • Received: <code>${m['total_usdt']:.2f}</code> ({m['pay_count']} deposits | Auto: <code>${m['auto_usdt']:.2f}</code>)\n"
        f"  • Orders: <code>{m['orders']}</code> | Sales: <code>${m['sales']:.2f}</code> | Profit: <code>${m['profit']:.2f}</code>\n\n"
        f"🏆 <b>All-Time Total:</b>\n"
        f"  • Total Received: <code>${all_t['total_usdt']:.2f} USDT</code> ({all_t['pay_count']} deposits)\n"
        f"  • Total Profit: <code>${all_t['profit']:.2f}</code> | 👥 Users: <code>{a['total_users']}</code>\n"
        f"  • ⏳ Pending Manual Verifications: <code>{a['pending_manual']}</code>"
    )
    await safe_edit(
        call,
        text,
        kb.kb(
            [
                [kb.btn("🔄 Refresh Stats", callback_data="admin:stats", style=kb.PRIMARY)],
                [kb.btn("⬅️ Back to Admin", callback_data="admin:home", style=kb.DANGER)],
            ]
        ),
    )
    await call.answer()


@router.callback_query(F.data == "admin:balance")
async def cb_admin_balance(call: CallbackQuery) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    res = await provider.get_balance()
    if isinstance(res, dict) and "balance" in res:
        text = (
            f"💰 <b>{esc(config.BRAND_NAME)} — Panel Balance</b>\n\n"
            f"Available Balance: <code>{esc(res['balance'])} {esc(res.get('currency', 'USD'))}</code>"
        )
    else:
        text = f"⚠️ Could not fetch panel balance: <code>{esc(res)}</code>"
    await safe_edit(
        call,
        text,
        kb.kb([[kb.btn("⬅️ Back to Admin", callback_data="admin:home", style=kb.PRIMARY)]]),
    )
    await call.answer()


@router.callback_query(F.data == "admin:sync")
async def cb_admin_sync(call: CallbackQuery) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    await call.answer("Syncing Telegram services...")
    svcs = await provider.get_telegram_services(force_refresh=True)
    cats = await provider.get_exact_categories("all")
    await safe_edit(
        call,
        f"✅ <b>Synced {esc(config.BRAND_NAME)} Catalog!</b>\n"
        f"Loaded <b>{len(svcs)}</b> Telegram services across <b>{len(cats)}</b> categories.",
        kb.kb([[kb.btn("⬅️ Back to Admin", callback_data="admin:home", style=kb.PRIMARY)]]),
    )


# ---- Pending Manual Payments ----


@router.callback_query(F.data == "admin:pending_pay")
async def cb_admin_pending_pay(call: CallbackQuery) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    pending = await db.get_pending_manual_payments()
    if not pending:
        await safe_edit(
            call,
            "✅ <b>No pending manual payment verifications.</b>",
            kb.kb([[kb.btn("⬅️ Back to Admin", callback_data="admin:home", style=kb.PRIMARY)]]),
        )
        await call.answer()
        return

    await call.answer(f"Showing {len(pending)} pending request(s).")
    for p in pending[:5]:
        await call.message.answer(
            f"🧾 <b>Pending Payment #{p['payment_id']}</b>\n"
            f"👤 User: <code>{p['user_id']}</code>\n"
            f"💵 Amount: <code>${p['amount']:.2f} USDT</code> ({esc(p['network'])})\n"
            f"🔗 TXID: <code>{esc(p['tx_id'])}</code>",
            reply_markup=kb.admin_verify_payment_kb(p["payment_id"]),
        )


@router.callback_query(F.data.startswith("admin:pay_ok:"))
async def cb_admin_pay_ok(call: CallbackQuery, bot: Bot) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    pay_id = call.data.split(":")[2]
    doc = await db.approve_manual_payment(pay_id, call.from_user.id)
    if not doc:
        await call.answer("Already processed.", show_alert=True)
        return
    await safe_edit(
        call,
        f"✅ <b>Approved Payment #{pay_id}</b>\n"
        f"Credited <code>${doc['amount']:.2f} USDT</code> to user <code>{doc['user_id']}</code>.",
    )
    with suppress(Exception):
        await bot.send_message(
            doc["user_id"],
            f"✅ <b>Your Payment Was Approved!</b>\n\n"
            f"💵 <b>Credited:</b> <code>+${doc['amount']:.2f} USDT</code>\n"
            f"🧾 <b>TXID:</b> <code>{esc(doc['tx_id'])}</code>",
            reply_markup=kb.back_home_kb(),
        )
    await call.answer("Approved!")


@router.callback_query(F.data.startswith("admin:pay_no:"))
async def cb_admin_pay_no(call: CallbackQuery, bot: Bot) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    pay_id = call.data.split(":")[2]
    doc = await db.reject_manual_payment(pay_id, call.from_user.id)
    if not doc:
        await call.answer("Already processed.", show_alert=True)
        return
    await safe_edit(call, f"❌ <b>Rejected Payment #{pay_id}</b> (User <code>{doc['user_id']}</code>).")
    with suppress(Exception):
        await bot.send_message(
            doc["user_id"],
            f"❌ <b>Your Payment Request #{pay_id} Was Rejected.</b>\n"
            f"Please double-check your TXID or open a support ticket.",
        )
    await call.answer("Rejected.")


# ---- Broadcast ----


@router.callback_query(F.data == "admin:broadcast")
async def cb_admin_broadcast(call: CallbackQuery, state: FSMContext) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    await state.set_state(AdminFlow.waiting_broadcast)
    await safe_edit(
        call,
        "📢 <b>Advanced Broadcast</b>\n\n"
        "Send any message (text, photo, video, or media with caption) to broadcast to all active users:",
        kb.kb([[kb.btn("❌ Cancel", callback_data="admin:home", style=kb.DANGER)]]),
    )
    await call.answer()


@router.message(AdminFlow.waiting_broadcast)
async def msg_admin_broadcast_run(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id, message.from_user.username):
        return
    await state.clear()

    user_ids = await db.get_all_user_ids()
    total = len(user_ids)
    status_msg = await message.answer(f"📢 Broadcasting to <b>{total}</b> users...")

    sent = blocked = failed = 0
    for idx, uid in enumerate(user_ids, start=1):
        try:
            await message.copy_to(chat_id=uid)
            sent += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 0.5)
            with suppress(Exception):
                await message.copy_to(chat_id=uid)
                sent += 1
        except TelegramForbiddenError:
            blocked += 1
        except Exception:
            failed += 1

        if idx % 25 == 0 or idx == total:
            pct = int((idx / max(total, 1)) * 100)
            bar = "█" * (pct // 10) + "░" * (10 - pct // 10)
            with suppress(Exception):
                await status_msg.edit_text(
                    f"📢 <b>Broadcasting...</b> [{bar}] {pct}%\n"
                    f"✅ Sent: <code>{sent}</code> | 🚫 Blocked: <code>{blocked}</code> | ❌ Failed: <code>{failed}</code>"
                )
        await asyncio.sleep(0.05)

    await status_msg.edit_text(
        f"✅ <b>Broadcast Complete!</b>\n\n"
        f"👥 Total Targets: <code>{total}</code>\n"
        f"✅ Delivered: <code>{sent}</code>\n"
        f"🚫 Blocked Bot: <code>{blocked}</code>\n"
        f"❌ Failed: <code>{failed}</code>",
        reply_markup=kb.admin_home_kb(),
    )


# ---- User Management ----


@router.callback_query(F.data == "admin:user")
async def cb_admin_user(call: CallbackQuery, state: FSMContext) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    await state.set_state(AdminFlow.waiting_user_query)
    await safe_edit(
        call,
        "👥 <b>Manage User</b>\n\nSend the user's Telegram ID or <code>@username</code>:",
        kb.kb([[kb.btn("❌ Cancel", callback_data="admin:home", style=kb.DANGER)]]),
    )
    await call.answer()


@router.message(AdminFlow.waiting_user_query)
async def msg_admin_user_lookup(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id, message.from_user.username):
        return
    await state.clear()
    u = await db.find_user(message.text or "")
    if not u:
        await message.answer("❌ User not found.", reply_markup=kb.admin_home_kb())
        return
    await message.answer(
        f"👤 <b>User Details</b>\n\n"
        f"🆔 ID: <code>{u['user_id']}</code>\n"
        f"📛 Name: {esc(u.get('full_name'))} (@{esc(u.get('username') or 'none')})\n"
        f"💰 Balance: <code>${u.get('balance', 0.0):.4f} USDT</code>\n"
        f"💳 Deposited: <code>${u.get('total_deposited', 0.0):.2f}</code>\n"
        f"📦 Orders: <code>{u.get('orders_count', 0)}</code>\n"
        f"🚫 Banned: <code>{u.get('banned', False)}</code>",
        reply_markup=kb.admin_user_actions_kb(u["user_id"], bool(u.get("banned"))),
    )


@router.callback_query(F.data.startswith("admin:addbal:") | F.data.startswith("admin:subbal:"))
async def cb_admin_bal_prompt(call: CallbackQuery, state: FSMContext) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    parts = call.data.split(":")
    op = parts[1]
    target_uid = int(parts[2])
    await state.set_state(AdminFlow.waiting_balance_delta)
    await state.update_data(target_uid=target_uid, sign=1 if op == "addbal" else -1)
    word = "add to" if op == "addbal" else "deduct from"
    await safe_edit(
        call,
        f"💵 Enter USDT amount to <b>{word}</b> user <code>{target_uid}</code>:",
        kb.kb([[kb.btn("❌ Cancel", callback_data="admin:home", style=kb.DANGER)]]),
    )
    await call.answer()


@router.message(AdminFlow.waiting_balance_delta)
async def msg_admin_bal_apply(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_owner(message.from_user.id, message.from_user.username):
        return
    try:
        amt = abs(float((message.text or "").replace("$", "").strip()))
    except ValueError:
        await message.answer("⚠️ Enter a valid number.")
        return
    data = await state.get_data()
    await state.clear()
    delta = amt * int(data["sign"])
    target_uid = int(data["target_uid"])
    new_bal = await db.adjust_balance(target_uid, delta, is_deposit=(delta > 0))
    await message.answer(
        f"✅ Updated user <code>{target_uid}</code> by <code>{delta:+.2f} USDT</code>.\n"
        f"New Balance: <code>${new_bal:.4f} USDT</code>",
        reply_markup=kb.admin_home_kb(),
    )
    with suppress(Exception):
        await bot.send_message(
            target_uid,
            f"💳 <b>Wallet Updated by Admin:</b> <code>{delta:+.2f} USDT</code>\n"
            f"💰 <b>New Balance:</b> <code>${new_bal:.4f} USDT</code>",
        )


@router.callback_query(F.data.startswith("admin:ban:"))
async def cb_admin_ban_toggle(call: CallbackQuery) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    target_uid = int(call.data.split(":")[2])
    u = await db.get_user(target_uid)
    if not u:
        return
    new_state = not bool(u.get("banned"))
    await db.set_banned(target_uid, new_state)
    await call.answer("User banned." if new_state else "User unbanned.", show_alert=True)
    await safe_edit(
        call,
        f"👤 User <code>{target_uid}</code> status: <b>{'BANNED' if new_state else 'ACTIVE'}</b>",
        kb.admin_user_actions_kb(target_uid, new_state),
    )


# ---- Live Bot Settings (Welcome Image, INR Rate, Min Deposit >= $3, Force Join) ----


@router.callback_query(F.data == "admin:settings")
async def cb_admin_settings(call: CallbackQuery) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    s = await db.get_settings()
    await safe_edit(call, f"⚙️ <b>{esc(config.BRAND_NAME)} — Live Bot Settings</b>", kb.admin_settings_kb(s))
    await call.answer()


@router.callback_query(F.data == "admin:toggle_autoverify")
async def cb_toggle_autoverify(call: CallbackQuery) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    s = await db.get_settings()
    await db.update_setting("auto_verify", not s.get("auto_verify", True))
    s = await db.get_settings()
    await safe_edit(call, f"⚙️ <b>{esc(config.BRAND_NAME)} — Live Bot Settings</b>", kb.admin_settings_kb(s))
    await call.answer("Updated!")


@router.callback_query(F.data == "admin:toggle_fsub")
async def cb_toggle_fsub(call: CallbackQuery) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    s = await db.get_settings()
    await db.update_setting("force_join_enabled", not s.get("force_join_enabled", True))
    s = await db.get_settings()
    await safe_edit(call, f"⚙️ <b>{esc(config.BRAND_NAME)} — Live Bot Settings</b>", kb.admin_settings_kb(s))
    await call.answer("Updated!")


@router.callback_query(F.data == "admin:toggle_maint")
async def cb_toggle_maint(call: CallbackQuery) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    s = await db.get_settings()
    await db.update_setting("maintenance", not s.get("maintenance", False))
    s = await db.get_settings()
    await safe_edit(call, f"⚙️ <b>{esc(config.BRAND_NAME)} — Live Bot Settings</b>", kb.admin_settings_kb(s))
    await call.answer("Updated!")


@router.callback_query(F.data == "admin:set_markup")
async def cb_set_markup(call: CallbackQuery, state: FSMContext) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    await state.set_state(AdminFlow.waiting_markup)
    await safe_edit(call, "📈 Send new profit markup percentage (e.g. <code>25</code> for +25%):")
    await call.answer()


@router.message(AdminFlow.waiting_markup)
async def msg_set_markup(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id, message.from_user.username):
        return
    try:
        val = float((message.text or "").replace("%", "").strip())
        assert val >= 0
    except Exception:
        await message.answer("⚠️ Send a non-negative number (e.g. <code>20</code>).")
        return
    await state.clear()
    await db.update_setting("markup_percent", val)
    s = await db.get_settings()
    await message.answer(f"✅ Profit markup set to <b>{val}%</b>.", reply_markup=kb.admin_settings_kb(s))


@router.callback_query(F.data == "admin:set_mindep")
async def cb_set_mindep(call: CallbackQuery, state: FSMContext) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    await state.set_state(AdminFlow.waiting_min_deposit)
    await safe_edit(
        call,
        f"💵 Send new minimum USDT deposit (minimum allowed is <b>${config.HARD_MIN_DEPOSIT_USD:.2f}</b>, e.g. <code>3</code> or <code>5</code>):",
    )
    await call.answer()


@router.message(AdminFlow.waiting_min_deposit)
async def msg_set_mindep(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id, message.from_user.username):
        return
    try:
        val = float((message.text or "").replace("$", "").strip())
    except ValueError:
        await message.answer("⚠️ Send a valid number.")
        return
    if val < config.HARD_MIN_DEPOSIT_USD:
        await message.answer(f"⚠️ Minimum deposit cannot be set below <code>${config.HARD_MIN_DEPOSIT_USD:.2f} USDT</code>.")
        return
    await state.clear()
    await db.update_setting("min_deposit", val)
    s = await db.get_settings()
    await message.answer(f"✅ Minimum deposit set to <b>${val:.2f} USDT</b>.", reply_markup=kb.admin_settings_kb(s))


@router.callback_query(F.data == "admin:set_inr_rate")
async def cb_set_inr_rate(call: CallbackQuery, state: FSMContext) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    await state.set_state(AdminFlow.waiting_inr_rate)
    await safe_edit(call, "🇮🇳 Send the display conversion rate for <b>1 USD in INR</b> (e.g. <code>86</code> or <code>87.5</code>):")
    await call.answer()


@router.message(AdminFlow.waiting_inr_rate)
async def msg_set_inr_rate(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id, message.from_user.username):
        return
    try:
        val = float((message.text or "").replace("₹", "").strip())
        assert val > 0
    except Exception:
        await message.answer("⚠️ Send a valid positive number (e.g. <code>86</code>).")
        return
    await state.clear()
    await db.update_setting("usd_to_inr", val)
    s = await db.get_settings()
    await message.answer(f"✅ INR display rate updated: <b>1 USD = ₹{val:.2f}</b>.", reply_markup=kb.admin_settings_kb(s))


@router.callback_query(F.data == "admin:set_welcome_img")
async def cb_set_welcome_img(call: CallbackQuery, state: FSMContext) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    await state.set_state(AdminFlow.waiting_welcome_photo)
    await safe_edit(
        call,
        "🖼 <b>Set Welcome Image</b>\n\n"
        "Send any photo (banner/logo) now. It will automatically be shown on <code>/start</code> and the Main Menu:",
        kb.kb([[kb.btn("❌ Cancel", callback_data="admin:settings", style=kb.DANGER)]]),
    )
    await call.answer()


@router.message(AdminFlow.waiting_welcome_photo, F.photo)
async def msg_save_welcome_img(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id, message.from_user.username):
        return
    file_id = message.photo[-1].file_id
    await state.clear()
    await db.update_setting("welcome_photo_id", file_id)
    s = await db.get_settings()
    await message.answer(
        "✅ <b>Welcome Image Saved!</b> Send <code>/start</code> to preview it.",
        reply_markup=kb.admin_settings_kb(s),
    )


@router.message(AdminFlow.waiting_welcome_photo)
async def msg_welcome_img_invalid(message: Message) -> None:
    await message.answer("⚠️ Please send a <b>Photo</b> (not a document or text).")


@router.callback_query(F.data == "admin:del_welcome_img")
async def cb_del_welcome_img(call: CallbackQuery) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    await db.update_setting("welcome_photo_id", "")
    s = await db.get_settings()
    await safe_edit(call, "🗑 Welcome image removed.", kb.admin_settings_kb(s))
    await call.answer("Removed!")




@router.callback_query(F.data.startswith("admin:ref_ok:"))
async def cb_admin_ref_ok(call: CallbackQuery, bot: Bot) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    parts = call.data.split(":")
    oid = int(parts[2])
    amt = float(parts[3])
    order = await db.get_order(oid)
    if not order:
        await call.answer("Order not found.", show_alert=True)
        return
    if order.get("refunded") is True:
        await call.answer("Already refunded!", show_alert=True)
        return
    await db.adjust_balance(order["user_id"], amt)
    await db.update_order_status(oid, order.get("status", "Canceled"), refunded=True)
    await safe_edit(
        call,
        f"✅ <b>Refund Approved for Order #{oid}</b>\n"
        f"Credited <code>+${amt:.4f} USDT</code> to user <code>{order['user_id']}</code>.",
    )
    with suppress(Exception):
        await bot.send_message(
            order["user_id"],
            f"💰 <b>Refund Credited — Order #{oid}</b>\n\n"
            f"💵 <b>Amount:</b> <code>+${amt:.4f} USDT</code> added to your wallet.",
            reply_markup=kb.back_home_kb(),
        )
    await call.answer("Refunded!")


@router.callback_query(F.data.startswith("admin:ref_no:"))
async def cb_admin_ref_no(call: CallbackQuery) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    oid = int(call.data.split(":")[2])
    order = await db.get_order(oid)
    if order:
        await db.update_order_status(oid, order.get("status", "Canceled"), refunded="dismissed")
    await safe_edit(call, f"❌ Refund dismissed for Order <code>#{oid}</code>.")
    await call.answer("Dismissed.")


@router.callback_query(F.data == "admin:set_lowbal")
async def cb_set_lowbal(call: CallbackQuery, state: FSMContext) -> None:
    if not is_owner(call.from_user.id, call.from_user.username):
        return
    await state.set_state(AdminFlow.waiting_low_balance)
    await safe_edit(call, "⚠️ Send the low-balance alert threshold in USD (e.g. <code>10</code>, or <code>0</code> to disable):")
    await call.answer()


@router.message(AdminFlow.waiting_low_balance)
async def msg_set_lowbal(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id, message.from_user.username):
        return
    try:
        val = float((message.text or "").replace("$", "").strip())
        assert val >= 0
    except Exception:
        await message.answer("⚠️ Send a non-negative number (e.g. <code>10</code>).")
        return
    await state.clear()
    await db.update_setting("low_balance_alert", val)
    s = await db.get_settings()
    await message.answer(f"✅ Low-balance alert threshold set to <b>${val:.2f}</b>.", reply_markup=kb.admin_settings_kb(s))


# ==================== Background Watchers ====================


async def _try_match_single_invoice(bot: Bot, inv: dict[str, Any]) -> bool:
    txs = await binance.fetch_all_recent_usdt(lookback_hours=6)
    return await _match_invoice_against_txs(bot, inv, txs)


async def _match_invoice_against_txs(
    bot: Bot, inv: dict[str, Any], txs: list[dict[str, Any]]
) -> bool:
    expected = round(float(inv["expected_amount"]), 2)
    created_ms = int(inv["created_at"].timestamp() * 1000) - 60_000

    for tx in txs:
        if tx["timestamp_ms"] < created_ms:
            continue
        if abs(round(tx["amount"], 2) - expected) > 0.009:
            continue
        if await db.tx_exists(tx["tx_id"]):
            continue

        pay = await db.record_verified_payment(
            user_id=inv["user_id"],
            amount=tx["amount"],
            tx_id=tx["tx_id"],
            network=tx["network"],
            method="binance_pay" if tx["method"] == "binance_pay" else "binance_auto",
            invoice_id=inv["invoice_id"],
        )
        if not pay:
            continue

        await db.mark_invoice_status(inv["invoice_id"], "paid", tx_id=tx["tx_id"])
        user = await db.get_user(inv["user_id"])
        new_bal = user["balance"] if user else tx["amount"]
        cur = user.get("currency", "USD") if user else "USD"

        with suppress(Exception):
            await bot.send_message(
                inv["user_id"],
                f"✅ <b>USDT Deposit Auto-Verified!</b>\n\n"
                f"🧾 <b>Invoice:</b> <code>{inv['invoice_id']}</code>\n"
                f"💵 <b>Received:</b> <code>+{tx['amount']:.2f} USDT</code> ({esc(tx['network'])})\n"
                f"🔗 <b>TXID:</b> <code>{esc(tx['tx_id'])}</code>\n"
                f"💰 <b>New Balance:</b> <code>${new_bal:.4f} USDT</code>",
                reply_markup=kb.main_menu_kb(is_owner=is_owner(inv["user_id"]), currency=cur),
            )
        await notify_admins(
            bot,
            f"💚 <b>Auto-Verified Binance USDT Payment</b>\n"
            f"👤 User: <code>{inv['user_id']}</code>\n"
            f"💵 Amount: <code>${tx['amount']:.2f} USDT</code> ({esc(tx['network'])})\n"
            f"🧾 TXID: <code>{esc(tx['tx_id'])}</code>",
        )
        return True
    return False


async def binance_payment_watcher(bot: Bot) -> None:
    logger.info("Binance auto-payment watcher started (every %ds).", config.PAYMENT_POLL_INTERVAL)
    while True:
        try:
            settings = await db.get_settings()
            if binance.is_configured and settings.get("auto_verify", True):
                pending = await db.get_pending_invoices()
                if pending:
                    txs = await binance.fetch_all_recent_usdt(lookback_hours=6)
                    if txs:
                        for inv in pending:
                            await _match_invoice_against_txs(bot, inv, txs)
        except Exception as exc:
            logger.error("Payment watcher error: %s", exc)
        await asyncio.sleep(config.PAYMENT_POLL_INTERVAL)


async def order_status_watcher(bot: Bot) -> None:
    logger.info("Order status watcher started (every %ds).", config.ORDER_SYNC_INTERVAL)
    while True:
        try:
            active = await db.get_active_orders(limit=100)
            if active:
                ids = [int(o["order_id"]) for o in active]
                statuses = await provider.get_multi_order_status(ids)
                for o in active:
                    oid = int(o["order_id"])
                    info = statuses.get(str(oid))
                    if not isinstance(info, dict) or "status" not in info:
                        continue

                    new_status = str(info["status"])
                    remains = int(float(info.get("remains") or 0))
                    start_count = int(float(info.get("start_count") or 0))
                    old_status = o.get("status")

                    if new_status != old_status or remains != o.get("remains"):
                        # Never auto-refund canceled/partial orders — keep in Order History and alert Admin for manual approval
                        calc_refund = 0.0
                        if new_status.lower() in ("canceled", "cancelled"):
                            calc_refund = float(o["user_cost"])
                        elif new_status.lower() == "partial" and remains > 0:
                            qty = max(1, int(o["quantity"]))
                            calc_refund = round(float(o["user_cost"]) * (remains / qty), 4)

                        await db.update_order_status(
                            oid,
                            new_status,
                            remains=remains,
                            start_count=start_count,
                        )

                        if new_status.lower() in ("completed", "canceled", "cancelled", "partial"):
                            with suppress(Exception):
                                await bot.send_message(
                                    o["user_id"],
                                    f"📦 <b>Order #{oid} Update</b>\n\n"
                                    f"📌 {esc(o['service_name'])}\n"
                                    f"📊 <b>Status:</b> <code>{esc(new_status)}</code>\n"
                                    f"⏳ <b>Remains:</b> <code>{remains:,}</code>",
                                )
                            if calc_refund > 0 and not o.get("refunded"):
                                await notify_admins(
                                    bot,
                                    f"⚠️ <b>Order #{oid} {esc(new_status)} — Manual Refund Review</b>\n\n"
                                    f"👤 User: <code>{o['user_id']}</code>\n"
                                    f"📌 {esc(o['service_name'])}\n"
                                    f"⏳ Remains: <code>{remains:,} / {o['quantity']:,}</code>\n"
                                    f"💵 Suggested Refund: <code>${calc_refund:.4f} USDT</code>\n"
                                    f"<i>(Not auto-refunded. Approve when ready.)</i>",
                                    reply_markup=kb.admin_refund_kb(oid, calc_refund),
                                )
        except Exception as exc:
            logger.error("Order status watcher error: %s", exc)
        await asyncio.sleep(config.ORDER_SYNC_INTERVAL)




async def low_balance_watcher(bot: Bot) -> None:
    """Pings Owner when upstream panel balance drops below configured threshold (at most once every 6 hours)."""
    last_alert_ts = 0.0
    while True:
        try:
            settings = await db.get_settings()
            threshold = float(settings.get("low_balance_alert", config.DEFAULT_LOW_BALANCE_ALERT))
            if threshold > 0 and config.PROSMM_API_KEY:
                res = await provider.get_balance()
                if isinstance(res, dict) and "balance" in res:
                    bal = float(res["balance"])
                    now_ts = asyncio.get_running_loop().time()
                    if bal < threshold and (now_ts - last_alert_ts) > 21600:
                        last_alert_ts = now_ts
                        await notify_admins(
                            bot,
                            f"⚠️ <b>Low Panel Balance Alert!</b>\n\n"
                            f"💰 Current Balance: <code>${bal:.2f} USD</code>\n"
                            f"📉 Alert Threshold: <code>${threshold:.2f} USD</code>\n\n"
                            f"Please top up your panel balance from Binance so orders keep running smoothly.",
                        )
        except Exception as exc:
            logger.error("Low-balance watcher error: %s", exc)
        await asyncio.sleep(600)


# ==================== Entrypoint ====================


async def main() -> None:
    if not config.BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing in .env")

    await db.init_indexes()
    logger.info("MongoDB connected & indexes ensured.")

    if config.PROSMM_API_KEY:
        await provider.get_telegram_services(force_refresh=True)

    bot = Bot(
        token=config.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    pay_task = asyncio.create_task(binance_payment_watcher(bot))
    ord_task = asyncio.create_task(order_status_watcher(bot))
    bal_task = asyncio.create_task(low_balance_watcher(bot))
    try:
        logger.info("Starting %s polling...", config.BRAND_NAME)
        await dp.start_polling(bot)
    finally:
        pay_task.cancel()
        ord_task.cancel()
        bal_task.cancel()
        await provider.close()
        await binance.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
