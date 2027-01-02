"""Paper-trading rules. Pure functions only: no network, files or clock.

Every number shown on the Paper trading page comes from here. Each rule has a test in
scripts/tests/test_paper_rules.py. Prices are per share; dollar results are per contract
(100 shares) unless a name says "total".
"""
from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

MULTIPLIER = 100
STRUCTURES = ("csp", "put_spread", "call_spread", "iron_condor", "covered_call")


def norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def mid(leg: dict[str, Any]) -> float:
    return (leg["bid"] + leg["ask"]) / 2


def spread_pct(leg: dict[str, Any]) -> float:
    return (leg["ask"] - leg["bid"]) / mid(leg) * 100


def has_quote(leg: dict[str, Any]) -> bool:
    bid, ask = leg.get("bid"), leg.get("ask")
    return bool(bid and ask and math.isfinite(bid) and math.isfinite(ask) and bid > 0 and ask >= bid)


def net(legs: list[dict[str, Any]], price=mid) -> float:
    """Credit received for opening: short legs add, long legs subtract."""
    return sum(price(leg) * (1 if leg["side"] == "short" else -1) for leg in legs)


def natural_open(legs: list[dict[str, Any]]) -> float:
    """Worst-side credit: sell at Bid, buy at Ask."""
    return sum(leg["bid"] if leg["side"] == "short" else -leg["ask"] for leg in legs)


def natural_close(legs: list[dict[str, Any]]) -> float:
    """Worst-side debit to close: buy back at Ask, sell at Bid."""
    return sum(leg["ask"] if leg["side"] == "short" else -leg["bid"] for leg in legs)


def payoff_debit(legs: list[dict[str, Any]], price: float) -> float:
    """What the option legs cost the seller at expiration."""
    total = 0.0
    for leg in legs:
        intrinsic = max(0.0, leg["strike"] - price if leg["type"] == "put" else price - leg["strike"])
        total += intrinsic if leg["side"] == "short" else -intrinsic
    return total


def expiry_pnl(legs: list[dict[str, Any]], credit: float, price: float) -> float:
    return (credit - payoff_debit(legs, price)) * MULTIPLIER


def breakevens(legs: list[dict[str, Any]], credit: float) -> list[float]:
    puts = [leg["strike"] for leg in legs if leg["side"] == "short" and leg["type"] == "put"]
    calls = [leg["strike"] for leg in legs if leg["side"] == "short" and leg["type"] == "call"]
    return [strike - credit for strike in puts] + [strike + credit for strike in calls]


def max_loss(structure: str, legs: list[dict[str, Any]], credit: float, underlying: float) -> float:
    """Worst case in dollars. A covered call's worst case is the shares it covers going to zero."""
    if structure == "covered_call":
        return (underlying - credit) * MULTIPLIER
    if structure == "csp":
        return breakevens(legs, credit)[0] * MULTIPLIER
    widths = []
    for kind in ("put", "call"):
        strikes = [leg["strike"] for leg in legs if leg["type"] == kind]
        if strikes:
            widths.append(max(strikes) - min(strikes))
    return (max(widths) - credit) * MULTIPLIER


def prob_below(price: float, underlying: float, sigma: float, years: float) -> float:
    """Lognormal chance of finishing below `price`, zero interest rate: N(-d2)."""
    if price <= 0:
        return 0.0
    return norm_cdf((math.log(price / underlying) + sigma ** 2 * years / 2) / (sigma * math.sqrt(years)))


def prob_profit(legs: list[dict[str, Any]], credit: float, underlying: float, years: float) -> float:
    """Chance of finishing between the breakevens, using each short leg's implied volatility."""
    chance = 1.0
    for leg in legs:
        if leg["side"] != "short":
            continue
        if leg["type"] == "put":
            chance -= prob_below(leg["strike"] - credit, underlying, leg["iv"], years)
        else:
            chance -= 1 - prob_below(leg["strike"] + credit, underlying, leg["iv"], years)
    return max(0.0, chance)


def option_value(kind: str, strike: float, underlying: float, sigma: float, years: float) -> float:
    root = sigma * math.sqrt(years)
    d1 = (math.log(underlying / strike) + sigma ** 2 * years / 2) / root
    put = strike * norm_cdf(root - d1) - underlying * norm_cdf(-d1)
    return put if kind == "put" else put + underlying - strike


