"""Single-recipient Feishu adapter. Importing this module never connects or loads credentials."""

from __future__ import annotations

import getpass
import json
import os
from pathlib import Path
from queue import Full, Queue
import re
import secrets
import stat
import tempfile
from threading import BoundedSemaphore, Event, Lock, Thread
import time
from typing import Callable
import warnings

from feishu_cards import render as _card


if os.name == "nt":
    import windows_secrets

    CONFIG = windows_secrets.location("feishu")
else:
    CONFIG = Path.home() / ".config" / "gutan" / "feishu.json"
ENV = "GUTAN_FEISHU_"


def _credentials():
    enabled = os.getenv(ENV + "ENABLED")
    if enabled is not None:
        if enabled != "1":
            return None
        cfg = {k: os.getenv(ENV + k.upper(), "") for k in ("app_id", "app_secret", "open_id")}
    elif os.name == "nt" and CONFIG.exists():
        cfg = windows_secrets.load(CONFIG)
    elif CONFIG.exists():
        with os.fdopen(os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW)) as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError()
            cfg = json.load(f)
    else:
        return None
    if not (
        re.fullmatch(r"cli_[a-zA-Z0-9]+", cfg["app_id"])
        and isinstance(cfg["app_secret"], str)
        and cfg["app_secret"].strip()
        and re.fullmatch(r"ou_[a-zA-Z0-9_-]+", cfg["open_id"])
    ):
        raise ValueError()
    return cfg


