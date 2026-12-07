import logging
import time
from typing import Any

import aiohttp

import config

logger = logging.getLogger("smm_bot.prosmm")

# High-level Telegram groups (Level 1) -> Exact ProSMM Categories (Level 2) -> Services (Level 3)
TG_GROUPS: list[tuple[str, str]] = [
    ("members", "👥 Members & Subscribers"),
    ("premium", "⭐ Premium, Boosts & Stars"),
    ("views", "👁 Views & Ads"),
    ("reactions", "❤️ Reactions & AI Reactions"),
    ("bots", "🤖 Bot Starts & Referrals"),
    ("packages", "📦 Packages & Special"),
]


def is_telegram_service(svc: dict[str, Any]) -> bool:
    """Strictly include only Telegram services from ProSMM (handles 'Telegram' and 'TG ')."""
    cat = str(svc.get("category", "")).strip().lower()
    name = str(svc.get("name", "")).strip().lower()
    combined = f"{cat} {name}"
    return (
        "telegram" in combined
        or cat.startswith("tg ")
        or " tg " in combined
        or name.startswith("tg ")
    )


def classify_category_group(category_name: str) -> str:
    """Assign an exact ProSMM Telegram category string into a Level-1 sub-menu group."""
    t = category_name.lower()
    if any(k in t for k in ("bot start", "bot subscription", "referral")):
        return "bots"
    if any(k in t for k in ("boost", "stars", "premium subscription", "premium ⭐", "premium member")):
        return "premium"
    if any(k in t for k in ("reaction", "ai reaction")):
        return "reactions"
    if any(k in t for k in ("view", "ads views", "auto views")):
        return "views"
    if any(k in t for k in ("package", "banned channel", "private link", "cheap package")):
        return "packages"
    if any(k in t for k in ("member", "subscriber", "group")):
        return "members"
    return "packages"


