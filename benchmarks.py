"""Fixed benchmark quotes. Keep venue prefixes to avoid collisions with equities."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from market import _CN, _ERRORS, _get, _number

_INDICES = {
    "sh000001": "上证指数",
    "sz399001": "深证成指",
    "sh000300": "沪深300",
    "sh000852": "中证1000",
}
_URL = "https://qt.gtimg.cn/q=" + ",".join(_INDICES)


def _record(line):
    match = re.fullmatch(r'v_((?:sh|sz)[0-9]{6})="([^"]+)";?', line.strip())
    if not match or match[1] not in _INDICES:
        return None
    code = match[1]
    fields = match[2].split("~")
    if (
        len(fields) < 62
        or fields[61] != "ZS"
        or fields[2] != code[2:]
        or "".join(fields[1].split()) != _INDICES[code]
    ):
        return None
    if not re.fullmatch(r"[0-9]{14}", fields[30]):
        return None
    stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S")
    if stamp > datetime.now(_CN).replace(tzinfo=None) + timedelta(seconds=60):
        return None
    price, prev, pct = (_number(fields[i]) for i in (3, 4, 32))
    amount = _number(fields[35].split("/")[2])
    if min(price, prev) <= 0 or amount < 0 or abs((price / prev - 1) * 100 - pct) > 0.02:
        return None
    return dict(
        code=code,
        name=_INDICES[code],
        price=price,
        pct=pct,
        asof=stamp.isoformat(sep=" "),
        amount=amount,
        source="腾讯行情",
    )


def indices() -> list[dict]:
    """Fetch each benchmark once. Missing, invalid or out-of-date rows are omitted."""
    try:
        text = _get(_URL, "https://gu.qq.com/").decode("gb18030")
    except _ERRORS:
        return []
    found = {}
    for line in text.splitlines():
        try:
            row = _record(line)
        except (ValueError, IndexError, OverflowError):
            continue
        if row and row["asof"] > found.get(row["code"], {}).get("asof", ""):
            found[row["code"]] = row
    newest = max((r["asof"][:10] for r in found.values()), default=None)
    return [found[c] for c in _INDICES if c in found and found[c]["asof"][:10] == newest]
