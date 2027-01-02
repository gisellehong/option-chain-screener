#!/usr/bin/env python3
"""Paper-trading desk. Reads quotes from moomoo OpenD; it never opens a trading connection.

  tick               scheduled run: update orders and positions; once per trading day from 09:45 ET, scan
                     and, when autopilot is on, submit the best candidates
  scan               rebuild the candidate table now
  approve / reject   decide one candidate by id (approve re-quotes and re-checks every rule)
  cancel             cancel an unfilled paper order
  settings           change the simulated account size or the shares used for covered calls

All state stays in data/private/paper, which Git ignores.
"""
from __future__ import annotations

import argparse
import csv
import fcntl
import json
import os
import statistics
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime, time as clock_time, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_rules as rules_lib
from publish_scope import load_fetcher

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config/paper-trading.json"
DEFAULT_ACCOUNT = 100_000
SCAN_TIME = clock_time(9, 45)
OPEN_STATES = {"MORNING", "AFTERNOON"}
JOURNAL_FIELDS = ["at", "event", "id", "ticker", "structure", "expiration", "legs", "contracts", "price",
                  "worstSidePrice", "fees", "pnl", "worstSidePnl", "reason"]


class PaperError(RuntimeError):
    """A problem the user should read; nothing was changed."""


def config() -> dict[str, Any]:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def universe(conf: dict[str, Any], watchlists: dict[str, Any]) -> list[str]:
    names = [t for key in conf["includeWatchlists"] for t in watchlists.get(key, [])] + conf["extraTickers"]
    return list(dict.fromkeys(names))


def now_et() -> datetime:
    return datetime.now(load_fetcher_cached().NEW_YORK_TZ)


_FETCHER = None


def load_fetcher_cached() -> Any:
    global _FETCHER
    if _FETCHER is None:
        _FETCHER = load_fetcher()
    return _FETCHER


