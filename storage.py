"""Local state. No broker credentials, no authentication tokens in the DB."""

import calendar
import csv
import io
import json
import math
import re
import sqlite3
import threading
import urllib.request
from datetime import date, datetime
from zoneinfo import ZoneInfo

CN = ZoneInfo("Asia/Shanghai")


def now():
    return datetime.now(CN).replace(tzinfo=None)


def timestamp():
    return now().strftime("%Y-%m-%d %H:%M:%S")


def checked_code(code):
    if not isinstance(code, str) or not re.fullmatch(r"(?:00|60)[0-9]{4}", code):
        raise ValueError("请输入 00 或 60 开头的六位主板股票代码")
    return code


def number(val, label, default=None):
    if val is None or val == "":
        return default
    try:
        v = float(val)
    except (ValueError, TypeError, OverflowError):
        raise ValueError(f"{label} 需要填写数字") from None
    if not (math.isfinite(v) and 0 < v < 1e11) or isinstance(val, bool):
        raise ValueError(f"{label} 须为有效正数")
    return v


_CALENDARS = {}
_CALENDAR_LOAD = threading.Lock()
_CALENDAR_URL = "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList?month="


def calendar_known(day: date) -> bool:
    """True only for a published built-in schedule or a complete validated exchange month."""
    return isinstance(day, date) and (day.year == 2026 or (day.year, day.month) in _CALENDARS)


def load_calendar(day: date) -> bool:
    """Fetch one exchange month. Only publish fully verified responses, never cache failures."""
    if not isinstance(day, date) or not 1990 <= day.year <= 2099:
        return False
    key = (day.year, day.month)
    with _CALENDAR_LOAD:
        if key in _CALENDARS:
            return True
        try:
            month = f"{day.year:04d}-{day.month:02d}"
            req = urllib.request.Request(
                _CALENDAR_URL + month,
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.szse.cn/"},
            )
            with urllib.request.urlopen(req, timeout=5) as response:
                raw = response.read(65_537)
            if len(raw) > 65_536:
                return False
            rows = json.loads(raw)["data"]
            count = calendar.monthrange(*key)[1]
            if not isinstance(rows, list) or len(rows) != count:
                return False
            dates, opened = set(), set()
            for item in rows:
                stamp, status = item["jyrq"], item["jybz"]
                stamp_day = date.fromisoformat(stamp)
                if (
                    stamp_day.isoformat() != stamp
                    or (stamp_day.year, stamp_day.month) != key
                    or stamp_day.day in dates
                    or status not in ("0", "1")
                ):
                    return False
                # SZSE numbers Sunday as 1 and Saturday as 7.
                if "zrxh" in item and item["zrxh"] != (stamp_day.weekday() + 1) % 7 + 1:
                    return False
                dates.add(stamp_day.day)
                if status == "1":
                    if stamp_day.weekday() >= 5:
                        return False
                    opened.add(stamp_day.day)
            if dates != set(range(1, count + 1)) or not 10 <= len(opened) <= 23:
                return False
        except Exception:
            # Calendar outages must not interrupt quote monitoring. The scheduler controls retries.
            return False
        _CALENDARS[key] = frozenset(opened)
        return True


# 2026 schedule published at https://www.sse.com.cn/disclosure/dealinstruc/closed/
def trading_day(day):
    if day.weekday() >= 5:
        return False
    md = day.month * 100 + day.day
    if day.year == 2026:
        return not any(
            a <= md <= b
            for a, b in (
                (101, 103),
                (215, 223),
                (404, 406),
                (501, 505),
                (619, 621),
                (925, 927),
                (1001, 1007),
            )
        )
    opened = _CALENDARS.get((day.year, day.month))
    # Weekday fallback remains unverified. Intraday activity also requires a same-day quote.
    return day.day in opened if opened is not None else True


def in_session(t):
    return trading_day(t) and (
        "09:30" <= t.strftime("%H:%M") < "11:30" or "13:00" <= t.strftime("%H:%M") < "15:00"
    )


