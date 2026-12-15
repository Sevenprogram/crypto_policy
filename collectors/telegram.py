"""Telegram 公开频道预览页 t.me/s/<频道>：无需登录，拿到全文。

每页只显示约 20 条，必须用 ?before=<帖子ID> 一直往前翻到 LOOKBACK_DAYS 之前（只翻第一页会漏活动）。
"""
import html as H
import re
from datetime import datetime, timedelta, timezone

import config
from .common import check, client, item


def _parse(page):
    got = []
    for b in page.split("tgme_widget_message_wrap")[1:]:
        p = re.search(r'data-post="([^"]+)"', b)
        d = re.search(r'datetime="([^"]+)"', b)
        if not p or not d:
            continue
        tx = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', b, re.S)
        raw = tx.group(1) if tx else ""
        links = re.findall(r'href="(https?://[^"]+)"', raw)
        txt = re.sub(r"<br\s*/?>", "\n", raw)
        txt = H.unescape(re.sub(r"<[^>]+>", "", txt)).strip()
        got.append((p.group(1), d.group(1), txt, links))
    return got


def channel(exchange, ch, pages=None):
    pages = pages or config.TELEGRAM_MAX_PAGES
    cutoff = datetime.now(timezone.utc) - timedelta(days=config.LOOKBACK_DAYS)
    out, before = [], None
    with client() as c:
        for _ in range(pages):
            u = f"https://t.me/s/{ch}" + (f"?before={before}" if before else "")
            got = _parse(check(c.get(u)).text)
            if not got:
                break
            for post, ts, txt, links in got:
                if not txt:
                    continue
                if datetime.fromisoformat(ts) < cutoff:      # 超出回看窗口的帖子不要
                    continue
                first = txt.split("\n", 1)[0][:160]
                out.append(item(exchange, "telegram", f"tg:{post}", first, f"https://t.me/{post}", ts,
                                text=txt, extra={"links": links[:10], "channel": ch}))
            oldest = min(datetime.fromisoformat(g[1]) for g in got)
            if oldest < cutoff:
                break
            nxt = min(int(g[0].split("/")[-1]) for g in got)
            if nxt == before:        # 翻页没生效，避免死循环
                break
            before = nxt
    return out
