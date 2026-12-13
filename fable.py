"""SkyProduction Messages client with bounded concurrency and an in-memory public evidence cache."""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import queue
import re
import stat
import tempfile
import threading
import time
from uuid import uuid4

MODEL = "sky-llm-4-5.2-fable"
NAME = "Fable 5.2"
HOST = "api-v6.skyproduction.ai"
ENDPOINT = "/openapi/v1/messages"
if os.name == "nt":
    import windows_secrets

    CONFIG = windows_secrets.location("fable")
else:
    CONFIG = Path.home() / ".config" / "gutan" / "fable.json"
KEY = "SKYPRODUCTION_API_KEY"
DEADLINE = 150.0
# The gateway can count reasoning tokens towards max_tokens. Keep visible text compact in the prompt.
MAX_TOKENS = 8192
CACHE_SECONDS = 300
LIMIT = 512 * 1024


class Unavailable(ValueError):
    """A safe, prewritten message that can be displayed in web and Feishu."""

    def __init__(self, message, *, usage=None):
        super().__init__(message)
        self.usage = dict(usage or {})


class FormatError(Unavailable):
    """A completed reply needs a stricter output format. Never include rejected text in a follow-up."""


def _private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > LIMIT
        ):
            raise Unavailable("请检查模型配置文件和密钥文件权限，仅当前用户可读写")
        raw = handle.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise Unavailable("模型配置文件过大")
        return raw.decode("utf-8-sig")


def _key_in(path):
    # Parse exactly one variable. Never execute shell syntax or load other project settings.
    if not path.is_absolute():
        raise Unavailable("请为密钥文件指定绝对路径")
    for line in _private(path).splitlines():
        match = re.fullmatch(
            r"\s*(?:export\s+)?" + KEY + r"""\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s#'"]+))\s*(?:#.*)?""", line
        )
        if match:
            return next(part for part in match.groups() if part is not None).strip()
    return ""


def _valid(key):
    if not isinstance(key, str) or not re.fullmatch(r"[!-~]{8,1024}", key) or "$" in key:
        raise Unavailable("未找到有效的 SkyProduction 密钥")
    return key


def bind_file(path):
    """Persist only a reference, never a second copy of the key."""
    if os.name == "nt":
        raise Unavailable("请通过 windows.cmd 配置 Fable")
    path = Path(path).expanduser().absolute()
    _valid(_key_in(path))
    CONFIG.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = CONFIG.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise Unavailable("请检查本机配置目录权限")
    fd, tmp = tempfile.mkstemp(dir=CONFIG.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"env_file": str(path)}, f, ensure_ascii=False)
        os.replace(tmp, CONFIG)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _credential(offline=False):
    if offline or os.getenv("GUTAN_OFFLINE") == "1":
        raise Unavailable("离线模式不调用模型")
    if os.getenv("GUTAN_FABLE_ENABLED", "1") != "1":
        raise Unavailable("已停用云端研判")
    try:
        if KEY in os.environ:
            return _valid(os.environ[KEY].strip())
        if not CONFIG.exists():
            raise Unavailable("尚未设置 SkyProduction 密钥")
        if os.name == "nt":
            return _valid(windows_secrets.load(CONFIG)[KEY])
        data = json.loads(_private(CONFIG))
        return _valid(_key_in(Path(data["env_file"])))
    except Unavailable:
        raise
    except (OSError, KeyError, TypeError, ValueError):
        raise Unavailable("无法读取 Fable 配置，请检查凭证路径与文件权限") from None


def _post(key, body):
    # Fixed HTTPS destination. http.client does not honor proxy env or follow redirections.
    conn = http.client.HTTPSConnection(HOST, timeout=DEADLINE)
    try:
        conn.request(
            "POST",
            ENDPOINT,
            body,
            headers={
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
                "Idempotency-Key": str(uuid4()),
            },
        )
        res = conn.getresponse()
        if res.status in (401, 403):
            raise Unavailable("SkyProduction 拒绝授权，请检查密钥与模型权限")
        if res.status in (402, 429):
            raise Unavailable("SkyProduction 额度或频率受限，请稍后再试")
        if res.status != 200:
            raise Unavailable(f"SkyProduction 暂不可用（HTTP {res.status}）")
        raw = res.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise Unavailable("返回内容过长，已舍弃")
        return json.loads(raw)
    finally:
        conn.close()


