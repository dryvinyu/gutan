"""Explicit, read-only lookups of the CSRC's public news and policy columns."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import html
import http.client
import re
from threading import Lock
import time
from storage import now

_HOST = "www.csrc.gov.cn"
_PATH = re.compile(r"/csrc/c\d+/c\d+/content\.shtml")
_LOCK = Lock()
_snapshot = ()
_checked = 0.0


def _page(path):
    if path != "/csrc/" and not _PATH.fullmatch(path):
        raise ValueError("地址不在证监会公开栏目")
    client = http.client.HTTPSConnection(_HOST, timeout=5)
    try:
        client.request("GET", path, headers={"User-Agent": "Mozilla/5.0 (compatible; GuTan/1.0)"})
        reply = client.getresponse()
        if reply.status != 200:
            raise OSError()
        data = reply.read(600_001)
        if len(data) > 600_000:
            raise ValueError("页面过长")
        return data.decode("utf-8")
    finally:
        client.close()


def _links(page):
    # Use dated links under news or policy only. No redirects, article content, or dynamic URLs.
    refs = {}
    for path in re.findall(r'href="(/csrc/c100028/c\d+/content\.shtml)"', page)[:3]:
        refs[path] = "要闻"
    pos = page.find("政策解读")
    if pos >= 0:
        for path in re.findall(r'href="(/csrc/c\d+/c\d+/content\.shtml)"', page[pos : pos + 3600])[:2]:
            refs.setdefault(path, "政策解读")
    return list(refs.items())


def _published(ref):
    path, section = ref
    try:
        page = _page(path)

        def meta(key):
            m = re.search(r'<meta\s+name="' + key + r'"\s+content="([^"]+)"', page, re.I)
            return html.unescape(m[1]).strip() if m else ""

        published = datetime.fromisoformat(meta("PubDate"))
        title = re.sub(r"\s+", " ", meta("ArticleTitle"))
        if not title or published > now() or len(title) > 200:
            return None
        return {
            "date": published.date().isoformat(),
            "title": title,
            "url": "https://" + _HOST + path,
            "section": section,
        }
    except (ValueError, OSError, TypeError, http.client.HTTPException):
        return None


def headlines(offline=False):
    global _snapshot, _checked
    with _LOCK:
        if not offline and _checked and 0 <= time.monotonic() - _checked < (1800 if _snapshot else 120):
            return list(_snapshot)
        if offline:
            return []
        try:
            refs = _links(_page("/csrc/"))
            with ThreadPoolExecutor(3) as pool:
                rows = [r for r in pool.map(_published, refs) if r]
        except (OSError, ValueError, http.client.HTTPException):
            rows = []
        _snapshot = tuple(sorted(rows, key=lambda x: x["date"], reverse=True))
        _checked = time.monotonic()
        return list(_snapshot)
