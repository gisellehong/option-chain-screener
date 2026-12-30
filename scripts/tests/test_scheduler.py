import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('snapshot', Path(__file__).parents[1] / 'run-scheduled-snapshot.py')
snapshot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snapshot)

class SignalTests(unittest.TestCase):
    def signal(self, strategy='soxl_csp', at='2026-09-04T13:30:00+00:00'):
        return snapshot.compact_signal({'id':'SOXL260911P70000','ticker':'SOXL','optionType':'put','expiration':'2026-09-11','bid':1,'ask':1.2,'mid':1.1,'strike':70,'underlyingPrice':100},strategy,'half_hourly',at,1)
    def quote(self, ask):
        return {'bid':max(0,(ask or 0)-0.01),'ask':ask,'underlyingPrice':100}
    def test_bid_entry_capture_milestones_and_drawdown(self):
        s=self.signal()
        snapshot.update_signal_outcome(s,self.quote(2),'2026-09-04T14:00:00+00:00')
        self.assertEqual(s['outcome']['worstProfitCapturePct'],-100)
        for ask,hour in [(0.5,15),(0.3,16),(0.2,17)]:
            snapshot.update_signal_outcome(s,self.quote(ask),f'2026-09-04T{hour}:00:00+00:00')
        for pct in [50,70,80]:self.assertIsNotNone(s['outcome'][f'hit{pct}At'])
        self.assertEqual(s['outcome']['bestProfitCapturePct'],80)
        self.assertTrue(s['outcome']['hit80Within5D'])
    def test_invalid_quotes_do_not_create_profit(self):
        for ask in [None,0,-1,float('nan')]:
            s=self.signal();snapshot.update_signal_outcome(s,self.quote(ask),'2026-09-04T14:00:00+00:00')
            self.assertIsNone(s['outcome']['hit80At']);self.assertEqual(s['observations']['count'],0)
    def test_us_trading_day_dedup_and_version(self):
        a=self.signal(at='2026-09-05T01:00:00+08:00');b=self.signal(at='2026-09-05T03:00:00+08:00')
        self.assertEqual(snapshot.signal_key(a),snapshot.signal_key(b))
        b['strategyVersion']='v2';self.assertNotEqual(snapshot.signal_key(a),snapshot.signal_key(b))
    def test_expiration_uses_new_york_date_not_singapore_midnight(self):
        s=self.signal();snapshot.update_signal_outcome(s,self.quote(1),'2026-09-12T03:00:00+08:00')
        self.assertFalse(s['outcome']['expired'])
        snapshot.update_signal_outcome(s,self.quote(1),'2026-09-12T13:00:00+08:00')
        self.assertTrue(s['outcome']['expired']);self.assertEqual(s['outcome']['settlementStatus'],'unverified')
    def test_legacy_mid_convention_preserved(self):
        s=self.signal('weekly_csp');snapshot.update_signal_outcome(s,self.quote(0.22),'2026-09-04T14:00:00+00:00')
        self.assertIsNotNone(s['outcome']['hit80At'])

if __name__=='__main__':unittest.main()

