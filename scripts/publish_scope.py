#!/usr/bin/env python3
"""Build the only option data that may leave this computer.

The local fetch also quotes contracts from the private ledger. Publishing one of those
would reveal a position, so a contract is published only when public settings alone
explain it: the configured ranges, an AAG trade, or a Lao K reference. The private
ledger is never read here, so nothing in the output can depend on it.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from opend_storage import read_document, write_document

ROOT = Path(__file__).resolve().parents[1]
PUBLISHED_DIR = Path("src/data/published")
PUBLISHED_FILES = [str(PUBLISHED_DIR / name) for name in ("realOptions.parquet", "meta.json", "tracking.json")]
# Everything the dashboard reads. New fields stay local until they are added here.
CANDIDATE_FIELDS = (
    "id", "ticker", "companyName", "sector", "optionType", "expiration", "dte", "tradingDte", "strike",
    "underlyingPrice", "marketCapB", "lastPrice", "bid", "ask", "delta", "gamma", "theta", "vega", "iv",
    "ivPercentile", "openInterest", "volume", "dayChangePct", "quoteTimeEt", "priceSource",
    "underlyingPriceSource", "ivPercentileSource", "soxlFridayBucket", "expiryItmProbability",
    "touchProbability", "probabilitySampleSize", "probabilitySource",
)
SIGNAL_FIELDS = ("signalAt", "strategy", "strategyVersion", "ticker", "contractId", "optionType", "expiration", "strike")
OUTCOME_FIELDS = ("status", "hit50At", "hit70At", "hit80At", "hit80Within5D", "expired", "bestProfitCapturePct", "worstProfitCapturePct")


def load_fetcher() -> Any:
    spec = importlib.util.spec_from_file_location("fetch_moomoo_data", Path(__file__).with_name("fetch-moomoo-data.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def within(value: float, bounds: tuple[float, float]) -> bool:
    return bounds[0] <= value <= bounds[1]


class PublicScope:
    def __init__(self, fetcher: Any, watchlists: dict[str, Any], put_collection: dict[str, Any],
                 comparison: set[str], references: list[dict[str, list[dict[str, Any]]]]):
        self.fetcher = fetcher
        normalize = fetcher.normalize_code
        self.screened = {normalize(t) for key in ("leaps", "weekly_csp") for t in watchlists.get(key, [])}
        self.covered = {normalize(t) for t in watchlists.get("covered_call", [])}
        self.comparison = comparison
        self.put_collection = {normalize(t): scope for t, scope in put_collection.items()}
        self.references = {
            (code, str(c["expiration"]), str(c["optionType"]), round(float(c["strike"]), 4))
            for contracts_by_code in references for code, contracts in contracts_by_code.items() for c in contracts
        }

    @classmethod
    def load(cls, root: Path = ROOT, fetcher: Any = None) -> "PublicScope":
        fetcher = fetcher or load_fetcher()
        laok = root / "data/laok-reference/recommendations.json"
        return cls(
            fetcher,
            json.loads((root / "config/watchlists.json").read_text(encoding="utf-8")),
            json.loads((root / "config/put-collection.json").read_text(encoding="utf-8")),
            fetcher.comparison_universe(laok),
            [fetcher.load_active_tracked_contracts(root / "data/youtuber-trades/trades.json"),
             fetcher.load_comparison_contracts(laok, root / "data/laok-comparison/decisions")],
        )

    def allows(self, row: dict[str, Any]) -> bool:
        f = self.fetcher
        code = f.normalize_code(str(row["ticker"]))
        kind, strike, dte = row["optionType"], float(row["strike"]), float(row["dte"])
        if (code, str(row["expiration"]), kind, round(strike, 4)) in self.references:
            return True
        price = float(row.get("underlyingPrice") or 0)
        if price <= 0:
            return False
        ratio = strike / price
        call_only = code in self.covered and code not in self.screened
        in_windows = (code in self.screened or code in self.comparison) and not call_only and (
            within(dte, f.WEEKLY_DTE) or within(dte, f.LEAPS_DTE))
        if kind == "call":
            return (code in self.covered and within(dte, (0, f.COVERED_CALL_MAX_DTE)) and within(ratio, f.COVERED_CALL_STRIKE_RANGE)
                    or in_windows and within(ratio, f.SCREENER_CALL_STRIKE_RANGE))
        scope = self.put_collection.get(code)
        if scope:
            return within(dte, (scope["minDte"], scope["maxDte"])) and within(ratio, (scope["minStrikeRatio"], scope["maxStrikeRatio"]))
        return (code in self.comparison and within(dte, (0, f.COMPARISON_MAX_DTE)) and within(ratio, f.COMPARISON_STRIKE_RANGE)
                or in_windows and within(ratio, f.SCREENER_PUT_STRIKE_RANGE))


def public_candidates(rows: list[dict[str, Any]], scope: PublicScope) -> list[dict[str, Any]]:
    return [{key: row[key] for key in CANDIDATE_FIELDS if key in row} for row in rows if scope.allows(row)]


def public_meta(meta: dict[str, Any], candidate_count: int) -> dict[str, Any]:
    telegram = meta.get("telegram") or {}
    return {
        "generatedAt": meta.get("generatedAt"),
        "session": meta.get("session"),
        "candidateCount": candidate_count,
        "telegram": {"enabled": bool(telegram.get("enabled")), "sent": bool(telegram.get("sent"))},
    }


def public_tracking(tracking: dict[str, Any]) -> dict[str, Any]:
    signals = []
    for signal in tracking.get("signals", []):
        row = {key: signal[key] for key in SIGNAL_FIELDS if key in signal}
        row["outcome"] = {key: signal["outcome"][key] for key in OUTCOME_FIELDS if signal.get("outcome", {}).get(key) is not None}
        row["observations"] = {"count": (signal.get("observations") or {}).get("count", 0)}
        signals.append(row)
    return {"schemaVersion": tracking.get("schemaVersion"), "generatedAt": tracking.get("generatedAt"),
            "summary": tracking.get("summary", {}), "signals": signals}


def compact(path: Path, rows: list[dict[str, Any]]) -> None:
    """Keep only the column the dashboard reads. Every run adds this file to the Git history."""
    import pyarrow.parquet as pq
    table = pq.read_table(path, columns=["__opend_json"])
    pq.write_table(table, path, compression="zstd", compression_level=19)
    if read_document(path) != rows:
        raise ValueError(f"Published data verification failed: {path}")


def write_published(destination_root: Path, candidates: list[dict[str, Any]], meta: dict[str, Any],
                    tracking: dict[str, Any], scope: PublicScope) -> dict[str, int]:
    out = destination_root / PUBLISHED_DIR
    rows = public_candidates(candidates, scope)
    write_document(out / "realOptions.parquet", rows)
    compact(out / "realOptions.parquet", rows)
    (out / "meta.json").write_text(json.dumps(public_meta(meta, len(rows)), indent=2) + "\n", encoding="utf-8")
    # One signal per line keeps Git deltas small between runs.
    public = public_tracking(tracking)
    signals = public.pop("signals")
    head = json.dumps(public, ensure_ascii=False, separators=(",", ":"))[:-1]
    lines = ",\n".join(json.dumps(s, ensure_ascii=False, separators=(",", ":")) for s in signals)
    (out / "tracking.json").write_text(f'{head},"signals":[\n{lines}\n]}}\n', encoding="utf-8")
    return {"published": len(rows), "withheld": len(candidates) - len(rows)}


if __name__ == "__main__":
    generated = ROOT / "src/data/generated"
    destination = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT
    result = write_published(destination, read_document(generated / "realOptions.parquet"),
                             read_document(generated / "realOptions.meta.parquet"),
                             json.loads((generated / "tracking.json").read_text(encoding="utf-8")), PublicScope.load())
    print(json.dumps(result))
