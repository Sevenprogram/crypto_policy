import html as H
import re
from datetime import datetime, timezone

import httpx

from config import UA


class Blocked(Exception):
    """来源拒绝自动程序（403 / 人机验证 / 地区屏蔽）。记录下来转人工，不重试、不绕过。"""


def client():
    return httpx.Client(headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9,ru;q=0.8"},
                        timeout=30, follow_redirects=True)


def check(r):
    head = r.text[:3000]
    if r.status_code in (401, 403, 451) or "Just a moment" in head or "Access Denied" in head \
            or "cf-challenge" in head or "block access from your country" in head:
        raise Blocked(f"HTTP {r.status_code}：{re.sub(r'<[^>]+>', ' ', head)[:120].strip()}")
    r.raise_for_status()
    return r


def iso(x):
    """毫秒/秒时间戳或 ISO 字符串 → UTC ISO。"""
    if x in (None, "", 0):
        return None
    if isinstance(x, (int, float)) or (isinstance(x, str) and x.isdigit()):
        x = int(x)
        x = x / 1000 if x > 1e11 else x
        return datetime.fromtimestamp(x, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def html_to_text(s, limit=20000):
    s = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h\d>|</tr>", "\n", s)
    s = H.unescape(re.sub(r"<[^>]+>", " ", s))
    s = re.sub(r"[ \t\xa0]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()[:limit]


def item(exchange, source, key, title, url, published_at=None, text="", lang="", extra=None):
    return dict(exchange=exchange, source=source, source_key=key, title=(title or "").strip(),
                url=url, published_at=iso(published_at) if published_at else None,
                text=text, lang=lang, extra=extra or {})
