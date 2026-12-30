#!/usr/bin/env python3
"""Fetch moomoo option data through OpenD and write the app's JSON format.

OpenD must be running and logged in before this script starts. The script writes
the generated JSON file consumed by the dashboard.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import socket
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from opend_storage import read_document, write_document

DEFAULT_UNIVERSE = ["AAPL", "AMD", "NVDA", "TSLA", "MSFT", "SMH"]
DEFAULT_OUTPUT_PATH = Path("src/data/generated/realOptions.parquet")
DEFAULT_TRACKED_TRADES_PATH = Path("data/youtuber-trades/trades.json")
OPTION_CHAIN_DELAY_SECONDS = 3.1
SNAPSHOT_DELAY_SECONDS = 0.55
SNAPSHOT_BATCH_SIZE = 400
SOXL_CONSERVATIVE_MAX_DTE = 42
SOXL_CONSERVATIVE_EXPIRATIONS = 6
SOXL_HISTORY_LOOKBACK_YEARS = 8
WEEKLY_DTE = (1, 10)
LEAPS_DTE = (365, 900)
SCREENER_CALL_STRIKE_RANGE = (0.45, 0.90)
SCREENER_PUT_STRIKE_RANGE = (0.65, 1.0)
COMPARISON_MAX_DTE = 63
COMPARISON_STRIKE_RANGE = (0.40, 1.10)
# Calls collected for tickers in the watchlists' "covered_call" list: every listed
# expiration up to this DTE, at strikes within this multiple of the underlying price.
COVERED_CALL_MAX_DTE = 63
COVERED_CALL_STRIKE_RANGE = (0.95, 1.75)
NEW_YORK_TZ = ZoneInfo("America/New_York")


try:
    from moomoo import AuType, KLType, OpenQuoteContext, RET_OK
except ImportError as exc:
    raise SystemExit(
        "Missing moomoo Python SDK. Install it with `python3 -m pip install moomoo` "
        "and make sure OpenD is running before retrying."
    ) from exc


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch option candidates from moomoo OpenD.")
    parser.add_argument("tickers", nargs="*", help="Underlying tickers. Plain US tickers are normalized to US.*.")
    parser.add_argument("--host", default=os.getenv("MOOMOO_OPEND_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("MOOMOO_OPEND_PORT", "11111")))
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--weekly-min-dte", type=int, default=WEEKLY_DTE[0])
    parser.add_argument("--weekly-max-dte", type=int, default=WEEKLY_DTE[1])
    parser.add_argument("--leaps-min-dte", type=int, default=LEAPS_DTE[0])
    parser.add_argument("--leaps-max-dte", type=int, default=LEAPS_DTE[1])
    parser.add_argument("--max-expirations-per-ticker", type=int, default=24)
    parser.add_argument(
        "--tracked-trades",
        type=Path,
        default=DEFAULT_TRACKED_TRADES_PATH,
        help="Optional AAG trades JSON. Active contracts are included even when outside screener strike ranges.",
    )
    return parser.parse_args()


def normalize_code(ticker: str) -> str:
    trimmed = ticker.strip().upper()
    if trimmed.startswith(("US.", "HK.", "SH.", "SZ.")):
        return trimmed
    return f"US.{trimmed}"


def display_ticker(code: str) -> str:
    return code.split(".", 1)[1] if "." in code else code


def apply_download_exclusions(codes, watchlist_config):
    excluded = {normalize_code(t) for t in watchlist_config.get('excluded', [])}
    return [code for code in codes if normalize_code(code) not in excluded]


def covered_call_scope(watchlist_config: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Covered-call codes, and those among them that no screener list uses (call data only)."""
    covered = {normalize_code(t) for t in watchlist_config.get("covered_call", [])}
    screened = {normalize_code(t) for key in ("leaps", "weekly_csp") for t in watchlist_config.get(key, [])}
    return covered, covered - screened


def days_to_expiration(expiration: str) -> int:
    expiry = datetime.strptime(expiration, "%Y-%m-%d").date()
    return max(0, (expiry - market_today()).days)


def market_today() -> date:
    return datetime.now(NEW_YORK_TZ).date()


def trading_days_to_expiration(expiration: str) -> int:
    """Count weekdays after today through expiry; exchange holidays are not included."""
    expiry = datetime.strptime(expiration, "%Y-%m-%d").date()
    cursor = market_today() + timedelta(days=1)
    count = 0
    while cursor <= expiry:
        if cursor.weekday() < 5:
            count += 1
        cursor += timedelta(days=1)
    return max(1, count)