class Store:
    def __init__(self, folder: Path | None = None):
        self.folder = folder or ROOT / "data/private/paper"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.state_path = self.folder / "state.json"
        self.settings_path = self.folder / "settings.json"
        self.journal_path = self.folder / "journal.csv"
        self.iv_path = self.folder / "iv_history.csv"

    @contextmanager
    def locked(self):
        with (self.folder / ".lock").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def settings(self) -> dict[str, Any]:
        if self.settings_path.exists():
            return json.loads(self.settings_path.read_text(encoding="utf-8"))
        return {"accountSize": DEFAULT_ACCOUNT, "autopilot": True, "holdings": {}}

    def state(self) -> dict[str, Any]:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        return {"schemaVersion": 1, "scan": None, "orders": [], "positions": [], "closed": [], "day": None,
                "updatedAt": None, "lastError": None}

    def write(self, path: Path, value: Any) -> None:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(temporary, path)

    def save(self, state: dict[str, Any]) -> None:
        self.write(self.state_path, state)

    def journal(self, event: str, item: dict[str, Any], at: str, **extra: Any) -> None:
        new = not self.journal_path.exists()
        legs = " ".join(f"{leg['side']}:{leg['type']}:{leg['strike']:g}" for leg in item["legs"])
        row = {**{key: item.get(key) for key in ("id", "ticker", "structure", "expiration", "contracts")},
               "legs": legs, "at": at, "event": event, **extra}
        with self.journal_path.open("a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, JOURNAL_FIELDS)
            if new:
                writer.writeheader()
            writer.writerow(row)

    def iv_history(self) -> dict[str, dict[str, float]]:
        history: dict[str, dict[str, float]] = {}
        if self.iv_path.exists():
            with self.iv_path.open(encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    history.setdefault(row["ticker"], {})[row["date"]] = float(row["iv"])
        return history

    def add_iv(self, day: str, values: dict[str, float]) -> None:
        history = self.iv_history()
        for ticker, value in values.items():
            history.setdefault(ticker, {})[day] = value
        rows = sorted((d, t, v) for t, days in history.items() for d, v in days.items())
        temporary = self.iv_path.with_suffix(".tmp")
        with temporary.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["date", "ticker", "iv"])
            writer.writerows(rows)
        os.replace(temporary, self.iv_path)


# ---- account ---------------------------------------------------------------

def summarize(state: dict[str, Any], settings: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    closed, positions = state["closed"], state["positions"]
    realized = sum(t["pnl"] for t in closed)
    unrealized = sum(p.get("unrealized") or 0 for p in positions)
    equity = settings["accountSize"] + realized + unrealized
    active = positions + state["orders"]
    risky = [t for t in active if t["structure"] != "covered_call"]
    open_risk = sum(t["maxLoss"] * t["contracts"] for t in risky)
    reserved = sum((t["legs"][0]["strike"] * 100 if t["structure"] == "csp" else t["maxLoss"]) * t["contracts"] for t in risky)
    sectors: dict[str, int] = {}
    for trade in risky:
        sectors[trade["sector"]] = sectors.get(trade["sector"], 0) + 1
    shares = {ticker: int(h["shares"]) for ticker, h in settings["holdings"].items()}
    for trade in active:
        if trade["structure"] == "covered_call":
            shares[trade["ticker"]] = shares.get(trade["ticker"], 0) - trade["contracts"] * 100
    wins = sum(t["pnl"] > 0 for t in closed)
    return {
        "accountSize": settings["accountSize"], "equity": equity, "realized": realized, "unrealized": unrealized,
        "worstSideRealized": sum(t["worstSidePnl"] for t in closed), "openRisk": open_risk,
        "riskLimit": equity * rules["maxTotalRiskPct"] / 100, "tradeLimit": equity * rules["riskPerTradePct"] / 100,
        "freeCash": equity - reserved, "sectorCounts": sectors, "freeShares": shares,
        "averageCosts": {t: h.get("averageCost") for t, h in settings["holdings"].items()},
        "halted": bool((state.get("day") or {}).get("halted")),
        "submittedToday": (state.get("day") or {}).get("submitted", 0), "tickers": sorted({t["ticker"] for t in risky}),
        "maxDrawdown": rules_lib.max_drawdown([h["profit"] for h in state.get("history", [])], settings["accountSize"]),
        "trades": len(closed), "wins": wins, "winRate": rules_lib.win_rate_range(wins, len(closed)),
    }


def roll_day(state: dict[str, Any], account: dict[str, Any], today: str, rules: dict[str, Any], is_open: bool = True) -> None:
    day = state.get("day")
    if not day or day["date"] != today:
        # Yesterday's last equity, so an overnight gap counts toward today's loss.
        state["day"] = {"date": today, "startEquity": (day or {}).get("lastEquity", account["equity"]),
                        "halted": False, "submitted": 0}
    state["day"]["lastEquity"] = account["equity"]
    history = state.setdefault("history", [])
    if history and history[-1]["date"] == today:
        history[-1]["profit"] = account["realized"] + account["unrealized"]
    elif is_open:  # Closed days add no point.
        history.append({"date": today, "profit": account["realized"] + account["unrealized"]})
    if rules_lib.daily_loss_hit(state["day"]["startEquity"], account["equity"], rules):
        state["day"]["halted"] = True  # Stays on for the rest of the day.


# ---- market data -----------------------------------------------------------

def leg_from_snapshot(row: dict[str, Any], f: Any) -> dict[str, Any] | None:
    kind = f.option_type_value(row.get("option_type"))
    strike = f.to_float(row.get("option_strike_price"))
    if kind is None or strike <= 0 or f.to_float(row.get("option_contract_size"), 100) != 100:
        return None
    return {"code": str(row["code"]), "type": kind, "strike": strike, "expiration": str(row.get("strike_time", ""))[:10],
            "bid": f.to_float(row.get("bid_price")), "ask": f.to_float(row.get("ask_price")),
            "delta": f.to_float(row.get("option_delta")), "iv": f.to_float(row.get("option_implied_volatility")) / 100,
            "openInterest": f.to_int(row.get("option_open_interest"))}


@contextmanager
def quotes():
    f = load_fetcher_cached()
    host, port = os.getenv("MOOMOO_OPEND_HOST", "127.0.0.1"), int(os.getenv("MOOMOO_OPEND_PORT", "11111"))
    f.ensure_opend_available(host, port)
    context = f.OpenQuoteContext(host=host, port=port)
    try:
        raw = ROOT / "data/opend-raw" / now_et().strftime("%Y-%m-%d/%H%M%S-%f-paper")
        yield f.InventoryContext(f.RecordingContext(context, raw), ROOT / "data/option-inventory")
    finally:
        context.close()


def market_open(context: Any) -> bool:
    now = now_et()
    if now.weekday() >= 5 or not clock_time(9, 30) <= now.time() < clock_time(16, 0):
        return False
    data = load_fetcher_cached().call_or_raise("get_global_state", context.get_global_state)
    return str(data.get("market_us", "")).upper() in OPEN_STATES


def dividend_estimate(ex_dates: list[str], today: str) -> dict[str, Any]:
    """Next ex-dividend date from the usual gap between past ones. No dividend for 400 days means non-payer."""
    past = sorted(d for d in set(ex_dates) if d <= today)
    cutoff = (date.fromisoformat(today) - timedelta(days=400)).isoformat()
    if not past or past[-1] < cutoff:
        return {"dividendKnown": True}
    if len(past) < 2:
        return {"dividendKnown": False}
    days = [date.fromisoformat(d) for d in past[-9:]]
    gap = round(statistics.median((b - a).days for a, b in zip(days, days[1:])))
    estimate = days[-1] + timedelta(days=gap)
    return {"dividendKnown": True, "exDividendEstimate": max(estimate, date.fromisoformat(today)).isoformat()}


def fetch_event(context: Any, ticker: str, today: str, is_etf: bool) -> dict[str, Any]:
    f = load_fetcher_cached()
    try:
        history = f.frame_records(f.call_or_raise("get_rehab", context.get_rehab, f.normalize_code(ticker)))
        event = dividend_estimate([str(r["ex_div_date"])[:10] for r in history if f.to_float(r.get("per_cash_div")) > 0], today)
    except RuntimeError:
        event = {"dividendKnown": False}
    if is_etf:
        return event
    try:
        import yfinance
        calendar = yfinance.Ticker(ticker).calendar or {}
    except Exception:  # Yahoo is unofficial; any failure means the date is unknown, which blocks the trade.
        return event
    upcoming = sorted(str(d)[:10] for d in calendar.get("Earnings Date") or [] if str(d)[:10] >= today)
    if upcoming:
        event["earnings"] = upcoming[0]
    ex_dividend = str(calendar.get("Ex-Dividend Date") or "")[:10]
    if ex_dividend >= today and ex_dividend[:1].isdigit():
        event.update(dividendKnown=True, exDividend=ex_dividend)
    return event


def atm_iv(underlying: float, legs: list[dict[str, Any]], today: str) -> float | None:
    """Mean IV of the put and call nearest the money, in the earliest expiration with both."""
    for expiration in sorted({leg["expiration"] for leg in legs}):
        values = []
        for kind in ("put", "call"):
            side = [leg for leg in legs if leg["expiration"] == expiration and leg["type"] == kind and leg["iv"] > 0]
            if side:
                values.append(min(side, key=lambda leg: abs(leg["strike"] - underlying))["iv"])
        if len(values) == 2:
            return sum(values) / 2
    return None


def collect(context: Any, tickers: list[str], conf: dict[str, Any], today: str) -> tuple[list[dict[str, Any]], dict[str, str]]:
    f, rules = load_fetcher_cached(), conf["rules"]
    codes = {ticker: f.normalize_code(ticker) for ticker in tickers}
    prices, errors, collected = {}, {}, []
    for ticker, code in codes.items():  # One unknown code fails a whole batch, so ask one by one.
        try:
            price = f.to_float((f.get_snapshot_map(context, [code]).get(code) or {}).get("last_price"))
            if price <= 0:
                raise RuntimeError("沒有股價")
            prices[ticker] = price
        except RuntimeError as exc:
            errors[ticker] = str(exc)
    for ticker, underlying in prices.items():
        try:
            code = codes[ticker]
            expirations = f.expiration_dates(context, code, rules["minDte"], rules["maxDte"], 100)
            option_codes = []
            for expiration in expirations:
                chain = f.call_or_raise("get_option_chain", context.get_option_chain, code=code, start=expiration, end=expiration)
                option_codes += [str(r["code"]) for r in f.frame_records(chain)
                                 if 0.5 * underlying <= f.to_float(r.get("strike_price")) <= 1.75 * underlying]
            snapshots = f.get_snapshot_map(context, option_codes) if option_codes else {}
            legs = [leg for leg in (leg_from_snapshot(row, f) for row in snapshots.values()) if leg]
            start = (date.fromisoformat(today) - timedelta(days=80)).isoformat()
            history = f.call_or_raise("request_history_kline", lambda **kw: context.request_history_kline(**kw)[:2],
                                      code=code, start=start, end=today, ktype=f.KLType.K_DAY, autype=f.AuType.QFQ, max_count=200)
            closes = [f.to_float(r["close"]) for r in f.frame_records(history) if str(r["time_key"])[:10] < today]
            is_etf = ticker in conf["etfs"]
            collected.append({
                "ticker": ticker, "underlying": underlying, "expirations": expirations, "legs": legs, "isEtf": is_etf,
                "sector": conf["sectors"].get(ticker, "Unknown"), "rv": rules_lib.realized_volatility(closes, rules["rvDays"]),
                "event": fetch_event(context, ticker, today, is_etf), "atmIv": atm_iv(underlying, legs, today),
            })
        except RuntimeError as exc:
            errors[ticker] = str(exc)
    return collected, errors


def build_scan(collected: list[dict[str, Any]], errors: dict[str, str], is_open: bool, account: dict[str, Any],
               history: dict[str, dict[str, float]], conf: dict[str, Any], at: datetime) -> dict[str, Any]:
    rules, today, rows, tickers = conf["rules"], at.date().isoformat(), [], []
    for item in collected:
        market = {key: item[key] for key in ("ticker", "underlying", "sector", "rv", "event", "isEtf")}
        market.update(today=today, marketOpen=is_open)
        chains = {e: [leg for leg in item["legs"] if leg["expiration"] == e] for e in item["expirations"]}
        found = rules_lib.scan_ticker(market, chains, account, rules, account["freeShares"].get(item["ticker"], 0) >= 100)
        for row in found:
            row["market"] = market
        rows += found
        note = None
        if not item["expirations"]:
            note = f"沒有 {rules['minDte']}–{rules['maxDte']} DTE 的到期日"
        elif not found:
            note = "沒有符合 Delta 範圍且有報價的合約"
        days = history.get(item["ticker"], {})
        rank = rules_lib.iv_rank(list(days.values()), item["atmIv"], rules["ivRankMinDays"]) if item["atmIv"] else None
        tickers.append({"ticker": item["ticker"], "underlying": item["underlying"], "sector": item["sector"],
                        "iv": item["atmIv"], "rv": item["rv"], "ivRank": rank, "ivDays": len(days),
                        "event": item["event"], "isEtf": item["isEtf"], "note": note})
    tickers += [{"ticker": t, "note": f"抓取失敗：{message[:160]}"} for t, message in errors.items()]
    rows.sort(key=lambda r: (not r["tradable"], len(r["reasons"]), -r.get("evOnRisk", -9e9)))
    return {"at": at.isoformat(timespec="seconds"), "date": today, "marketOpen": is_open, "rows": rows, "tickers": tickers}


def run_scan(store: Store, context: Any, is_open: bool) -> dict[str, Any]:
    conf = config()
    watchlists = json.loads((ROOT / "config/watchlists.json").read_text(encoding="utf-8"))
    at = now_et()
    collected, errors = collect(context, universe(conf, watchlists), conf, at.date().isoformat())
    with store.locked():
        state = store.state()
        if is_open:  # Closed-market IV is stale and would distort the history.
            store.add_iv(at.date().isoformat(), {c["ticker"]: round(c["atmIv"], 6) for c in collected if c["atmIv"]})
        account = summarize(state, store.settings(), conf["rules"])
        state["scan"] = build_scan(collected, errors, is_open, account, store.iv_history(), conf, at)
        state.update(updatedAt=at.isoformat(timespec="seconds"), lastError=None)
        store.save(state)
        return state["scan"]


# ---- orders and positions --------------------------------------------------

def requote(legs: list[dict[str, Any]], fresh: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    empty = {"bid": 0, "ask": 0, "delta": 0, "iv": 0}
    return [{**leg, **{key: (fresh.get(leg["code"]) or empty)[key] for key in empty}} for leg in legs]


def fetch_legs(context: Any, trades: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    f = load_fetcher_cached()
    codes = sorted({leg["code"] for trade in trades for leg in trade["legs"]})
    rows = f.get_snapshot_map(context, codes).values() if codes else []
    return {leg["code"]: leg for leg in (leg_from_snapshot(row, f) for row in rows) if leg}


def approve(store: Store, row_id: str, fresh: dict[str, dict[str, Any]], underlying: float, is_open: bool,
            at: datetime, automatic: bool = False) -> dict[str, Any]:
    """Re-check every rule at current quotes, then place a paper limit order at the midpoint."""
    rules = config()["rules"]
    with store.locked():
        state = store.state()
        scan = state.get("scan") or {}
        row = next((r for r in scan.get("rows", []) if r["id"] == row_id), None)
        if row is None or scan.get("date") != at.date().isoformat():
            raise PaperError("這一列不是今天的候選，請等今天的掃描完成。")
        if row.get("decision") or any(t["id"] == row_id for t in state["orders"] + state["positions"]):
            raise PaperError("這一列已經決定過了。")
        market = {**row["market"], "underlying": underlying, "marketOpen": is_open, "expiration": row["expiration"], "dte": row["dte"]}
        account = summarize(state, store.settings(), rules)
        checked = rules_lib.evaluate(row["structure"], requote(row["legs"], fresh), market, account, rules)
        if not checked["tradable"]:
            raise PaperError("最新報價沒有通過規則：" + "、".join(checked["reasons"]))
        stamp = at.isoformat(timespec="seconds")
        keep = ("id", "ticker", "sector", "structure", "expiration", "underlying", "legs", "contracts", "maxLoss",
                "breakevens", "probProfit", "ev", "shortDeltas", "calledAwayPnl")
        order = {**{key: checked[key] for key in keep if key in checked}, "tradeId": uuid.uuid4().hex[:10],
                 "limit": checked["credit"], "submittedAt": stamp, "submittedDate": at.date().isoformat(), "automatic": automatic}
        state["orders"].append(order)
        row["decision"] = "approved"
        if not state.get("day") or state["day"]["date"] != order["submittedDate"]:
            roll_day(state, account, order["submittedDate"], rules)
        state["day"]["submitted"] = state["day"].get("submitted", 0) + 1
        store.journal("submitted", order, stamp, price=round(order["limit"], 4), reason="autopilot" if automatic else "manual")
        store.save(state)
        return order


def submit_now(store: Store, context: Any, row: dict[str, Any], is_open: bool, automatic: bool = False) -> None:
    f = load_fetcher_cached()
    code = f.normalize_code(row["ticker"])
    underlying = f.to_float((f.get_snapshot_map(context, [code]).get(code) or {}).get("last_price"))
    if underlying <= 0:
        raise PaperError("目前沒有股價，不能送出。")
    approve(store, row["id"], fetch_legs(context, [row]), underlying, is_open, now_et(), automatic)


def autopilot(store: Store, submit: Any) -> int:
    """Submit today's candidates from best to worst. Every rule runs again on fresh quotes before each one."""
    limit, sent = config()["rules"]["maxNewPerDay"], 0
    for row in [r for r in store.state()["scan"]["rows"] if r["tradable"]]:
        state = store.state()
        # Read the switch each time, so turning autopilot off stops the next order.
        if not store.settings().get("autopilot", True) or (state.get("day") or {}).get("submitted", 0) >= limit:
            break
        try:
            submit(row)
            sent += 1
        except (PaperError, RuntimeError) as exc:
            with store.locked():
                state = store.state()
                next(r for r in state["scan"]["rows"] if r["id"] == row["id"])["autopilotNote"] = str(exc)[:200]
                store.save(state)
    return sent


def decide(store: Store, row_id: str, at: datetime) -> None:
    with store.locked():
        state = store.state()
        row = next((r for r in (state.get("scan") or {}).get("rows", []) if r["id"] == row_id), None)
        if row is None or row.get("decision"):
            raise PaperError("找不到這一列，或已經決定過了。")
        row["decision"] = "rejected"
        store.journal("rejected", row, at.isoformat(timespec="seconds"))
        store.save(state)


def cancel(store: Store, trade_id: str, at: datetime) -> None:
    with store.locked():
        state = store.state()
        order = next((o for o in state["orders"] if o["tradeId"] == trade_id), None)
        if order is None:
            raise PaperError("這張模擬委託已成交或已取消。")
        state["orders"].remove(order)
        store.journal("cancelled", order, at.isoformat(timespec="seconds"))
        store.save(state)


def update_trades(store: Store, state: dict[str, Any], fresh: dict[str, dict[str, Any]], is_open: bool, at: datetime,
                  rules: dict[str, Any]) -> None:
    """Fill or expire orders, mark positions and apply the exit rules."""
    stamp, today = at.isoformat(timespec="seconds"), at.date()
    for order in list(state["orders"]):
        legs = requote(order["legs"], fresh)
        if is_open and order["submittedDate"] == today.isoformat() and all(map(rules_lib.has_quote, legs)):
            credit = rules_lib.net(legs)
            if credit >= order["limit"] - 1e-9:
                fees = len(legs) * rules["feePerContractLeg"] * order["contracts"]
                position = {**order, "legs": legs, "credit": order["limit"], "worstSideCredit": rules_lib.natural_open(legs),
                            "openedAt": stamp, "entryFees": fees, "mark": credit, "unrealized": -fees, "issue": None}
                state["orders"].remove(order)
                state["positions"].append(position)
                store.journal("opened", position, stamp, price=round(position["credit"], 4),
                              worstSidePrice=round(position["worstSideCredit"], 4), fees=round(fees, 2))
                continue
        if order["submittedDate"] < today.isoformat() or at.time() >= clock_time(16, 0):
            state["orders"].remove(order)
            store.journal("expired_unfilled", order, stamp, price=round(order["limit"], 4))
    for position in list(state["positions"]):
        dte = (date.fromisoformat(position["expiration"]) - today).days
        position["dte"] = dte
        if not is_open:
            continue
        legs = requote(position["legs"], fresh)
        if dte < 0 or not all(map(rules_lib.has_quote, legs)):
            position["issue"] = "合約已過期仍未平倉，需要人工處理" if dte < 0 else "缺少 Bid/Ask，這次沒有檢查出場規則"
            continue
        close_mid, close_worst, size = rules_lib.net(legs), rules_lib.natural_close(legs), position["contracts"]
        position.update(mark=close_mid, markedAt=stamp, issue=None,
                        unrealized=(position["credit"] - close_mid) * 100 * size - position["entryFees"])
        reason = rules_lib.exit_reason(position["credit"], close_mid, dte, rules)
        if not reason:
            continue
        # A profit target is a resting limit; stops and time exits pay the worst side.
        price = close_mid if reason == "take_profit" else close_worst
        fees = position["entryFees"] + len(legs) * rules["feePerContractLeg"] * size
        trade = {**position, "closedAt": stamp, "closePrice": price, "exitReason": reason, "fees": fees,
                 "pnl": (position["credit"] - price) * 100 * size - fees,
                 "worstSidePnl": (position["worstSideCredit"] - close_worst) * 100 * size - fees}
        state["positions"].remove(position)
        state["closed"].append(trade)
        store.journal("closed", trade, stamp, price=round(price, 4), worstSidePrice=round(close_worst, 4),
                      fees=round(fees, 2), pnl=round(trade["pnl"], 2), worstSidePnl=round(trade["worstSidePnl"], 2), reason=reason)


def run_update(store: Store, context: Any, is_open: bool) -> None:
    rules = config()["rules"]
    snapshot = store.state()
    fresh = fetch_legs(context, snapshot["orders"] + snapshot["positions"]) if is_open else {}
    with store.locked():
        state, at = store.state(), now_et()
        update_trades(store, state, fresh, is_open, at, rules)
        roll_day(state, summarize(state, store.settings(), rules), at.date().isoformat(), rules, is_open)
        state.update(updatedAt=at.isoformat(timespec="seconds"), lastError=None)
        store.save(state)


def update_settings(store: Store, payload: dict[str, Any], at: datetime) -> None:
    with store.locked():
        settings = store.settings()
        if "accountSize" in payload:
            size = float(payload["accountSize"])
            if not 1_000 <= size <= 100_000_000:
                raise PaperError("模擬帳戶大小要在 $1,000 到 $100,000,000 之間。")
            # Move the day's baseline too, or a smaller account would look like a loss and halt trading.
            state, change = store.state(), size - settings["accountSize"]
            if change and state.get("day"):
                for key in ("startEquity", "lastEquity"):
                    if key in state["day"]:
                        state["day"][key] += change
                store.save(state)
            settings["accountSize"] = size
        if "autopilot" in payload:
            if not isinstance(payload["autopilot"], bool):
                raise PaperError("自動駕駛只能是開或關。")
            settings["autopilot"] = payload["autopilot"]
        for ticker, holding in (payload.get("holdings") or {}).items():
            shares, cost = int(holding["shares"]), float(holding.get("averageCost") or 0)
            if ticker not in config()["sectors"] or shares < 0 or cost < 0:
                raise PaperError("持股資料不正確。")
            settings["holdings"][ticker] = {"shares": shares, "averageCost": cost,
                                            "asOf": holding.get("asOf") or at.date().isoformat(), "source": holding.get("source", "手動輸入")}
        store.write(store.settings_path, settings)


def view(store: Store) -> dict[str, Any]:
    state, settings, conf = store.state(), store.settings(), config()
    return {**state, "settings": settings, "rules": conf["rules"], "account": summarize(state, settings, conf["rules"])}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["tick", "scan", "approve", "reject", "cancel", "settings", "view"])
    parser.add_argument("--json", help="Command input as JSON, for example {\"id\": \"...\"}")
    args = parser.parse_args()
    store, payload = Store(), json.loads(args.json or "{}")
    try:
        if args.command in {"tick", "scan"}:
            with quotes() as context:
                is_open = market_open(context)
                run_update(store, context, is_open)
                scanned = (store.state().get("scan") or {})
                due = is_open and now_et().time() >= SCAN_TIME and not (
                    scanned.get("date") == now_et().date().isoformat() and scanned.get("marketOpen"))
                if args.command == "scan" or due:
                    scan = run_scan(store, context, is_open)
                    sent = autopilot(store, lambda row: submit_now(store, context, row, market_open(context), True)) if is_open else 0
                    print(json.dumps({"rows": len(scan["rows"]), "tradable": sum(r["tradable"] for r in scan["rows"]), "submitted": sent}))
        elif args.command == "approve":
            row = next((r for r in (store.state().get("scan") or {}).get("rows", []) if r["id"] == payload.get("id")), None)
            if row is None:
                raise PaperError("找不到這一列候選。")
            with quotes() as context:
                submit_now(store, context, row, market_open(context))
        elif args.command == "reject":
            decide(store, payload.get("id", ""), now_et())
        elif args.command == "cancel":
            cancel(store, payload.get("tradeId", ""), now_et())
        elif args.command == "settings":
            update_settings(store, payload, now_et())
        if args.command not in {"tick", "scan"}:
            print(json.dumps(view(store), ensure_ascii=False))
        return 0
    except (PaperError, RuntimeError, ValueError, KeyError) as exc:
        message = str(exc) or type(exc).__name__
        if args.command in {"tick", "scan"}:
            with store.locked():
                state = store.state()
                state["lastError"] = {"at": now_et().isoformat(timespec="seconds"), "message": message[:400]}
                store.save(state)
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
