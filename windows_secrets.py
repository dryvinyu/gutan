"""Windows current-user DPAPI storage. Never fall back to unencrypted files."""

import json
import os
from pathlib import Path
import tempfile


def location(name):
    return Path(os.environ["LOCALAPPDATA"]) / "GuTan" / (name + ".dpapi")


def protect(data, decrypt=False):
    try:
        import win32crypt

        if decrypt:
            return win32crypt.CryptUnprotectData(data, None, None, None, 1)[1]
        # CRYPTPROTECT_UI_FORBIDDEN, no machine-wide scope.
        return win32crypt.CryptProtectData(data, "GuTan", None, None, None, 1)
    except Exception:
        raise OSError("无法处理本机凭证，请检查 Windows 账户及依赖") from None


def save(path, value):
    sealed = protect(json.dumps(value).encode())
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(sealed)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def load(path):
    with path.open("rb") as stream:
        sealed = stream.read(65537)
    if not sealed or len(sealed) > 65536:
        raise ValueError("无效的本机凭证")
    value = json.loads(protect(sealed, decrypt=True))
    if not isinstance(value, dict):
        raise ValueError("无效的本机凭证")
    return value