def fresh(row, at=None):
    t = at or now()
    try:
        ts = datetime.strptime(row["asof"], "%Y-%m-%d %H:%M:%S")
        return (
            in_session(t)
            and in_session(ts)
            and 0 <= (t - ts).total_seconds() <= 180
            and all(math.isfinite(row[k]) and row[k] > 0 for k in ("price", "amount", "open"))
            and not row.get("halted")
            and not row.get("suspended")
        )
    except (TypeError, KeyError, ValueError):
        return False


class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=8)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS book(code TEXT PRIMARY KEY, content TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS journal(id INTEGER PRIMARY KEY, time TEXT, code TEXT, note TEXT, price REAL);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, time TEXT, tag TEXT UNIQUE,
            content TEXT, delivery TEXT);
        """)
        columns = {r["name"] for r in self.db.execute("PRAGMA table_info(events)")}
        if "observed" not in columns:
            self.db.execute("ALTER TABLE events ADD COLUMN observed TEXT NOT NULL DEFAULT ''")
        if "attempts" not in columns:
            self.db.execute("ALTER TABLE events ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")

    def settings(self):
        with self.lock:
            saved = {r["key"]: json.loads(r["value"]) for r in self.db.execute("SELECT * FROM settings")}
        return {"capital": None, "push": False, "briefs": True, "radar": False, "ai": True, **saved}

    def configure(self, data):
        updated = {}
        if "capital" in data:
            updated["capital"] = number(data["capital"], "账户权益")
        for field in ["push", "briefs", "radar", "ai"]:
            if field in data:
                if not isinstance(data[field], bool):
                    raise ValueError("开关格式不正确")
                updated[field] = data[field]
        with self.lock, self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO settings VALUES (?,?)",
                [(k, json.dumps(v)) for k, v in updated.items()],
            )
        return self.settings()

    def book(self):
        with self.lock:
            return {
                r["code"]: json.loads(r["content"])
                for r in self.db.execute("SELECT * FROM book ORDER BY rowid DESC")
            }

    def upsert(self, data):
        code = checked_code(data.get("code"))
        with self.lock, self.db:
            old = self.book().get(code, {})
            d = {**old, **data}
            v = {
                "code": code,
                "name": str(d.get("name") or code)[:24],
                "note": str(d.get("note") or "").strip()[:500],
                "updated": timestamp(),
            }
            for key, label in [
                ("entry", "观察价"),
                ("stop", "失效价"),
                ("target", "目标价"),
                ("cost", "持仓成本"),
                ("shares", "股数"),
                ("above", "上穿提醒"),
                ("below", "下破提醒"),
            ]:
                v[key] = number(d.get(key), label)
            if bool(v["shares"]) != bool(v["cost"]) or (v["shares"] and v["shares"] % 1):
                raise ValueError("持仓成本与整数股数须一起填写或一起清空")
            if v["shares"]:
                v["shares"] = int(v["shares"])
            if v["above"] and v["below"] and v["above"] <= v["below"]:
                raise ValueError("上沿应高于下沿")
            anchor = v["entry"] or v["cost"]
            if v["stop"] and v["target"] and v["target"] <= v["stop"]:
                raise ValueError("目标价应高于失效价")
            if v["entry"] and (
                (v["target"] and v["target"] <= anchor) or (v["stop"] and v["stop"] >= anchor)
            ):
                raise ValueError("计划价需位于失效价与目标价之间")
            self.db.execute(
                "INSERT INTO book VALUES (?,?) ON CONFLICT(code) DO UPDATE SET content=excluded.content",
                (code, json.dumps(v, ensure_ascii=False)),
            )
        return v

    def remove(self, code):
        with self.lock, self.db:
            self.db.execute("DELETE FROM book WHERE code=?", (checked_code(code),))

    def log(self, code, note, price=None):
        note = str(note or "").strip()
        if not note or len(note) > 1500:
            raise ValueError("复盘内容应在 1 到 1500 字之间")
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO journal(time,code,note,price) VALUES (?,?,?,?)",
                (timestamp(), checked_code(code) if code else "", note, price),
            )

    def journal(self):
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM journal ORDER BY id DESC LIMIT 200")]

    def record(self, tag, card, delivery="本地"):
        with self.lock, self.db:
            return (
                self.db.execute(
                    "INSERT OR IGNORE INTO events(time,tag,content,delivery) VALUES(?,?,?,?)",
                    (timestamp(), tag, json.dumps(card, ensure_ascii=False), delivery),
                ).rowcount
                == 1
            )

    def recorded(self, tag):
        with self.lock:
            return self.db.execute("SELECT 1 FROM events WHERE tag=?", (tag,)).fetchone() is not None

    def claim(self, tag, message, enabled, connected, observed=""):
        """Reserve a send atomically. Retries require a newer matching quote on the same day."""
        content = json.dumps(message, ensure_ascii=False)
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            old = self.db.execute("SELECT * FROM events WHERE tag=?", (tag,)).fetchone()
            if old is not None:
                if not (
                    enabled
                    and connected
                    and observed
                    and old["observed"]
                    and observed[:10] == old["observed"][:10]
                    and observed > old["observed"]
                    and old["delivery"] in ("飞书未连接", "飞书发送失败")
                    and old["attempts"] < 2
                ):
                    return 0
                # A market radar slot can rotate to another symbol before it is sent.
                # Never retry a former alert under the same ID with a different action.
                if json.loads(old["content"]).get("actions") != message.get("actions"):
                    return 0
                attempts = old["attempts"] + 1
                self.db.execute(
                    """
                    UPDATE events SET time=?,content=?,delivery='发送中',observed=?,attempts=? WHERE tag=?
                """,
                    (timestamp(), content, observed, attempts, tag),
                )
                return attempts
            attempts = int(bool(enabled and connected))
            delivery = "发送中" if attempts else ("飞书未连接" if enabled else "仅本地")
            self.db.execute(
                """
                INSERT INTO events(time,tag,content,delivery,observed,attempts) VALUES (?,?,?,?,?,?)
            """,
                (timestamp(), tag, content, delivery, observed, attempts),
            )
            return attempts

    def set_delivery(self, tag, result):
        with self.lock, self.db:
            self.db.execute("UPDATE events SET delivery=? WHERE tag=?", (result, tag))

    def events(self):
        with self.lock:
            return [
                {**dict(r), "content": json.loads(r["content"])}
                for r in self.db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 100")
            ]

    def export(self):
        output = io.StringIO()
        fields = ["code", "name", "cost", "shares", "entry", "stop", "target", "above", "below", "note"]
        writer = csv.writer(output)
        writer.writerow(fields)
        for row in self.book().values():

            def cell(value):
                if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                    return "'" + value
                return value

            writer.writerow([cell(row[k]) for k in fields])
        return "\ufeff" + output.getvalue()

    def import_csv(self, text, names):
        if not isinstance(text, str):
            raise ValueError("需要 CSV 文本")
        fields = {
            "证券代码": "code",
            "股票代码": "code",
            "代码": "code",
            "持仓成本": "cost",
            "成本价": "cost",
            "成本": "cost",
            "股数": "shares",
            "持仓数量": "shares",
            "股票余额": "shares",
            "证券数量": "shares",
            "备注": "note",
            "计划价": "entry",
            "失效价": "stop",
            "目标价": "target",
            "提醒上沿": "above",
            "提醒下沿": "below",
        }
        reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
        rows = []
        seen = set()
        for line, record in enumerate(reader, 2):
            d = {fields.get(k.strip(), k.strip()): str(v or "").strip() for k, v in record.items() if k}
            code = d.get("code", "").strip("'").zfill(6)
            if code not in names or code in seen:
                raise ValueError(f"第 {line} 行代码重复或不在当前主板行情池")
            if not ("cost" in d and "shares" in d):
                raise ValueError("需要 code、cost、shares 三列，支持证券代码、成本价、持仓数量")
            seen.add(code)
            rows.append({**d, "code": code, "name": names[code]})
        if not rows or len(rows) > 500:
            raise ValueError("请导入 1 至 500 行数据")
        # Prepare all rows first. A malformed line must not modify the original book.
        test = Store(":memory:")
        try:
            with self.lock, self.db:
                previous = self.book()
                prepared = [test.upsert({**previous.get(r["code"], {}), **r}) for r in rows]
                self.db.executemany(
                    "INSERT OR REPLACE INTO book VALUES (?,?)",
                    [(v["code"], json.dumps(v, ensure_ascii=False)) for v in prepared],
                )
        finally:
            test.db.close()
        return len(rows)
