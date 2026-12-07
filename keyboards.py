from typing import Any

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

import config

PRIMARY = "primary"
SUCCESS = "success"
DANGER = "danger"

NUM_EMOJIS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]


def fmt_price(usd_amount: float, currency: str, inr_rate: float, decimals: int = 2) -> str:
    """Format a USD amount into USD ($) or INR (₹) for display."""
    if currency == "INR":
        val = usd_amount * inr_rate
        return f"₹{val:,.{decimals}f}"
    return f"${usd_amount:,.{decimals}f}"


def btn(
    text: str,
    callback_data: str | None = None,
    url: str | None = None,
    copy_text: str | None = None,
    style: str | None = None,
) -> InlineKeyboardButton:
    kwargs: dict[str, Any] = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    elif url is not None:
        kwargs["url"] = url
    elif copy_text is not None:
        kwargs["copy_text"] = CopyTextButton(text=copy_text)

    if style:
        try:
            return InlineKeyboardButton(**kwargs, style=style)
        except TypeError:
            pass
    return InlineKeyboardButton(**kwargs)


def kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ---------------- Main Menu ----------------


def main_menu_kb(is_owner: bool = False, currency: str = "USD") -> InlineKeyboardMarkup:
    cur_label = "💱 Currency: INR (₹)" if currency == "INR" else "💱 Currency: USD ($)"
    rows = [
        [btn("🛒 New Order • Telegram Services", callback_data="menu:categories", style=PRIMARY)],
        [
            btn("💳 Add Funds (USDT)", callback_data="menu:deposit", style=SUCCESS),
            btn("📦 My Orders", callback_data="menu:orders", style=PRIMARY),
        ],
        [
            btn("🔍 Search Service", callback_data="menu:search"),
            btn("👤 Account & Wallet", callback_data="menu:profile"),
        ],
        [
            btn(cur_label, callback_data="menu:toggle_currency", style=PRIMARY),
            btn("🎫 Support Tickets", callback_data="menu:tickets"),
        ],
        [btn("💬 Direct Support (@Spideyweba)", url=f"https://t.me/{config.SUPPORT_USERNAME}")],
    ]
    if is_owner:
        rows.append([btn("👑 Admin Control Panel", callback_data="admin:home", style=DANGER)])
    return kb(rows)


def back_home_kb() -> InlineKeyboardMarkup:
    return kb([[btn("🏠 Main Menu", callback_data="menu:home", style=PRIMARY)]])


def force_join_kb(channel_url: str, channel_label: str) -> InlineKeyboardMarkup:
    return kb(
        [
            [btn(f"📢 Join {channel_label}", url=channel_url, style=PRIMARY)],
            [btn("✅ I've Joined — Verify", callback_data="fsub:check", style=SUCCESS)],
        ]
    )


# ---------------- Level 1: Telegram Sub-Menu Groups ----------------


def groups_kb(
    groups: list[tuple[str, str, int, int]],
    total_cats: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [btn(f"📋 All Telegram Categories ({total_cats})", callback_data="grp:all:0", style=SUCCESS)]
    ]
    for key, label, cat_cnt, svc_cnt in groups:
        rows.append(
            [btn(f"{label} • {cat_cnt} ({svc_cnt})", callback_data=f"grp:{key}:0", style=PRIMARY)]
        )
    rows.append(
        [
            btn("🔍 Search Service", callback_data="menu:search", style=PRIMARY),
            btn("🏠 Main Menu", callback_data="menu:home", style=DANGER),
        ]
    )
    return kb(rows)


# ---------------- Level 2: Exact Panel Categories ----------------


def exact_categories_kb(
    group: str,
    categories: list[dict[str, Any]],
    page: int = 0,
    per_page: int = 8,
) -> InlineKeyboardMarkup:
    start = page * per_page
    chunk = categories[start : start + per_page]
    total_pages = max(1, (len(categories) + per_page - 1) // per_page)

    rows: list[list[InlineKeyboardButton]] = []
    # 2 compact numbered buttons per row — full category names are shown clearly in the message above!
    row: list[InlineKeyboardButton] = []
    for idx, cat in enumerate(chunk):
        num = NUM_EMOJIS[idx] if idx < len(NUM_EMOJIS) else f"{idx + 1}."
        cnt = len(cat["services"])
        row.append(btn(f"{num} Open ({cnt})", callback_data=f"ecat:{cat['idx']}:0", style=PRIMARY))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)

    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(btn("⬅️ Prev", callback_data=f"grp:{group}:{page - 1}", style=PRIMARY))
        nav.append(btn(f"📄 {page + 1}/{total_pages}", callback_data="noop"))
        if page + 1 < total_pages:
            nav.append(btn("Next ➡️", callback_data=f"grp:{group}:{page + 1}", style=PRIMARY))
        rows.append(nav)

    rows.append(
        [
            btn("⬅️ Service Groups", callback_data="menu:categories", style=PRIMARY),
            btn("🏠 Home", callback_data="menu:home", style=DANGER),
        ]
    )
    return kb(rows)


