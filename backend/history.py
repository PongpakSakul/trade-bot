"""Versioned, minimal scanner decision inputs; no provider metadata is retained."""
import math

VERSION = 1
SCANNER_RULE_VERSION = 1
_FIELDS = {
    'chainId': None, 'dexId': None, 'pairAddress': None, 'priceUsd': None,
    'marketCap': None, 'pairCreatedAt': None,
    'baseToken': {'symbol': None, 'address': None},
    'liquidity': {'usd': None}, 'volume': {'m5': None},
    'txns': {'m5': {'buys': None, 'sells': None}}, 'priceChange': {'m5': None},
}


def _scalar(value):
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    # An object is invalid for every scalar input and is JSON-safe.
    return []


def _project(value, fields, *, top=False):
    if not isinstance(value, dict):
        return None if value is None and not top else []
    return {key: (_scalar(value[key]) if sub is None else _project(value[key], sub))
            for key, sub in fields.items() if key in value}


def pair(value):
    return _project(value, _FIELDS, top=True)


def digest(record):
    import hashlib
    import json
    body = {key: value for key, value in record.items() if key != 'digest'}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()
