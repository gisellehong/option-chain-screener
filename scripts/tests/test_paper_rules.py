"""One test per paper-trading rule. Reference numbers are the ABC example: $50, 28% IV, 30 days, zero rates."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import paper_rules as r

RULES = json.loads((ROOT / 'config/paper-trading.json').read_text())['rules']


def leg(kind, strike, price, side='short', delta=None, width=0.02, iv=0.28):
    return {'code': f'{kind}{strike}', 'type': kind, 'strike': strike, 'side': side, 'bid': price * (1 - width / 2),
            'ask': price * (1 + width / 2), 'delta': delta if delta is not None else (-0.25 if kind == 'put' else 0.25), 'iv': iv}


def market(**kw):
    base = {'ticker': 'ABC', 'underlying': 50, 'sector': 'Technology', 'rv': 0.20, 'isEtf': False, 'today': '2027-01-04',
            'marketOpen': True, 'expiration': '2027-02-05', 'dte': 32,
            'event': {'earnings': '2027-03-01', 'dividendKnown': True}}
    return {**base, **kw}


def account(**kw):
    return {**{'equity': 250000, 'openRisk': 0, 'freeCash': 250000, 'sectorCounts': {}, 'freeShares': {}}, **kw}


SPREAD = [leg('put', 47.5, 0.62), leg('put', 45, 0.17, 'long')]
CONDOR = SPREAD + [leg('call', 52.5, 0.69), leg('call', 55, 0.24, 'long')]


def check(structure='put_spread', legs=SPREAD, m=None, a=None):
    return r.evaluate(structure, legs, m or market(), a or account(), RULES)


class NumberTests(unittest.TestCase):
    def test_credit_breakeven_max_loss(self):
        self.assertAlmostEqual(r.net(SPREAD), 0.45)
        self.assertAlmostEqual(r.breakevens(SPREAD, 0.45)[0], 47.05)
        self.assertAlmostEqual(r.max_loss('put_spread', SPREAD, 0.45, 50), 205)
        self.assertAlmostEqual(r.max_loss('csp', SPREAD[:1], 0.62, 50), 4688)
        self.assertAlmostEqual(r.max_loss('iron_condor', CONDOR, 0.90, 50), 160)
        for got, want in zip(r.breakevens(CONDOR, 0.90), (46.60, 53.40)):
            self.assertAlmostEqual(got, want)

    def test_expiry_pnl_never_exceeds_max_loss(self):
        for structure, legs in (('put_spread', SPREAD), ('iron_condor', CONDOR)):
            credit = r.net(legs)
            worst = min(r.expiry_pnl(legs, credit, price / 10) for price in range(0, 1500))
            self.assertAlmostEqual(-worst, r.max_loss(structure, legs, credit, 50))

    def test_probability_matches_reference_table(self):
        years = 30 / 365
        self.assertAlmostEqual(r.prob_below(47.5, 50, 0.28, years), 0.275, places=3)
        self.assertAlmostEqual(r.prob_profit(SPREAD[:1], 0.62, 50, years), 0.777, places=3)
        self.assertAlmostEqual(r.option_value('put', 47.5, 50, 0.28, years), 0.619, places=3)
        self.assertAlmostEqual(r.option_value('call', 52.5, 50, 0.28, years), 0.685, places=3)

    def test_expected_value_is_zero_at_fair_volatility_and_positive_below_it(self):
        years = 30 / 365
        credit = r.option_value('put', 47.5, 50, 0.28, years) - r.option_value('put', 45, 50, 0.28, years)
        self.assertAlmostEqual(r.expected_value(SPREAD, credit, 50, 0.28, years, 0), 0, places=6)
        self.assertAlmostEqual(r.expected_value(SPREAD, credit, 50, 0.24, years, 0), 9.59, places=2)
        self.assertLess(r.expected_value(SPREAD, credit, 50, 0.35, years, 0), 0)

    def test_expected_move(self):
        self.assertAlmostEqual(r.expected_move(50, 0.28, 30), 4.01, places=2)

    def test_realized_volatility_needs_full_window(self):
        self.assertIsNone(r.realized_volatility([100] * 30, 30))
        self.assertAlmostEqual(r.realized_volatility([100, 101] * 16, 30), 0.1607, places=3)

    def test_win_rate_range(self):
        got = r.win_rate_range(20, 25)
        self.assertAlmostEqual(got['low'], 0.6432); self.assertAlmostEqual(got['high'], 0.9568)
        self.assertIsNone(r.win_rate_range(0, 0))


class DrawdownTests(unittest.TestCase):
    def test_max_drawdown_from_highest_value(self):
        got = r.max_drawdown([0, 1000, -500, 2000, 1400], 100000)
        self.assertAlmostEqual(got['dollars'], 1500); self.assertAlmostEqual(got['pct'], 1500 / 101000 * 100)
        self.assertEqual(r.max_drawdown([], 100000)['dollars'], 0)


class EntryRuleTests(unittest.TestCase):
    def rejects(self, text, row):
        self.assertFalse(row['tradable'])
        self.assertTrue(any(text in reason for reason in row['reasons']), row['reasons'])

    def test_good_trade_passes(self):
        row = check()
        self.assertEqual(row['reasons'], [])
        self.assertEqual(row['contracts'], 24)  # 5000 / 205 = 24.4, rounded down

    def test_bid_ask_spread_over_10_percent(self):
        self.rejects('買賣價差', check(legs=[leg('put', 47.5, 0.62, width=0.12), SPREAD[1]]))
        self.assertTrue(check(legs=[leg('put', 47.5, 0.62, width=0.0999), SPREAD[1]])['tradable'])

    def test_missing_quote(self):
        self.rejects('缺少 Bid/Ask', check(legs=[{**SPREAD[0], 'bid': 0}, SPREAD[1]]))

    def test_dte_window(self):
        for dte in (29, 46):
            self.rejects('DTE', check(m=market(dte=dte)))

    def test_short_delta_window(self):
        for delta in (-0.14, -0.31):
            self.rejects('Short delta', check(legs=[leg('put', 47.5, 0.62, delta=delta), SPREAD[1]]))

    def test_negative_expected_value(self):
        self.rejects('EV', check(m=market(rv=0.45)))

    def test_missing_realized_volatility(self):
        self.rejects('實際波動率', check(m=market(rv=None)))

    def test_risk_per_trade(self):
        self.rejects('單筆 2%', check('csp', SPREAD[:1], a=account(equity=100000, freeCash=100000)))
        self.assertEqual(check('csp', SPREAD[:1])['contracts'], 1)

    def test_total_risk_cap(self):
        self.rejects('總風險', check(a=account(openRisk=24900)))
        self.assertEqual(check(a=account(openRisk=24000))['contracts'], 4)

    def test_csp_needs_full_cash(self):
        self.rejects('現金', check('csp', SPREAD[:1], a=account(freeCash=4749)))

    def test_covered_call_needs_shares_and_reports_cost_basis(self):
        call = [leg('call', 52.5, 0.69)]
        self.rejects('持股', check('covered_call', call))
        row = check('covered_call', call, a=account(freeShares={'ABC': 1250}, averageCosts={'ABC': 60}))
        self.assertEqual(row['contracts'], 12)
        self.assertAlmostEqual(row['calledAwayPnl'], -681)

    def test_earnings(self):
        self.rejects('財報', check(m=market(event={'earnings': '2027-02-05', 'dividendKnown': True})))
        self.rejects('財報日不明', check(m=market(event={'dividendKnown': True})))
        self.assertTrue(check(m=market(isEtf=True, event={'dividendKnown': True}))['tradable'])

    def test_ex_dividend(self):
        ok = {'earnings': '2027-03-01'}
        self.rejects('除息', check(m=market(event={**ok, 'dividendKnown': True, 'exDividend': '2027-01-20'})))
        self.rejects('除息日不明', check(m=market(event=ok)))
        self.rejects('推估', check(m=market(event={**ok, 'dividendKnown': True, 'exDividendEstimate': '2027-02-10'})))

    def test_sector_limit(self):
        self.rejects('已有 2 筆', check(a=account(sectorCounts={'Technology': 2})))

    def test_one_position_per_ticker_except_covered_calls(self):
        self.rejects('同一標的', check(a=account(tickers=['ABC'])))
        self.assertTrue(check('covered_call', [leg('call', 52.5, 0.69)], a=account(tickers=['ABC'], freeShares={'ABC': 100}))['tradable'])

    def test_new_trades_per_day(self):
        self.rejects('今天已送出', check(a=account(submittedToday=2)))

    def test_daily_loss_halt(self):
        self.assertTrue(r.daily_loss_hit(100000, 97000, RULES)); self.assertFalse(r.daily_loss_hit(100000, 97001, RULES))
        self.rejects('停開新倉', check(a=account(halted=True)))

    def test_market_closed(self):
        self.rejects('休市', check(m=market(marketOpen=False)))

    def test_iv_rank_waits_for_30_days(self):
        self.assertIsNone(r.iv_rank([0.18] * 14 + [0.45] * 15, 0.28, 30))
        self.assertAlmostEqual(r.iv_rank([0.18] * 15 + [0.45] * 15, 0.28, 30), 37.04, places=2)


class ExitRuleTests(unittest.TestCase):
    def test_exits(self):
        self.assertEqual(r.exit_reason(0.45, 0.225, 20, RULES), 'take_profit')
        self.assertEqual(r.exit_reason(0.45, 1.35, 20, RULES), 'stop_loss')
        self.assertIsNone(r.exit_reason(0.45, 1.34, 20, RULES))
        self.assertEqual(r.exit_reason(0.45, 0.40, 7, RULES), 'time_exit')
        self.assertIsNone(r.exit_reason(0.45, 0.40, 8, RULES))


class ScanTests(unittest.TestCase):
    def test_one_best_row_per_structure(self):
        legs = [{k: v for k, v in {**x, 'expiration': '2027-02-05'}.items() if k != 'side'} for x in CONDOR]
        rows = r.scan_ticker(market(), {'2027-02-05': legs}, account(freeShares={'ABC': 100}), RULES, True)
        self.assertEqual({row['structure'] for row in rows}, set(r.STRUCTURES))
        self.assertTrue(all(row['tradable'] for row in rows), [row['reasons'] for row in rows])


if __name__ == '__main__':
    unittest.main()
