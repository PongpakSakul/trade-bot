from contextlib import closing
import json
from backend import config
from .connection import database


def init():
    with closing(database()) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS scans (ts BIGINT PRIMARY KEY, payload TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS scan_inputs (ts BIGINT PRIMARY KEY, payload TEXT NOT NULL)"
        )
        db.commit()


def save(data, record=None):
    with closing(database()) as db:
        args = "%s,%s" if config.URL else "?,?"
        db.execute(f"INSERT INTO scans VALUES ({args})", (data["ts"], json.dumps(data)))
        if record is not None:
            if record.get("decision_ms") != data["ts"]:
                raise ValueError("timestamp mismatch")
            db.execute(f"INSERT INTO scan_inputs VALUES ({args})",
                       (data["ts"], json.dumps(record, allow_nan=False)))
        db.commit()


def export_history(start_ms, end_ms, limit=1000):
    """Read bounded ordered records; missing capture is an explicit gap."""
    if (type(start_ms) is not int or type(end_ms) is not int
            or not 0 <= start_ms <= end_ms or type(limit) is not int
            or not 1 <= limit <= 10000):
        raise ValueError("invalid history bounds")
    mark = "%s" if config.URL else "?"
    with closing(database()) as db:
        rows = db.execute(
            "SELECT s.ts, s.payload, i.payload FROM scans s LEFT JOIN scan_inputs i ON s.ts=i.ts "
            f"WHERE s.ts >= {mark} AND s.ts <= {mark} ORDER BY s.ts ASC LIMIT {mark}",
            (start_ms, end_ms, limit)).fetchall()
    result = []
    for ts, snapshot, record in rows:
        snapshot = json.loads(snapshot)
        if not isinstance(snapshot, dict) or type(snapshot.get("ts")) is not int or snapshot.get("ts") != ts:
            raise ValueError("stored snapshot timestamp mismatch")
        if record is None:
            result.append({"gap": "missing_input", "decision_ms": ts, "snapshot": snapshot})
        else:
            item = json.loads(record)
            if not isinstance(item, dict) or item.get("decision_ms") != ts or json.dumps(item.get("expected"), sort_keys=True) != json.dumps(snapshot, sort_keys=True):
                raise ValueError("stored scan and input mismatch")
            result.append(item)
    return result


def recent():
    with closing(database()) as db:
        records = db.execute(
            "SELECT payload FROM scans ORDER BY ts DESC LIMIT 60"
        ).fetchall()
    return [json.loads(r[0]) for r in records]
