import gzip
import importlib.util
import json
import tempfile
import unittest
import io
from datetime import datetime
from unittest.mock import patch
from datetime import date
from pathlib import Path

spec = importlib.util.spec_from_file_location("spx_collector", Path(__file__).parents[1] / "fetch-spx-options.py")
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


class SpxOptionsTests(unittest.TestCase):
    def test_price_reference_keeps_previous_close_before_market_open(self):
        stamp = int(datetime(2026, 10, 5, 16, tzinfo=collector.NY_TZ).timestamp())
        raw = {'chart': {'result': [{'meta': {'symbol': '^GSPC'}, 'timestamp': [stamp],
                                    'indicators': {'quote': [{'close': [7773.95]}]}}]}}
        with tempfile.TemporaryDirectory() as folder, patch.object(collector.urllib.request, 'urlopen', return_value=io.BytesIO(json.dumps(raw).encode())), patch.object(collector, 'datetime') as clock:
            clock.now.return_value = datetime(2026, 10, 6, 7, tzinfo=collector.NY_TZ)
            clock.fromtimestamp.side_effect = datetime.fromtimestamp
            reference = collector.spx_price_reference(Path(folder))
            self.assertEqual(reference['price'], 7773.95)
            self.assertTrue(reference['isDelayed'])
            self.assertFalse(reference['isStaleDuringRth'])
            archive = next(Path(folder).rglob('*.parquet'))
            self.assertEqual(collector.read_document(archive)['rawResponse'], raw)

    def test_stale_index_reference_during_rth_stops_range_collection(self):
        stamp = int(datetime(2026, 10, 5, 16, tzinfo=collector.NY_TZ).timestamp())
        raw = {'chart': {'result': [{'meta': {'symbol': '^GSPC'}, 'timestamp': [stamp],
                                    'indicators': {'quote': [{'close': [7773.95]}]}}]}}
        with tempfile.TemporaryDirectory() as folder, patch.object(collector.urllib.request, 'urlopen', return_value=io.BytesIO(json.dumps(raw).encode())), patch.object(collector, 'datetime') as clock:
            clock.now.return_value = datetime(2026, 10, 6, 10, 10, tzinfo=collector.NY_TZ)
            clock.fromtimestamp.side_effect = datetime.fromtimestamp
            with self.assertRaisesRegex(RuntimeError, '30 minutes'):
                collector.spx_price_reference(Path(folder))

    def test_strike_ratio_boundaries_and_unusable_reference(self):
        config = {'minStrikeRatio': 0.4, 'maxStrikeRatio': 1.1}
        for strike in (40, 100, 110):
            self.assertTrue(collector.strike_in_scope(strike, 100, config))
        for strike in (39.99, 110.01, None):
            self.assertFalse(collector.strike_in_scope(strike, 100, config))
        self.assertFalse(collector.strike_in_scope(100, None, config))

    def quote(self, delta=-0.4, **overrides):
        row = {"code": "US.SPXW261009P7500000", "option_delta": delta,
               "bid_price": 1.0, "ask_price": 1.2, "update_time": "2026-10-05 15:00:00"}
        row.update(overrides)
        definition = {"strike_time": "2026-10-09", "strike_price": 7500,
                      "expiration_cycle": "WEEK", "option_settlement_mode": "PM"}
        return collector.compact_quote(row, definition, {"underlying": "US..SPX"},
                                       date(2026, 10, 6), "request", "receive")

    def test_delta_does_not_filter_quotes_including_missing_values(self):
        for delta in (-1, -0.9, -0.400001, -0.4, -0.01, 0, 0.1):
            quote, reason = self.quote(delta)
            self.assertIsNone(reason)
            self.assertEqual(quote['delta'], delta)
            self.assertEqual(quote['rawQuote']['option_delta'], delta)
        for delta in (None, "N/A", float("nan")):
            quote, reason = self.quote(delta)
            self.assertIsNone(reason)
            self.assertIsNone(quote['delta'])
            self.assertIs(quote['rawQuote']['option_delta'], delta)

    def test_keeps_source_timestamp_and_settlement_without_inventing_underlying(self):
        quote, reason = self.quote()
        self.assertIsNone(reason)
        self.assertIsNone(quote["underlyingPrice"])
        self.assertEqual(quote["quoteUpdateTime"], "2026-10-05 15:00:00")
        self.assertEqual(quote["settlementMode"], "PM")
        self.assertEqual(quote["dte"], 3)

    def test_rejects_untradeable_quotes(self):
        for override in ({"bid_price": 0}, {"ask_price": 0.5}, {"ask_price": float("inf")}):
            self.assertEqual(self.quote(**override)[1], "invalid_quote")

    def test_roots_and_expiration_boundaries(self):
        self.assertEqual(collector.root_for("US.SPX261016P7500000"), "SPX")
        self.assertEqual(collector.root_for("US.SPXW261009P7500000"), "SPXW")
        self.assertIsNone(collector.root_for("US.SPY261009P750000"))
        rows = [{"strike_time": x} for x in ("2026-10-05", "2026-10-06", "2026-11-20", "2026-11-21")]
        self.assertEqual(collector.selected_expirations(rows, date(2026, 10, 6), 0, 45),
                         ["2026-10-06", "2026-11-20"])

    def test_parquet_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested/latest.parquet"
            payload = {"quotes": [self.quote()[0]]}
            collector.write_document(path, payload)
            self.assertEqual(collector.read_document(path), payload)


if __name__ == "__main__":
    unittest.main()