def _save(cfg):
    if os.name == "nt":
        return windows_secrets.save(CONFIG, cfg)
    CONFIG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = CONFIG.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError()
    fd, tmp = tempfile.mkstemp(dir=CONFIG.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(cfg, f)
        os.replace(tmp, CONFIG)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _text(event, app_id):
    try:
        sender, msg = event.event.sender, event.event.message
        if (
            event.header.app_id != app_id
            or sender.sender_type != "user"
            or msg.chat_type != "p2p"
            or msg.message_type != "text"
            or not msg.message_id
        ):
            return None
        source = sender.sender_id.open_id
        text = json.loads(msg.content)["text"].strip()
        if re.fullmatch(r"ou_[a-zA-Z0-9_-]+", source) and 0 < len(text) <= 512:
            return source, msg.message_id, text
    except (AttributeError, TypeError, ValueError, KeyError):
        pass
    return None


class Bot:
    """One opt-in, dedicated app connection. No CLI identity or webhook fallback."""

    def __init__(self, handle: Callable[[str], dict]):
        self.handle = handle
        self._cfg = self._ws = self._api = None
        self._started = False
        self._detail = "未启用 · 请运行飞书配对向导"
        self._error = ""
        self._queue = Queue(maxsize=30)
        self._seen = {}
        self._lock = Lock()
        self._outbound = Lock()
        self._research_slot = Lock()
        self._auto_slots = BoundedSemaphore(2)
        self._last_send = 0.0
        self._pair_code = None
        self._paired = Event()
        self._failed = Event()

    def status(self):
        # SDK 1.9.0 sets _conn only after a successful handshake, and clears it on disconnect.
        connected = getattr(self._ws, "_conn", None) is not None and not self._failed.is_set()
        detail = "已连接 · 独立单聊" if connected else self._detail
        return {"enabled": bool(self._cfg), "connected": connected, "detail": self._error or detail}

    def start(self):
        with self._lock:
            if self._started:
                return
            self._started = True
            try:
                self._cfg = _credentials()
            except (OSError, ValueError, KeyError, TypeError):
                self._detail = "请检查飞书配置和文件权限（仅当前用户可读写）"
                return
            if self._cfg:
                self._launch()

    def _launch(self):
        self._detail = "飞书长连接建立中或正在重连"
        Thread(target=self._listen, daemon=True, name="gutan-feishu").start()

    def _listen(self):
        try:
            import lark_oapi as lark

            # Never emit SDK logs containing connection URLs, tokens, or event payloads.
            level = lark.LogLevel.CRITICAL
            events = (
                lark.EventDispatcherHandler.builder("", "", level)
                .register_p2_im_message_receive_v1(self._receive)
                .register_p2_card_action_trigger(self._callback)
                .build()
            )
            app, secret = self._cfg["app_id"], self._cfg["app_secret"]
            self._ws = lark.ws.Client(app, secret, event_handler=events, log_level=level)
            if not self._pair_code:
                self._api = (
                    lark.Client.builder()
                    .app_id(app)
                    .app_secret(secret)
                    .timeout(10)
                    .log_level(level)
                    .build()
                )
                Thread(target=self._work, daemon=True, name="gutan-replies").start()
            self._ws.start()
            self._detail = "飞书长连接已退出，请重启"
        except ImportError:
            self._detail = "缺少飞书依赖，请使用带 bot_requirements.txt 的启动方式"
        except Exception:
            self._detail = "连接失败，请检查网络和独立应用的凭证后重启"
        finally:
            self._failed.set()

    def _accept(self, event_id, text):
        if not event_id or not isinstance(text, str) or not 0 < len(text.strip()) <= 512:
            return False
        with self._lock:
            now = time.monotonic()
            self._seen = {k: when for k, when in self._seen.items() if now - when < 24 * 3600}
            if event_id in self._seen:
                return False
            try:
                self._queue.put_nowait(text.strip())
            except Full:
                self._error = "消息积压，请稍后重试"
                return False
            self._seen[event_id] = now
            return True

    def _receive(self, event):
        record = _text(event, self._cfg["app_id"])
        if not record:
            return
        source, mid, text = record
        if self._pair_code:
            if (
                secrets.compare_digest(self._pair_code.encode(), text.encode())
                and not self._paired.is_set()
            ):
                self._cfg["open_id"] = source
                self._paired.set()
        elif source == self._cfg["open_id"]:
            self._accept(mid, text)

    def _action(self, data):
        try:
            evt = data.event
            if (
                self._pair_code
                or data.header.app_id != self._cfg["app_id"]
                or evt.operator.open_id != self._cfg["open_id"]
                or evt.action.tag != "button"
            ):
                return False
            return self._accept(data.header.event_id, evt.action.value["gutan"])
        except (AttributeError, TypeError, KeyError):
            return False

    def _callback(self, data):
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse

        ok = self._action(data)
        return P2CardActionTriggerResponse(
            {
                "toast": {
                    "type": "info" if ok else "warning",
                    "content": "已收到，结果将发到单聊" if ok else "未重复处理或无权操作",
                }
            }
        )

    def _reply(self, text, slot=None):
        try:
            try:
                answer = self.handle(text)
            except Exception:
                answer = {
                    "title": "股探",
                    "body": "处理失败，请在本地查看数据状态后重试",
                    "color": "orange",
                }
            self.send(answer)
        finally:
            if slot is not None:
                slot.release()
            self._queue.task_done()

    def _dispatch(self, text):
        # Keep fast reads and ordered notebook writes independent from model latency.
        compact = re.sub(r"[\s:：，,]+", "", text)
        if (
            compact in ("帮助", "菜单", "自选", "持仓", "模型状态", "股探状态", "研判", "你好", "指令")
            or compact.startswith(
                (
                    "研判菜单",
                    "研判更多",
                    "研判帮助",
                    "研判指令",
                    "研判状态",
                    "报价",
                    "核验",
                    "关注",
                    "加入自选",
                    "盯住",
                    "提醒",
                    "日志",
                    "模拟",
                    "原始",
                    "只看数据",
                    "仅看数据",
                    "纯数据",
                )
            )
            or re.match(r"^持仓\s+\d{6}", text)
        ):
            self._reply(text)
            return
        slot = (
            self._research_slot
            if compact.startswith(("研判", "本地研判")) and "预览" not in compact
            else self._auto_slots
        )
        if slot.acquire(blocking=False):
            try:
                Thread(target=self._reply, args=(text, slot), daemon=True, name="gutan-review").start()
                return
            except RuntimeError:
                slot.release()
        self._queue.task_done()
        self.send({"title": "研判暂忙", "body": "此次没有调用模型，请等待当前研判完成后再试。"})

    def _work(self):
        while True:
            self._dispatch(self._queue.get())

    def send(self, message: dict) -> bool:
        """A True result means Feishu accepted the card, not that it was read."""
        if self._api is None or self._pair_code or not self._cfg:
            return False
        try:
            from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

            content = json.dumps(_card(message), ensure_ascii=False, separators=(",", ":"))
            builder = (
                CreateMessageRequestBody.builder()
                .receive_id(self._cfg["open_id"])
                .msg_type("interactive")
                .content(content)
            )
            if "_dedup" in message:
                ident = message["_dedup"]
                if not isinstance(ident, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", ident):
                    self._error = "飞书消息去重标识格式错误"
                    return False
                builder.uuid(ident)
            body = builder.build()
            request = CreateMessageRequest.builder().receive_id_type("open_id").request_body(body).build()
            with self._outbound:
                time.sleep(max(0, 0.25 - (time.monotonic() - self._last_send)))
                self._last_send = time.monotonic()
                result = self._api.im.v1.message.create(request)
            if result.success():
                self._error = ""
                return True
            code = result.code if type(result.code) is int else "未知"
            self._error = f"飞书拒绝发送（{code}），请检查应用权限和可见范围"
        except Exception:
            self._error = "飞书发送失败，请检查网络和应用配置"
        return False


def setup():
    print("请先停止其他设备和本机运行的股探。可沿用已有股探应用，首次使用请在 https://open.feishu.cn/app 创建并启用机器人。")
    print("权限管理中开通 im:message.p2p_msg:readonly 和 im:message:send_as_bot，应用可用范围只选本人。")
    if os.name == "nt":
        print("凭证将使用当前 Windows 账户加密保存在 %LOCALAPPDATA%\\GuTan。")
    else:
        print("凭证只在本机录入，验证通过后明文保存在 ~/.config/gutan/feishu.json，文件权限 600。")
    if CONFIG.exists() and input("重新配对将覆盖股探原配置。输入 YES 继续：").strip() != "YES":
        return False
    app = input("股探应用的 App ID：").strip()
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            secret = getpass.getpass("App Secret（输入不显示）：").strip()
        except getpass.GetPassWarning:
            print("当前窗口无法隐藏密钥，请从本机终端重新执行。")
            return False
    if not re.fullmatch(r"cli_[a-zA-Z0-9]+", app) or not secret:
        print("凭证格式有误，未保存。")
        return False
    bot = Bot(lambda _: {})
    bot._cfg = {"app_id": app, "app_secret": secret}
    bot._pair_code = "配对 " + secrets.token_hex(8)
    print("正在建立长连接，请稍候。")
    bot._launch()
    deadline = time.monotonic() + 75
    while not bot.status()["connected"]:
        if bot._failed.wait(0.25) or time.monotonic() > deadline:
            print(bot.status()["detail"], "未保存。")
            return False
    print("已连接。保持本窗口开启，在开发者后台「事件与回调」中完成以下两步。")
    print("1. 事件配置选长连接，添加接收消息 im.message.receive_v1。")
    print("2. 回调配置选长连接，添加卡片回传交互 card.action.trigger。")
    print("首次配置请保存、创建版本并发布。已发布的应用直接在本人单聊中发送下一行，口令 15 分钟内有效。")
    print(bot._pair_code, flush=True)
    if not bot._paired.wait(900):
        print("未收到匹配的单聊口令，未保存。")
        return False
    _save(bot._cfg)
    print("配对成功。请重新启动股探，然后在机器人私聊中发送「帮助」检查收发。")
    return True


if __name__ == "__main__":
    import sys

    if sys.argv[1:] != ["setup"]:
        sys.exit("本地配对请运行 bot.py setup")
    try:
        sys.exit(0 if setup() else 1)
    except (EOFError, KeyboardInterrupt, OSError, ValueError):
        sys.exit("配置未完成，请检查终端、网络及本机配置目录权限。")
