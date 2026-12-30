import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).parents[1]
sys.path.insert(0, str(SCRIPTS))
import publish_scope as p

with patch.dict('sys.modules', {'moomoo': SimpleNamespace(AuType=None, KLType=None, OpenQuoteContext=None, RET_OK=0)}):
    fetcher = p.load_fetcher()

WATCHLISTS = {'leaps': ['AMD', 'SPY'], 'weekly_csp': ['AMD', 'SPY'], 'covered_call': ['SOXL']}
SPY_PUTS = {'SPY': {'minDte': 0, 'maxDte': 45, 'minStrikeRatio': 0.4, 'maxStrikeRatio': 1.1}}
REFERENCE = {'US.AMD': [{'expiration': '2027-02-19', 'optionType': 'put', 'strike': 80.0}]}


def row(**changes):
    return {'id': 'x', 'ticker': 'AMD', 'optionType': 'put', 'expiration': '2027-01-08', 'dte': 9, 'strike': 90.0,
            'underlyingPrice': 100.0, 'bid': 1.0, 'ask': 1.1, **changes}


class PublishScopeTests(unittest.TestCase):
    def setUp(self):
        self.scope = p.PublicScope(fetcher, WATCHLISTS, SPY_PUTS, REFERENCE)

    def test_contracts_only_the_private_ledger_explains_are_withheld(self):
        for private in (
            {'ticker': 'ZZZ'},                                                    # ticker on no public list
            {'dte': 51, 'expiration': '2027-02-19'},                              # expiration outside every range
            {'strike': 60.0}, {'strike': 101.0},                                  # strike outside the range
            {'ticker': 'SPY', 'dte': 400},                                        # long-dated SPY put
            {'ticker': 'SOXL', 'optionType': 'call', 'dte': 400, 'strike': 80.0},  # long-dated SOXL call
            {'ticker': 'SOXL', 'optionType': 'call', 'dte': 20, 'strike': 180.0},
            {'ticker': 'SOXL', 'dte': 9},                                          # SOXL is call data only
            {'underlyingPrice': 0},
        ):
            self.assertFalse(self.scope.allows(row(**private)), private)

    def test_public_ranges_and_references_are_published(self):
        for public in (
            {}, {'dte': 400}, {'dte': 400, 'optionType': 'call', 'strike': 80.0},
            {'dte': 51, 'expiration': '2027-02-19', 'strike': 80.0},              # referenced contract
            {'ticker': 'SPY', 'dte': 30, 'strike': 45.0},
            {'ticker': 'SOXL', 'optionType': 'call', 'dte': 50, 'strike': 170.0},
        ):
            self.assertTrue(self.scope.allows(row(**public)), public)

    def test_published_files_hold_only_listed_fields(self):
        meta = {'generatedAt': 'T', 'session': 'close', 'candidateCount': 9, 'snapshotPath': '/Users/someone/x', 'watchlists': {},
                'telegram': {'enabled': True, 'sent': True, 'error': 'secret', 'response': 'secret'}, 'fetch': {'stdout': 'secret', 'command': '/Users/x'}}
        tracking = {'schemaVersion': 1, 'generatedAt': 'T', 'summary': {}, 'signals': [
            {'signalAt': 'T', 'ticker': 'AMD', 'note': 'secret', 'entry': {'mid': 1}, 'outcome': {'status': 'open', 'other': 'secret'}, 'observations': {'count': 2}}]}
        with tempfile.TemporaryDirectory() as folder:
            counts = p.write_published(Path(folder), [row(position='secret'), row(ticker='ZZZ')], meta, tracking, self.scope)
            out = Path(folder) / p.PUBLISHED_DIR
            rows = p.read_document(out / 'realOptions.parquet')
            self.assertEqual(sorted(f.name for f in out.iterdir()), ['meta.json', 'realOptions.parquet', 'tracking.json'])
            self.assertEqual(json.loads((out / 'meta.json').read_text()),
                             {'generatedAt': 'T', 'session': 'close', 'candidateCount': 1, 'telegram': {'enabled': True, 'sent': True}})
            signal = json.loads((out / 'tracking.json').read_text())['signals'][0]
        self.assertEqual(counts, {'published': 1, 'withheld': 1})
        self.assertEqual(rows, [row()])
        self.assertEqual(signal, {'signalAt': 'T', 'ticker': 'AMD', 'outcome': {'status': 'open'}, 'observations': {'count': 2}})

    def test_publisher_never_copies_local_option_files(self):
        source = (SCRIPTS / 'run-scheduled-snapshot.py').read_text()
        body = source[source.index('def publish_generated_data'):source.index('def write_outputs')]
        for name in ('src/data/generated/realOptions', 'src/data/generated/tracking', 'laok', 'soxl-trades', 'data/private'):
            self.assertNotIn(name, body)


if __name__ == '__main__':
    unittest.main()
