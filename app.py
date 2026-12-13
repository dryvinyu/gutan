"""股探 · A local-only dashboard and optional Feishu private bot."""

import argparse
import json
import socket
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from urllib.parse import urlsplit, parse_qs
import webbrowser

from engine import Engine, ROOT
from storage import checked_code, now
from strategy import simulate
from bot import Bot
import research
from simulation import Paper


class Handler(BaseHTTPRequestHandler):
    server_version = "GuTan/1"

    def log_message(self, *args):
        pass

    def reply(self, obj, status=200, kind="application/json", name=None):
        if isinstance(obj, bytes):
            content = obj
        else:
            content = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; connect-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
        )
        if name:
            self.send_header("Content-Disposition", 'attachment; filename="' + name + '"')
        self.end_headers()
        self.wfile.write(content)

    def process(self):
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        # A link opened from chat may carry cross-site navigation metadata.
        # Only the empty HTML shell is public. All data still require same-origin reads.
        landing = (
            self.command == "GET"
            and self.path == "/"
            and self.headers.get("Sec-Fetch-Dest", "document") == "document"
        )
        if (
            host not in {f"{ip}:{self.server.server_port}" for ip in ("127.0.0.1", "localhost")}
            or (origin and origin != "http://" + host)
            or (not landing and self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"))
        ):
            return self.reply({"error": "只允许本机同源访问"}, 403)
        p = urlsplit(self.path)
        e = self.server.engine
        store = e.store
        paper = self.server.paper
        if self.command == "GET":
            if p.path in ("/", "/app.js", "/charts.js", "/style.css", "/mark.svg"):
                path = ROOT / "static" / (p.path[1:] or "index.html")
                return self.reply(
                    path.read_bytes(),
                    200,
                    {
                        ".js": "text/javascript",
                        ".html": "text/html",
                        ".css": "text/css",
                        ".svg": "image/svg+xml",
                    }[path.suffix],
                )
            if p.path in ("/guide", "/feishu", "/strategy", "/replay"):
                return self.reply(
                    (
                        ROOT
                        / {
                            "/guide": "README.md",
                            "/feishu": "FEISHU.md",
                            "/strategy": "STRATEGY.md",
                            "/replay": "REPLAY.md",
                        }[p.path]
                    ).read_bytes(),
                    200,
                    "text/plain",
                )
            code = parse_qs(p.query).get("code", [""])[0]
            if p.path == "/api/state":
                rev = parse_qs(p.query).get("revision", [""])[0]
                with e.lock:
                    data = e.state(rev != str(e.revision))
                    data["paper"] = paper.state(e.rows, e.meta["asof"])
                data["model"] = os.environ.get("GUTAN_MODEL", "") if not e.network_off else ""
                data["fable"] = research.status(e)
                return self.reply(data)
            if p.path == "/api/detail":
                return self.reply(e.detail(code))
            if p.path == "/api/trend":
                r = e.row(code)
                if e.network_off:
                    raise ValueError("离线时无法载入分时行情")
                from intraday import trend

                try:
                    points = trend(code)
                    points = [v for v in points if v["time"][:10] == r["asof"][:10]]
                    if not points:
                        raise ValueError
                    return self.reply(points)
                except Exception:
                    raise ValueError("缺少同交易日分时数据，请改看日线")
            if p.path == "/api/fundamentals":
                return self.reply(e.fundamentals(code))
            if p.path == "/api/notices":
                return self.reply(e.notices(code))
            if p.path == "/api/book.csv":
                return self.reply(store.export().encode(), 200, "text/csv", "gutan-book.csv")
        if self.command == "POST":
            if (
                self.headers.get("Content-Type", "").split(";")[0] != "application/json"
                or self.headers.get("X-Gutan") != "local"
            ):
                return self.reply({"error": "请求未通过本地校验"}, 403)
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n < 1024 * 1024:
                raise ValueError("提交数据大小应小于 1MB")
            d = json.loads(self.rfile.read(n))
            if not isinstance(d, dict):
                raise ValueError("需要 JSON 对象")
            code = d.get("code", "")
            if p.path == "/api/chat":
                return self.reply(e.handle(d.get("text", "")))
            if p.path == "/api/replay":
                return self.reply(e.replay(code, d["kind"], d["days"], d["fee"], d["slip"]))
            if p.path == "/api/confirm":
                return self.reply({"started": e.confirm()})
            if p.path == "/api/refresh":
                return self.reply({"started": e.refresh()})
            if p.path == "/api/book":
                r = e.rows.get(code) or store.book().get(code)
                if not r:
                    raise ValueError("请检查代码，需属于本次行情池")
                return self.reply(store.upsert({**d, "name": r["name"]}))
            if p.path == "/api/remove":
                store.remove(code)
                return self.reply({"ok": True})
            if p.path == "/api/note":
                row = e.row(checked_code(code), True) if code else None
                store.log(code, d.get("note"), row["price"] if row else None)
                return self.reply({"ok": True})
            if p.path == "/api/settings":
                return self.reply(store.configure(d))
            if p.path == "/api/import":
                return self.reply(
                    {"count": store.import_csv(d["text"], {c: r["name"] for c, r in e.rows.items()})}
                )
            if p.path == "/api/paper":
                with e.lock:
                    if d.get("op") in ("buy", "sell") and "asof" in d:
                        r = e.row(code)
                        if d.get("price") != r["price"] or d.get("asof") != r["asof"]:
                            raise ValueError("行情已变化，请重新确认模拟价格与时间")
                    updated = paper.apply(d, e.rows, e.meta["asof"])
                return self.reply(updated)
            if p.path == "/api/simulate":
                return self.reply(
                    simulate(
                        d.get("entry"),
                        d.get("stop"),
                        d.get("target"),
                        d.get("shares"),
                        d.get("capital") or store.settings()["capital"],
                    )
                )
        self.reply({"error": "没有这个页面"}, 404)

    def do_GET(self):
        try:
            self.process()
        except (ConnectionError, BrokenPipeError):
            pass
        except (KeyError, TypeError, ValueError) as exc:
            self.reply({"error": str(exc)[:150]}, 400)
        except Exception as exc:
            self.reply({"error": "暂时无法完成请求，请重试 · " + type(exc).__name__}, 500)

    do_POST = do_GET


class LocalServer(ThreadingHTTPServer):
    def server_bind(self):
        if os.name == "nt":
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def build(home, port):
    server = LocalServer(("127.0.0.1", port), Handler)
    e = server.engine = Engine(home)
    server.paper = Paper(e.home / "paper.sqlite3")
    e.bot = Bot(e.handle)
    return server


def main():
    parser = argparse.ArgumentParser(description="股探 · 本地 A 股观察工具")
    parser.add_argument("--port", type=int, default=18626)
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--offline", action="store_true", help="不拉取行情或连接飞书")
    args = parser.parse_args()
    os.umask(0o077)
    if args.offline:
        os.environ["GUTAN_OFFLINE"] = "1"
    addr = f"http://127.0.0.1:{args.port}/"
    try:
        server = build(os.getenv("GUTAN_HOME") or ROOT / ".local", args.port)
    except OSError as exc:
        if args.open and (exc.errno in (48, 98, 10048) or getattr(exc, "winerror", 0) == 10048):
            print("本地端口已使用，请检查原股探窗口。", addr)
            webbrowser.open(addr)
            return
        raise
    e = server.engine
    if not e.network_off:
        e.bot.start()
        threading.Thread(target=e.run, daemon=True).start()
        if (
            not e.rows
            or e.meta["asof"][:10] < now().date().isoformat()
            or (now().hour >= 15 and e.meta["asof"][11:16] < "15:00")
        ):
            e.refresh()
    print("股探已启动   " + addr + "\n关闭本窗口或按 Ctrl+C 停止本地服务与监控", flush=True)
    if args.open:
        webbrowser.open(addr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
