import sqlite3
from backend import config


def database():
    if config.URL:
        import psycopg

        return psycopg.connect(config.URL)
    return sqlite3.connect(config.SQLITE_PATH)
