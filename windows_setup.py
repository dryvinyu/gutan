"""Interactive Windows entry point. All task changes require an explicit menu choice."""

import getpass
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import warnings
import webbrowser

ROOT = Path(__file__).resolve().parent
ADDRESS = "http://127.0.0.1:18626/"
PYTHONW = Path(sys.executable).with_name("pythonw.exe")


def in_use():
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", 18626))
        except OSError:
            return True
    return False


def configure_key():
    import fable
    import windows_secrets

    if fable.CONFIG.exists() and input("覆盖当前账户的 Fable 密钥？输入 YES 确认  ").strip() != "YES":
        return
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        key = fable._valid(getpass.getpass("SkyProduction API Key（输入不显示）  ").strip())
    windows_secrets.save(fable.CONFIG, {fable.KEY: key})
    print("密钥已由当前 Windows 账户加密保存。未发起模型请求。")


def identity():
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        return win32security.ConvertSidToStringSid(sid)
    finally:
        token.Close()


def definition(service, sid):
    job = service.NewTask(0)
    job.RegistrationInfo.Description = "GuTan personal A-share dashboard and Feishu assistant"
    job.Principal.UserId = sid
    job.Principal.LogonType = 3  # TASK_LOGON_INTERACTIVE_TOKEN
    job.Principal.RunLevel = 0
    job.Triggers.Create(9).UserId = sid  # TASK_TRIGGER_LOGON
    settings = job.Settings
    settings.ExecutionTimeLimit = "PT0S"
    settings.MultipleInstances = 2  # ignore a second start
    settings.DisallowStartIfOnBatteries = False
    settings.StopIfGoingOnBatteries = False
    settings.StartWhenAvailable = True
    settings.RestartInterval = "PT1M"
    settings.RestartCount = 3
    action = job.Actions.Create(0)
    action.Path = str(PYTHONW)
    action.WorkingDirectory = str(ROOT)
    action.Arguments = '-X utf8 "app.py"'
    return job


def scheduler_error(err):
    # IDispatch can wrap the actual status in EXCEPINFO.scode.
    code = err.hresult & 0xFFFFFFFF
    info = getattr(err, "excepinfo", None)
    if code == 0x80020009 and info and len(info) > 5 and info[5]:
        code = info[5] & 0xFFFFFFFF
    return code


def background(enable):
    from win32com.client import Dispatch
    import pywintypes
    import pythoncom
    import win32security

    service = Dispatch("Schedule.Service")
    service.Connect()
    folder = service.GetFolder("\\")
    sid = identity()
    name = "GuTan-" + sid
    try:
        old = folder.GetTask(name)
    except pywintypes.com_error as err:
        if scheduler_error(err) != 0x80070002:
            raise
        old = None
    if old is not None:
        actions = old.Definition.Actions
        if actions.Count != 1 or Path(actions.Item(1).Path) != PYTHONW:
            raise ValueError("检测到同名任务来自其他目录，请先在原目录关闭后台。")
    if not enable:
        if old is not None:
            if old.State in (2, 4):
                old.Stop(0)
            folder.DeleteTask(name, 0)
        print("已取消登录启动。手动启动的前台窗口仍需按 Ctrl+C 退出。")
        return
    job = definition(service, sid)
    # The registration API expects an account name here. A SID is valid in the task XML.
    user, domain, _ = win32security.LookupAccountSid(None, win32security.ConvertStringSidToSid(sid))
    account = f"{domain}\\{user}" if domain else user
    registered = folder.RegisterTaskDefinition(name, job, 6, account, pythoncom.Empty, 3)
    # Start by registered name, without passing COM argument variants to a parameterless job.
    scheduler = Path(os.environ["SystemRoot"]) / "System32" / "schtasks.exe"
    subprocess.run([str(scheduler), "/Run", "/TN", name], check=True)
    print("已设置当前账户登录后启动，正在等待本机网页就绪…")
    from urllib.request import urlopen

    for _ in range(30):
        try:
            with urlopen(ADDRESS, timeout=1) as res:
                if res.headers.get("Server", "").startswith("GuTan/"):
                    print("后台已启动。可关闭此窗口。")
                    webbrowser.open(ADDRESS)
                    return
        except OSError:
            pass
        time.sleep(1)
    print(f"已登记任务，但未检测到股探网页（代码 {registered.LastTaskResult & 0xFFFFFFFF:#x}）。请选 5 停用，再选 1 查看启动信息。")


def main():
    os.chdir(ROOT)
    print("股探  ·  Windows 个人版    " + ADDRESS)
    while True:
        print("""
  1  前台运行并打开网页         2  配对飞书（可沿用已有应用）
  3  配置 Fable 5.2             4  后台运行并在登录后启动
  5  停止后台并取消登录启动     6  打开已在运行的股探
  7  离线体验                   0  退出菜单
""")
        choice = input("请选择  ").strip()
        if choice == "0":
            return
        if choice in ("1", "2", "3", "4", "7") and in_use():
            print("18626 端口正被使用。选 6 打开网页。配置前先选 5 或停止前台实例。")
            continue
        try:
            if choice in ("1", "7"):
                args = ["--open"] + (["--offline"] if choice == "7" else [])
                subprocess.run([sys.executable, "app.py", *args], check=True)
            elif choice == "2":
                subprocess.run([sys.executable, "bot.py", "setup"], check=True)
            elif choice == "3":
                configure_key()
            elif choice in ("4", "5"):
                background(choice == "4")
            elif choice == "6":
                webbrowser.open(ADDRESS)
            else:
                print("请输入菜单中的数字。")
        except KeyboardInterrupt:
            print("已中断。")
        except (ValueError, OSError, getpass.GetPassWarning, subprocess.CalledProcessError) as exc:
            print("操作未完成。", str(exc))
        except Exception as exc:
            print(
                "操作未完成，请检查任务计划程序和账户权限。", type(exc).__name__, getattr(exc, "hresult", "")
            )


if __name__ == "__main__":
    if sys.platform != "win32":
        sys.exit("请在 Windows 中运行 windows.cmd。")
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        pass
