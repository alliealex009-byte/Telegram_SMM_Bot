import random
from datetime import datetime, timedelta, timezone
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

import config


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Database:
    """Async MongoDB layer for users, orders, invoices, payments, tickets, and analytics."""

    def __init__(self, uri: str | None = None, db_name: str | None = None):
        self.client = AsyncIOMotorClient(uri or config.MONGO_URI)
        self.db: AsyncIOMotorDatabase = self.client[db_name or config.MONGO_DB_NAME]
        self.users = self.db["users"]
        self.orders = self.db["orders"]
        self.invoices = self.db["invoices"]
        self.payments = self.db["payments"]
        self.tickets = self.db["tickets"]
        self.settings = self.db["settings"]

    async def init_indexes(self) -> None:
        await self.users.create_index("user_id", unique=True)
        await self.orders.create_index("order_id", unique=True)
        await self.orders.create_index([("user_id", 1), ("created_at", -1)])
        await self.orders.create_index("status")
        await self.invoices.create_index("invoice_id", unique=True)
        await self.invoices.create_index([("status", 1), ("expires_at", 1)])
        await self.payments.create_index("tx_id", unique=True, sparse=True)
        await self.payments.create_index([("status", 1), ("created_at", -1)])
        await self.tickets.create_index("ticket_id", unique=True)

        await self.settings.update_one(
            {"_id": "global"},
            {
                "$setOnInsert": {
                    "markup_percent": config.DEFAULT_MARKUP_PERCENT,
                    "min_deposit": config.DEFAULT_MIN_DEPOSIT,
                    "usd_to_inr": config.DEFAULT_USD_TO_INR,
                    "low_balance_alert": config.DEFAULT_LOW_BALANCE_ALERT,
                    "welcome_photo_id": "",
                    "auto_verify": True,
                    "maintenance": False,
                    "force_channel": config.FORCE_JOIN_CHANNEL,
                    "force_join_enabled": bool(config.FORCE_JOIN_CHANNEL),
                }
            },
            upsert=True,
        )
        # Ensure existing deployments also enforce at least $3 min deposit
        doc = await self.settings.find_one({"_id": "global"})
        if doc and float(doc.get("min_deposit", 0)) < config.HARD_MIN_DEPOSIT_USD:
            await self.settings.update_one(
                {"_id": "global"}, {"$set": {"min_deposit": config.HARD_MIN_DEPOSIT_USD}}
            )

    # ---------------- Settings ----------------

    async def get_settings(self) -> dict[str, Any]:
        doc = await self.settings.find_one({"_id": "global"})
        if not doc:
            await self.init_indexes()
            doc = await self.settings.find_one({"_id": "global"})
        base = {
            "markup_percent": config.DEFAULT_MARKUP_PERCENT,
            "min_deposit": config.DEFAULT_MIN_DEPOSIT,
            "usd_to_inr": config.DEFAULT_USD_TO_INR,
            "low_balance_alert": config.DEFAULT_LOW_BALANCE_ALERT,
            "welcome_photo_id": "",
            "auto_verify": True,
            "maintenance": False,
            "force_channel": config.FORCE_JOIN_CHANNEL,
            "force_join_enabled": bool(config.FORCE_JOIN_CHANNEL),
        }
        if doc:
            base.update(doc)
        base["min_deposit"] = max(config.HARD_MIN_DEPOSIT_USD, float(base.get("min_deposit", 3.0)))
        return base

    async def update_setting(self, key: str, value: Any) -> None:
        if key == "min_deposit":
            value = max(config.HARD_MIN_DEPOSIT_USD, float(value))
        await self.settings.update_one(
            {"_id": "global"}, {"$set": {key: value}}, upsert=True
        )

    # ---------------- Users ----------------

    async def ensure_user(
        self,
        user_id: int,
        username: str | None = None,
        full_name: str = "",
        referred_by: int | None = None,
    ) -> dict[str, Any]:
        existing = await self.users.find_one({"user_id": user_id})
        if existing:
            await self.users.update_one(
                {"user_id": user_id},
                {
                    "$set": {
                        "username": username or "",
                        "full_name": full_name,
                        "last_active": utcnow(),
                    }
                },
            )
            existing["username"] = username or ""
            existing["full_name"] = full_name
            existing.setdefault("currency", "USD")
            return existing

        doc = {
            "user_id": user_id,
            "username": username or "",
            "full_name": full_name,
            "currency": "USD",
            "balance": 0.0,
            "total_deposited": 0.0,
            "total_spent": 0.0,
            "orders_count": 0,
            "referred_by": referred_by if referred_by and referred_by != user_id else None,
            "referral_earnings": 0.0,
            "banned": False,
            "joined_at": utcnow(),
            "last_active": utcnow(),
        }
        await self.users.insert_one(doc)
        return doc

    async def get_user(self, user_id: int) -> dict[str, Any] | None:
        doc = await self.users.find_one({"user_id": user_id})
        if doc:
            doc.setdefault("currency", "USD")
        return doc

    async def get_user_currency(self, user_id: int) -> str:
        doc = await self.users.find_one({"user_id": user_id}, {"currency": 1})
        cur = (doc.get("currency") if doc else "USD") or "USD"
        return "INR" if cur == "INR" else "USD"

    async def toggle_user_currency(self, user_id: int) -> str:
        cur = await self.get_user_currency(user_id)
        new_cur = "INR" if cur == "USD" else "USD"
        await self.users.update_one(
            {"user_id": user_id}, {"$set": {"currency": new_cur}}, upsert=True
        )
        return new_cur

    async def find_user(self, query: str) -> dict[str, Any] | None:
        q = query.strip().lstrip("@")
        if q.isdigit():
            return await self.users.find_one({"user_id": int(q)})
        return await self.users.find_one({"username": {"$regex": f"^{q}$", "$options": "i"}})

    async def adjust_balance(
        self,
        user_id: int,
        delta: float,
        is_deposit: bool = False,
        is_spend: bool = False,
    ) -> float:
        inc: dict[str, Any] = {"balance": round(delta, 4)}
        if is_deposit and delta > 0:
            inc["total_deposited"] = round(delta, 4)
        if is_spend and delta < 0:
            inc["total_spent"] = round(abs(delta), 4)
            inc["orders_count"] = 1
        updated = await self.users.find_one_and_update(
            {"user_id": user_id},
            {"$inc": inc},
            return_document=True,
        )
        return round(float(updated["balance"]), 4) if updated else 0.0

    async def set_banned(self, user_id: int, banned: bool) -> None:
        await self.users.update_one({"user_id": user_id}, {"$set": {"banned": banned}})

    async def get_all_user_ids(self) -> list[int]:
        cursor = self.users.find({"banned": {"$ne": True}}, {"user_id": 1})
        return [doc["user_id"] async for doc in cursor]

    async def count_users(self) -> int:
        return await self.users.count_documents({})

    # ---------------- Support Tickets ----------------

    async def create_ticket(self, user_id: int, message_text: str) -> dict[str, Any]:
        now = utcnow()
        ticket_id = f"TKT{int(now.timestamp())}{random.randint(10, 99)}"
        doc = {
            "ticket_id": ticket_id,
            "user_id": user_id,
            "message": message_text,
            "status": "open",
            "created_at": now,
        }
        await self.tickets.insert_one(doc)
        return doc

    async def close_ticket(self, ticket_id: str) -> None:
        await self.tickets.update_one(
            {"ticket_id": ticket_id},
            {"$set": {"status": "closed", "closed_at": utcnow()}},
        )

    # ---------------- Invoices (Unique-Amount USDT Auto-Match) ----------------

    async def create_invoice(
        self, user_id: int, base_amount: float, network: str
    ) -> dict[str, Any]:
        now = utcnow()
        expires = now + timedelta(minutes=config.INVOICE_EXPIRE_MINUTES)

        active_cursor = self.invoices.find(
            {"status": "pending", "expires_at": {"$gt": now}},
            {"expected_amount": 1},
        )
        used_amounts = {round(float(d["expected_amount"]), 2) async for d in active_cursor}

        expected = round(base_amount, 2)
        for _ in range(90):
            cents = random.randint(1, 99) / 100.0
            candidate = round(int(base_amount) + cents, 2)
            if candidate < base_amount:
                candidate = round(base_amount + cents, 2)
            if candidate not in used_amounts:
                expected = candidate
                break

        invoice_id = f"INV{int(now.timestamp())}{random.randint(100, 999)}"
        doc = {
            "invoice_id": invoice_id,
            "user_id": user_id,
            "base_amount": round(base_amount, 2),
            "expected_amount": expected,
            "network": network,
            "status": "pending",
            "created_at": now,
            "expires_at": expires,
        }
        await self.invoices.insert_one(doc)
        return doc

    async def get_invoice(self, invoice_id: str) -> dict[str, Any] | None:
        return await self.invoices.find_one({"invoice_id": invoice_id})

    async def get_pending_invoices(self) -> list[dict[str, Any]]:
        now = utcnow()
        await self.invoices.update_many(
            {"status": "pending", "expires_at": {"$lte": now}},
            {"$set": {"status": "expired"}},
        )
        cursor = self.invoices.find({"status": "pending", "expires_at": {"$gt": now}})
        return [doc async for doc in cursor]

    async def mark_invoice_status(self, invoice_id: str, status: str, tx_id: str = "") -> None:
        upd: dict[str, Any] = {"status": status, "updated_at": utcnow()}
        if tx_id:
            upd["tx_id"] = tx_id
        await self.invoices.update_one({"invoice_id": invoice_id}, {"$set": upd})

    # ---------------- Payments (Auto & Manual Verification) ----------------

    async def tx_exists(self, tx_id: str) -> bool:
        if not tx_id:
            return False
        doc = await self.payments.find_one({"tx_id": tx_id.strip()})
        return doc is not None

    async def record_verified_payment(
        self,
        user_id: int,
        amount: float,
        tx_id: str,
        network: str,
        method: str = "binance_auto",
        invoice_id: str = "",
    ) -> dict[str, Any] | None:
        now = utcnow()
        pay_id = f"PAY{int(now.timestamp())}{random.randint(100, 999)}"
        doc = {
            "payment_id": pay_id,
            "user_id": user_id,
            "amount": round(amount, 4),
            "tx_id": tx_id.strip(),
            "network": network,
            "method": method,
            "invoice_id": invoice_id,
            "status": "approved",
            "created_at": now,
            "verified_at": now,
        }
        try:
            await self.payments.insert_one(doc)
        except Exception:
            return None

        await self.adjust_balance(user_id, amount, is_deposit=True)

        if config.REFERRAL_BONUS_PERCENT > 0:
            user = await self.get_user(user_id)
            ref_id = user.get("referred_by") if user else None
            if ref_id:
                bonus = round(amount * (config.REFERRAL_BONUS_PERCENT / 100.0), 4)
                if bonus > 0:
                    await self.users.update_one(
                        {"user_id": ref_id},
                        {"$inc": {"balance": bonus, "referral_earnings": bonus}},
                    )
        return doc

    async def create_manual_payment_request(
        self,
        user_id: int,
        amount: float,
        tx_id: str,
        network: str,
        note: str = "",
    ) -> dict[str, Any]:
        now = utcnow()
        pay_id = f"REQ{int(now.timestamp())}{random.randint(100, 999)}"
        doc = {
            "payment_id": pay_id,
            "user_id": user_id,
            "amount": round(amount, 4),
            "tx_id": tx_id.strip() or f"MANUAL-{pay_id}",
            "network": network,
            "method": "manual",
            "note": note,
            "status": "pending",
            "created_at": now,
        }
        await self.payments.insert_one(doc)
        return doc

    async def get_pending_manual_payments(self, limit: int = 15) -> list[dict[str, Any]]:
        cursor = (
            self.payments.find({"status": "pending"})
            .sort("created_at", -1)
            .limit(limit)
        )
        return [d async for d in cursor]

    async def approve_manual_payment(self, payment_id: str, admin_id: int) -> dict[str, Any] | None:
        doc = await self.payments.find_one_and_update(
            {"payment_id": payment_id, "status": "pending"},
            {
                "$set": {
                    "status": "approved",
                    "method": "manual_approved",
                    "verified_by": admin_id,
                    "verified_at": utcnow(),
                }
            },
            return_document=True,
        )
        if not doc:
            return None
        await self.adjust_balance(doc["user_id"], float(doc["amount"]), is_deposit=True)
        return doc

    async def reject_manual_payment(self, payment_id: str, admin_id: int) -> dict[str, Any] | None:
        return await self.payments.find_one_and_update(
            {"payment_id": payment_id, "status": "pending"},
            {
                "$set": {
                    "status": "rejected",
                    "verified_by": admin_id,
                    "verified_at": utcnow(),
                }
            },
            return_document=True,
        )

    # ---------------- Orders ----------------

    async def create_order(
        self,
        order_id: int,
        user_id: int,
        service_id: int,
        service_name: str,
        link: str,
        quantity: int,
        user_cost: float,
        base_cost: float,
        can_refill: bool = False,
        can_cancel: bool = False,
    ) -> dict[str, Any]:
        doc = {
            "order_id": order_id,
            "user_id": user_id,
            "service_id": service_id,
            "service_name": service_name,
            "link": link,
            "quantity": quantity,
            "user_cost": round(user_cost, 4),
            "base_cost": round(base_cost, 5),
            "profit": round(user_cost - base_cost, 4),
            "status": "Pending",
            "remains": quantity,
            "start_count": 0,
            "can_refill": can_refill,
            "can_cancel": can_cancel,
            "refunded": False,
            "created_at": utcnow(),
            "updated_at": utcnow(),
        }
        await self.orders.insert_one(doc)
        return doc

    async def get_order(self, order_id: int) -> dict[str, Any] | None:
        return await self.orders.find_one({"order_id": order_id})

    async def get_user_orders(self, user_id: int, limit: int = 10) -> list[dict[str, Any]]:
        cursor = (
            self.orders.find({"user_id": user_id})
            .sort("created_at", -1)
            .limit(limit)
        )
        return [d async for d in cursor]

    async def get_active_orders(self, limit: int = 100) -> list[dict[str, Any]]:
        cursor = (
            self.orders.find(
                {"status": {"$nin": ["Completed", "Canceled", "Cancelled", "Partial"]}}
            )
            .sort("created_at", -1)
            .limit(limit)
        )
        return [d async for d in cursor]

    async def update_order_status(
        self,
        order_id: int,
        status: str,
        remains: int | None = None,
        start_count: int | None = None,
        refunded: bool | None = None,
    ) -> None:
        upd: dict[str, Any] = {"status": status, "updated_at": utcnow()}
        if remains is not None:
            upd["remains"] = remains
        if start_count is not None:
            upd["start_count"] = start_count
        if refunded is not None:
            upd["refunded"] = refunded
        await self.orders.update_one({"order_id": order_id}, {"$set": upd})

    # ---------------- Day / Week / Month Payment & Revenue Analytics ----------------

    async def _sum_window(self, since: datetime | None) -> dict[str, Any]:
        pay_match: dict[str, Any] = {"status": "approved"}
        ord_match: dict[str, Any] = {}
        if since is not None:
            pay_match["created_at"] = {"$gte": since}
            ord_match["created_at"] = {"$gte": since}

        pay_agg = await self.payments.aggregate(
            [
                {"$match": pay_match},
                {
                    "$group": {
                        "_id": None,
                        "total_usdt": {"$sum": "$amount"},
                        "count": {"$sum": 1},
                        "auto_usdt": {
                            "$sum": {
                                "$cond": [
                                    {"$in": ["$method", ["binance_auto", "binance_pay"]]},
                                    "$amount",
                                    0,
                                ]
                            }
                        },
                        "manual_usdt": {
                            "$sum": {
                                "$cond": [
                                    {"$eq": ["$method", "manual_approved"]},
                                    "$amount",
                                    0,
                                ]
                            }
                        },
                    }
                },
            ]
        ).to_list(length=1)

        ord_agg = await self.orders.aggregate(
            [
                {"$match": ord_match},
                {
                    "$group": {
                        "_id": None,
                        "orders": {"$sum": 1},
                        "sales": {"$sum": "$user_cost"},
                        "profit": {"$sum": "$profit"},
                    }
                },
            ]
        ).to_list(length=1)

        p = pay_agg[0] if pay_agg else {}
        o = ord_agg[0] if ord_agg else {}
        return {
            "total_usdt": round(float(p.get("total_usdt", 0.0)), 2),
            "pay_count": int(p.get("count", 0)),
            "auto_usdt": round(float(p.get("auto_usdt", 0.0)), 2),
            "manual_usdt": round(float(p.get("manual_usdt", 0.0)), 2),
            "orders": int(o.get("orders", 0)),
            "sales": round(float(o.get("sales", 0.0)), 2),
            "profit": round(float(o.get("profit", 0.0)), 2),
        }

    async def get_payment_analytics(self) -> dict[str, Any]:
        now = utcnow()
        start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_ago = now - timedelta(days=7)
        month_ago = now - timedelta(days=30)

        return {
            "today": await self._sum_window(start_of_day),
            "week": await self._sum_window(week_ago),
            "month": await self._sum_window(month_ago),
            "all_time": await self._sum_window(None),
            "pending_manual": await self.payments.count_documents({"status": "pending"}),
            "total_users": await self.count_users(),
        }
