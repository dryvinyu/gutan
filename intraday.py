"""Minutes for one trading day. Volume in shares, amount in CNY, both incremental."""

from __future__ import annotations
import json
from datetime import datetime

from market import _CN, _ERRORS, _get, _number, _symbol


def _convert(points, source, cumulative=False):
    result = []
    prev_lots = 0.0
    prev_value = 0.0
    now = datetime.now(_CN).replace(tzinfo=None)
    for timestamp, price, lots, amount in points:
        stamp = datetime.strptime(timestamp, "%Y-%m-%d %H:%M")
        hm = stamp.strftime("%H:%M")
        if not ("09:30" <= hm <= "11:30" or "13:00" <= hm <= "15:00"):
            continue
        if stamp.date() > now.date() or (
            result and (timestamp <= result[-1]["time"] or timestamp[:10] != result[0]["time"][:10])
        ):
            raise ValueError("分时时间异常")
        price, lots, amount = map(_number, (price, lots, amount))
        if cumulative:
            lots, prev_lots = lots - prev_lots, lots
            amount, prev_value = amount - prev_value, amount
        if lots < 0 or amount < 0 or price <= 0:
            raise ValueError("分时价格或成交量异常")
        result.append(
            dict(
                time=timestamp,
                price=price,
                volume=round(lots * 100),
                amount=round(amount, 2),
                source=source,
            )
        )
    if not result or not any(p["volume"] for p in result):
        raise ValueError("无分时成交")
    return result


def _east(code, market):
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/trends2/get?"
        f"secid={market}.{code}&fields1=f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13"
        "&fields2=f51,f52,f53,f54,f55,f56,f57,f58&ndays=1&iscr=0&iscca=0"
    )
    data = json.loads(_get(url, "https://quote.eastmoney.com/"))["data"]
    if data["code"] != code or int(data["market"]) != market:
        raise ValueError("证券不匹配")
    rows = (line.split(",") for line in data["trends"])
    return _convert(((r[0], r[2], r[5], r[6]) for r in rows), "东方财富")


def _tencent(symbol):
    url = "https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=" + symbol
    data = json.loads(_get(url, "https://gu.qq.com/"))["data"][symbol]["data"]
    day = datetime.strptime(str(data["date"]), "%Y%m%d").date().isoformat()
    rows = (line.split() for line in data["data"])
    points = ((day + " " + r[0][:2] + ":" + r[0][2:], *r[1:4]) for r in rows)
    return _convert(points, "腾讯行情", cumulative=True)


def trend(code: str) -> list[dict]:
    """Return the provider's latest 09:30–15:00 session. Excludes post-close trades."""
    symbol = _symbol(code)
    try:
        return _east(code, int(symbol.startswith("sh")))
    except _ERRORS:
        try:
            return _tencent(symbol)
        except _ERRORS as error:
            raise RuntimeError(f"{code} 暂无可核验的分时数据") from error
