import hashlib
import hmac
import logging
import time
from typing import Any
from urllib.parse import urlencode

import aiohttp

import config

logger = logging.getLogger("smm_bot.binance")


class BinanceVerifier:
    """
    Automatic USDT deposit & Binance Pay verifier using official Binance REST API
    (Read-Only API key + secret is sufficient).
      - On-chain USDT deposits (TRC20 / BEP20 / TON / etc.): GET /sapi/v1/capital/deposit/hisrec
      - Binance Pay incoming USDT transfers:                 GET /sapi/v1/pay/transactions
    """

    def __init__(
        self,
        api_key: str | None = None,
        api_secret: str | None = None,
        base_url: str | None = None,
    ):
        self.api_key = api_key or config.BINANCE_API_KEY
        self.api_secret = api_secret or config.BINANCE_API_SECRET
        self.base_url = (base_url or config.BINANCE_BASE_URL).rstrip("/")
        self._session: aiohttp.ClientSession | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=20)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    def sign_params(self, params: dict[str, Any]) -> str:
        clean = {k: v for k, v in params.items() if v is not None}
        clean["timestamp"] = int(time.time() * 1000)
        clean.setdefault("recvWindow", 10000)
        query = urlencode(clean)
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            query.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"{query}&signature={signature}"

    async def _signed_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not self.is_configured:
            return None
        qs = self.sign_params(params or {})
        url = f"{self.base_url}{path}?{qs}"
        headers = {"X-MBX-APIKEY": self.api_key}
        session = await self._get_session()
        try:
            async with session.get(url, headers=headers) as resp:
                data = await resp.json(content_type=None)
                if resp.status != 200:
                    logger.warning("Binance API %s status %s: %s", path, resp.status, data)
                    return None
                return data
        except Exception as exc:
            logger.error("Binance API request failed (%s): %s", path, exc)
            return None

    async def fetch_recent_usdt_deposits(self, lookback_hours: int = 24) -> list[dict[str, Any]]:
        """
        Fetch confirmed on-chain USDT deposits (status == 1) from Binance Spot Wallet.
        Normalized format:
          {"tx_id": str, "amount": float, "network": str, "method": "onchain", "timestamp_ms": int}
        """
        start_ms = int((time.time() - lookback_hours * 3600) * 1000)
        raw = await self._signed_get(
            "/sapi/v1/capital/deposit/hisrec",
            {"coin": "USDT", "status": 1, "startTime": start_ms, "limit": 100},
        )
        if not isinstance(raw, list):
            return []

        deposits: list[dict[str, Any]] = []
        for item in raw:
            try:
                if int(item.get("status", 0)) != 1:
                    continue
                if str(item.get("coin", "")).upper() != "USDT":
                    continue
                tx_id = str(item.get("txId") or item.get("id") or "").strip()
                amount = float(item.get("amount", 0))
                if not tx_id or amount <= 0:
                    continue
                deposits.append(
                    {
                        "tx_id": tx_id,
                        "amount": round(amount, 4),
                        "network": str(item.get("network", "USDT")).upper(),
                        "method": "onchain",
                        "timestamp_ms": int(item.get("insertTime", 0)),
                    }
                )
            except (ValueError, TypeError):
                continue
        return deposits

    async def fetch_recent_binance_pay(self, lookback_hours: int = 24) -> list[dict[str, Any]]:
        """
        Fetch incoming Binance Pay USDT transfers.
        Normalized format:
          {"tx_id": str, "amount": float, "network": "BINANCE_PAY", "method": "binance_pay", "timestamp_ms": int}
        """
        start_ms = int((time.time() - lookback_hours * 3600) * 1000)
        raw = await self._signed_get(
            "/sapi/v1/pay/transactions",
            {"startTime": start_ms, "limit": 100},
        )
        if not isinstance(raw, dict):
            return []
        rows = raw.get("data") or []
        if not isinstance(rows, list):
            return []

        payments: list[dict[str, Any]] = []
        for item in rows:
            try:
                currency = str(item.get("currency", "")).upper()
                amount = float(item.get("amount", 0))
                # Incoming Binance Pay credits have positive amount
                if currency != "USDT" or amount <= 0:
                    continue
                order_id = str(item.get("orderId") or item.get("transactionId") or "").strip()
                if not order_id:
                    continue
                payments.append(
                    {
                        "tx_id": order_id,
                        "amount": round(amount, 4),
                        "network": "BINANCE_PAY",
                        "method": "binance_pay",
                        "timestamp_ms": int(item.get("transactionTime", 0)),
                    }
                )
            except (ValueError, TypeError):
                continue
        return payments

    async def fetch_all_recent_usdt(self, lookback_hours: int = 24) -> list[dict[str, Any]]:
        """Combine confirmed on-chain USDT deposits and incoming Binance Pay transfers."""
        if not self.is_configured:
            return []
        onchain = await self.fetch_recent_usdt_deposits(lookback_hours=lookback_hours)
        bpay = await self.fetch_recent_binance_pay(lookback_hours=lookback_hours)
        return onchain + bpay

    async def find_by_txid(self, tx_id: str, lookback_hours: int = 72) -> dict[str, Any] | None:
        """Match a user-submitted TXID / Binance Pay Order ID against Binance history."""
        target = tx_id.strip().lower()
        if not target or not self.is_configured:
            return None
        all_tx = await self.fetch_all_recent_usdt(lookback_hours=lookback_hours)
        for tx in all_tx:
            if tx["tx_id"].lower() == target or target in tx["tx_id"].lower():
                return tx
        return None
