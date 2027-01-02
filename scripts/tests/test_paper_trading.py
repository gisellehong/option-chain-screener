import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import paper_rules
import paper_trading as desk

RULES = desk.config()['rules']


def at(text):
    return datetime.fromisoformat(text + '-05:00')


def quote(kind, strike, price, width=0.02):
    return {'code': f'{kind}{strike}', 'type': kind, 'strike': strike, 'expiration': '2027-02-05', 'bid': price * (1 - width / 2),
            'ask': price * (1 + width / 2), 'delta': -0.25 if kind == 'put' else 0.25, 'iv': 0.28, 'openInterest': 10}


def fresh(short, long):
    return {q['code']: q for q in (quote('put', 47.5, short), quote('put', 45, long))}


class DeskTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.store = desk.Store(Path(self.temp.name) / 'paper')
        desk.update_settings(self.store, {'accountSize': 250000}, at('2027-01-04T09:00:00'))
        item = {'ticker': 'BB', 'underlying': 50, 'expirations': ['2027-02-05'], 'legs': list(fresh(0.62, 0.17).values()),
                'isEtf': False, 'sector': 'Technology', 'rv': 0.2, 'atmIv': 0.28,
                'event': {'earnings': '2027-04-08', 'dividendKnown': True}}
        state = self.store.state()
        account = desk.summarize(state, self.store.settings(), RULES)
        state['scan'] = desk.build_scan([item], {'XX': 'no data'}, True, account, {}, desk.config(), at('2027-01-04T09:50:00'))
        self.store.save(state)
        self.row = next(r for r in state['scan']['rows'] if r['structure'] == 'put_spread')

    def approve(self, quotes=None, is_open=True, when='2027-01-04T10:00:00'):
        return desk.approve(self.store, self.row['id'], quotes or fresh(0.62, 0.17), 50, is_open, at(when))

    def step(self, quotes, when, is_open=True):
        state = self.store.state()
        desk.update_trades(self.store, state, quotes, is_open, at(when), RULES)
        desk.roll_day(state, desk.summarize(state, self.store.settings(), RULES), when[:10], RULES)
        self.store.save(state)
        return state

    def test_scan_lists_failures_and_nothing_is_ordered_without_approval(self):
        state = self.store.state()
        self.assertTrue(self.row['tradable'])
        self.assertIn('抓取失敗', state['scan']['tickers'][-1]['note'])
        self.assertEqual(self.step(fresh(0.62, 0.17), '2027-01-04T10:15:00')['positions'], [])

    def test_approval_rechecks_current_quotes(self):
        for kwargs in ({'quotes': fresh(0.62, 0)}, {'is_open': False}, {'when': '2027-01-05T10:00:00'}):
            with self.assertRaises(desk.PaperError):
                self.approve(**kwargs)
        self.assertEqual(self.store.state()['orders'], [])

    def test_row_cannot_be_approved_twice(self):
        self.approve()
        with self.assertRaises(desk.PaperError):
            self.approve()

    def test_limit_fills_only_at_midpoint_or_better(self):
        self.approve()
        self.assertEqual(len(self.step(fresh(0.55, 0.17), '2027-01-04T10:15:00')['orders']), 1)
        state = self.step(fresh(0.70, 0.17), '2027-01-04T10:30:00')
        self.assertAlmostEqual(state['positions'][0]['credit'], 0.45)
        self.assertLess(state['positions'][0]['worstSideCredit'], 0.53)

    def test_unfilled_order_expires_at_the_close(self):
        self.approve()
        self.assertEqual(self.step({}, '2027-01-04T16:02:00', False)['orders'], [])
        self.assertIn('expired_unfilled', self.store.journal_path.read_text())

    def open_position(self):
        self.approve()
        return self.step(fresh(0.62, 0.17), '2027-01-04T10:15:00')['positions'][0]

    def test_take_profit_result_and_win_rate(self):
        n = self.open_position()['contracts']
        state = self.step(fresh(0.28, 0.08), '2027-01-12T11:00:00')
        trade = state['closed'][0]
        self.assertEqual(trade['exitReason'], 'take_profit')
        self.assertAlmostEqual(trade['pnl'], (0.45 - 0.20) * 100 * n - 4 * 0.65 * n)
        self.assertLess(trade['worstSidePnl'], trade['pnl'])
        self.assertEqual(desk.summarize(state, self.store.settings(), RULES)['winRate']['rate'], 1)

    def test_stop_pays_the_worst_side(self):
        n = self.open_position()['contracts']
        trade = self.step(fresh(2.00, 0.60), '2027-01-05T09:31:00')['closed'][0]
        self.assertEqual(trade['exitReason'], 'stop_loss')
        self.assertAlmostEqual(trade['closePrice'], 2.02 - 0.594)
        self.assertLess(trade['pnl'], -90 * n)

    def test_time_exit_at_7_days(self):
        self.open_position()
        self.assertEqual(self.step(fresh(0.55, 0.15), '2027-01-28T10:00:00')['closed'], [])
        self.assertEqual(self.step(fresh(0.55, 0.15), '2027-01-29T10:00:00')['closed'][0]['exitReason'], 'time_exit')

    def test_missing_quote_is_reported_not_guessed(self):
        self.open_position()
        state = self.step(fresh(2.00, 0), '2027-01-05T10:00:00')
        self.assertEqual(state['closed'], []); self.assertIn('缺少', state['positions'][0]['issue'])

    def test_daily_halt_counts_overnight_gap_and_resets_next_day(self):
        self.open_position()
        state = self.store.state(); state['positions'][0]['contracts'] = 100; self.store.save(state)
        state = self.step(fresh(2.00, 0.60), '2027-01-05T09:31:00')
        self.assertTrue(state['day']['halted'])
        self.assertFalse(self.step({}, '2027-01-06T09:31:00')['day']['halted'])

    def test_settings_reject_bad_input(self):
        for payload in ({'accountSize': 5}, {'holdings': {'SOXL': {'shares': -1}}}, {'holdings': {'NOPE': {'shares': 1}}}):
            with self.assertRaises(desk.PaperError):
                desk.update_settings(self.store, payload, at('2027-01-04T10:00:00'))

    def autopilot(self, quotes=None):
        now = at('2027-01-04T10:00:00')
        return desk.autopilot(self.store, lambda row: desk.approve(self.store, row['id'], quotes or fresh(0.62, 0.17), 50, True, now, True))

    def test_autopilot_submits_one_trade_per_ticker_and_marks_it(self):
        self.assertGreater(sum(r['tradable'] for r in self.store.state()['scan']['rows']), 1)
        self.assertEqual(self.autopilot(), 1)
        state = self.store.state()
        self.assertTrue(state['orders'][0]['automatic']); self.assertEqual(state['day']['submitted'], 1)
        self.assertTrue(any('同一標的' in r.get('autopilotNote', '') for r in state['scan']['rows']))

    def test_autopilot_respects_daily_limit_and_switch(self):
        state = self.store.state(); state['day'] = {'date': '2027-01-04', 'startEquity': 250000, 'halted': False, 'submitted': 2}
        self.store.save(state)
        self.assertEqual(self.autopilot(), 0)
        state['day']['submitted'] = 0; self.store.save(state)
        desk.update_settings(self.store, {'autopilot': False}, at('2027-01-04T10:00:00'))
        self.assertEqual(self.autopilot(), 0); self.assertEqual(self.store.state()['orders'], [])

    def test_autopilot_rechecks_fresh_quotes(self):
        self.assertEqual(self.autopilot(fresh(0.62, 0)), 0 if not any(
            r['structure'] == 'csp' and r['tradable'] for r in self.store.state()['scan']['rows']) else 1)
        self.assertNotIn('put_spread', [o['structure'] for o in self.store.state()['orders']])

    def test_profit_history_has_one_point_per_open_day(self):
        self.step({}, '2027-01-04T10:00:00'); self.step({}, '2027-01-04T10:15:00')
        state = self.store.state()
        desk.roll_day(state, desk.summarize(state, self.store.settings(), RULES), '2027-01-18', RULES, False)
        self.assertEqual([h['date'] for h in state['history']], ['2027-01-04'])

    def test_smaller_account_is_not_a_daily_loss(self):
        self.step({}, '2027-01-04T10:00:00')
        desk.update_settings(self.store, {'accountSize': 100000}, at('2027-01-04T10:05:00'))
        for when in ('2027-01-04T10:15:00', '2027-01-05T09:31:00'):
            state = self.step({}, when)
            self.assertFalse(state['day']['halted']); self.assertEqual(state['day']['startEquity'], 100000)

    def test_dividend_estimate(self):
        self.assertEqual(desk.dividend_estimate([], '2027-01-04'), {'dividendKnown': True})
        self.assertEqual(desk.dividend_estimate(['2026-12-01'], '2027-01-04'), {'dividendKnown': False})
        self.assertEqual(desk.dividend_estimate(['2026-09-01', '2026-12-01'], '2027-01-04')['exDividendEstimate'], '2027-03-02')

    def test_every_paper_ticker_has_a_sector_and_state_is_ignored_by_git(self):
        import subprocess
        conf = desk.config(); lists = json.loads((desk.ROOT / 'config/watchlists.json').read_text())
        self.assertEqual([t for t in desk.universe(conf, lists) if t not in conf['sectors']], [])
        self.assertEqual(subprocess.run(['git', 'check-ignore', '-q', 'data/private/paper/state.json'], cwd=desk.ROOT).returncode, 0)

    def test_scheduler_ticks_after_market_snapshots_and_its_failure_is_ignored(self):
        import contextlib, importlib.util, io
        from types import SimpleNamespace
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('due', desk.ROOT / 'scripts/run-due-snapshot.py')
        due = importlib.util.module_from_spec(spec); spec.loader.exec_module(due)
        for session, ticks in (('half_hourly', 1), ('close', 1), ('pre_market', 0)):
            folder = Path(self.temp.name) / session; folder.mkdir()
            run = lambda cmd, **kw: SimpleNamespace(returncode=int('scripts/paper_trading.py' in cmd))
            with patch.object(sys, 'argv', ['x', '--no-gex']), patch.object(due, 'due_job', return_value={'session': session, 'key': session}), \
                    patch.object(due, 'STATE_DIR', folder), patch.object(due, 'STATE_PATH', folder / 's.json'), \
                    patch.object(due, 'LOCK_PATH', folder / 'l'), patch.object(due.subprocess, 'run', side_effect=run) as called, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(due.main(), 0)
            self.assertEqual(sum('scripts/paper_trading.py' in c.args[0] for c in called.call_args_list), ticks)

    def test_desk_never_opens_a_trading_connection(self):
        source = (desk.ROOT / 'scripts/paper_trading.py').read_text()
        for name in ('place_order', 'TradeContext', 'unlock_trade'):
            self.assertNotIn(name, source)


if __name__ == '__main__':
    unittest.main()
