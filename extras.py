"""Latest disclosed cumulative financial statements, for reading, not point-in-time tests."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from urllib.parse import urlencode

from market import _CN, _ERRORS, _get, _number, _symbol


def _report(symbol, cashflow):
    date_key = "REPORT_DATE" if cashflow else "REPORTDATE"
    cols = (
        "NETCASH_OPERATE"
        if cashflow
        else "TOTAL_OPERATE_INCOME,PARENT_NETPROFIT,SJLTZ,WEIGHTAVG_ROE,UPDATE_DATE,YSTZ"
    )
    params = dict(
        reportName="RPT_DMSK_FN_CASHFLOW" if cashflow else "RPT_LICO_FN_CPD",
        columns=f"SECUCODE,NOTICE_DATE,{date_key},{cols}",
        pageNumber=1,
        pageSize=16,
        sortColumns=date_key,
        sortTypes=-1,
        source="WEB",
        client="WEB",
        filter=f'(SECUCODE="{symbol}")',
    )
    raw = _get(
        "https://datacenter-web.eastmoney.com/api/data/v1/get?" + urlencode(params),
        "https://data.eastmoney.com/",
    )
    return json.loads(raw)["result"]["data"]


def _num(x):
    try:
        return _number(x)
    except (TypeError, ValueError, OverflowError):
        return None


def _published(rows, symbol, date_key, today):
    reports = {}
    for row in rows:
        if row.get("SECUCODE") != symbol:
            continue
        try:
            period = date.fromisoformat(row[date_key][:10])
            release = date.fromisoformat(row["NOTICE_DATE"][:10])
            revised = date.fromisoformat((row.get("UPDATE_DATE") or row["NOTICE_DATE"])[:10])
        except (KeyError, TypeError, ValueError):
            continue
        if period > release or max(release, revised) > today:
            continue
        if period not in reports or reports[period][0] < max(release, revised):
            reports[period] = max(release, revised), row
    return reports


def fundamentals(code: str) -> list[dict]:
    """Latest 12 published periods, newest first. Currency CNY, growth and ROE in %."""
    symbol = code + "." + _symbol(code)[:2].upper()
    today = datetime.now(_CN).date()
    with ThreadPoolExecutor(2) as pool:
        income = pool.submit(_report, symbol, False)
        flows = pool.submit(_report, symbol, True)
        try:
            main = _published(income.result(), symbol, "REPORTDATE", today)
        except _ERRORS as error:
            raise RuntimeError("业绩报表接口暂不可用") from error
        try:
            cash = _published(flows.result(), symbol, "REPORT_DATE", today)
        except _ERRORS:
            cash = {}
    result = []
    for period in sorted(main, reverse=True)[:12]:
        revised, row = main[period]
        cash_day, flow = cash.get(period, (None, {}))
        result.append(
            dict(
                date=period.isoformat(),
                revenue=_num(row.get("TOTAL_OPERATE_INCOME")),
                profit=_num(row.get("PARENT_NETPROFIT")),
                growth=_num(row.get("SJLTZ")),
                roe=_num(row.get("WEIGHTAVG_ROE")),
                cash=_num(flow.get("NETCASH_OPERATE")),
                revenue_growth=_num(row.get("YSTZ")),
                disclosed=row["NOTICE_DATE"][:10],
                updated=revised.isoformat(),
                cash_disclosed=cash_day.isoformat() if cash_day else None,
                source="东方财富 · 累计业绩报表",
            )
        )
    return result