def to_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    if isinstance(value, str) and value.strip().upper() in {"", "N/A", "NONE", "NAN"}:
        return default
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(numeric) or math.isinf(numeric):
        return default
    return numeric


def to_int(value: Any, default: int = 0) -> int:
    return int(to_float(value, float(default)))


def frame_records(frame: Any) -> list[dict[str, Any]]:
    if frame is None:
        return []
    if hasattr(frame, "to_dict"):
        return list(frame.to_dict("records"))
    if isinstance(frame, list):
        return frame
    return []


def call_or_raise(label: str, func: Any, *args: Any, **kwargs: Any) -> Any:
    for attempt in range(3):
        ret, data = func(*args, **kwargs)
        if ret == RET_OK:
            return data
        if attempt < 2 and any(token in str(data).lower() for token in ("high frequency", "too frequent", "rate limit")):
            time.sleep(31)
            continue
        raise RuntimeError(f"{label} failed: {data}")


def ensure_opend_available(host: str, port: int) -> None:
    try:
        with socket.create_connection((host, port), timeout=2):
            return
    except OSError as exc:
        raise RuntimeError(
            f"OpenD is not listening at {host}:{port}. Start and log in to moomoo OpenD, "
            "or pass --host/--port / MOOMOO_OPEND_HOST/MOOMOO_OPEND_PORT for your OpenD settings."
        ) from exc


def chunked(values: list[str], size: int) -> Iterable[list[str]]:
    for index in range(0, len(values), size):
        yield values[index : index + size]


def load_active_tracked_contracts(path: Path) -> dict[str, list[dict[str, Any]]]:
    if not path.exists():
        return {}

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Unable to read tracked trades from {path}: {exc}") from exc

    tracked: dict[str, list[dict[str, Any]]] = {}
    today = market_today().isoformat()
    for trade in payload.get("trades", []):
        ticker = str(trade.get("ticker", "")).strip().upper()
        expiration = str(trade.get("expiration") or "")
        if trade.get("closeDate"):
            continue
        option_type = option_type_value(trade.get("optionType") or ("call" if trade.get("strategy") == "CC" else "put" if trade.get("strategy") in {"CSP", "BPS"} else ""))
        strike = to_float(trade.get("strike"))
        if not ticker or not expiration or expiration < today or option_type is None or strike <= 0:
            continue
        tracked.setdefault(normalize_code(ticker), []).append(
            {
                "expiration": expiration,
                "optionType": option_type,
                "strike": strike,
            }
        )
        if trade.get("strategy") == "BPS" and to_float(trade.get("longStrike")) > 0:
            tracked[normalize_code(ticker)].append({"expiration": expiration, "optionType": "put", "strike": to_float(trade["longStrike"])})
    return tracked



def load_comparison_contracts(reference_path: Path, decisions_root: Path) -> dict[str, list[dict[str, Any]]]:
    """Keep source recommendations and frozen screener picks quoted until expiry.

    These are paper observations, not personal positions or an expanded screener universe.
    """
    rows = []
    if reference_path.exists():
        rows.extend(json.loads(reference_path.read_text(encoding="utf-8")).get("recommendations", []))
    if decisions_root.exists():
        for filename in decisions_root.glob("*/*.json"):
            decision = json.loads(filename.read_text(encoding="utf-8"))
            for picks in decision.get("scenarios", {}).values():
                rows.extend(picks)
    tracked: dict[str, list[dict[str, Any]]] = {}
    seen = set()
    today = market_today().isoformat()
    for row in rows:
        ticker = str(row.get("ticker", "")).strip().upper()
        expiration = str(row.get("expiration", ""))
        strike = to_float(row.get("strike"))
        option_type = option_type_value(row.get("optionType", "put"))
        key = (ticker, expiration, strike, option_type)
        if not ticker or not expiration or expiration < today or strike <= 0 or option_type is None or key in seen:
            continue
        seen.add(key)
        tracked.setdefault(normalize_code(ticker), []).append({"expiration": expiration, "strike": strike, "optionType": option_type})
    return tracked