# ---------------- Level 3: Services Inside an Exact Category ----------------


def services_page_kb(
    cat_idx: int,
    group: str,
    services: list[dict[str, Any]],
    markup: float,
    currency: str = "USD",
    inr_rate: float = 86.0,
    page: int = 0,
    per_page: int = 6,
) -> InlineKeyboardMarkup:
    start = page * per_page
    chunk = services[start : start + per_page]
    total_pages = max(1, (len(services) + per_page - 1) // per_page)

    rows: list[list[InlineKeyboardButton]] = []
    # Put number + price + ID cleanly on each button so price is NEVER truncated on mobile!
    # Full service names & limits are printed in full in the message body above.
    row: list[InlineKeyboardButton] = []
    for idx, svc in enumerate(chunk):
        num = NUM_EMOJIS[idx] if idx < len(NUM_EMOJIS) else f"{idx + 1}."
        user_rate_usd = round(svc["rate"] * (1.0 + markup / 100.0), 4)
        price_str = fmt_price(user_rate_usd, currency, inr_rate, decimals=2 if currency == "INR" else 3)
        row.append(
            btn(
                f"{num} {price_str}/1k • #{svc['service']}",
                callback_data=f"svc:{svc['service']}",
                style=PRIMARY,
            )
        )
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)

    if total_pages > 1 and cat_idx >= 0:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(btn("⬅️ Prev", callback_data=f"ecat:{cat_idx}:{page - 1}", style=PRIMARY))
        nav.append(btn(f"📄 {page + 1}/{total_pages}", callback_data="noop"))
        if page + 1 < total_pages:
            nav.append(btn("Next ➡️", callback_data=f"ecat:{cat_idx}:{page + 1}", style=PRIMARY))
        rows.append(nav)

    back_cb = f"grp:{group}:0" if cat_idx >= 0 else "menu:categories"
    rows.append(
        [
            btn("⬅️ Categories", callback_data=back_cb, style=PRIMARY),
            btn("🏠 Home", callback_data="menu:home", style=DANGER),
        ]
    )
    return kb(rows)


def service_detail_kb(service_id: int, cat_idx: int) -> InlineKeyboardMarkup:
    return kb(
        [
            [btn("⚡ Order This Service", callback_data=f"order:start:{service_id}", style=SUCCESS)],
            [
                btn("⬅️ Back to Services", callback_data=f"ecat:{cat_idx}:0", style=PRIMARY),
                btn("🏠 Home", callback_data="menu:home", style=DANGER),
            ],
        ]
    )


def quantity_presets_kb(service_id: int, min_q: int, max_q: int) -> InlineKeyboardMarkup:
    candidates = [min_q, 100, 250, 500, 1000, 2500, 5000, 10000]
    valid = sorted({q for q in candidates if min_q <= q <= max_q})[:6]
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for q in valid:
        row.append(btn(f"{q:,}", callback_data=f"order:qty:{service_id}:{q}", style=PRIMARY))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([btn("❌ Cancel Order", callback_data="menu:home", style=DANGER)])
    return kb(rows)


def confirm_order_kb() -> InlineKeyboardMarkup:
    return kb(
        [
            [btn("✅ Confirm & Execute Order", callback_data="order:confirm", style=SUCCESS)],
            [btn("❌ Cancel", callback_data="order:abort", style=DANGER)],
        ]
    )


# ---------------- Deposit (USDT Binance Only — Min $3.00) ----------------


