#!/usr/bin/env python3
"""Collect local SPX/SPXW put quotes without requiring an index snapshot.

Included after stock snapshots in the scheduled collector. Chain definitions
are cached each New York morning/afternoon; quotes are always fetched again.
"""

import argparse
import gzip
import importlib.util
import json
import math
import os
import tempfile
import time
import urllib.request
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from opend_storage import read_document, write_document

ROOT = Path(__file__).resolve().parents[1]
NY_TZ = ZoneInfo("America/New_York")
SPX_PRICE_URL = 'https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC?interval=5m&range=5d'


def finite(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def selected_expirations(rows, today, min_dte, max_dte):
    return sorted({row["strike_time"] for row in rows
                   if min_dte <= (date.fromisoformat(row["strike_time"]) - today).days <= max_dte})


def root_for(code):
    # Match the longer root first; SPXW is not a second underlying index.
    for root in ("SPXW", "SPX"):
        if code.startswith("US." + root) and code[len("US.") + len(root):len("US.") + len(root) + 1].isdigit():
            return root
    return None


def strike_in_scope(strike, price, config):
    strike, price = finite(strike), finite(price)
    return strike is not None and price is not None and price > 0 and price * config['minStrikeRatio'] <= strike <= price * config['maxStrikeRatio']


def spx_price_reference(output_root):
    request = urllib.request.Request(SPX_PRICE_URL, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(request, timeout=15) as response:
        raw = json.load(response)
    results = raw.get('chart', {}).get('result') or []
    if not results or results[0].get('meta', {}).get('symbol') != '^GSPC':
        raise RuntimeError('No valid SPX price reference returned; range collection aborted')
    data = results[0]
    closes = data.get('indicators', {}).get('quote', [{}])[0].get('close', [])
    points = [(stamp, finite(close)) for stamp, close in zip(data.get('timestamp', []), closes)
              if finite(close) is not None and finite(close) > 0]
    if not points:
        raise RuntimeError('SPX 5-minute price reference is empty; range collection aborted')
    stamp, price = max(points)
    now = datetime.now(NY_TZ)
    quoted_at = datetime.fromtimestamp(stamp, NY_TZ)
    regular_hours = now.weekday() < 5 and (9, 30) <= (now.hour, now.minute) < (16, 0)
    reference = {'symbol': '^GSPC', 'price': price, 'source': 'yahoo_spx_5m',
                 'sourceUrl': SPX_PRICE_URL, 'quotedAt': quoted_at.isoformat(),
                 'fetchedAt': now.isoformat(), 'isDelayed': True,
                 'isStaleDuringRth': regular_hours and (now.timestamp() - stamp) > 1800}
    if reference['isStaleDuringRth'] and (now.hour, now.minute) >= (10, 0):
        raise RuntimeError('SPX price reference is over 30 minutes old during RTH; range collection aborted')
    write_document(output_root / 'price-reference' / str(now.date()) / f'{now:%H%M%S-%f}.parquet',
                   {'reference': reference, 'rawResponse': raw})
    return reference


def compact_quote(row, definition, config, today, requested_at, received_at):
    delta = finite(row.get("option_delta"))
    bid, ask = finite(row.get("bid_price")), finite(row.get("ask_price"))
    if bid is None or ask is None or bid <= 0 or ask < bid:
        return None, "invalid_quote"
    expiration = definition["strike_time"]
    return {
        "code": row["code"], "optionRoot": root_for(row["code"]),
        "underlying": config["underlying"], "underlyingPrice": None,
        "optionType": "put", "expiration": expiration,
        "dte": (date.fromisoformat(expiration) - today).days,
        "strike": finite(definition.get("strike_price")),
        "expirationCycle": definition.get("expiration_cycle"),
        "settlementMode": definition.get("option_settlement_mode"),
        "contractMultiplier": finite(row.get("option_contract_multiplier")),
        "bid": bid, "ask": ask, "delta": delta,
        "lastPrice": finite(row.get("last_price")),
        "iv": finite(row.get("option_implied_volatility")),
        "gamma": finite(row.get("option_gamma")),
        "theta": finite(row.get("option_theta")),
        "vega": finite(row.get("option_vega")),
        "openInterest": finite(row.get("option_open_interest")),
        "volume": finite(row.get("volume")),
        "quoteUpdateTime": row.get("update_time"),
        "quoteUpdateTimezone": "America/New_York",
        "requestedAt": requested_at, "receivedAt": received_at,
        "priceSource": "moomoo_snapshot",
        "rawQuote": row,
        "rawDefinition": definition,
    }, None


def collect(ctx, helper, config, output_root, reference):
    started = time.monotonic()
    now = datetime.now(NY_TZ)
    today = now.date()
    slot = f"{today}-{'pm' if now.hour >= 12 else 'am'}"
    cache_root = output_root / "inventory" / slot

    def inventory(method, **kwargs):
        path = cache_root / f"{method}-{kwargs.get('start', 'all')}.parquet"
        if path.exists():
            return read_document(path)
        data = helper.call_or_raise(method, getattr(ctx, method), **kwargs)
        rows = helper.frame_records(data)
        write_document(path, rows)
        time.sleep(helper.OPTION_CHAIN_DELAY_SECONDS)
        return rows

    dates = selected_expirations(inventory("get_option_expiration_date", code=config["underlying"]),
                                 today, config["minDte"], config["maxDte"])
    definitions = {}
    for expiration in dates:
        for row in inventory("get_option_chain", code=config["underlying"], start=expiration, end=expiration):
            if row.get("option_type") == "PUT" and root_for(row["code"]) in config["optionRoots"]:
                if strike_in_scope(row.get('strike_price'), reference['price'], config):
                    definitions[row["code"]] = row

    quotes, returned = [], set()
    excluded = {"invalid_quote": 0}
    batches = list(helper.chunked(sorted(definitions), helper.SNAPSHOT_BATCH_SIZE))
    for index, batch in enumerate(batches):
        requested_at = datetime.now(NY_TZ).isoformat()
        data = helper.call_or_raise("get_market_snapshot", ctx.get_market_snapshot, batch)
        received_at = datetime.now(NY_TZ).isoformat()
        for row in helper.frame_records(data):
            code = row.get("code")
            if code not in definitions or code in returned:
                continue
            returned.add(code)
            quote, reason = compact_quote(row, definitions[code], config, today, requested_at, received_at)
            if quote is not None:
                quote['underlyingPrice'] = reference['price']
                quote['underlyingPriceSource'] = reference['source']
                quote['underlyingPriceQuotedAt'] = reference['quotedAt']
                quotes.append(quote)
            else:
                excluded[reason] += 1
        if index < len(batches) - 1:
            time.sleep(helper.SNAPSHOT_DELAY_SECONDS)

    generated_at = datetime.now(NY_TZ)
    payload = {
        "schemaVersion": 1, "generatedAt": generated_at.isoformat(),
        "config": config, "elapsedSeconds": round(time.monotonic() - started, 2),
        "underlyingPrice": reference['price'], "underlyingPriceReference": reference,
        "freshnessStatus": "Quote update time retained; API success does not confirm fresh quotes",
        "expirations": dates,
        "coverage": {"requested": len(definitions), "returned": len(returned),
                     "notReturned": len(definitions) - len(returned),
                     "saved": len(quotes), **excluded},
        "quotes": quotes,
    }
    archive = output_root / "snapshots" / str(today) / f"{generated_at:%H%M%S-%f}.parquet"
    write_document(archive, payload)
    write_document(output_root / "latest.parquet", payload)
    return {"archivePath": str(archive), "latestPath": str(output_root / "latest.parquet"),
            "elapsedSeconds": payload["elapsedSeconds"], "coverage": payload["coverage"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config/spx-options.json")
    parser.add_argument("--output-root", type=Path, default=ROOT / "data/spx-options")
    parser.add_argument("--max-dte", type=int, help="Override only for a bounded manual probe.")
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    if args.max_dte is not None:
        config["maxDte"] = args.max_dte
    if not 0 <= config["minDte"] <= config["maxDte"]:
        parser.error("Invalid DTE limits")
    if not 0 < config['minStrikeRatio'] <= config['maxStrikeRatio']:
        parser.error('Invalid strike ratio limits')
    if config["underlying"] != "US..SPX" or config["optionType"] != "put" or not set(config["optionRoots"]) <= {"SPX", "SPXW"}:
        parser.error("This collector supports SPX/SPXW puts only")
    if config['underlyingPriceSource'] != 'yahoo_spx_5m':
        parser.error('The configured SPX price reference must be yahoo_spx_5m')
    spec = importlib.util.spec_from_file_location("moomoo_fetch_helpers", ROOT / "scripts/fetch-moomoo-data.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    reference = spx_price_reference(args.output_root)
    helper.ensure_opend_available(os.getenv("MOOMOO_OPEND_HOST", "127.0.0.1"),
                                  int(os.getenv("MOOMOO_OPEND_PORT", "11111")))
    ctx = helper.OpenQuoteContext(host=os.getenv("MOOMOO_OPEND_HOST", "127.0.0.1"),
                                 port=int(os.getenv("MOOMOO_OPEND_PORT", "11111")))
    try:
        raw_root = args.output_root / 'raw' / datetime.now(NY_TZ).strftime('%Y-%m-%d/%H%M%S-%f')
        result = collect(helper.RecordingContext(ctx, raw_root), helper, config, args.output_root, reference)
    finally:
        ctx.close()
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
