import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
import opend_storage as store


class LosslessStorageTests(unittest.TestCase):
    def roundtrip(self, payload):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'data.parquet'
            store.write_document(path, payload)
            self.assertEqual(store.canonical(store.read_document(path)), store.canonical(payload))
            self.assertEqual(path.read_bytes()[:4], b'PAR1')

    def test_nested_types_missing_null_and_numbers(self):
        self.roundtrip({'generatedAt': '2026-10-06T00:00:00+08:00', 'coverage': {'x': []},
                        'candidates': [{'id': 'a', 'delta': -0.0, 'nested': {'a': None, 'b': [False, 2**70, 1.0]}},
                                       {'id': 'b', 'delta': -0.12345678901234567, 'missing': None},
                                       {'id': 'c', 'mixed': 1}, {'id': 'd', 'mixed': 1.0}]})

    def test_empty_arrays_objects_and_scalars(self):
        for payload in ([], {}, {'candidates': [], 'fresh': False}, None, [1, 1.0, '1', None]):
            self.roundtrip(payload)

    def test_all_api_fields_and_nonfinite_legacy_values(self):
        self.roundtrip([{'code': 'US.SPY', 'close': float('nan'), 'ratio': float('inf'),
                         'unicode': '繁體中文', '__opend_json': 'user field'}])

    def test_original_provenance_hash_and_legacy_path_resolution(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'snapshot.json'
            raw = b'{ "candidates": [], "fresh": true }\n'
            digest = hashlib.sha256(raw).hexdigest()
            target = store.parquet_path(source)
            store.write_document(target, json.loads(raw), source_sha256=digest)
            self.assertEqual(store.source_digest(source), digest)
            self.assertEqual(store.read_document(source), json.loads(raw))

    def test_unverified_write_never_replaces_source(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'snapshot.parquet'
            store.write_document(path, [1])
            before = path.read_bytes()
            with self.assertRaises(TypeError):
                store.write_document(path, [{'bad': object()}])
            self.assertEqual(path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
