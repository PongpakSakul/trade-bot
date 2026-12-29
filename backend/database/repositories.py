from contextlib import closing
import json
from backend import config
from .connection import database


def init():
    with closing(database()) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS scans (ts BIGINT PRIMARY KEY, payload TEXT NOT NULL)"
        )
        db.commit()


def save(data):
    with closing(database()) as db:
        args = "%s,%s" if config.URL else "?,?"
        db.execute(f"INSERT INTO scans VALUES ({args})", (data["ts"], json.dumps(data)))
        db.commit()


def recent():
    with closing(database()) as db:
        records = db.execute(
            "SELECT payload FROM scans ORDER BY ts DESC LIMIT 60"
        ).fetchall()
    return [json.loads(r[0]) for r in records]
