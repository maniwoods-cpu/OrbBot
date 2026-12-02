"""
ORB paper-trading bot: SPY & QQQ on Alpaca, with alerts and /status on Telegram.
All times are New York time. Paper account only.

Environment variables needed:
  TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, ALPACA_API_KEY, ALPACA_SECRET_KEY
"""
import os
import time
import threading
import datetime as dt
from zoneinfo import ZoneInfo

import telebot
from alpaca.trading.client import TradingClient
from alpaca.trading.requests import MarketOrderRequest, TakeProfitRequest, StopLossRequest
from alpaca.trading.enums import OrderSide, TimeInForce, OrderClass
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest, StockLatestTradeRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.data.enums import DataFeed

# --- SECRETS (from environment, never hard-coded) ---
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
ALPACA_KEY = os.environ["ALPACA_API_KEY"]
ALPACA_SECRET = os.environ["ALPACA_SECRET_KEY"]

# --- SETTINGS ---
SYMBOLS = ["SPY", "QQQ"]
NY = ZoneInfo("America/New_York")
MARKET_OPEN = dt.time(9, 30)
ORB_MINUTES = 15               # opening range = 9:30-9:45
RANGE_READY = dt.time(9, 46)   # wait for the last range bar to finish
LAST_ENTRY = dt.time(15, 0)    # no new trades after 3:00 PM
FLATTEN_BEFORE_CLOSE = 5       # close everything 5 min before the bell
RISK_DOLLARS = 50              # loss per trade if the stop is hit
REWARD_RATIO = 2.0             # target = 2x the risk
MAX_NOTIONAL = 20000           # max dollars per position
CHECK_EVERY = 10               # seconds between price checks

bot = telebot.TeleBot(TELEGRAM_TOKEN)
trading = TradingClient(ALPACA_KEY, ALPACA_SECRET, paper=True)
data = StockHistoricalDataClient(ALPACA_KEY, ALPACA_SECRET)

state = {"date": None, "flattened": False, "symbols": {}}


def now_ny():
    return dt.datetime.now(NY)


def send(msg):
    print(msg)
    try:
        bot.send_message(TELEGRAM_CHAT_ID, msg)
    except Exception as e:
        print(f"[TELEGRAM ERROR] {e}")


def reset_day(today):
    # If the bot restarts mid-day, don't re-enter a symbol we already hold.
    try:
        held = {p.symbol for p in trading.get_all_positions()}
    except Exception:
        held = set()
    state["date"] = today
    state["flattened"] = False
    state["symbols"] = {
        s: {"high": None, "low": None, "trade": "HELD" if s in held else None}
        for s in SYMBOLS
    }
    print(f"[ORB] New day: {today}")


def build_range(symbol, today):
    start = dt.datetime.combine(today, MARKET_OPEN, NY)
    end = start + dt.timedelta(minutes=ORB_MINUTES) - dt.timedelta(seconds=1)
    req = StockBarsRequest(symbol_or_symbols=symbol, timeframe=TimeFrame.Minute,
                           start=start, end=end, feed=DataFeed.IEX)
    bars = data.get_stock_bars(req).data.get(symbol, [])
    if not bars:
        return None, None
    return max(b.high for b in bars), min(b.low for b in bars)


def latest_price(symbol):
    req = StockLatestTradeRequest(symbol_or_symbols=symbol, feed=DataFeed.IEX)
    return data.get_stock_latest_trade(req)[symbol].price


def enter(symbol, side, price, stop):
    """Places a bracket order. Returns a label for today's trade on this symbol."""
    risk = abs(price - stop)
    qty = min(int(RISK_DOLLARS / risk), int(MAX_NOTIONAL / price)) if risk > 0 else 0
    if qty < 1:
        send(f"{symbol}: range too wide for ${RISK_DOLLARS} risk, skipping today")
        return "SKIPPED"

    is_long = side == OrderSide.BUY
    target = price + risk * REWARD_RATIO if is_long else price - risk * REWARD_RATIO
    try:
        trading.submit_order(MarketOrderRequest(
            symbol=symbol, qty=qty, side=side, time_in_force=TimeInForce.DAY,
            order_class=OrderClass.BRACKET,
            take_profit=TakeProfitRequest(limit_price=round(target, 2)),
            stop_loss=StopLossRequest(stop_price=round(stop, 2)),
        ))
    except Exception as e:
        send(f"{symbol}: order failed: {e}")
        return "ERROR"

    label = "LONG" if is_long else "SHORT"
    send(f"ORB {label} {symbol}\nQty: {qty} @ ~${price:.2f}\n"
         f"Stop: ${stop:.2f}\nTarget: ${target:.2f}")
    return label


def strategy_loop():
    send("ORB bot started (paper trading)")
    while True:
        try:
            clock = trading.get_clock()
            if not clock.is_open:
                time.sleep(60)
                continue

            now = now_ny()
            today, t = now.date(), now.time()
            if state["date"] != today:
                reset_day(today)

            # Flatten before the close (handles early-close days too)
            flatten_at = (clock.next_close.astimezone(NY)
                          - dt.timedelta(minutes=FLATTEN_BEFORE_CLOSE)).time()
            if t >= flatten_at:
                if not state["flattened"]:
                    trading.close_all_positions(cancel_orders=True)
                    state["flattened"] = True
                    send("Session close: all positions flattened")
                time.sleep(30)
                continue

            if t < RANGE_READY:
                time.sleep(CHECK_EVERY)
                continue

            for sym, s in state["symbols"].items():
                if s["trade"]:
                    continue  # one trade per symbol per day
                if s["high"] is None:
                    s["high"], s["low"] = build_range(sym, today)
                    if s["high"] is None:
                        continue
                    send(f"{sym} opening range: ${s['low']:.2f} - ${s['high']:.2f}")
                if t >= LAST_ENTRY:
                    continue

                price = latest_price(sym)
                if price > s["high"]:
                    s["trade"] = enter(sym, OrderSide.BUY, price, s["low"])
                elif price < s["low"]:
                    s["trade"] = enter(sym, OrderSide.SELL, price, s["high"])

            time.sleep(CHECK_EVERY)

        except Exception as e:
            print(f"[ORB ERROR] {e}")
            time.sleep(10)


@bot.message_handler(commands=["status"])
def status(message):
    if str(message.chat.id) != str(TELEGRAM_CHAT_ID):
        return  # only answer you
    lines = [f"ORB status ({now_ny():%a %H:%M} NY)"]
    for sym, s in state["symbols"].items():
        rng = f"${s['low']:.2f} - ${s['high']:.2f}" if s["high"] else "not set yet"
        lines.append(f"{sym}: range {rng} | trade: {s['trade'] or 'none'}")
    try:
        acct = trading.get_account()
        lines.append(f"Paper equity: ${float(acct.equity):,.2f}")
    except Exception:
        pass
    bot.reply_to(message, "\n".join(lines))


if __name__ == "__main__":
    reset_day(now_ny().date())
    threading.Thread(target=strategy_loop, daemon=True).start()
    print("ORB bot running...")
    bot.infinity_polling()