class ProSMMClient:
    """Async client for ProSMM.io API v2 (https://prosmm.io/api/v2)."""

    def __init__(self, api_key: str | None = None, api_url: str | None = None):
        self.api_key = api_key or config.PROSMM_API_KEY
        self.api_url = api_url or config.PROSMM_API_URL
        self._session: aiohttp.ClientSession | None = None
        self._services_cache: list[dict[str, Any]] = []
        self._services_by_id: dict[int, dict[str, Any]] = {}
        # Preserves exact ProSMM category order from the API!
        # Each item: {"idx": int, "name": str, "group": str, "services": list[dict]}
        self._exact_categories: list[dict[str, Any]] = []
        self._cat_by_idx: dict[int, dict[str, Any]] = {}
        self._cache_ts: float = 0.0

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=25)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _post(self, payload: dict[str, Any]) -> Any:
        if not self.api_key:
            return {"error": "PROSMM_API_KEY is not configured in .env"}
        data = {"key": self.api_key, **payload}
        session = await self._get_session()
        try:
            async with session.post(self.api_url, data=data) as resp:
                resp.raise_for_status()
                return await resp.json(content_type=None)
        except Exception as exc:
            logger.error("ProSMM API error (%s): %s", payload.get("action"), exc)
            return {"error": str(exc)}

    async def get_balance(self) -> dict[str, Any]:
        return await self._post({"action": "balance"})

    def _build_cache(self, raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
        tg_only: list[dict[str, Any]] = []
        by_id: dict[int, dict[str, Any]] = {}
        cat_map: dict[str, dict[str, Any]] = {}
        exact_cats: list[dict[str, Any]] = []

        for item in raw:
            if not isinstance(item, dict) or not is_telegram_service(item):
                continue
            try:
                sid = int(item["service"])
                cat_name = str(item.get("category", "Telegram")).strip()
                if cat_name not in cat_map:
                    cat_idx = len(exact_cats)
                    entry = {
                        "idx": cat_idx,
                        "name": cat_name,
                        "group": classify_category_group(cat_name),
                        "services": [],
                    }
                    cat_map[cat_name] = entry
                    exact_cats.append(entry)

                cat_entry = cat_map[cat_name]
                svc = {
                    "service": sid,
                    "name": str(item.get("name", f"Service #{sid}")).strip(),
                    "type": str(item.get("type", "Default")),
                    "category": cat_name,
                    "cat_idx": cat_entry["idx"],
                    "group": cat_entry["group"],
                    "rate": float(item.get("rate", 0)),
                    "min": int(item.get("min", 10)),
                    "max": int(item.get("max", 100000)),
                    "refill": bool(item.get("refill", False)),
                    "cancel": bool(item.get("cancel", False)),
                }
                tg_only.append(svc)
                by_id[sid] = svc
                cat_entry["services"].append(svc)
            except (KeyError, ValueError, TypeError):
                continue

        self._services_cache = tg_only
        self._services_by_id = by_id
        self._exact_categories = exact_cats
        self._cat_by_idx = {c["idx"]: c for c in exact_cats}
        return tg_only

    async def get_telegram_services(self, force_refresh: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        if (
            not force_refresh
            and self._services_cache
            and (now - self._cache_ts) < config.SERVICES_CACHE_TTL
        ):
            return self._services_cache

        raw = await self._post({"action": "services"})
        if not isinstance(raw, list):
            logger.warning("ProSMM services returned non-list: %s", raw)
            return self._services_cache

        tg_only = self._build_cache(raw)
        self._cache_ts = now
        logger.info(
            "Loaded %d Telegram-only services across %d exact ProSMM categories.",
            len(tg_only),
            len(self._exact_categories),
        )
        return tg_only

    async def get_service(self, service_id: int) -> dict[str, Any] | None:
        if not self._services_by_id:
            await self.get_telegram_services()
        return self._services_by_id.get(service_id)

    async def get_groups_with_counts(self) -> list[tuple[str, str, int, int]]:
        """Returns list of (group_key, label, category_count, service_count)."""
        await self.get_telegram_services()
        cat_counts: dict[str, int] = {}
        svc_counts: dict[str, int] = {}
        for cat in self._exact_categories:
            g = cat["group"]
            cat_counts[g] = cat_counts.get(g, 0) + 1
            svc_counts[g] = svc_counts.get(g, 0) + len(cat["services"])

        result: list[tuple[str, str, int, int]] = []
        for key, label in TG_GROUPS:
            if cat_counts.get(key, 0) > 0:
                result.append((key, label, cat_counts[key], svc_counts[key]))
        return result

    async def get_exact_categories(self, group: str = "all") -> list[dict[str, Any]]:
        await self.get_telegram_services()
        if group == "all":
            return self._exact_categories
        return [c for c in self._exact_categories if c["group"] == group]

    async def get_category_by_idx(self, cat_idx: int) -> dict[str, Any] | None:
        if not self._cat_by_idx:
            await self.get_telegram_services()
        return self._cat_by_idx.get(cat_idx)

    async def search_services(self, query: str) -> list[dict[str, Any]]:
        q = query.strip().lower()
        services = await self.get_telegram_services()
        if q.isdigit():
            exact = self._services_by_id.get(int(q))
            return [exact] if exact else []
        return [
            s for s in services
            if q in s["name"].lower() or q in s["category"].lower()
        ][:30]

    async def add_order(
        self,
        service_id: int,
        link: str,
        quantity: int,
        runs: int | None = None,
        interval: int | None = None,
        comments: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "action": "add",
            "service": service_id,
            "link": link,
            "quantity": quantity,
        }
        if runs and interval:
            payload["runs"] = runs
            payload["interval"] = interval
        if comments:
            payload["comments"] = comments
        return await self._post(payload)

    async def get_order_status(self, order_id: int) -> dict[str, Any]:
        return await self._post({"action": "status", "order": order_id})

    async def get_multi_order_status(self, order_ids: list[int]) -> dict[str, Any]:
        if not order_ids:
            return {}
        joined = ",".join(str(oid) for oid in order_ids[:100])
        res = await self._post({"action": "status", "orders": joined})
        return res if isinstance(res, dict) else {}

    async def create_refill(self, order_id: int) -> dict[str, Any]:
        return await self._post({"action": "refill", "order": order_id})

    async def cancel_order(self, order_id: int) -> Any:
        return await self._post({"action": "cancel", "orders": str(order_id)})

    @staticmethod
    def calc_user_rate(base_rate_per_1k: float, markup_percent: float) -> float:
        return round(base_rate_per_1k * (1.0 + markup_percent / 100.0), 4)

    @staticmethod
    def calc_order_cost(base_rate_per_1k: float, quantity: int, markup_percent: float) -> tuple[float, float]:
        """Returns (user_cost_usd, base_cost_usd)."""
        base_cost = round((base_rate_per_1k / 1000.0) * quantity, 5)
        user_cost = round(base_cost * (1.0 + markup_percent / 100.0), 4)
        return max(user_cost, 0.0001), base_cost