def expected_value(legs: list[dict[str, Any]], credit: float, underlying: float, realized_vol: float,
                   years: float, fees: float) -> float:
    """Average result held to expiration if the stock moves at its realized volatility, after fees.

    Implied volatility is deliberately not used: pricing a trade with the volatility that set
    its premium always returns about zero.
    """
    cost = sum(option_value(leg["type"], leg["strike"], underlying, realized_vol, years)
               * (1 if leg["side"] == "short" else -1) for leg in legs)
    return (credit - cost) * MULTIPLIER - fees


def expected_move(underlying: float, iv: float, dte: int) -> float:
    return underlying * iv * math.sqrt(dte / 365)


def realized_volatility(closes: list[float], days: int) -> float | None:
    """Annualized standard deviation of daily log returns over the last `days` returns."""
    window = closes[-(days + 1):]
    if len(window) < days + 1 or min(window) <= 0:
        return None
    returns = [math.log(b / a) for a, b in zip(window, window[1:])]
    average = sum(returns) / len(returns)
    return math.sqrt(sum((r - average) ** 2 for r in returns) / (len(returns) - 1) * 252)


def iv_rank(history: list[float], current: float, min_days: int) -> float | None:
    if len(history) < min_days or max(history) == min(history):
        return None
    return (current - min(history)) / (max(history) - min(history)) * 100


def round_trip_fees(legs: list[dict[str, Any]], rules: dict[str, Any]) -> float:
    return len(legs) * rules["feePerContractLeg"] * 2


