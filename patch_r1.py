#!/usr/bin/env python3
"""+1R lock only. Nudge the order by one tick. Two rejects, then market-close if profit is back to +0.25R."""
import os
import shutil
import py_compile

TARGET = "main.py"
BACKUP = "main.py.bak_r1"

SIG_OLD = """async def replace_close_position_stop(symbol: str, side: str, stop_price: float) -> Optional[dict]:
"""
SIG_NEW = """async def replace_close_position_stop(symbol: str, side: str, stop_price: float, ensure_tick: bool = False) -> Optional[dict]:
"""

LIMIT_OLD = """    limit_px = trigger - cushion if side == "BUY" else trigger + cushion
    limit_px = await adjust_price(limit_px, symbol)
"""
LIMIT_NEW = """    limit_px = trigger - cushion if side == "BUY" else trigger + cushion
    limit_px = await adjust_price(limit_px, symbol)
    if ensure_tick:
        try:
            tick = float((await get_symbol_precision(symbol)).get("tick_size") or 0)
        except Exception:
            tick = 0.0
        if tick > 0 and abs(float(limit_px) - float(trigger)) < tick:
            nudged = float(trigger) - tick if side == "BUY" else float(trigger) + tick
            limit_px = await adjust_price(nudged, symbol)
"""

LOCK_OLD = '''async def arm_one_r_lock(symbol: str, trade: dict, entry_price: float, stop_dist: float, side: str) -> None:
    """At peak +1.00R park the stop at +0.40R. The +1.50R ratchet still follows after that."""
    if trade.get("snap"):
        return
    if trade.get("r1_locked") or trade.get("trailing_activated"):
        return
    lock_r = float(getattr(config, "R1_LOCK_STOP_R", 0.50))
    if float(trade.get("ratchet_r") or 0) >= lock_r:
        trade["r1_locked"] = True
        return
    peak = float(trade.get("peak_r") or 0)
    need = float(getattr(config, "R1_LOCK_PEAK_R", 1.00))
    if peak < need or peak >= float(getattr(config, "RATCHET_START_R", 1.50)):
        return
    if entry_price <= 0 or stop_dist <= 0 or side not in ("BUY", "SELL"):
        return
    cd = trade.get("sl_replace_cooldown_until")
    if cd is not None and now_utc() < cd:
        return
    if trade.get("_be_busy"):
        return
    trade["_be_busy"] = True
    try:
        price = entry_price + stop_dist * lock_r if side == "BUY" else entry_price - stop_dist * lock_r
        price = await adjust_price(price, symbol)
        order = await replace_close_position_stop(symbol, side, price)
        if order:
            trade["r1_locked"] = True
            trade["ratchet_r"] = lock_r
            trade["dollar_be"] = True
            trade["breakeven_moved"] = True
            trade["arm_stop_moved"] = True
            logger.info(f"🔐 +1R lock {symbol} @ {price} | peak={peak:.2f} → SL +{lock_r:.2f}R")
            await send_telegram(f"🔐 +1R lock {symbol} | peak={peak:.2f} → SL +{lock_r:.2f}R")
        else:
            trade["sl_replace_cooldown_until"] = now_utc() + timedelta(seconds=45)
            logger.warning(f"⚠️ +1R lock skipped {symbol} — retry in 45s")
    finally:
        trade["_be_busy"] = False
'''

