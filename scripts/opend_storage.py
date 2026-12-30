"""Lossless OpenD document storage in Zstandard-compressed Parquet.

Scalar record fields have native queryable columns. An authoritative per-record
encoding preserves missing keys, nested values, integer/float types and signed
zero; the document envelope is a compressed first row, not a JSON sidecar.
"""
import gzip
import hashlib
import json
import os
import tempfile
from pathlib import Path


def canonical(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=True)


def parquet_path(path):
    path = Path(path)
    name = path.name[:-8] if path.name.endswith(".json.gz") else path.stem
    return path.with_name(name + ".parquet")


def resolve_path(path):
    path = Path(path)
    if not path.exists() and path.suffix == ".json":
        alternative = parquet_path(path)
        if alternative.exists():
            return alternative
    return path


def read_document(path):
    path = resolve_path(path)
    if path.suffix != ".parquet":
        opener = gzip.open if path.name.endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8") as stream:
            return json.load(stream)
    import pyarrow.parquet as pq
    rows = pq.read_table(path, columns=["__opend_json"]).column(0).to_pylist()
    header = json.loads(rows[0])
    records = [json.loads(row) for row in rows[1:]]
    if header["shape"] == "list":
        return records
    if header["shape"] == "object":
        value = header["envelope"]
        value[header["listKey"]] = records
        # Preserve object-key insertion order for canonical verification.
        return {key: value[key] for key in header["keys"]}
    return header["value"]


def write_document(path, value, source_sha256=None, verify=True):
    import pyarrow as pa
    import pyarrow.parquet as pq
    path = Path(path)
    if path.suffix != ".parquet":
        raise ValueError("OpenD data must be saved as .parquet")
    if isinstance(value, list):
        records = value
        header = {"shape": "list"}
    elif isinstance(value, dict) and any(isinstance(value.get(k), list) for k in ("candidates", "quotes", "tickers", "contracts")):
        key = next(k for k in ("candidates", "quotes", "tickers", "contracts") if isinstance(value.get(k), list))
        records = value[key]
        header = {"shape": "object", "listKey": key, "keys": list(value),
                  "envelope": {k: v for k, v in value.items() if k != key}}
    else:
        records = []
        header = {"shape": "value", "value": value}
    columns = {"__opend_json": pa.array([canonical(header)] + [canonical(row) for row in records], type=pa.string())}
    fields = sorted({key for row in records if isinstance(row, dict) for key in row if not key.startswith("__opend_")})
    for key in fields:
        values = [row.get(key) if isinstance(row, dict) else None for row in records]
        nonnull = [v for v in values if v is not None]
        types = {type(v) for v in nonnull}
        # Mixed/nested values remain complete in __opend_json; homogeneous
        # scalars additionally get lossless typed columns for direct queries.
        if types <= {bool}:
            typ = pa.bool_()
        elif types <= {int} and all(-(2**63) <= v < 2**63 for v in nonnull):
            typ = pa.int64()
        elif types <= {float}:
            typ = pa.float64()
        elif types <= {str}:
            typ = pa.string()
        else:
            continue
        columns[key] = pa.array([None] + values, type=typ)
    table = pa.table(columns)
    metadata = {b"opend.format": b"lossless-document-v1"}
    if source_sha256:
        metadata[b"opend.source_sha256"] = source_sha256.encode()
    table = table.replace_schema_metadata(metadata)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".partial-", suffix=".parquet", dir=path.parent)
    os.close(fd)
    try:
        pq.write_table(table, temporary, compression="zstd", compression_level=7,
                       use_dictionary=True, row_group_size=65536)
        if verify and canonical(read_document(temporary)) != canonical(value):
            raise ValueError(f"Lossless verification failed: {path}")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def source_digest(path):
    path = resolve_path(path)
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        original = (pq.read_metadata(path).metadata or {}).get(b"opend.source_sha256")
        if original:
            return original.decode()
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    import sys
    action, filename = sys.argv[1:3]
    if action == "read":
        print(canonical(read_document(filename)))
    elif action == "digest":
        print(source_digest(filename))
    elif action == "write":
        write_document(filename, json.load(sys.stdin))
    else:
        raise SystemExit("Unknown storage action")
