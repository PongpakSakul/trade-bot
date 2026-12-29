import os
from pathlib import Path

URL = os.getenv("DATABASE_URL")
DEX = "https://api.dexscreener.com"
RAY = "https://api-v3.raydium.io/pools/info/list"
INTERVAL = max(30, int(os.getenv("SCAN_SECONDS", "30")))


SQLITE_PATH = Path(__file__).resolve().parent.parent / "sentinel.db"