def _receipt(data):
    usage = data.get("usage")
    info = {}
    if not isinstance(usage, dict):
        return info
    for name in ("input_tokens", "output_tokens"):
        value = usage.get(name)
        if type(value) is int and 0 <= value < 10**9:
            info[name] = value
    cost = usage.get("cost")
    if isinstance(cost, dict):
        currency = cost.get("currency")
        cost = cost.get("amount")
    else:
        currency = None
    currency = currency or usage.get("currency") or data.get("currency")
    if isinstance(cost, (int, str, float)) and not isinstance(cost, bool):
        try:
            value = float(cost)
            if math.isfinite(value) and value >= 0:
                info["cost"] = value
                if isinstance(currency, str) and re.fullmatch("[A-Za-z]{3}", currency):
                    info["currency"] = currency.upper()
        except (ValueError, OverflowError):
            pass
    return info


def _read(data, key):
    if not isinstance(data, dict) or data.get("type") == "error" or data.get("error"):
        raise Unavailable("模型服务没有返回正常消息，已保留本地数据")
    if data.get("stop_reason") == "max_tokens":
        raise Unavailable("模型达到单次输出上限，结果不完整。没有自动重试")
    if data.get("stop_reason") in ("refusal", "content_filter"):
        raise Unavailable("模型未提供该项解读，已保留本地数据")
    if data.get("stop_reason") not in ("end_turn", "stop_sequence"):
        raise Unavailable("模型缺少有效的结束标记，已保留本地数据")
    content = data.get("content")
    if not isinstance(content, list) or any(
        not isinstance(b, dict) or b.get("type") in ("tool_use", "server_tool_use") for b in content
    ):
        raise Unavailable("模型返回的内容不符合纯文本要求")
    text = "".join(
        b["text"] for b in content if b.get("type") == "text" and isinstance(b.get("text"), str)
    ).strip()
    if (
        not text
        or len(text) > 6000
        or key in text
        or re.search(
            r"(?i)<think|x-api-key|SKYPRODUCTION_API_KEY|(?:https?|file)://|[a-zA-Z0-9_-]{36,}", text
        )
    ):
        raise Unavailable("模型未返回可安全显示的研判")
    return text, _receipt(data)


