import importlib.util
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location('fetcher', Path(__file__).parents[1] / 'fetch-moomoo-data.py')
fetcher = importlib.util.module_from_spec(spec)
with patch.dict('sys.modules', {'moomoo': SimpleNamespace(AuType=None, KLType=None, OpenQuoteContext=None, RET_OK=0)}):
    spec.loader.exec_module(fetcher)

class ExpiryWeekTests(unittest.TestCase):
    def test_spy_put_scope_bypasses_expiry_cap_and_keeps_tracking(self):
        dates = ['2026-10-06', '2026-10-07', '2026-10-08']
        class Context:
            def get_option_chain(self, code, start, end):
                return 0, [{'code': f'{start}-P{k}', 'strike_price': k, 'option_type': 'PUT'}
                           for k in [39, 40, 100, 110, 111]]
        scope = {'expirations': dates, 'minStrikeRatio': 0.4, 'maxStrikeRatio': 1.1}
        tracked = [{'expiration': '2026-10-06', 'optionType': 'put', 'strike': 111}]
        with patch.object(fetcher.time, 'sleep'):
            codes = fetcher.collect_chain_codes(Context(), 'US.SPY', dates, 100, 1, tracked,
                                                 put_scope=scope)
        self.assertEqual(len(codes), 10)
        self.assertIn('2026-10-08-P110', codes)
        self.assertNotIn('2026-10-08-P111', codes)
        self.assertIn('2026-10-06-P111', codes)

    def test_covered_call_ticker_fetches_calls_and_tracked_puts_only(self):
        import argparse
        quotes = []
        class Context:
            def get_option_chain(self, code, start, end):
                return 0, [{'code': f'{start}-{kind[0]}{k}', 'strike_price': k, 'option_type': kind}
                           for kind in ('CALL', 'PUT') for k in (50, 94, 95, 175, 176)]
        def expirations(ctx, code, low, high, count):
            return [d for d, dte in (('2026-12-31', 1), ('2027-03-03', 63), ('2027-03-04', 64), ('2028-01-21', 387)) if low <= dte <= high]
        def snapshots(ctx, codes):
            quotes.append(codes)
            return {'US.SOXL': {'last_price': 100}} if codes == ['US.SOXL'] else {}
        for tracked, puts in (([], []), ([{'expiration': '2026-12-31', 'optionType': 'put', 'strike': 50}], ['2026-12-31-P50'])):
            args = argparse.Namespace(weekly_min_dte=1, weekly_max_dte=10, leaps_min_dte=365, leaps_max_dte=900,
                                      max_expirations_per_ticker=24,
                                      covered_call_codes={'US.SOXL'}, call_data_only_codes={'US.SOXL'})
            with patch.object(fetcher, 'expiration_dates', side_effect=expirations), \
                    patch.object(fetcher, 'market_today', return_value=date(2026, 12, 30)), \
                    patch.object(fetcher, 'get_snapshot_map', side_effect=snapshots), \
                    patch.object(fetcher, 'fetch_adjusted_daily_history', return_value=[]), \
                    patch.object(fetcher.time, 'sleep'):
                fetcher.fetch_ticker_candidates(Context(), 'US.SOXL', args, tracked)
            self.assertEqual(quotes[-1], sorted([f'{d}-{c}' for d in ('2026-12-31', '2027-03-03') for c in ['C95', 'C175']] + puts))

    def test_configured_lists_reach_the_fetcher_without_exclusions(self):
        import json
        config = json.loads((Path(__file__).parents[2] / 'config/watchlists.json').read_text())
        covered, call_only = fetcher.covered_call_scope(config)
        self.assertEqual((covered, call_only), ({'US.SOXL'}, {'US.SOXL'}))
        listed = config['leaps'] + config['weekly_csp'] + config['covered_call']
        self.assertEqual(fetcher.apply_download_exclusions(listed, config), listed)
        self.assertEqual(fetcher.covered_call_scope({'weekly_csp': ['X'], 'covered_call': ['X']}), ({'US.X'}, set()))

    def test_covered_calls_only_on_covered_call_expirations(self):
        class Context:
            def get_option_chain(self, code, start, end):
                return 0, [{'code': f'{start}-C{k}', 'strike_price': k, 'option_type': 'CALL'}
                           for k in [50, 94, 95, 130, 175, 176]]
        friday, other = '2026-11-13', '2026-11-11'
        with patch.object(fetcher.time, 'sleep'):
            codes = fetcher.collect_chain_codes(Context(), 'US.SOXL', [other, friday], 100, 24, [],
                                                 otm_call_expirations={friday})
        self.assertEqual(codes, [other + '-C50', friday + '-C130', friday + '-C175', friday + '-C50',
                                 friday + '-C95'])

    def test_spy_leaps_call_preserved_but_untracked_long_put_not_added(self):
        class Context:
            def get_option_chain(self, code, start, end):
                return 0, [{'code': f'{start}-{kind}', 'strike_price': 70, 'option_type': kind}
                           for kind in ['PUT', 'CALL']]
        short, long = '2026-10-06', '2028-01-21'
        scope = {'expirations': [short], 'minStrikeRatio': 0.4, 'maxStrikeRatio': 1.1}
        with patch.object(fetcher.time, 'sleep'):
            codes = fetcher.collect_chain_codes(Context(), 'US.SPY', [long], 100, 24, [],
                                                 put_scope=scope, call_expirations={long})
        self.assertEqual(codes, [short + '-PUT', long + '-CALL'])

    def test_exclusions_apply_even_to_tracked_additions(self):
        excluded = ['AAPL', 'AMZN', 'ASX', 'BRK.B', 'CRCL', 'INTC', 'SMH', 'SMR']
        codes = ['US.' + ticker for ticker in excluded] + ['US.SOXL', 'US.SPY', 'US.NBIS']
        self.assertEqual(fetcher.apply_download_exclusions(codes, {'excluded': excluded}),
                         ['US.SOXL', 'US.SPY', 'US.NBIS'])

    def test_inventory_cache_reuses_definitions_and_refreshes_at_noon(self):
        from unittest.mock import Mock
        method=Mock(return_value=(0,[{'code':'US.X','strike_price':50,'option_type':'PUT'}]))
        with tempfile.TemporaryDirectory() as directory, patch.object(fetcher.time,'sleep'):
            with patch.object(fetcher,'datetime') as clock:
                clock.now.return_value=SimpleNamespace(date=lambda:date(2026,9,11),hour=9)
                for _ in range(2):
                    fetcher.inventory_call(Path(directory),'get_option_chain',method,code='US.SOXL',start='2026-09-18')
                self.assertEqual(method.call_count,1)
                clock.now.return_value=SimpleNamespace(date=lambda:date(2026,9,11),hour=12)
                fetcher.inventory_call(Path(directory),'get_option_chain',method,code='US.SOXL',start='2026-09-18')
                self.assertEqual(method.call_count,2)

    def test_rate_limit_retries_but_other_errors_fail_immediately(self):
        from unittest.mock import Mock
        method=Mock(side_effect=[(1,'high frequency'),(0,[])])
        with patch.object(fetcher.time,'sleep') as sleep:
            self.assertEqual(fetcher.call_or_raise('chain',method),[])
            sleep.assert_called_once_with(31)
        with patch.object(fetcher.time,'sleep') as sleep:
            with self.assertRaises(RuntimeError):
                fetcher.call_or_raise('chain',lambda:(1,'permission denied'))
            sleep.assert_not_called()

    def dates(self, today, dates):
        with patch.object(fetcher, 'market_today', return_value=date.fromisoformat(today)), patch.object(fetcher, 'expiration_dates', return_value=dates):
            return fetcher.friday_expiration_dates(None, 'US.SOXL')

    def test_current_week_and_five_future_weeks(self):
        dates = ['2026-09-11', '2026-09-18', '2026-09-25', '2026-10-02', '2026-10-09', '2026-10-16']
        self.assertEqual(self.dates('2026-09-10', list(reversed(dates)) + ['2026-10-23']), dates)

    def test_weekend_does_not_extend_fifth_week(self):
        dates = ['2026-09-11', '2026-09-18', '2026-09-25', '2026-10-02', '2026-10-09', '2026-10-16', '2026-10-23']
        self.assertEqual(self.dates('2026-09-12', dates), dates[1:6])

    def test_friday_keeps_current_expiry(self):
        self.assertEqual(self.dates('2026-09-11', ['2026-09-11']), ['2026-09-11'])
