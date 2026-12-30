#!/usr/bin/env python3
"""Verify every JSON/JSON.gz document before removing its original file."""
import argparse
import gzip
import hashlib
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path
from opend_storage import canonical, parquet_path, read_document, write_document, source_digest

ROOT = Path(__file__).resolve().parents[1]


def migrate(filename):
    source = Path(filename)
    opener = gzip.open if source.name.endswith('.gz') else open
    with opener(source, 'rb') as stream:
        original = stream.read()
    payload = json.loads(original)
    digest = hashlib.sha256(original).hexdigest()
    target = parquet_path(source)
    if target.exists():
        if source_digest(target) != digest or canonical(read_document(target)) != canonical(payload):
            raise ValueError(f'Existing Parquet differs from source: {source}')
    else:
        write_document(target, payload, source_sha256=digest)
    # Recheck the original before unlinking; a concurrently changed file stays.
    with opener(source, 'rb') as stream:
        if hashlib.sha256(stream.read()).hexdigest() != digest:
            raise ValueError(f'Source changed during migration: {source}')
    entry = {'source': str(source), 'destination': str(target), 'sha256': digest,
             'originalBytes': source.stat().st_size, 'parquetBytes': target.stat().st_size,
             'verified': True}
    source.unlink()
    return entry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers', type=int, default=3)
    args = parser.parse_args()
    sources = []
    for directory in ('data/snapshots', 'data/option-inventory', 'data/spx-options', 'data/laok-comparison/cache', 'data/opend-raw'):
        for path in (ROOT / directory).rglob('*'):
            if path.is_file() and (path.name.endswith('.json') or path.name.endswith('.json.gz')):
                sources.append(str(path))
    for name in ('realOptions.json', 'realOptions.meta.json', 'realOptions.coverage.json'):
        path = ROOT / 'src/data/generated' / name
        if path.exists():
            sources.append(str(path))
    manifest = ROOT / 'data/parquet-migration' / f'{datetime.now():%Y%m%d-%H%M%S}.parquet'
    entries, errors = [], []
    print(f'Migrating {len(sources)} files; manifest {manifest}', flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        # map preserves input order; every worker verifies before deleting.
        from concurrent.futures import as_completed
        futures = {pool.submit(migrate, p): p for p in sorted(sources)}
        for future in as_completed(futures):
            try:
                entries.append(future.result())
            except Exception as exc:
                errors.append({'source': futures[future], 'error': str(exc)})
                print(f'ERROR {futures[future]}: {exc}', flush=True)
            if (len(entries) + len(errors)) % 100 == 0:
                write_document(manifest, {'entries': entries, 'errors': errors})
                print(f'Verified {len(entries)}/{len(sources)}; errors {len(errors)}', flush=True)
    write_document(manifest, {'entries': entries, 'errors': errors})
    print(json.dumps({'verified': len(entries), 'errors': len(errors),
                      'originalBytes': sum(e['originalBytes'] for e in entries),
                      'parquetBytes': sum(e['parquetBytes'] for e in entries), 'manifest': str(manifest)}, indent=2), flush=True)
    if errors:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