class Client:
    """One account per process. Deduplicate identical evidence in memory, never log prompts."""

    def __init__(self):
        self._lock = threading.Lock()
        self._active = set()
        self._cache = {}
        self._last = {}
        self._calls = 0
        self._costs = {}
        self._unpriced = 0
        self._issue = ""
        self._corrections = 0

    def status(self, offline=False):
        try:
            _credential(offline)
            ready = True
            detail = "已配置"
        except Unavailable as exc:
            ready = False
            detail = str(exc)
        with self._lock:
            last = dict(self._last) if ready else {}
            if last.get("ok"):
                detail = "已连接"
            elif last:
                detail = last["detail"]
            return {
                "name": NAME,
                "model": MODEL,
                "ready": ready,
                "detail": detail,
                "busy": bool(self._active),
                "inflight": len(self._active),
                "requests": self._calls,
                "costs": {k: round(v, 10) for k, v in self._costs.items()},
                "unpriced": self._unpriced,
                "corrections": self._corrections,
                "issue": self._issue if ready else "",
                "last": last,
            }

    def _account(self, usage):
        if "cost" in usage:
            unit = usage.get("currency", "币种未返回")
            self._costs[unit] = self._costs.get(unit, 0.0) + usage["cost"]
        else:
            self._unpriced += 1

    def run(self, system, evidence, parse, *, offline=False, task="", correction=""):
        key = _credential(offline)
        try:
            max_tokens = int(os.environ.get("GUTAN_FABLE_MAX_TOKENS", MAX_TOKENS))
            if not 256 <= max_tokens <= MAX_TOKENS:
                raise ValueError()
        except ValueError:
            raise Unavailable("请将 GUTAN_FABLE_MAX_TOKENS 设在 256 至 8192 之间") from None
        body = json.dumps(
            {
                "model": MODEL,
                "max_tokens": max_tokens,
                "system": system,
                "messages": [
                    {
                        "role": "user",
                        "content": json.dumps(
                            evidence, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                        ),
                    }
                ],
            },
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
        if len(body) > 24 * 1024:
            raise Unavailable("研判依据过多，请缩小范围")
        digest = hashlib.sha256(key.encode() + b"\0" + body + b"\0" + correction.encode()).digest()
        stamp = time.monotonic()
        with self._lock:
            self._cache = {k: v for k, v in self._cache.items() if 0 <= stamp - v[0] < CACHE_SECONDS}
            if digest in self._cache:
                _, report, usage = self._cache[digest]
                return dict(report), dict(usage), True
            if digest in self._active:
                raise Unavailable("另一次研判正在进行，此次没有重复调用")
            if len(self._active) >= 6:
                raise Unavailable("各专项正在分析，请稍后再试")
            self._active.add(digest)
        out = queue.Queue(maxsize=1)
        limit = stamp + DEADLINE

        def do_request():
            usage = {}
            report = None
            finish = "unknown"
            message = "暂时无法完成本次研判"
            corrected = ""
            payload = body
            try:
                for attempt in range(2):
                    with self._lock:
                        self._calls += 1
                    data = _post(key, payload)
                    if isinstance(data, dict):
                        usage = _receipt(data)
                        reason = data.get("stop_reason")
                        if reason in (
                            "end_turn",
                            "stop_sequence",
                            "max_tokens",
                            "tool_use",
                            "refusal",
                            "content_filter",
                            "pause_turn",
                        ):
                            finish = reason
                    text, usage = _read(data, key)
                    try:
                        report = parse(text)
                    except FormatError as exc:
                        if attempt or not correction or time.monotonic() + 10 >= limit:
                            raise
                        # A new format instruction on exactly the original public data. Never
                        # transmit rejected text and never re-submit network / authorization errors.
                        revised = json.loads(body)
                        revised["system"] = system + correction
                        payload = json.dumps(revised, ensure_ascii=False, separators=(",", ":")).encode()
                        if len(payload) > 24 * 1024:
                            raise
                        corrected = str(exc)
                        with self._lock:
                            self._account(usage)
                            self._corrections += 1
                        usage = {}
                        finish = "unknown"
                        continue
                    message = "已完成"
                    break
            except Unavailable as exc:
                message = str(exc)
            except Exception:
                message = "连接失败或返回格式异常。没有自动重试，请查看原始数据"
            finally:
                if time.monotonic() > limit:
                    report = None
                    message = "模型请求超时，未自动重试"
                with self._lock:
                    self._active.discard(digest)
                    self._account(usage)
                    if not report or corrected:
                        detail = corrected.split("，")[0] + "，已通过格式复核" if report else message
                        self._issue = (task + " · " if task else "") + detail
                    self._last = {
                        "ok": bool(report),
                        "detail": message,
                        "usage": usage,
                        "stop_reason": finish,
                        "max_tokens": max_tokens,
                    }
                    if report:
                        if len(self._cache) >= 32:
                            self._cache.pop(next(iter(self._cache)))
                        self._cache[digest] = (time.monotonic(), dict(report), dict(usage))
                out.put((report, usage, message))

        try:
            threading.Thread(target=do_request, daemon=True, name="gutan-fable").start()
        except RuntimeError:
            with self._lock:
                self._active.discard(digest)
            raise Unavailable("无法启动研判任务") from None
        try:
            report, usage, message = out.get(timeout=DEADLINE)
        except queue.Empty:
            raise Unavailable("模型请求超时，未自动重试") from None
        if not report:
            raise Unavailable(message, usage=usage)
        return report, usage, False


if __name__ == "__main__":
    import argparse

    if os.name == "nt":
        raise SystemExit("请打开 windows.cmd 并选择配置 Fable。")
    parser = argparse.ArgumentParser(
        description="为股探指定已有的 SkyProduction 密钥文件。只保存文件路径，不发起模型请求。"
    )
    parser.add_argument("--env-file", type=Path, required=True)
    args = parser.parse_args()
    try:
        bind_file(args.env_file)
    except (ValueError, OSError):
        parser.exit(1, "未能读取密钥，请检查路径、变量名和文件权限。\n")
    print("已绑定 Fable 5.2 密钥文件。未联网，未复制密钥。")
