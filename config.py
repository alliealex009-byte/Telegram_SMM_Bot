import os
from dotenv import load_dotenv

load_dotenv()


def _parse_int_list(raw: str) -> list[int]:
    result = []
    for part in raw.replace(" ", "").split(","):
        if part.lstrip("-").isdigit():
            result.append(int(part))
    return result


def _parse_str_list(raw: str) -> list[str]:
    return [p.strip().lstrip("@").lower() for p in raw.split(",") if p.strip()]


BRAND_NAME: str = os.getenv("BRAND_NAME", "KING SMM PANEL").strip()

BOT_TOKEN: str = os.getenv("BOT_TOKEN", "").strip()
OWNER_IDS: list[int] = _parse_int_list(os.getenv("OWNER_IDS", ""))
OWNER_USERNAMES: list[str] = _parse_str_list(os.getenv("OWNER_USERNAMES", "Spideyweba"))
LOG_CHANNEL_ID: int = int(os.getenv("LOG_CHANNEL_ID", "0") or 0)
SUPPORT_USERNAME: str = os.getenv("SUPPORT_USERNAME", "Spideyweba").lstrip("@").strip()

# Force-Join Channel (bot must be admin in this channel to verify membership)
FORCE_JOIN_CHANNEL: str = os.getenv("FORCE_JOIN_CHANNEL", "@thebotcore").strip()
FORCE_JOIN_URL: str = os.getenv("FORCE_JOIN_URL", "https://t.me/thebotcore").strip()

# MongoDB URL Database
MONGO_URI: str = os.getenv("MONGO_URI", "mongodb://localhost:27017").strip()
MONGO_DB_NAME: str = os.getenv("MONGO_DB_NAME", "tg_smm_bot").strip()

# Upstream SMM API v2
PROSMM_API_URL: str = os.getenv("PROSMM_API_URL", "https://prosmm.io/api/v2").strip()
PROSMM_API_KEY: str = os.getenv("PROSMM_API_KEY", "").strip()
SERVICES_CACHE_TTL: int = int(os.getenv("SERVICES_CACHE_TTL", "600") or 600)

# Pricing & Defaults (editable live in Admin Panel)
DEFAULT_MARKUP_PERCENT: float = float(os.getenv("DEFAULT_MARKUP_PERCENT", "20") or 20)
HARD_MIN_DEPOSIT_USD: float = 3.0
DEFAULT_MIN_DEPOSIT: float = max(HARD_MIN_DEPOSIT_USD, float(os.getenv("DEFAULT_MIN_DEPOSIT", "3.0") or 3.0))
DEFAULT_USD_TO_INR: float = float(os.getenv("DEFAULT_USD_TO_INR", "86.0") or 86.0)
DEFAULT_LOW_BALANCE_ALERT: float = float(os.getenv("DEFAULT_LOW_BALANCE_ALERT", "10.0") or 10.0)
REFERRAL_BONUS_PERCENT: float = float(os.getenv("REFERRAL_BONUS_PERCENT", "5") or 5)

# Binance Auto-Verification (USDT Only — Read-Only API Key is enough)
BINANCE_API_KEY: str = os.getenv("BINANCE_API_KEY", "").strip()
BINANCE_API_SECRET: str = os.getenv("BINANCE_API_SECRET", "").strip()
BINANCE_BASE_URL: str = os.getenv("BINANCE_BASE_URL", "https://api.binance.com").strip()

# Your Binance USDT Deposit Details shown to users
USDT_TRC20_ADDRESS: str = os.getenv("USDT_TRC20_ADDRESS", "").strip()
USDT_BEP20_ADDRESS: str = os.getenv("USDT_BEP20_ADDRESS", "").strip()
BINANCE_PAY_ID: str = os.getenv("BINANCE_PAY_ID", "").strip()

# Background Intervals (seconds)
PAYMENT_POLL_INTERVAL: int = int(os.getenv("PAYMENT_POLL_INTERVAL", "30") or 30)
ORDER_SYNC_INTERVAL: int = int(os.getenv("ORDER_SYNC_INTERVAL", "180") or 180)
INVOICE_EXPIRE_MINUTES: int = int(os.getenv("INVOICE_EXPIRE_MINUTES", "30") or 30)