def deposit_network_kb() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if config.USDT_TRC20_ADDRESS:
        rows.append([btn("🟢 USDT (TRC20 • Tron)", callback_data="dep:net:TRC20", style=SUCCESS)])
    if config.USDT_BEP20_ADDRESS:
        rows.append([btn("🟡 USDT (BEP20 • BSC)", callback_data="dep:net:BEP20", style=PRIMARY)])
    if config.BINANCE_PAY_ID:
        rows.append([btn("⚡ Binance Pay (0% Fee)", callback_data="dep:net:BINANCE_PAY", style=SUCCESS)])
    if not rows:
        rows.append([btn("⚡ Binance USDT Deposit", callback_data="dep:net:TRC20", style=SUCCESS)])
    rows.append([btn("🧾 Verify by TXID Directly", callback_data="dep:txid_direct", style=PRIMARY)])
    rows.append([btn("🏠 Main Menu", callback_data="menu:home", style=DANGER)])
    return kb(rows)


def deposit_amount_kb(network: str, min_deposit: float = 3.0) -> InlineKeyboardMarkup:
    presets = [a for a in [3, 5, 10, 25, 50, 100] if a >= min_deposit]
    if not presets:
        presets = [int(min_deposit), int(min_deposit * 2), int(min_deposit * 5)]
    rows = [
        [btn(f"${a} USDT", callback_data=f"dep:amt:{network}:{a}", style=SUCCESS) for a in presets[:3]],
    ]
    if len(presets) > 3:
        rows.append(
            [btn(f"${a} USDT", callback_data=f"dep:amt:{network}:{a}", style=SUCCESS) for a in presets[3:6]]
        )
    rows.append([btn("✏️ Enter Custom Amount (Min $3)", callback_data=f"dep:custom:{network}", style=PRIMARY)])
    rows.append([btn("⬅️ Back", callback_data="menu:deposit", style=DANGER)])
    return kb(rows)