def comparison_universe(reference_path: Path) -> set[str]:
    rows = json.loads(reference_path.read_text()).get("recommendations", []) if reference_path.exists() else []
    return {normalize_code(t) for t in ["SOXL", "NBIS", "LITE"] + [r["ticker"] for r in rows if r.get("ticker")]}


def inventory_call(cache_root: Path, method: str, function: Any, **kwargs: Any) -> list[dict[str, Any]]:
    """Refresh chain definitions daily and after noon; quotes are never cached."""
    now = datetime.now(NEW_YORK_TZ)
    slot = f"{now.date()}-{'pm' if now.hour >= 12 else 'am'}"
    key = '-'.join([method, str(kwargs['code']), str(kwargs.get('start', 'all'))])
    filename = cache_root / slot / f"{key}.parquet"
    if filename.exists():
        return read_document(filename)
    rows = frame_records(call_or_raise(method, function, **kwargs))
    # Persist only the definition fields we actually use, never quote/account data.
    rows = [{k: str(r[k]) if k == 'option_type' else r[k] for k in
             ('code', 'strike_time', 'strike_price', 'option_type') if k in r} for r in rows]
    filename.parent.mkdir(parents=True, exist_ok=True)
    write_document(filename, rows)
    time.sleep(OPTION_CHAIN_DELAY_SECONDS)
    return rows


class InventoryContext:
    def __init__(self, context: Any, cache_root: Path):
        self.context, self.cache_root = context, cache_root

    def __getattr__(self, name: str) -> Any:
        function = getattr(self.context, name)
        if name in {"get_option_chain", "get_option_expiration_date"}:
            return lambda **kwargs: (RET_OK, inventory_call(self.cache_root, name, function, **kwargs))
        return function