LOCK_NEW = '''async def _close_r1_giveback(symbol: str, trade: dict, side: str, current_r: float) -> None:
    """Peak already reached +1R and the +0.50R stop was rejected twice. Bank what is left."""
    if trade.get("daily_carry") or trade.get("r1_locked"):
        return
    if not mark_exit_inflight(symbol):
        return
    try:
        live_qty = await get_current_position_qty(symbol)
        if live_qty > 0.0001:
            await cancel_existing_exit_orders(symbol)
            await safe_place_order(
                symbol, "SELL" if side == "BUY" else "BUY", "MARKET",
                quantity=live_qty, reduceOnly=True,
            )
        closed_r = await estimate_closed_r(symbol, trade, float(current_r))
        for trades in active_trades.values():
            trades.pop(symbol, None)
        clear_symbol_occupancy(symbol, force=True, reason="R1_GIVEBACK")
        update_online_adaptation(closed_r, str(trade.get("strategy") or ""), trade=trade)
        peak = float(trade.get("peak_r") or current_r)
        logger.info(f"🔐 +1R giveback close {symbol} | R={closed_r:.2f} peak={peak:.2f}")
        await send_telegram(f"🔐 +1R giveback {symbol} | R={closed_r:.2f} | peak={peak:.2f}")
    except Exception as e:
        logger.warning(f"+1R giveback close {symbol}: {e}")
    finally:
        clear_exit_inflight(symbol)


async def arm_one_r_lock(symbol: str, trade: dict, entry_price: float, stop_dist: float, side: str, current_r: float = None) -> None:
    """At peak +1.00R park the stop at +0.50R. Two rejects, then flat if profit is back to +0.25R."""
    if trade.get("snap"):
        return
    if trade.get("r1_locked") or trade.get("trailing_activated"):
        return
    lock_r = float(getattr(config, "R1_LOCK_STOP_R", 0.50))
    if float(trade.get("ratchet_r") or 0) >= lock_r:
        trade["r1_locked"] = True
        return
    peak = float(trade.get("peak_r") or 0)
    need = float(getattr(config, "R1_LOCK_PEAK_R", 1.00))
    if peak < need or peak >= float(getattr(config, "RATCHET_START_R", 1.50)):
        return
    if entry_price <= 0 or stop_dist <= 0 or side not in ("BUY", "SELL"):
        return
    if trade.get("_r1_giveup"):
        if (current_r is not None and float(current_r) <= 0.25 and not trade.get("daily_carry")):
            await _close_r1_giveback(symbol, trade, side, float(current_r))
        return
    cd = trade.get("sl_replace_cooldown_until")
    if cd is not None and now_utc() < cd:
        return
    if trade.get("_be_busy"):
        return
    trade["_be_busy"] = True
    try:
        price = entry_price + stop_dist * lock_r if side == "BUY" else entry_price - stop_dist * lock_r
        price = await adjust_price(price, symbol)
        order = await replace_close_position_stop(symbol, side, price, ensure_tick=True)
        if order:
            trade["r1_locked"] = True
            trade["ratchet_r"] = lock_r
            trade["dollar_be"] = True
            trade["breakeven_moved"] = True
            trade["arm_stop_moved"] = True
            logger.info(f"🔐 +1R lock {symbol} @ {price} | peak={peak:.2f} → SL +{lock_r:.2f}R")
            await send_telegram(f"🔐 +1R lock {symbol} | peak={peak:.2f} → SL +{lock_r:.2f}R")
        else:
            trade["_r1_fail"] = int(trade.get("_r1_fail") or 0) + 1
            if int(trade["_r1_fail"]) >= 2:
                trade["_r1_giveup"] = True
                logger.warning(f"⚠️ +1R lock failed twice {symbol}")
                if current_r is not None and float(current_r) <= 0.25 and not trade.get("daily_carry"):
                    await _close_r1_giveback(symbol, trade, side, float(current_r))
            else:
                trade["sl_replace_cooldown_until"] = now_utc() + timedelta(seconds=45)
                logger.warning(f"⚠️ +1R lock skipped {symbol} — retry in 45s")
    finally:
        trade["_be_busy"] = False
'''

CALL_OLD = "arm_one_r_lock(symbol, trade, entry_price, stop_dist, side)"
CALL_NEW = "arm_one_r_lock(symbol, trade, entry_price, stop_dist, side, current_r)"


def fail(msg):
    shutil.copy2(BACKUP, TARGET)
    print(msg)
    print(f"restored from {BACKUP} — bot file was not changed")


def put(text, old, new, label, n_ok):
    n = text.count(old)
    if n not in n_ok:
        raise RuntimeError(f"{label} count={n}")
    return text.replace(old, new)


def main():
    if not os.path.exists(TARGET):
        print(f"STOPPED missing {TARGET}")
        return
    shutil.copy2(TARGET, BACKUP)
    text = open(TARGET, encoding="utf-8").read().replace("\r\n", "\n").replace("\r", "\n")
    if "def _close_r1_giveback(" in text:
        fail("STOPPED +1R giveback patch is already in this file")
        return
    try:
        text = put(text, SIG_OLD, SIG_NEW, "sig", (1,))
        text = put(text, LIMIT_OLD, LIMIT_NEW, "tick", (1,))
        text = put(text, LOCK_OLD, LOCK_NEW, "lock", (1,))
        text = put(text, CALL_OLD, CALL_NEW, "call", (2,))
    except RuntimeError as e:
        fail(f"STOPPED {e}")
        return
    open(TARGET, "w", encoding="utf-8").write(text)
    try:
        py_compile.compile(TARGET, doraise=True)
    except Exception as e:
        fail(f"STOPPED compile: {e}")
        return
    print("DONE pieces=4")
    print(f"backup={BACKUP}")


if __name__ == "__main__":
    main()
