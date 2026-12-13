"""Market state, price checks and personal monitoring. No order or broker interface."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import re
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import extras
import fable
import market
from research_data import Closes
import strategy
from storage import (
    calendar_known,
    load_calendar,
    Store,
    checked_code,
    fresh,
    in_session,
    now,
    timestamp,
    trading_day,
)

ROOT = Path(__file__).resolve().parent
LABELS = {"strong": "热点追强", "pullback": "强势回踩"}


def read(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return default


def save(path, obj):
    temp = path.with_suffix(f".{threading.get_ident()}.tmp")
    temp.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False), encoding="utf8")
    temp.replace(path)


def card(title, body, buttons=(), color="blue", *, layout=None):
    return {
        "title": title,
        "body": body,
        "color": color,
        "actions": [{"label": label, "text": text} for label, text in buttons],
        **({"layout": layout} if layout else {}),
    }


def snapshot_fields(row):
    """Freeze public values for display, without copying the notebook or raw provider row."""
    return {
        k: row[k]
        for k in ("code", "name", "price", "pct", "sector", "asof", "low", "high", "amount")
        if k in row
    }


def pick_fields(row, match):
    return {
        **snapshot_fields(row),
        **{k: match.get(k, "") for k in ("kind", "confirmed", "reason", "watch", "invalid")},
    }


def normalize(rows):
    return {
        r["code"]: r
        for r in rows
        if re.fullmatch(r"(?:00|60)\d{4}", r.get("code", "")) and r.get("price", 0) > 0
    }


def fetch_notices(code):
    url = (
        "https://np-anotice-stock.eastmoney.com/api/security/ann?"
        "sr=-1&page_size=15&page_index=1&ann_type=A&stock_list=" + checked_code(code)
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=6) as res:
        data = json.loads(res.read(1000000))["data"]["list"]
    items = []
    for item in data:
        article = item.get("art_code", "")
        if not re.fullmatch(r"AN\d+", article) or not any(
            x.get("stock_code") == code for x in item.get("codes", [])
        ):
            continue
        title = item["title"]
        m = re.search(
            "立案|减持|解禁|风险提示|预亏|诉讼|质押|冻结|处罚|退市|停牌|问询|亏损|异常波动", title
        )
        items.append(
            {
                "date": item["notice_date"][:10],
                "title": title,
                "flag": m.group(0) if m else "",
                "url": f"https://data.eastmoney.com/notices/detail/{code}/{article}.html",
            }
        )
    return {"items": items, "time": timestamp(), "error": ""}


class Engine:
    def __init__(self, home, snapshot=None):
        self.home = Path(home)
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.store = Store(self.home / "gutan.sqlite3")
        self.lock = threading.RLock()
        self.busy = False
        self.error = ""
        self.checked = ""
        self.revision = 0
        self.bot = None
        self.status_text = "未连接"
        self.histories = {}
        self.last_refresh = 0
        self.hot = {}
        self.last_alert = 0
        self.last_announcement = 0
        self.degraded = False
        self.confirming = False
        self.confirm_note = ""
        self._last_confirm = None
        self._failed_history = {}
        self._failed_fundamentals = {}
        self._coverage_lost = False
        self.network_off = os.getenv("GUTAN_OFFLINE") == "1"
        self.fable = fable.Client()
        self.closes = Closes(self.home)
        self._daily_locks = [threading.Lock() for _ in range(13)]
        if snapshot is None:
            snapshot = read(self.home / "quotes.json") or read(ROOT / "data/seed.json", {})
        if snapshot is not None and "indices" not in snapshot:
            snapshot = {**snapshot, "indices": read(ROOT / "data/indices.json", [])}
        self._apply(snapshot or {})
        self.origin = "已存快照" if self.rows else "等待行情"

    def _apply(self, snap):
        rows = normalize(snap.get("rows", []))
        meta = {k: snap.get(k, "") for k in ("asof", "source", "realtime", "coverage", "partial")}
        analysis = (
            strategy.analyze(list(rows.values()), meta["asof"], dict(self.histories))
            if rows
            else {
                "stats": {"up": 0, "down": 0, "flat": 0, "amount": 0, "median": 0, "eligible": 0},
                "sectors": [],
                "picks": [],
            }
        )
        with self.lock:
            self.rows, self.meta, self.analysis = rows, meta, analysis
            self.indices = [
                x
                for x in snap.get("indices", [])
                if x.get("asof", "")[:10] == meta["asof"][:10]
                and not self._out_of_sync(x["asof"], meta["asof"])
            ]
            self.hot = {
                c: q for c, q in self.hot.items() if q["asof"] > rows.get(c, {}).get("asof", meta["asof"])
            }
            self.confirm_note = ""
            self.revision += 1
        if not self.network_off:
            self.closes.observe(meta, analysis)

    def session(self):
        t = now()
        if not self.rows:
            return "暂无数据"
        if not in_session(t):
            return "午间休市" if trading_day(t) and "11:30" <= t.strftime("%H:%M") < "13:00" else "休市快照"
        if self.origin != "在线更新" or self.error or not self.meta["realtime"]:
            return "待核验"
        if not fresh({"asof": self.meta["asof"], "price": 1, "open": 1, "amount": 1}, t):
            return "行情延迟"
        return "盘中快照"

    def state(self, full=True):
        bot = (
            self.bot.status()
            if self.bot
            else {"enabled": False, "connected": False, "detail": self.status_text}
        )
        with self.lock:
            meta = {
                **self.meta,
                "session": self.session(),
                "origin": self.origin,
                "busy": self.busy,
                "error": self.error,
                "checked": self.checked,
                "offline": self.network_off,
                "now": timestamp(),
            }
            data = {
                "meta": meta,
                "revision": self.revision,
                "bot": bot,
                "confirming": self.confirming,
                "confirm_note": self.confirm_note,
                "settings": self.store.settings(),
                "book": self.store.book(),
                "events": self.store.events(),
                "journal": self.store.journal(),
                "hot": dict(self.hot),
            }
            if full:
                data.update({"rows": list(self.rows.values()), "indices": self.indices, **self.analysis})
        return data

    def refresh(self, block=False):
        with self.lock:
            if self.network_off:
                self.error = "离线模式已打开"
                return False
            if self.busy or time.monotonic() - self.last_refresh < 60 and self.last_refresh:
                return False
            self.busy = True
            self.last_refresh = time.monotonic()

        def fetch():
            try:
                snap = market.snapshot()
                if not snap.get("rows") or not snap.get("asof"):
                    raise ValueError("本次没有带时间的有效行情")
                if snap["asof"] < self.meta["asof"]:
                    raise ValueError("数据源返回了更早的时间，已保留原快照")
                self._apply(snap)
                self.origin = "在线更新"
                self.error = ""
                save(self.home / "quotes.json", snap)
            except Exception as exc:
                self.error = f"行情刷新未完成，保留原数据。{str(exc)[:95]}"
            finally:
                self.checked = timestamp()
                self.busy = False

        if block:
            fetch()
        else:
            threading.Thread(target=fetch, daemon=True).start()
        return True

    def row(self, code, quotes=False):
        checked_code(code)
        r = self.rows.get(code)
        if r is None:
            raise ValueError("本次行情没有该主板股票，可能停牌或数据不全")
        if quotes and self.hot.get(code, {}).get("asof", "") > r.get("asof", self.meta["asof"]):
            return self.hot[code]
        return r

    def history(self, code):
        self.row(code)
        with self._daily_locks[int(code) % len(self._daily_locks)]:
            path = self.home / (code + ".json")
            bars = self.histories.get(code) or read(path) or read(ROOT / f"data/daily/{code}.json", [])
            wanted = self.meta["asof"][:10]
            warning = ""
            needs = not bars or bars[-1]["date"] < wanted
            if (
                wanted == str(now().date())
                and (in_session(now()) or now().hour >= 15)
                and (
                    not path.exists()
                    or time.time() - path.stat().st_mtime > 300
                    and (in_session(now()) or datetime.fromtimestamp(path.stat().st_mtime).hour < 15)
                )
            ):
                needs = True
            if needs and not self.network_off and self._failed_history.get(code, 0) > time.monotonic():
                warning = "日线接口暂不可用"
            elif needs and not self.network_off:
                try:
                    data = market.history(code, days=240)
                    if data and (not bars or data[-1]["date"] >= bars[-1]["date"]):
                        bars = data
                        save(path, bars)
                        self._failed_history.pop(code, None)
                    else:
                        raise ValueError("日线响应为空或回退")
                except Exception:
                    self._failed_history[code] = time.monotonic() + 90
                    warning = "日线接口暂不可用"
            if bars:
                bars = [b for b in bars if b["date"] <= wanted]
            if bars and bars[-1]["date"] < wanted:
                warning = f"日线停在 {bars[-1]['date']}，仅供历史复盘"
            if not bars:
                warning = "暂无可用日线，无法确认形态"
            if bars:
                with self.lock:
                    if self.meta["asof"][:10] == wanted:
                        if warning:
                            self.histories.pop(code, None)
                        else:
                            self.histories[code] = bars
            return bars, warning

    def confirm(self):
        """Explicit, bounded candidate review. A replaced quote batch wins over any running job."""
        with self.lock:
            mark = time.monotonic()
            codes = tuple(p["code"] for p in self.analysis["picks"][:8])
            if (
                not codes
                or self.confirming
                or (self._last_confirm is not None and mark - self._last_confirm < 30)
            ):
                return False
            self.confirming = True
            self.confirm_note = "正在核验候选日线"
            self._last_confirm = mark
            batch, at = self.rows, self.meta["asof"]

        def load(code):
            try:
                bars, warning = self.history(code)
                return bars if bars and not warning else None
            except Exception:
                return None

        def worker():
            note = "日线核验暂不可用，请稍后重试"
            try:
                with ThreadPoolExecutor(max_workers=3, thread_name_prefix="daily") as pool:
                    checked = dict(zip(codes, pool.map(load, codes)))
                with self.lock:
                    if batch is not self.rows:
                        return
                    histories = dict(self.histories)
                for code, bars in checked.items():
                    if bars:
                        histories[code] = bars
                    else:
                        histories.pop(code, None)
                result = strategy.analyze(list(batch.values()), at, histories)
                with self.lock:
                    if batch is self.rows:
                        self.analysis = result
                        self.revision += 1
                        ready = sum(bool(b) for b in checked.values())
                        note = (
                            f"已获取 {ready}/{len(codes)} 只候选日线，未通过的已移出，替补股可能仍为初筛"
                            if ready
                            else "本次未取得可用日线，仅保留快照初筛"
                        )
            except Exception:
                pass
            finally:
                with self.lock:
                    self.confirm_note = note if batch is self.rows else "快照已更新，请按新名单重新核验"
                    self.confirming = False

        threading.Thread(target=worker, daemon=True, name="confirm").start()
        return True

    def detail(self, code):
        bars, warning = self.history(code)
        with self.lock:
            row = self.row(code, True)
            at = self.meta["asof"]
            batch = self.rows
        stamp = row.get("asof") or at
        if stamp[:10] != at[:10]:
            warning = "个股与板块行情跨日，暂不核验形态"
        elif stamp != at and self._out_of_sync(stamp, at):
            warning = "个股与板块时间相差超过三分钟，暂不核验形态"
        s = strategy.study(row, bars)
        picks = []
        if bars and not warning:
            # Replace only this symbol with its latest quote. Never display a stale breakout.
            universe = {**batch, code: row}
            res = strategy.analyze(list(universe.values()), max(at, stamp), {code: bars})
            picks = [p for p in res["picks"] if p["code"] == code]
        complete = bars
        if bars and bars[-1]["date"] == str(now().date()) and now().hour < 15:
            complete = bars[:-1]
        return {
            "row": row,
            "bars": bars,
            "warning": warning,
            "study": s,
            "picks": picks,
            "backtest": strategy.backtest(complete) if complete else [],
        }

    def replay(self, code, kind, days=5, fee=5, slip=5):
        import replay

        bars, warning = self.history(code)
        if bars and bars[-1]["date"] == str(now().date()) and now().hour < 15:
            bars = bars[:-1]
        if not bars:
            raise ValueError("没有完整日线可用于回放")
        report = replay.run(bars, kind, days, fee, slip)
        report.update({"start": bars[0]["date"], "end": bars[-1]["date"], "warning": warning})
        return report

    def notices(self, code):
        self.row(code)
        path = self.home / ("notice-" + code + ".json")
        old = read(path, {})
        if not self.network_off and (not old or time.time() - path.stat().st_mtime > 900):
            try:
                n = fetch_notices(code)
                save(path, n)
                return n
            except Exception:
                pass
        elif old and not self.network_off:
            return old
        return {**{"items": [], "time": ""}, **old, "error": "更新不可用，有缓存时仅显示历史公告"}

    def fundamentals(self, code):
        self.row(code)
        path = self.home / ("fundamentals-" + code + ".json")
        with self._daily_locks[int(code) % len(self._daily_locks)]:
            old = read(path, {})
            if old and 0 <= time.time() - path.stat().st_mtime < 86400:
                return old
            if not self.network_off and self._failed_fundamentals.get(code, 0) <= time.monotonic():
                try:
                    items = extras.fundamentals(code)
                    if not items:
                        raise ValueError("没有披露数据")
                    result = {"items": items, "time": timestamp(), "error": ""}
                    save(path, result)
                    self._failed_fundamentals.pop(code, None)
                    return result
                except Exception:
                    self._failed_fundamentals[code] = time.monotonic() + 90
            return {"items": [], "time": "", **old, "error": "财报更新不可用，有缓存时仅显示历史数据"}

    def publish(self, tag, message, observed=""):
        enabled = self.store.settings()["push"]
        bot = self.bot
        connected = enabled and bot is not None and bot.status()["connected"]
        attempt = self.store.claim(tag, message, enabled, connected, observed)
        if not attempt:
            return
        try:
            dedup = hashlib.sha256(tag.encode()).hexdigest()[:32]
            sent = bot.send({**message, "_dedup": dedup})
        except Exception:
            sent = False
        failed = "飞书发送失败" if attempt < 2 else "飞书发送失败 · 已重试"
        self.store.set_delivery(tag, "飞书已提交" if sent else failed)

    @staticmethod
    def _out_of_sync(a, b):
        try:
            return abs((datetime.fromisoformat(a) - datetime.fromisoformat(b)).total_seconds()) > 180
        except (ValueError, TypeError):
            return True

    def _accept_quote(self, q, at):
        code = q["code"]
        with self.lock:
            current = self.rows.get(code, {})
            latest = max(current.get("asof", ""), self.hot.get(code, {}).get("asof", ""))
            if not fresh(q, at) or q["asof"] < latest:
                return None
            self.hot[code] = {**current, **q}
            return self.hot[code]

    def recheck(self, code, key="", threshold=None, original_day=""):
        checked_code(code)
        date = str(now().date())
        if original_day and original_day != date:
            return card(
                "原提醒已过期",
                f"{code} · {original_day} 的盘中条件仅限当日，需重新观察",
                [("查看快照", "分析 " + code)],
                "orange",
            )
        r = self.row(code, True)
        if not in_session(now()):
            return card(
                "休市 · 无法确认",
                f"{r['name']} {code}\n行情时间 {r.get('asof') or self.meta['asof']}\n仅有历史快照，盘中才能重新核验",
                [("查看快照", "分析 " + code)],
                "orange",
            )
        if self.network_off:
            return card("离线 · 无法确认", "没有联网获取新报价", "", "orange")
        try:
            q = max((x for x in market.quotes([code]) if x["code"] == code), key=lambda x: x["asof"])
            new = self._accept_quote(q, now())
            if not new:
                raise ValueError("报价延迟或倒退")
        except Exception:
            return card(
                "行情延迟 · 无法确认", "未获得三分钟内有成交的有效报价，请在行情终端核对", (), "orange"
            )
        body = f"{new['name']} {code} · {q['price']:.2f} 元\n行情时间 {q['asof']}"
        buttons = [("查看分析", "分析 " + code)]
        if key in LABELS:
            with self.lock:
                at = self.meta["asof"]
                universe = {**self.rows, code: new}
                history = self.histories.get(code)
                partial = self.meta.get("partial")
            if (
                partial
                or not fresh({"asof": at, "price": 1, "open": 1, "amount": 1}, now())
                or self._out_of_sync(at, q["asof"])
            ):
                return card("板块行情延迟 · 无法确认", body + "\n请刷新市场快照后核验", buttons, "orange")
            # Recompute the sector including this quote. A lower display rank is not a failed condition.
            result = strategy.analyze(list(universe.values()), max(at, q["asof"]))
            sector = next((s for s in result["sectors"] if s["name"] == new.get("sector")), None)
            day = datetime.fromisoformat(q["asof"]).date()
            match = (
                None
                if strategy._eligible(new, day, None)
                else strategy._candidate(new, day, sector, history)
            )
            if not match or match["kind"] != key:
                return card("已失效", body + "\n已不满足" + LABELS[key] + "条件", buttons, "orange")
            if threshold == 1 and not match["confirmed"]:
                return card("日线不足 · 无法确认", body + "\n" + match["reason"], buttons, "orange")
            label = "仍满足" if match["confirmed"] else "仍满足初筛"
            return card(label, body + "\n" + match["reason"] + "\n" + match["invalid"], buttons)
        if key in ("above", "below", "stop", "target") and threshold:
            plan = self.store.book().get(code, {})
            if plan.get(key) != threshold:
                return card("提醒条件已修改", body + "\n请按最新计划核对", buttons, "orange")
            above = key in ("above", "target")
            ok = q["price"] >= threshold if above else q["price"] <= threshold
            return card(
                "仍满足" if ok else "已失效",
                body + f"\n条件 {'≥' if above else '≤'} {threshold:g} 元",
                buttons,
                "blue" if ok else "orange",
            )
        return card(
            "最新报价", body + f"\n涨跌幅 {q['pct']:+.2f}%\n本次核验价格，板块与日线以各自时间为准", buttons
        )

    def evaluate(self, quotes, at=None):
        live = at is None
        at = at or now()
        day = str(at.date())
        plans = self.store.book()
        valid = 0
        latest = {}
        for q in quotes:
            if q.get("code") in plans and fresh(q, at):
                if q["asof"] >= latest.get(q["code"], {}).get("asof", ""):
                    latest[q["code"]] = q
        for c, q in latest.items():
            if not self._accept_quote(q, now() if live else at):
                continue
            valid += 1
            p = plans[c]
            for k, label in [
                ("stop", "计划失效价"),
                ("below", "价格下沿"),
                ("target", "目标参考价"),
                ("above", "价格上沿"),
            ]:
                level = p.get(k)
                under = k in ("stop", "below")
                if level and (q["price"] <= level if under else q["price"] >= level):
                    if live and (not fresh(q, now()) or self.store.book().get(c, {}).get(k) != level):
                        continue
                    body = (
                        f"{q['name']} {c} · {q['price']:.2f} 元\n条件 {'≤' if under else '≥'} {level:g} 元\n"
                        f"行情时间 {q['asof']} · 当日有效\n仅表示报价满足条件，请复核成交可能性"
                    )
                    self.publish(
                        f"{day}:{c}:{k}:{level}",
                        card(
                            f"{label} · 已触发",
                            body,
                            [("现在还成立吗？", f"核验 {c} {k} {level} {day}"), ("查看分析", "分析 " + c)],
                            "red" if under else "blue",
                            layout={
                                "kind": "threshold",
                                "stock": snapshot_fields(q),
                                "label": label,
                                "under": under,
                                "level": level,
                            },
                        ),
                        observed=q["asof"],
                    )
        return valid

    def watch_cycle(self, t):
        plans = self.store.book()
        codes = list(plans)
        if not codes:
            return
        try:
            quotes = market.quotes(codes)
        except Exception:
            quotes = []
        valid = self.evaluate(quotes)
        if not in_session(now()):
            return
        if valid < len(codes) and not self.degraded:
            self.degraded = True
            self.publish(
                f"{t.date()}-lost-{t.hour}",
                card(
                    "监控不完整",
                    f"{len(codes)} 只自选中仅 {valid} 只取得有效报价。可能停牌或数据延迟，缺失的股票已暂停判断",
                    (),
                    "orange",
                ),
            )
        elif valid == len(codes) and self.degraded:
            self.degraded = False
            self.publish(f"{t.date()}-ok-{t.hour}", card("自选行情恢复", f"已获得 {valid} 只有效报价"))

    def review_announcements(self, t):
        for code in list(self.store.book()):
            if code not in self.rows:
                continue
            result = self.notices(code)
            if result.get("error"):
                continue
            for art in result["items"]:
                if art["flag"] and art["date"] == str(t.date()):
                    self.publish(
                        art["url"],
                        card(
                            "持仓 / 自选公告 · " + art["flag"],
                            art["title"] + "\n" + art["url"] + "\n仅按标题筛选，请阅读原公告",
                            [("解读公告", "公告 " + code)],
                            "orange",
                            layout={
                                "kind": "sources",
                                "code": code,
                                "sources": [art],
                                "stamp": art["date"],
                                "warning": "仅按标题筛选，请阅读原公告",
                            },
                        ),
                    )
            time.sleep(0.3)

    def _cutoff_ready(self, t, threshold):
        stamp = self.meta["asof"]
        return not self.meta.get("partial") and stamp[:10] == str(t.date()) and stamp[11:16] >= threshold

    def _ensure_coverage(self, t):
        """Retry noon and close until the data arrive. Submitting a request is not success."""
        hm = t.strftime("%H:%M")
        if in_session(t):
            if (self.busy or not self.checked) and (
                not self.last_refresh or time.monotonic() - self.last_refresh < 360
            ):
                return
            # A five-minute scheduled scan is not itself an outage at the three-minute freshness gate.
            at = self.meta["asof"]
            try:
                delay = (t - datetime.fromisoformat(at)).total_seconds()
            except ValueError:
                delay = float("inf")
            lost = bool(
                self.busy
                or self.error
                or self.meta.get("partial")
                or delay > 360
                or delay < 0
                or (not self.meta["realtime"] and self.origin == "在线更新")
            )
        else:
            if "11:30" <= hm < "12:10":
                target, due = "11:30", "11:35"
            elif "15:00" <= hm < "16:30" or "20:30" <= hm < "21:30":
                target, due = "15:00", "15:30"
            else:
                return
            lost = not self._cutoff_ready(t, target)
            if lost:
                self.refresh()  # refresh() already debounces requests and serializes workers.
                if hm < due:
                    return
        if lost and not self._coverage_lost:
            self._coverage_lost = True
            self.publish(
                f"{t.date()}:market-lost:{t.hour}",
                card(
                    "市场行情延迟或覆盖不足",
                    f"最近快照 {self.meta['asof'] or '暂无'}。市场候选或简报可能缺失，请核对行情源。",
                    (),
                    "orange",
                ),
            )
        elif not lost and self._coverage_lost:
            self._coverage_lost = False
            self.publish(
                f"{t.date()}:market-ok:{t.hour}", card("市场行情恢复", "最新快照 " + self.meta["asof"])
            )

    def morning_ready(self, t):
        from datetime import timedelta

        if not calendar_known(t) or self.meta.get("partial"):
            return False
        for gap in range(1, 15):
            day = t.date() - timedelta(days=gap)
            if not calendar_known(day):
                return False
            if trading_day(day):
                return self._cutoff_ready(datetime.combine(day, t.time()), "15:00")
        return False

    def _brief(self, tag, title, cmd, window):
        # A restart within the delivery window must not pay for an already recorded report.
        if self.store.recorded(tag) or not self.store.settings()["briefs"]:
            return
        message = self.handle(cmd, brief=window)
        if self.store.settings()["briefs"]:
            self.publish(tag, {**message, "title": title})

    def run(self):
        if self.network_off:
            return
        daily = set()
        last_radar = 0
        retry_calendar = 0
        while True:
            t = now()
            hm = t.strftime("%H:%M")
            mark = time.monotonic()
            try:
                if not calendar_known(t) and mark >= retry_calendar:
                    retry_calendar = mark + 900
                    if load_calendar(t.date()):
                        from datetime import timedelta

                        prior = t.date() - timedelta(days=14)
                        if not calendar_known(prior):
                            load_calendar(prior)
                if trading_day(t):
                    if in_session(t):
                        if mark - self.last_refresh >= 300 or not self.last_refresh:
                            self.refresh()
                        if mark - self.last_alert >= 60 or not self.last_alert:
                            self.last_alert = mark
                            self.watch_cycle(t)
                        opts = self.store.settings()
                        if (
                            opts["radar"]
                            and self.session() == "盘中快照"
                            and self.revision != last_radar
                            and hm >= "09:40"
                        ):
                            last_radar = self.revision
                            for kind in LABELS:
                                match = next(
                                    (
                                        p
                                        for p in self.analysis["picks"]
                                        if p["kind"] == kind and fresh(self.rows.get(p["code"], {}))
                                    ),
                                    None,
                                )
                                if match:
                                    c = match["code"]
                                    r = self.rows[c]
                                    if (
                                        r.get("asof") != match.get("asof")
                                        or self.hot.get(c, {}).get("asof", "") > r["asof"]
                                    ):
                                        continue
                                    status = "日线已核验" if match["confirmed"] else "初筛"
                                    action = f"核验 {c} {kind} {int(match['confirmed'])} {t.date()}"
                                    self.publish(
                                        f"{t.date()}:{kind}:{t.hour}",
                                        card(
                                            LABELS[kind] + " · " + status,
                                            f"{r['name']} {c} {r['pct']:+.2f}%\n"
                                            f"{r['asof']}\n{match['reason']}\n{match['invalid']}",
                                            [("现在还成立吗？", action), ("查看日线", "分析 " + c)],
                                            layout={"kind": "signal", "stock": pick_fields(r, match)},
                                        ),
                                        observed=r["asof"],
                                    )
                    self._ensure_coverage(t)
                    if self.store.settings()["briefs"] and self.rows:
                        for start, end, title, cmd in [
                            ("08:30", "09:20", "盘前观察 · 前次快照", "观察名单"),
                            ("11:35", "12:10", "午间简报", "市场"),
                            ("15:30", "16:30", "收盘复盘", "复盘"),
                            ("20:30", "21:30", "下个交易日观察", "观察名单"),
                        ]:
                            key = (t.date(), start)
                            if start <= hm < end and key not in daily:
                                if start != "08:30" and not self._cutoff_ready(
                                    t, "11:30" if start == "11:35" else "15:00"
                                ):
                                    continue
                                if start == "08:30" and not self.morning_ready(t):
                                    continue
                                # Do not let an analyst request block the next quote / alert cycle.
                                threading.Thread(
                                    target=self._brief,
                                    args=(f"{t.date()}:{start}", title, cmd, start),
                                    daemon=True,
                                    name="gutan-brief",
                                ).start()
                                daily.add(key)
                    if "08:00" <= hm < "22:00" and (
                        not self.last_announcement or mark - self.last_announcement >= 1800
                    ):
                        self.last_announcement = mark
                        threading.Thread(target=self.review_announcements, args=(t,), daemon=True).start()
            except Exception as exc:
                self.store.record(
                    "monitor:" + str(t)[:16], card("监控出现异常", type(exc).__name__, (), "orange")
                )
            time.sleep(10)

    def handle(self, text, *, brief=""):
        from assistant import answer
        from insights import split_query, enrich

        try:
            query, raw = split_query(str(text or "").strip()[:800])
            stamp = self.meta["asof"]
            message = answer(self, query)
            return message if raw else enrich(self, query, message, stamp, brief)
        except ValueError as exc:
            return card("请检查输入", str(exc), (), "orange")
        except Exception:
            return card("当前无法完成查询", "行情或数据服务不可用，请稍后再试", (), "orange")