class QuarterHourTests(unittest.TestCase):
    def test_successful_stock_fetch_also_collects_index_puts_and_records_failures(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        calls = [SimpleNamespace(returncode=0, stdout='stocks', stderr=''),
                 SimpleNamespace(returncode=1, stdout='', stderr='index source unavailable')]
        with patch.object(snapshot.subprocess, 'run', side_effect=calls) as run:
            result = snapshot.run_fetch(['SPY'], Path('options.parquet'))
        self.assertEqual(run.call_count, 2)
        self.assertEqual(result['exitCode'], 0)
        self.assertEqual(result['indexOptions']['exitCode'], 1)
        self.assertIn('fetch-spx-options.py', result['indexOptions']['command'])

    def test_snapshot_and_metadata_only_write_parquet(self):
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch
        from opend_storage import read_document
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            args=SimpleNamespace(session='manual',meta_output=root/'meta.parquet',output=root/'options.parquet',skip_fetch=True)
            with patch.object(snapshot,'ROOT',root),patch.object(snapshot,'SNAPSHOT_ROOT',root/'snapshots'),patch.object(snapshot,'REPORT_ROOT',root/'reports'):
                snapshot.write_outputs(args,'2026-10-06T19:00:00+08:00',{'leaps':[],'weekly_csp':['SOXL'],'combined':['SOXL']},[],{'exitCode':None},'test',{}, {},{})
            archive=next((root/'snapshots').rglob('*.parquet'))
            self.assertFalse(read_document(archive)['fresh'])
            self.assertEqual(read_document(args.meta_output)['candidateCount'],0)
            self.assertEqual(list(root.rglob('*.json')),[])

    def test_quarter_hour_slots_preserve_close_and_have_no_duplicates(self):
        from datetime import datetime
        spec=importlib.util.spec_from_file_location('due',Path(__file__).parents[1]/'run-due-snapshot.py')
        due=importlib.util.module_from_spec(spec);spec.loader.exec_module(due)
        times=[item['time'] for item in due.SCHEDULE]
        self.assertEqual(len(times),len(set(times)))
        for minute in range(570,960,15):
            job=due.due_job(datetime(2026,9,11,minute//60,minute%60,tzinfo=due.NY_TZ),10)
            self.assertIsNotNone(job)
        self.assertEqual(due.due_job(datetime(2026,9,11,16,0,tzinfo=due.NY_TZ),10)['session'],'close')

class RetiredStrategyTests(unittest.TestCase):
    def test_retired_strategy_gets_no_new_signals_or_report_but_history_is_kept(self):
        import json
        import tempfile
        from unittest.mock import patch
        self.assertEqual(snapshot.ACTIVE_STRATEGIES, ('leaps', 'weekly_csp'))
        old = SignalTests().signal()
        watchlists = {'leaps': [], 'weekly_csp': ['SOXL'], 'combined': ['SOXL']}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'tracking.json'
            path.write_text(json.dumps({'schemaVersion': 1, 'signals': [old]}))
            with patch.object(snapshot, 'TRACKING_PATH', path), \
                    patch.object(snapshot, 'scored_candidates', return_value=[]) as scored:
                result = snapshot.update_tracking('2026-12-30T22:00:00+08:00', 'pre_market', watchlists, [], 3)
                report = snapshot.build_report('pre_market', '2026-12-30T22:00:00+08:00', watchlists, [], 3)
        self.assertNotIn('soxl_csp', [call.args[1] for call in scored.call_args_list])
        self.assertEqual([s['id'] for s in result['signals']], [old['id']])
        self.assertNotIn('SOXL', report)
        self.assertIn('Weekly CSP', report)


class GexScheduleTests(unittest.TestCase):
    def test_spx_gex_stays_due_and_soxl_gex_is_off_but_reversible(self):
        from datetime import datetime
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('due_gex', Path(__file__).parents[1] / 'run-due-snapshot.py')
        due = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(due)
        for item in due.SOXL_GEX_SCHEDULE:
            now = datetime.combine(datetime(2026, 12, 30), item['time'], tzinfo=due.NY_TZ)
            self.assertEqual(due.due_gex_job(now, 10)['ticker'], 'SPX')
            self.assertIsNone(due.due_soxl_gex_job(now, 10))
            with patch.object(due, 'SOXL_GEX_ENABLED', True):
                self.assertEqual(due.due_soxl_gex_job(now, 10)['key'], item['key'])
        overnight = datetime(2026, 12, 30, 3, 0, tzinfo=due.NY_TZ)
        self.assertEqual(due.due_gex_job(overnight, 10)['key'], 'spx_gex_gth_0300')


class WatchlistTests(unittest.TestCase):
    def test_covered_call_ticker_is_fetched_but_never_scored(self):
        from unittest.mock import patch
        lists = snapshot.load_watchlists(snapshot.WATCHLIST_PATH)
        self.assertEqual(lists['covered_call'], ['SOXL'])
        self.assertIn('SOXL', lists['combined'])
        self.assertEqual(len(lists['combined']), 16)
        rows = [{'ticker': t} for t in lists['combined']]
        with patch.object(snapshot.subprocess, 'run') as run:
            run.return_value.stdout = '[]'
            snapshot.score_active_strategies(rows, lists)
        for call in run.call_args_list:
            self.assertNotIn('SOXL', call.kwargs['input'])