def position_size(structure: str, loss: float, equity: float, open_risk: float, free_cash: float,
                  strike: float, free_shares: int, rules: dict[str, Any]) -> int:
    """Contracts allowed, always rounded down."""
    if structure == "covered_call":
        return max(0, free_shares // MULTIPLIER)
    if loss <= 0:
        return 0
    budget = min(equity * rules["riskPerTradePct"] / 100, equity * rules["maxTotalRiskPct"] / 100 - open_risk)
    contracts = math.floor(budget / loss + 1e-9)
    if structure == "csp":
        contracts = min(contracts, math.floor(free_cash / (strike * MULTIPLIER) + 1e-9))
    return max(0, contracts)


def event_reasons(expiration: str, today: str, event: dict[str, Any], is_etf: bool, margin_days: int) -> list[str]:
    reasons = []
    if not is_etf:
        earnings = event.get("earnings")
        if not earnings or earnings < today:
            reasons.append("財報日不明")
        elif earnings <= expiration:
            reasons.append(f"到期前有財報 {earnings}")
    if not event.get("dividendKnown"):
        reasons.append("除息日不明")
    elif event.get("exDividend") and today <= event["exDividend"] <= expiration:
        reasons.append(f"到期前有除息 {event['exDividend']}")
    elif event.get("exDividendEstimate"):
        early = (date.fromisoformat(event["exDividendEstimate"]) - timedelta(days=margin_days)).isoformat()
        if early <= expiration:
            reasons.append(f"到期前可能除息（推估 {event['exDividendEstimate']}）")
    return reasons


def leg_reasons(legs: list[dict[str, Any]], dte: int, rules: dict[str, Any]) -> list[str]:
    reasons = []
    if not rules["minDte"] <= dte <= rules["maxDte"]:
        reasons.append(f"DTE {dte} 不在 {rules['minDte']}–{rules['maxDte']}")
    if any(not has_quote(leg) for leg in legs):
        return reasons + ["缺少 Bid/Ask"]
    wide = max(spread_pct(leg) for leg in legs)
    if wide > rules["maxSpreadPct"]:
        reasons.append(f"買賣價差 {wide:.0f}% 超過 {rules['maxSpreadPct']}%")
    for leg in legs:
        if leg["side"] != "short":
            continue
        if not leg.get("delta") or not leg.get("iv"):
            reasons.append("缺少 Delta 或 IV")
        elif not rules["minDelta"] <= abs(leg["delta"]) <= rules["maxDelta"]:
            reasons.append(f"Short delta {abs(leg['delta']):.2f} 不在 {rules['minDelta']}–{rules['maxDelta']}")
    return reasons


def evaluate(structure: str, legs: list[dict[str, Any]], market: dict[str, Any], account: dict[str, Any],
             rules: dict[str, Any]) -> dict[str, Any]:
    """Apply every entry rule to one trade. `reasons` is empty only when it may be approved."""
    dte, underlying, rv = market["dte"], market["underlying"], market.get("rv")
    reasons = leg_reasons(legs, dte, rules)
    row: dict[str, Any] = {
        "id": "|".join([market["ticker"], structure, market["expiration"],
                        *(f"{leg['side'][0]}{leg['type'][0]}{leg['strike']:g}" for leg in legs)]),
        "ticker": market["ticker"], "sector": market["sector"], "structure": structure,
        "expiration": market["expiration"], "dte": dte, "underlying": underlying, "legs": legs, "contracts": 0,
    }
    if "缺少 Bid/Ask" not in reasons:
        credit = net(legs)
        loss = max_loss(structure, legs, credit, underlying)
        shorts = [leg for leg in legs if leg["side"] == "short"]
        fees = round_trip_fees(legs, rules)
        row.update(credit=credit, naturalCredit=natural_open(legs), creditDollars=credit * MULTIPLIER,
                   breakevens=breakevens(legs, credit), maxLoss=loss, fees=fees,
                   shortDeltas=[leg.get("delta") for leg in shorts])
        if credit <= 0 or loss <= 0:
            reasons.append("淨收 credit 或最大虧損不合理")
        elif all(leg.get("iv") for leg in shorts) and dte > 0:
            years = dte / 365
            row["probProfit"] = prob_profit(legs, credit, underlying, years)
            row["expectedMove"] = expected_move(underlying, sum(leg["iv"] for leg in shorts) / len(shorts), dte)
            if rv:
                row["ev"] = expected_value(legs, credit, underlying, rv, years, fees)
                row["evOnRisk"] = row["ev"] / loss
                if row["ev"] < 0:
                    reasons.append("EV 為負")
        if not rv:
            reasons.append("缺少 30 天實際波動率")
        size = position_size(structure, loss, account["equity"], account["openRisk"], account["freeCash"],
                             legs[0]["strike"], account.get("freeShares", {}).get(market["ticker"], 0), rules)
        row["contracts"] = size
        if size < 1:
            if structure == "covered_call":
                reasons.append("沒有可用的 100 股持股")
            elif loss > account["equity"] * rules["riskPerTradePct"] / 100:
                reasons.append(f"最大虧損超過單筆 {rules['riskPerTradePct']}% 上限")
            elif account["equity"] * rules["maxTotalRiskPct"] / 100 - account["openRisk"] < loss:
                reasons.append(f"總風險會超過 {rules['maxTotalRiskPct']}%")
            else:
                reasons.append("現金不足以接股")
        if structure == "covered_call":
            cost = account.get("averageCosts", {}).get(market["ticker"])
            if cost:
                row["calledAwayPnl"] = (legs[0]["strike"] + credit - cost) * MULTIPLIER
    reasons += event_reasons(market["expiration"], market["today"], market["event"], market["isEtf"],
                             rules["dividendEstimateMarginDays"])
    # A covered call adds no stock exposure, so it does not use up a sector slot.
    if structure != "covered_call" and account.get("sectorCounts", {}).get(market["sector"], 0) >= rules["maxPerSector"]:
        reasons.append(f"{market['sector']} 已有 {rules['maxPerSector']} 筆")
    if structure != "covered_call" and market["ticker"] in account.get("tickers", []):
        reasons.append("同一標的已有持倉或委託")
    if account.get("submittedToday", 0) >= rules["maxNewPerDay"]:
        reasons.append(f"今天已送出 {rules['maxNewPerDay']} 筆")
    if account.get("halted"):
        reasons.append(f"帳戶今日虧損達 {rules['dailyLossPct']}%，停開新倉")
    if not market["marketOpen"]:
        reasons.append("休市 Market closed")
    row["reasons"] = list(dict.fromkeys(reasons))
    row["tradable"] = not row["reasons"]
    return row


def daily_loss_hit(start_equity: float, equity: float, rules: dict[str, Any]) -> bool:
    return equity <= start_equity * (1 - rules["dailyLossPct"] / 100)


def max_drawdown(profits: list[float], start: float) -> dict[str, float]:
    """Largest fall of account value from an earlier high, in dollars and percent of that high."""
    peak, worst, worst_pct = start, 0.0, 0.0
    for profit in profits:
        peak = max(peak, start + profit)
        fall = peak - (start + profit)
        worst, worst_pct = max(worst, fall), max(worst_pct, fall / peak * 100)
    return {"dollars": worst, "pct": worst_pct}


def exit_reason(credit: float, close_mid: float, dte: int, rules: dict[str, Any]) -> str | None:
    """Stop: loss of 2 credits means paying 3 credits to buy back."""
    if close_mid >= credit * (1 + rules["stopLossCredits"]) - 1e-9:
        return "stop_loss"
    if close_mid <= credit * (1 - rules["takeProfitPct"] / 100) + 1e-9:
        return "take_profit"
    if dte <= rules["closeDte"]:
        return "time_exit"
    return None


def win_rate_range(wins: int, trades: int) -> dict[str, float] | None:
    """p ± 1.96·sqrt(p(1-p)/n), clipped to 0–100%."""
    if trades <= 0:
        return None
    p = wins / trades
    error = math.sqrt(p * (1 - p) / trades)
    return {"rate": p, "se": error, "low": max(0.0, p - 1.96 * error), "high": min(1.0, p + 1.96 * error)}


def verticals_of(legs: list[dict[str, Any]], kind: str) -> list[list[dict[str, Any]]]:
    """Every defined-risk vertical of one type: short strike nearer the money, long strike further out."""
    pairs = []
    for short in legs:
        for long in legs:
            if kind == "put" and long["strike"] < short["strike"] or kind == "call" and long["strike"] > short["strike"]:
                pairs.append([{**short, "side": "short"}, {**long, "side": "long"}])
    return pairs


def best(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Tradable first, then fewest failed rules, then highest EV per dollar at risk."""
    return min(rows, key=lambda r: (len(r["reasons"]), -r.get("evOnRisk", -math.inf)), default=None)


def scan_ticker(market: dict[str, Any], chains: dict[str, list[dict[str, Any]]], account: dict[str, Any],
                rules: dict[str, Any], can_cover: bool) -> list[dict[str, Any]]:
    """One best row per structure. `chains` maps expiration to quoted option legs."""
    found: dict[str, list[dict[str, Any]]] = {name: [] for name in STRUCTURES}
    for expiration, options in chains.items():
        here = {**market, "expiration": expiration, "dte": (date.fromisoformat(expiration) - date.fromisoformat(market["today"])).days}
        run = lambda structure, legs: evaluate(structure, legs, here, account, rules)
        verticals: dict[str, list[dict[str, Any]]] = {}
        for kind in ("put", "call"):
            quoted = [leg for leg in options if leg["type"] == kind and has_quote(leg)]
            shorts = [leg for leg in quoted if leg.get("delta") and leg.get("iv")
                      and rules["minDelta"] <= abs(leg["delta"]) <= rules["maxDelta"]]
            if kind == "put":
                found["csp"] += [run("csp", [{**leg, "side": "short"}]) for leg in shorts]
            elif can_cover:
                found["covered_call"] += [run("covered_call", [{**leg, "side": "short"}]) for leg in shorts]
            usable = [leg for leg in quoted if spread_pct(leg) <= rules["maxSpreadPct"]]
            strikes = {leg["strike"] for leg in shorts}
            pairs = [pair for pair in verticals_of(usable, kind) if pair[0]["strike"] in strikes]
            verticals[kind] = [run(f"{kind}_spread", pair) for pair in pairs]
            found[f"{kind}_spread"] += verticals[kind]
        top = {kind: sorted((r for r in rows if "evOnRisk" in r), key=lambda r: -r["evOnRisk"])[:12]
               for kind, rows in verticals.items()}
        found["iron_condor"] += [run("iron_condor", p["legs"] + c["legs"]) for p in top["put"] for c in top["call"]
                                 if p["legs"][0]["strike"] < c["legs"][0]["strike"]]
    return [row for row in (best(rows) for rows in found.values()) if row]
