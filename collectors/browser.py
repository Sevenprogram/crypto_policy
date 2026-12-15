"""要真浏览器才能打开的页面（MEXC、HTX）。用本机/服务器已装的 Chrome，无头模式，低频访问。"""
import re
from datetime import datetime, timezone

from config import UA
from .common import Blocked, item


class Browser:
    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._p = sync_playwright().start()
        try:
            self._b = self._p.chromium.launch(channel="chrome", headless=True)
        except Exception:
            self._b = self._p.chromium.launch(headless=True)   # 服务器上用 playwright 自带浏览器
        self.ctx = self._b.new_context(locale="en-US", user_agent=UA)
        return self

    def __exit__(self, *a):
        self._b.close()
        self._p.stop()

    def _open(self, url, wait=5000):
        pg = self.ctx.new_page()
        resp = pg.goto(url, wait_until="domcontentloaded", timeout=45000)
        pg.wait_for_timeout(wait)
        body = pg.inner_text("body")[:3000]
        if (resp and resp.status in (401, 403)) or "Access Denied" in body or "Just a moment" in body:
            pg.close()
            raise Blocked(f"浏览器打开被拒：{url}")
        return pg

    def links(self, url):
        pg = self._open(url)
        a = pg.eval_on_selector_all(
            "a", "els=>els.map(e=>[e.href, (e.innerText||'').trim()]).filter(x=>x[0]&&x[1].length>12)")
        pg.close()
        return a

    def text(self, url, limit=20000):
        pg = self._open(url, wait=4000)
        t = pg.inner_text("main") if pg.query_selector("main") else pg.inner_text("body")
        pg.close()
        return t[:limit]


def mexc(br):
    out, seen = [], set()
    # 活动列表（进行中 / 最新）+ 合约标签页（合约专属活动有时不放进活动列表）
    for path in ("latest-events/ongoing", "latest-events", "tag/futures-19"):
        try:
            links = br.links(f"https://www.mexc.com/announcements/{path}")
        except Blocked:
            continue
        for href, txt in links:
            if "/announcements/article/" in href and href not in seen:
                seen.add(href)
                out.append(item("MEXC", "browser", f"mexc:{href.split('?')[0]}", txt.split("\n")[0], href,
                                None, lang="en"))
    return out


_HTX_DATE = re.compile(r"(\d{2})/(\d{2}) (\d{2}:\d{2}:\d{2}) \(UTC\)")


def _htx_date(s):
    m = _HTX_DATE.search(s)
    if not m:
        return None
    now = datetime.now(timezone.utc)
    mo, d = int(m.group(1)), int(m.group(2))
    year = now.year if mo <= now.month else now.year - 1
    return f"{year}-{mo:02d}-{d:02d}T{m.group(3)}Z"


def htx(br):
    out, seen = [], set()
    for href, txt in br.links("https://www.htx.com/en-us/support/list/360000031362/"):
        if re.search(r"/support/\d+/?$", href) and href not in seen:
            seen.add(href)
            flat = txt.replace("\n", " ")
            title = _HTX_DATE.split(flat)[0]
            title = re.sub(r"[A-Z0-9]+/USDT[\d.,+\-%]*$", "", title).strip()
            out.append(item("HTX", "browser", f"htx:{href.rstrip('/').split('/')[-1]}", title, href,
                            _htx_date(flat), lang="en"))
    return out
