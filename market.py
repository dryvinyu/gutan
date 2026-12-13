"""Read-only Shanghai/Shenzhen market data in CNY, shares and percentage points.

Public web feeds are best effort. No local clock substitution for exchange dates.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone, timedelta
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from urllib.parse import urlencode
from urllib.request import Request, urlopen

_CN = timezone(timedelta(hours=8))
_SEED = Path(__file__).resolve().parent / "data" / "seed.json"
_METADATA = {}
_METADATA_DATE = None
_LOCK = Lock()
_BATCH = 400
_ERRORS = (
    OSError,
    HTTPException,
    ValueError,
    TypeError,
    AttributeError,
    KeyError,
    IndexError,
    OverflowError,
    RuntimeError,
)


def _symbol(code):
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
        raise ValueError("股票代码应为 6 位数字，保留开头的零")
    if "000001" <= code <= "000999" or "001200" <= code <= "004999":
        return "sz" + code
    if code.startswith(("600", "601", "603", "605")):
        return "sh" + code
    raise ValueError("只支持深市 00 与沪市 60 主板 A 股，排除存托凭证")


def _get(url, referer):
    req = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; Gutan/1.0)",
            "Referer": referer,
            "Accept-Encoding": "identity",
        },
    )
    with urlopen(req, timeout=7) as resp:
        data = resp.read(2_000_001)
    if not data or len(data) > 2_000_000:
        raise ValueError("行情响应大小异常")
    return data


def _metadata_page(page):
    params = dict(
        reportName="RPT_F10_BASIC_ORGINFO",
        columns="SECUCODE,SECURITY_CODE,SECURITY_TYPE,LISTING_DATE,EM2016",
        pageNumber=page,
        pageSize=500,
        sortColumns="SECUCODE",
        sortTypes=1,
        source="WEB",
        client="WEB",
        filter=(
            '(SECURITY_TYPE in ("深交所主板A股","上交所主板A股",'
            '"上交所风险警示板A股","深交所风险警示板A股"))(SECURITY_CODE<"606000")'
        ),
    )
    return json.loads(
        _get(
            "https://datacenter-web.eastmoney.com/api/data/v1/get?" + urlencode(params),
            "https://data.eastmoney.com/",
        )
    )["result"]


def _metadata():
    """Refresh the security master once per local CN day, not per quote."""
    global _METADATA_DATE, _METADATA
    today = datetime.now(_CN).date()
    with _LOCK:
        if _METADATA_DATE == today and _METADATA:
            return _METADATA
        first = _metadata_page(1)
        count = int(first["pages"])
        if not 1 <= count <= 20:
            raise ValueError("股票名录页数异常")
        with ThreadPoolExecutor(3) as pool:
            pages = [first, *pool.map(_metadata_page, range(2, count + 1))]
        values = {}
        for page in pages:
            for item in page["data"]:
                code = item["SECURITY_CODE"]
                try:
                    market = _symbol(code)[:2].upper()
                except ValueError:
                    continue
                venue = "深交所" if market == "SZ" else "上交所"
                expected = (venue + "主板A股", venue + "风险警示板A股")
                if item["SECURITY_TYPE"] not in expected or item["SECUCODE"] != code + "." + market:
                    continue
                listed = (item.get("LISTING_DATE") or "")[:10]
                if listed and date.fromisoformat(listed) > today:
                    continue
                industry = (item.get("EM2016") or "未知").split("-")
                values[code] = {"sector": industry[min(len(industry) - 1, 1)] or "未知", "listed": listed}
        # Feed includes old listings; active membership is checked against traded quotes.
        if len(values) < 2500 or sum(len(p["data"]) for p in pages) != int(first["count"]):
            raise ValueError("股票名录不完整")
        _METADATA, _METADATA_DATE = values, today
        return values


def _local_metadata():
    if _METADATA:
        return _METADATA
    try:
        seed = json.loads(_SEED.read_text(encoding="utf-8"))
        return {r["code"]: {"sector": r["sector"], "listed": r.get("listed", "")} for r in seed["rows"]}
    except _ERRORS:
        return {}


def _number(x):
    value = float(x)
    if not math.isfinite(value):
        raise ValueError("非有限行情值")
    return value


def _valid_ohlc(o, h, l, c):
    return 0 < l <= min(o, c) and max(o, c) <= h


def _row(line, metadata, requested):
    record = re.fullmatch(r'v_((?:sz|sh)[0-9]{6})="([^"]+)";?', line.strip())
    if not record or record[1] not in requested:
        return None
    fields = record[2].split("~")
    code = record[1][2:]
    if len(fields) < 62 or fields[2] != code or fields[61] != "GP-A":
        return None
    name = "".join(fields[1].split())
    o, h, l, p, prev, pct = (_number(fields[i]) for i in (5, 33, 34, 3, 4, 32))
    amount = _number(fields[35].split("/")[2])
    volume = _number(fields[36]) * 100
    if not name or not _valid_ohlc(o, h, l, p) or min(prev, volume, amount) <= 0:
        return None
    if abs((p / prev - 1) * 100 - pct) > 0.02:
        return None
    if not re.fullmatch(r"[0-9]{14}", fields[30]):
        return None
    stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S")
    if stamp.date() > datetime.now(_CN).date():
        return None
    meta = metadata.get(code, {})
    return dict(
        code=code,
        name=name,
        sector=meta.get("sector") or "未知",
        listed=meta.get("listed", ""),
        asof=stamp.isoformat(sep=" "),
        open=o,
        high=h,
        low=l,
        price=p,
        prev=prev,
        pct=pct,
        turnover=_number(fields[38]),
        amount=amount,
        volume=volume,
        st="ST" in name.upper(),
        ratio=_number(fields[49]) if fields[49] else None,
        limit_up=_number(fields[47] or 0),
        limit_down=_number(fields[48] or 0),
        cap=round(_number(fields[45] or 0) * 100_000_000),
        source="腾讯行情",
    )


def _batch(symbols, metadata):
    text = _get("https://qt.gtimg.cn/q=" + ",".join(symbols), "https://gu.qq.com/").decode("gb18030")
    requested = set(symbols)
    rows = {}
    for line in text.splitlines():
        try:
            row = _row(line, metadata, requested)
        except (ValueError, IndexError, OverflowError):
            continue
        if row:
            rows[row["code"]] = row
    return list(rows.values())


def _fetch(codes, metadata):
    symbols = list(dict.fromkeys(_symbol(code) for code in codes))
    rows, missing = [], 0
    batches = [symbols[i : i + _BATCH] for i in range(0, len(symbols), _BATCH)]
    with ThreadPoolExecutor(3) as pool:
        jobs = [pool.submit(_batch, b, metadata) for b in batches]
        for job in jobs:
            try:
                quotes_in_batch = job.result()
            except _ERRORS:
                quotes_in_batch = []
            if not quotes_in_batch:
                missing += 1
            rows.extend(quotes_in_batch)
    if not rows:
        raise RuntimeError("未获取到有效成交行情，可能是停牌、尚未成交或数据源不可用")
    return rows, missing


def quotes(codes: list[str]) -> list[dict]:
    """Return only valid observations. Treat absent symbols as unknown, not unchanged."""
    if not codes:
        return []
    return _fetch(codes, _local_metadata())[0]


def snapshot() -> dict:
    """Never use seed prices as a successful market refresh."""
    fallback = False
    try:
        metadata = _metadata()
    except _ERRORS as error:
        metadata = _local_metadata()
        if not metadata:
            raise RuntimeError("主板股票名录获取失败") from error
        fallback = True
    rows, missing = _fetch(sorted(metadata), metadata)
    day = Counter(r["asof"][:10] for r in rows).most_common(1)[0][0]
    current = [r for r in rows if r["asof"][:10] == day]
    asof = max(r["asof"] for r in current)
    info = [f"沪深主板有成交 {len(current)} 只"]
    if fallback:
        info.append("沿用本地名录，可能遗漏新股")
    if missing:
        info.append(f"缺失 {missing} 批行情")
    if len(rows) != len(current):
        info.append(f"已排除 {len(rows) - len(current)} 条异日数据")
    partial = fallback or bool(missing) or len(current) < 2500
    if len(current) < 2500:
        info.append("仅部分覆盖")
    # An intraday-capable feed may be delayed. Gate live use on each symbol's clock.
    live = not partial and (
        0 <= (datetime.now(_CN).replace(tzinfo=None) - datetime.fromisoformat(asof)).total_seconds() <= 180
    )
    from benchmarks import indices

    return dict(
        source="腾讯行情 · 东方财富行业",
        indices=indices(),
        asof=asof,
        rows=current,
        coverage=" · ".join(info),
        realtime=live,
        partial=partial,
    )


def _bars(rows, days, qq=False):
    result = {}
    for row in rows:
        values = row if qq else row.split(",")
        day = date.fromisoformat(values[0])
        if day > datetime.now(_CN).date():
            continue
        o, c, h, l, lots = map(_number, values[1:6])
        amount = round(_number(values[8]) * 10_000, 2) if qq else _number(values[6])
        if _valid_ohlc(o, h, l, c) and lots > 0 and amount > 0:
            result[day] = dict(
                date=day.isoformat(),
                open=o,
                high=h,
                low=l,
                close=c,
                volume=round(lots * 100),
                amount=amount,
                source="腾讯行情" if qq else "东方财富",
                adjust="前复权",
            )
    if not result:
        raise ValueError("未取得有效复权日线")
    return [result[day] for day in sorted(result)[-days:]]


def history(code: str, days: int = 120) -> list[dict]:
    """Forward-adjusted daily bars, up to 640, oldest first. No mixing vendors."""
    symbol = _symbol(code)
    if type(days) is not int or not 1 <= days <= 640:
        raise ValueError("日线条数应在 1 至 640 之间")
    market = int(symbol.startswith("sh"))
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get?"
        f"secid={market}.{code}&klt=101&fqt=1&fields1=f1,f2,f3,f4,f5,f6"
        "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
        f"&end=20500101&lmt={days}"
    )
    try:
        data = json.loads(_get(url, "https://quote.eastmoney.com/"))["data"]
        if data["code"] == code and int(data["market"]) == market:
            return _bars(data["klines"], days)
    except _ERRORS:
        pass
    try:
        url = f"https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get?param={symbol},day,,,{days},qfq"
        data = json.loads(_get(url, "https://gu.qq.com/"))["data"][symbol]
        return _bars(data["qfqday"], days, qq=True)
    except _ERRORS as error:
        raise RuntimeError(f"{code} 暂无可核验的前复权日线") from error
