import importlib.util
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

    def test_soxl_comparison_range_unchanged(self):
        class Context:
            def get_option_chain(self, **kwargs):
                return 0, [{'code': f'P{k}', 'strike_price': k, 'option_type': 'PUT'}
                           for k in [39, 40, 100, 110, 111]]
        codes = fetcher.collect_chain_codes(Context(), 'US.SOXL', ['2026-10-09'], 100, 24, [],
                                             comparison_expirations={'2026-10-09'})
        self.assertEqual(codes, ['P100', 'P110', 'P40'])

    def test_soxl_otm_calls_only_on_friday_expirations(self):
        class Context:
            def get_option_chain(self, code, start, end):
                return 0, [{'code': f'{start}-C{k}', 'strike_price': k, 'option_type': 'CALL'}
                           for k in [50, 95, 100, 130, 160, 161]]
        friday, other = '2026-11-13', '2026-11-11'
        with patch.object(fetcher.time, 'sleep'):
            codes = fetcher.collect_chain_codes(Context(), 'US.SOXL', [other, friday], 100, 24, [],
                                                 otm_call_expirations={friday})
        self.assertEqual(codes, [other + '-C50', friday + '-C100', friday + '-C130', friday + '-C160',
                                 friday + '-C50'])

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

    def test_exclusions_apply_even_to_tracking_or_comparison_additions(self):
        excluded = ['AAPL', 'AMZN', 'ASX', 'BRK.B', 'CRCL', 'INTC', 'SMH', 'SMR']
        codes = ['US.' + ticker for ticker in excluded] + ['US.SOXL', 'US.SPY', 'US.NBIS']
        self.assertEqual(fetcher.apply_download_exclusions(codes, {'excluded': excluded}),
                         ['US.SOXL', 'US.SPY', 'US.NBIS'])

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