def invoice_kb(invoice_id: str, address_or_id: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if address_or_id:
        rows.append([btn("📋 Copy Address / Pay ID", copy_text=address_or_id, style=PRIMARY)])
    rows.append([btn("🔄 Check Payment Now", callback_data=f"dep:check:{invoice_id}", style=SUCCESS)])
    rows.append([btn("🧾 Submit TXID / Order ID", callback_data=f"dep:submit_tx:{invoice_id}", style=PRIMARY)])
    rows.append([btn("❌ Cancel Invoice", callback_data=f"dep:cancel:{invoice_id}", style=DANGER)])
    return kb(rows)


# ---------------- User Orders ----------------


def orders_list_kb(orders: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for o in orders[:8]:
        oid = o["order_id"]
        st = o.get("status", "Pending")
        rows.append([btn(f"#{oid} • {st} • Qty {o['quantity']:,}", callback_data=f"ord:view:{oid}")])
    rows.append(
        [
            btn("🔄 Refresh All", callback_data="menu:orders", style=PRIMARY),
            btn("🏠 Home", callback_data="menu:home", style=DANGER),
        ]
    )
    return kb(rows)


def order_detail_kb(order: dict[str, Any]) -> InlineKeyboardMarkup:
    oid = order["order_id"]
    rows: list[list[InlineKeyboardButton]] = [
        [btn("🔄 Live Status Check", callback_data=f"ord:refresh:{oid}", style=PRIMARY)]
    ]
    action_row: list[InlineKeyboardButton] = []
    if order.get("can_refill"):
        action_row.append(btn("♻️ Request Refill", callback_data=f"ord:refill:{oid}", style=SUCCESS))
    if order.get("can_cancel"):
        action_row.append(btn("🚫 Cancel Order", callback_data=f"ord:cancel:{oid}", style=DANGER))
    if action_row:
        rows.append(action_row)
    rows.append([btn("⬅️ My Orders", callback_data="menu:orders", style=PRIMARY)])
    return kb(rows)


# ---------------- Support Tickets ----------------


def ticket_admin_kb(ticket_id: str, user_id: int) -> InlineKeyboardMarkup:
    return kb(
        [
            [
                btn("💬 Reply to User", callback_data=f"admin:tkt_reply:{ticket_id}:{user_id}", style=PRIMARY),
                btn("✅ Close Ticket", callback_data=f"admin:tkt_close:{ticket_id}", style=SUCCESS),
            ]
        ]
    )


# ---------------- Admin Panel ----------------


def admin_home_kb() -> InlineKeyboardMarkup:
    return kb(
        [
            [btn("📊 Day / Week / Month Payments", callback_data="admin:stats", style=PRIMARY)],
            [
                btn("📢 Broadcast", callback_data="admin:broadcast", style=PRIMARY),
                btn("🧾 Verify Payments", callback_data="admin:pending_pay", style=SUCCESS),
            ],
            [
                btn("👥 Manage User", callback_data="admin:user", style=PRIMARY),
                btn("💰 Panel Balance", callback_data="admin:balance", style=SUCCESS),
            ],
            [
                btn("🔄 Sync TG Services", callback_data="admin:sync", style=PRIMARY),
                btn("⚙️ Bot Settings", callback_data="admin:settings", style=PRIMARY),
            ],
            [btn("🏠 Exit Admin", callback_data="menu:home", style=DANGER)],
        ]
    )


def admin_settings_kb(settings: dict[str, Any]) -> InlineKeyboardMarkup:
    auto_v = "ON ✅" if settings.get("auto_verify", True) else "OFF ❌"
    fsub = "ON ✅" if settings.get("force_join_enabled", True) else "OFF ❌"
    fch = settings.get("force_channel") or config.FORCE_JOIN_CHANNEL
    maint = "ON 🔴" if settings.get("maintenance", False) else "OFF 🟢"
    has_img = bool(settings.get("welcome_photo_id"))
    inr_rate = float(settings.get("usd_to_inr", config.DEFAULT_USD_TO_INR))

    rows = [
        [btn(f"📈 Markup: {settings.get('markup_percent', 20)}%", callback_data="admin:set_markup", style=PRIMARY), btn(f"⚠️ Low Bal Alert: ${settings.get('low_balance_alert', 10.0):.0f}", callback_data="admin:set_lowbal", style=PRIMARY)],
        [
            btn(f"💵 Min Deposit: ${settings.get('min_deposit', 3.0):.2f}", callback_data="admin:set_mindep", style=PRIMARY),
            btn(f"🇮🇳 1 USD = ₹{inr_rate:.2f}", callback_data="admin:set_inr_rate", style=PRIMARY),
        ],
        [btn("🖼 Set Welcome Image" + (" ✅" if has_img else ""), callback_data="admin:set_welcome_img", style=SUCCESS)],
    ]
    if has_img:
        rows.append([btn("🗑 Remove Welcome Image", callback_data="admin:del_welcome_img", style=DANGER)])
    rows.extend(
        [
            [btn(f"📢 Force Join ({fch}): {fsub}", callback_data="admin:toggle_fsub", style=PRIMARY)],
            [btn(f"🤖 Binance Auto-Verify: {auto_v}", callback_data="admin:toggle_autoverify", style=SUCCESS)],
            [btn(f"🛠 Maintenance Mode: {maint}", callback_data="admin:toggle_maint", style=DANGER)],
            [btn("⬅️ Back to Admin", callback_data="admin:home", style=PRIMARY)],
        ]
    )
    return kb(rows)


def admin_verify_payment_kb(payment_id: str) -> InlineKeyboardMarkup:
    return kb(
        [
            [
                btn("✅ Approve & Credit", callback_data=f"admin:pay_ok:{payment_id}", style=SUCCESS),
                btn("❌ Reject", callback_data=f"admin:pay_no:{payment_id}", style=DANGER),
            ]
        ]
    )


def admin_user_actions_kb(user_id: int, is_banned: bool) -> InlineKeyboardMarkup:
    ban_label = "🔓 Unban User" if is_banned else "🚫 Ban User"
    ban_style = SUCCESS if is_banned else DANGER
    return kb(
        [
            [
                btn("➕ Add Balance", callback_data=f"admin:addbal:{user_id}", style=SUCCESS),
                btn("➖ Deduct Balance", callback_data=f"admin:subbal:{user_id}", style=DANGER),
            ],
            [btn(ban_label, callback_data=f"admin:ban:{user_id}", style=ban_style)],
            [btn("⬅️ Back to Admin", callback_data="admin:home", style=PRIMARY)],
        ]
    )


def admin_refund_kb(order_id: int, refund_amount: float) -> InlineKeyboardMarkup:
    return kb(
        [
            [
                btn(f"✅ Refund ${refund_amount:.4f}", callback_data=f"admin:ref_ok:{order_id}:{refund_amount:.4f}", style=SUCCESS),
                btn("❌ Dismiss", callback_data=f"admin:ref_no:{order_id}", style=DANGER),
            ]
        ]
    )