def hex_bytes(value: Any) -> Any:
    # request_history_kline page keys are bytes, both returned and passed back as page_req_key.
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, dict):
        return {key: hex_bytes(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [hex_bytes(item) for item in value]
    return value


class RecordingContext:
    """Retain all fields returned by successful OpenD quote/history calls."""
    def __init__(self, context, root):
        self.context, self.root, self.sequence = context, root, 0

    def __getattr__(self, name):
        function = getattr(self.context, name)
        if name not in {'get_market_snapshot', 'get_option_chain', 'get_option_expiration_date', 'request_history_kline'}:
            return function
        def recorded(*args, **kwargs):
            requested_at = datetime.now(NEW_YORK_TZ).isoformat()
            result = function(*args, **kwargs)
            received_at = datetime.now(NEW_YORK_TZ).isoformat()
            if result[0] == RET_OK:
                self.sequence += 1
                write_document(self.root / f'{self.sequence:04d}-{name}.parquet', {
                    'method': name, 'requestedAt': requested_at, 'receivedAt': received_at,
                    'args': hex_bytes(list(args)), 'kwargs': hex_bytes(kwargs),
                    'pageRequestKey': hex_bytes(result[2]) if len(result) > 2 else None,
                    'quotes': frame_records(result[1]),
                })
            return result
        return recorded


def get_snapshot_map(quote_ctx: OpenQuoteContext, codes: list[str]) -> dict[str, dict[str, Any]]:
    snapshots: dict[str, dict[str, Any]] = {}
    batches = list(chunked(codes, SNAPSHOT_BATCH_SIZE))
    for index, batch in enumerate(batches):
        data = call_or_raise("get_market_snapshot", quote_ctx.get_market_snapshot, batch)
        for row in frame_records(data):
            code = row.get("code")
            if code:
                snapshots[str(code)] = row
        if index < len(batches) - 1:
            time.sleep(SNAPSHOT_DELAY_SECONDS)
    return snapshots


def expiration_dates(
    quote_ctx: OpenQuoteContext,
    code: str,
    min_dte: int,
    max_dte: int,
    max_count: int,
) -> list[str]:
    data = call_or_raise("get_option_expiration_date", quote_ctx.get_option_expiration_date, code=code)
    dates = []
    for row in frame_records(data):
        expiration = str(row.get("strike_time", ""))
        if not expiration:
            continue
        dte = days_to_expiration(expiration)
        if min_dte <= dte <= max_dte:
            dates.append(expiration)
    return dates[:max_count]


def friday_expiration_dates(
    quote_ctx: OpenQuoteContext,
    code: str,
    max_dte: int = SOXL_CONSERVATIVE_MAX_DTE,
    max_count: int = SOXL_CONSERVATIVE_EXPIRATIONS,
) -> list[str]:
    today = market_today()
    week_start = today - timedelta(days=today.weekday())
    dates = expiration_dates(quote_ctx, code, 0, max_dte, 64)
    return sorted({value for value in dates
                   if (expiry := date.fromisoformat(value)) >= today
                   and expiry.weekday() == 4
                   and 0 <= (expiry - week_start).days // 7 < max_count})


def fetch_adjusted_daily_history(quote_ctx: OpenQuoteContext, code: str) -> list[dict[str, Any]]:
    start = (market_today() - timedelta(days=SOXL_HISTORY_LOOKBACK_YEARS * 366)).isoformat()
    end = market_today().isoformat()
    page_req_key = None
    records: list[dict[str, Any]] = []

    while True:
        ret, data, next_page_req_key = quote_ctx.request_history_kline(
            code=code,
            start=start,
            end=end,
            ktype=KLType.K_DAY,
            autype=AuType.QFQ,
            max_count=1000,
            page_req_key=page_req_key,
        )
        if ret != RET_OK:
            raise RuntimeError(f"request_history_kline {code} failed: {data}")
        records.extend(frame_records(data))
        if next_page_req_key is None:
            break
        page_req_key = next_page_req_key
        time.sleep(SNAPSHOT_DELAY_SECONDS)

    normalized = []
    for row in records:
        close = to_float(row.get("close"))
        low = to_float(row.get("low"), close)
        timestamp = str(row.get("time_key", ""))
        if close > 0 and low > 0 and timestamp:
            normalized.append({"date": timestamp[:10], "close": close, "low": low})
    return sorted(normalized, key=lambda row: row["date"])


def empirical_downside_probabilities(
    history: list[dict[str, Any]],
    strike: float,
    underlying_price: float,
    horizon: int,
) -> tuple[float | None, float | None, int]:
    """Estimate terminal and path-touch probabilities from rolling adjusted SOXL paths."""
    if strike <= 0 or underlying_price <= 0 or horizon <= 0 or len(history) <= horizon:
        return None, None, 0

    threshold_ratio = strike / underlying_price
    terminal_hits = 0
    touch_hits = 0
    samples = 0
    for index in range(0, len(history) - horizon):
        start_close = history[index]["close"]
        if start_close <= 0:
            continue
        terminal_ratio = history[index + horizon]["close"] / start_close
        minimum_ratio = min(row["low"] for row in history[index + 1 : index + horizon + 1]) / start_close
        terminal_hits += int(terminal_ratio <= threshold_ratio)
        touch_hits += int(minimum_ratio <= threshold_ratio)
        samples += 1

    if samples == 0:
        return None, None, 0
    return round(terminal_hits / samples * 100, 2), round(touch_hits / samples * 100, 2), samples


def option_type_value(value: Any) -> str | None:
    text = str(value).lower()
    if "call" in text or text in {"1", "optiontype.call"}:
        return "call"
    if "put" in text or text in {"2", "optiontype.put"}:
        return "put"
    return None


def collect_chain_codes(
    quote_ctx: OpenQuoteContext,
    code: str,
    expirations: list[str],
    underlying_price: float,
    max_expirations: int,
    tracked_contracts: list[dict[str, Any]],
    conservative_expirations: set[str] | None = None,
    comparison_expirations: set[str] | None = None,
    audit: list[dict[str, Any]] | None = None,
    put_scope: dict[str, Any] | None = None,
    call_expirations: set[str] | None = None,
    otm_call_expirations: set[str] | None = None,
    put_expirations: set[str] | None = None,
) -> list[str]:
    option_codes: set[str] = set()
    selected_expirations = sorted(set(expirations[:max_expirations]) | {str(c["expiration"]) for c in tracked_contracts if str(c.get("expiration", "")) in expirations})
    selected_expirations = sorted(set(selected_expirations) | (comparison_expirations or set()))
    selected_expirations = sorted(set(selected_expirations) | (otm_call_expirations or set()))
    if put_scope:
        selected_expirations = sorted(set(selected_expirations) | set(put_scope['expirations']))
    tracked_keys = {
        (
            str(contract.get("expiration")),
            str(contract.get("optionType")),
            round(to_float(contract.get("strike")), 4),
        )
        for contract in tracked_contracts
    }
    for expiration in selected_expirations:
        data = call_or_raise(
            f"get_option_chain {code} {expiration}",
            quote_ctx.get_option_chain,
            code=code,
            start=expiration,
            end=expiration,
        )
        for row in frame_records(data):
            option_code = row.get("code")
            strike = to_float(row.get("strike_price"))
            opt_type = option_type_value(row.get("option_type"))
            if not option_code or not strike or opt_type is None:
                continue
            entry = {"ticker": display_ticker(code), "expiration": expiration, "strike": strike,
                     "optionType": opt_type, "code": str(option_code)}
            if audit is not None:
                audit.append(entry)
            if (expiration, opt_type, round(strike, 4)) in tracked_keys:
                option_codes.add(str(option_code))
                continue
            if opt_type == "call" and (call_expirations is None or expiration in call_expirations) and underlying_price * SCREENER_CALL_STRIKE_RANGE[0] <= strike <= underlying_price * SCREENER_CALL_STRIKE_RANGE[1]:
                option_codes.add(str(option_code))
            otm_call_floor, otm_call_ceiling = COVERED_CALL_STRIKE_RANGE
            if opt_type == "call" and expiration in (otm_call_expirations or set()) and underlying_price * otm_call_floor <= strike <= underlying_price * otm_call_ceiling:
                option_codes.add(str(option_code))
            if opt_type == "put" and put_expirations is not None and expiration not in put_expirations:
                continue
            put_floor, put_ceiling = SCREENER_PUT_STRIKE_RANGE
            if expiration in (conservative_expirations or set()):
                put_floor = 0.55
            if expiration in (comparison_expirations or set()):
                put_floor, put_ceiling = COMPARISON_STRIKE_RANGE
            if put_scope:
                if expiration not in put_scope['expirations']:
                    continue
                put_floor, put_ceiling = put_scope['minStrikeRatio'], put_scope['maxStrikeRatio']
            if opt_type == "put" and underlying_price * put_floor <= strike <= underlying_price * put_ceiling:
                option_codes.add(str(option_code))
        if expiration != selected_expirations[-1] and not isinstance(quote_ctx, InventoryContext):
            time.sleep(OPTION_CHAIN_DELAY_SECONDS)
    return sorted(option_codes)


def map_snapshot(row: dict[str, Any], underlying: dict[str, Any]) -> dict[str, Any] | None:
    option_type = option_type_value(row.get("option_type"))
    expiration = str(row.get("strike_time", ""))
    strike = to_float(row.get("option_strike_price"))
    code = str(row.get("code", ""))
    underlying_code = str(underlying.get("code", ""))
    underlying_price = to_float(underlying.get("last_price"))
    bid = to_float(row.get("bid_price"))
    ask = to_float(row.get("ask_price"))
    last_price = to_float(row.get("last_price"))

    if not code or option_type is None or not expiration or not strike or not underlying_price:
        return None

    if bid <= 0 or ask <= 0 or ask < bid:
        return None

    iv = to_float(row.get("option_implied_volatility"))
    if 0 < iv <= 1:
        iv *= 100

    market_cap_b = to_float(underlying.get("total_market_val")) / 1_000_000_000
    if market_cap_b <= 0:
        market_cap_b = 10

    volume = to_int(row.get("volume"))
    day_change_pct = to_float(row.get("change_rate"))

    return {
        "id": code,
        "ticker": display_ticker(underlying_code),
        "companyName": str(underlying.get("name") or display_ticker(underlying_code)),
        "sector": "ETF" if display_ticker(underlying_code) in {"SMH", "SOXL", "SPY", "QQQ", "IWM"} else "Unknown",
        "optionType": option_type,
        "expiration": expiration,
        "dte": days_to_expiration(expiration),
        "tradingDte": trading_days_to_expiration(expiration),
        "strike": strike,
        "underlyingPrice": underlying_price,
        "marketCapB": market_cap_b,
        "lastPrice": last_price if last_price > 0 else (bid + ask) / 2,
        "bid": bid,
        "ask": ask,
        "delta": to_float(row.get("option_delta")),
        "gamma": to_float(row.get("option_gamma")),
        "theta": to_float(row.get("option_theta")),
        "vega": to_float(row.get("option_vega")),
        "iv": iv,
        "ivPercentile": min(100, max(0, iv)),
        "openInterest": to_int(row.get("option_open_interest")),
        "volume": volume,
        "dayChangePct": day_change_pct,
        "priceSource": "moomoo_snapshot",
        "underlyingPriceSource": "moomoo_snapshot",
        "ivPercentileSource": "current_iv_proxy",
    }


def fetch_ticker_candidates(
    quote_ctx: OpenQuoteContext,
    code: str,
    args: argparse.Namespace,
    tracked_contracts: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    underlying = get_snapshot_map(quote_ctx, [code]).get(code)
    if not underlying:
        raise RuntimeError(f"No underlying snapshot returned for {code}")

    underlying_price = to_float(underlying.get("last_price"))
    if underlying_price <= 0:
        raise RuntimeError(f"No usable underlying price returned for {code}")

    covered_call = code in getattr(args, 'covered_call_codes', set())
    call_data_only = code in getattr(args, 'call_data_only_codes', set())
    covered_call_expirations = expiration_dates(quote_ctx, code, 0, COVERED_CALL_MAX_DTE, 1000) if covered_call else []
    weekly_expirations = [] if call_data_only else expiration_dates(
        quote_ctx,
        code,
        args.weekly_min_dte,
        args.weekly_max_dte,
        args.max_expirations_per_ticker,
    )
    leaps_expirations = [] if call_data_only else expiration_dates(
        quote_ctx,
        code,
        args.leaps_min_dte,
        args.leaps_max_dte,
        args.max_expirations_per_ticker,
    )
    conservative_expirations = friday_expiration_dates(quote_ctx, code) if display_ticker(code) == "SOXL" else []
    comparison_expirations = expiration_dates(quote_ctx, code, 0, COMPARISON_MAX_DTE, 1000) if code in getattr(args, 'comparison_codes', set()) else []
    put_scope = getattr(args, 'put_collection', {}).get(display_ticker(code))
    if put_scope:
        put_scope = dict(put_scope)
        put_scope['expirations'] = expiration_dates(quote_ctx, code, put_scope['minDte'], put_scope['maxDte'], 1000000)
    tracked_expirations = [
        str(contract["expiration"])
        for contract in tracked_contracts
        if days_to_expiration(str(contract["expiration"])) >= 0
    ]
    all_expirations = sorted(
        set(weekly_expirations + leaps_expirations + conservative_expirations + tracked_expirations)
    )
    audit: list[dict[str, Any]] = []
    option_codes = collect_chain_codes(
        quote_ctx,
        code,
        all_expirations,
        underlying_price,
        args.max_expirations_per_ticker,
        tracked_contracts,
        set(conservative_expirations),
        set(comparison_expirations),
        audit,
        put_scope,
        set(weekly_expirations + leaps_expirations) if put_scope or call_data_only else None,
        set(covered_call_expirations),
        # Call data only: puts stay limited to what the LaoK comparison collects.
        set(conservative_expirations + comparison_expirations) if call_data_only else None,
    )
    option_snapshots = get_snapshot_map(quote_ctx, option_codes) if option_codes else {}
    candidates = [
        candidate
        for candidate in (map_snapshot(row, underlying) for row in option_snapshots.values())
        if candidate is not None
    ]
    # When OpenD returned these quotes. Its own update_time is the contract's last trade, not the Bid/Ask time.
    quoted_at = datetime.now(NEW_YORK_TZ).strftime("%Y-%m-%d %H:%M:%S")
    for candidate in candidates:
        candidate["quoteTimeEt"] = quoted_at
    requested = set(option_codes)
    mapped = {r['id'] for r in candidates}
    for entry in audit:
        option_code = entry['code']
        entry['status'] = ('outside_scope' if option_code not in requested else
                           'not_returned' if option_code not in option_snapshots else
                           'invalid_quote' if option_code not in mapped else 'available')

    probability_history_error = None
    if display_ticker(code) == "SOXL":
        try:
            history = fetch_adjusted_daily_history(quote_ctx, code)
        except RuntimeError as exc:
            history = []
            probability_history_error = str(exc)
        bucket_by_expiration = {
            expiration: (date.fromisoformat(expiration) - market_today() + timedelta(days=market_today().weekday())).days // 7 + 1
            for expiration in conservative_expirations
        }
        for candidate in candidates:
            if candidate["optionType"] != "put":
                continue
            candidate["soxlFridayBucket"] = bucket_by_expiration.get(candidate["expiration"])
            expiry_probability, touch_probability, sample_size = empirical_downside_probabilities(
                history,
                candidate["strike"],
                candidate["underlyingPrice"],
                candidate["tradingDte"],
            )
            candidate["expiryItmProbability"] = expiry_probability
            candidate["touchProbability"] = touch_probability
            candidate["probabilitySampleSize"] = sample_size
            candidate["probabilitySource"] = "SOXL QFQ rolling daily paths (8Y)"

    return candidates, {
        "ticker": display_ticker(code),
        "underlyingPrice": underlying_price,
        "expirations": len(set(all_expirations) | set(comparison_expirations) | set(covered_call_expirations) | set(put_scope['expirations'] if put_scope else [])),
        "conservativeFridayExpirations": conservative_expirations,
        "probabilityHistoryError": probability_history_error,
        "trackedContracts": len(tracked_contracts),
        "optionCodes": len(option_codes),
        "candidates": len(candidates),
        "coverage": {"ticker": display_ticker(code), "comparisonMaxDte": COMPARISON_MAX_DTE if comparison_expirations else None,
                     "expirations": sorted(set(all_expirations[:args.max_expirations_per_ticker]) | set(comparison_expirations) | set(covered_call_expirations) | set(tracked_expirations) | set(put_scope['expirations'] if put_scope else [])), "contracts": audit,
                     "requested": len(requested), "returned": len(option_snapshots), "usable": len(candidates)},
    }


def main() -> int:
    started = time.monotonic()
    args = parse_args()
    if args.output.suffix != '.parquet':
        raise RuntimeError('OpenD output must use .parquet')
    codes = [normalize_code(ticker) for ticker in (args.tickers or DEFAULT_UNIVERSE)]
    tracked_contracts_by_code = load_active_tracked_contracts(args.tracked_trades)
    private_path = Path(__file__).resolve().parents[1] / "data/private/ledger.local.json"
    for code, contracts in load_active_tracked_contracts(private_path).items():
        tracked_contracts_by_code.setdefault(code, []).extend(contracts)
        if code not in codes:
            codes.append(code)
    project_root = Path(__file__).resolve().parents[1]
    args.put_collection = json.loads((project_root / 'config/put-collection.json').read_text())
    args.comparison_codes = comparison_universe(project_root / "data/laok-reference/recommendations.json")
    codes = sorted(set(codes) | args.comparison_codes)
    for code, contracts in load_comparison_contracts(
        project_root / "data/laok-reference/recommendations.json",
        project_root / "data/laok-comparison/decisions",
    ).items():
        tracked_contracts_by_code.setdefault(code, []).extend(contracts)
        if code not in codes:
            codes.append(code)
    watchlist_config = json.loads((project_root / 'config/watchlists.json').read_text())
    args.covered_call_codes, args.call_data_only_codes = covered_call_scope(watchlist_config)
    codes = apply_download_exclusions(sorted(set(codes) | args.covered_call_codes), watchlist_config)
    all_candidates: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []

    ensure_opend_available(args.host, args.port)
    quote_ctx = OpenQuoteContext(host=args.host, port=args.port)
    raw_root = project_root / 'data/opend-raw' / datetime.now(NEW_YORK_TZ).strftime('%Y-%m-%d/%H%M%S-%f')
    inventory_ctx = InventoryContext(RecordingContext(quote_ctx, raw_root), project_root / "data/option-inventory")
    try:
        for code in codes:
            candidates, summary = fetch_ticker_candidates(
                inventory_ctx,
                code,
                args,
                tracked_contracts_by_code.get(code, []),
            )
            all_candidates.extend(candidates)
            summaries.append(summary)
            if code != codes[-1]:
                time.sleep(OPTION_CHAIN_DELAY_SECONDS)
    finally:
        quote_ctx.close()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    coverage = {"schemaVersion": 1, "generatedAt": datetime.now(NEW_YORK_TZ).isoformat(),
                "elapsedSeconds": round(time.monotonic() - started, 2),
                "tickers": [s.pop('coverage') for s in summaries]}
    # Archive before replacing latest, even when later scheduler steps fail.
    write_document(raw_root / 'collected.parquet', {'candidates': all_candidates, 'coverage': coverage})
    write_document(args.output, all_candidates)
    write_document(args.output.with_suffix('.coverage.parquet'), coverage)
    print(json.dumps({"outputPath": str(args.output), "summaries": summaries, "totalCandidates": len(all_candidates)}, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
