# Telegram-Only ProSMM Bot (Binance Auto-USDT + Coloured Buttons)

An advanced `aiogram 3` Telegram SMM reseller bot powered by **ProSMM.io API v2** (strictly filtered to **Telegram-only services**) with native **Telegram Bot API 9.4 coloured buttons**, **automatic Binance USDT payment verification**, **Day / Week / Month revenue analytics**, and **Broadcast + Admin Control Panel**.

## Key Features
- **Telegram-Only Sub-Menu Catalog**: Automatically fetches `https://prosmm.io/api/v2` services, keeps only Telegram services, and organizes them into sub-menus (Members & Subscribers, Post Views, Reactions, Premium & Boosts, Engagement) with search, pagination, quick quantity buttons, link validation, and instant order execution.
- **Native Coloured Buttons**: Uses Telegram Bot API 9.4+ `style` (`primary` blue, `success` green, `danger` red) + 1-tap `CopyTextButton` for wallet addresses.
- **Automatic Binance USDT Verification**:
  - Supports **On-Chain USDT (TRC20 / BEP20)** via `GET /sapi/v1/capital/deposit/hisrec` and **Binance Pay** via `GET /sapi/v1/pay/transactions` using a **Read-Only** Binance API key.
  - Generates unique 2-decimal invoices (e.g. `$10.17 USDT`) so incoming deposits are matched and credited automatically every 30 seconds — plus instant TXID lookup and a fallback **Admin 1-Tap Approve/Reject** queue.
- **Day / Week / Month Payment Analytics**: Tracks Today, Last 7 Days, Last 30 Days, and All-Time USDT received (auto vs manual), orders, sales, and profit.
- **Auto Order Sync & Refunds**: Polls active ProSMM orders in batches and automatically refunds users for `Canceled` or `Partial` orders.
- **Admin Panel**: Broadcast (text/photo/video with progress bar), User Balance/Ban management, Live Markup % & Min Deposit settings, Maintenance toggle, and ProSMM balance check.

## Quick VPS Setup (Ubuntu)
```bash
git clone <your-repo-url> ~/TgSMMBot && cd ~/TgSMMBot
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
cp .env.example .env
nano .env
nohup ./venv/bin/python bot.py > bot.log 2>&1 &
```

## Binance API Key Setup (Safe & Read-Only)
1. In Binance → **API Management** → Create API (System-generated).
2. Enable **ONLY "Enable Reading"** (leave Spot/Margin/Withdrawals **OFF**).
3. Copy `API Key` and `Secret Key` into `.env` (`BINANCE_API_KEY`, `BINANCE_API_SECRET`) along with your `USDT_TRC20_ADDRESS`, `USDT_BEP20_ADDRESS`, and/or `BINANCE_PAY_ID`.
