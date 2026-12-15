"""要真浏览器才能打开的页面（MEXC、HTX）。用本机/服务器已装的 Chrome，无头模式，低频访问。"""
import ipaddress
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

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

    def _open(self, url, wait=5000, exchange=None):
        pg = self.ctx.new_page()
        if exchange:
            from evidence import official

            def guard(route):
                request_url = route.request.url
                parts = urlsplit(request_url)
                host = (parts.hostname or "").lower()
                try:
                    ip = ipaddress.ip_address(host)
                    private = ip.is_private or ip.is_loopback or ip.is_link_local
                except ValueError:
                    private = host in {"localhost", "localhost.localdomain"} or host.endswith(".local")
                if (
                    parts.scheme != "https"
                    or parts.username
                    or parts.password
                    or private
                    or (route.request.is_navigation_request() and route.request.frame == pg.main_frame
                        and not official(exchange, request_url, telegram=False))
                ):
                    route.abort()
                else:
                    route.continue_()

            pg.route("**/*", guard)
        try:
            # 活动页可能被非必要资源拖住 DOMContentLoaded；等待实际可见正文而不是全部脚本。
            resp = pg.goto(url, wait_until="commit" if exchange else "domcontentloaded", timeout=45000)
            if resp and resp.status >= 400:
                raise Blocked(f"浏览器打开被拒：HTTP {resp.status}")
            if exchange:
                pg.locator("body").wait_for(state="attached", timeout=15000)
            pg.wait_for_timeout(wait)
            body = pg.locator("body").evaluate("(el)=>el.innerText.slice(0,3000)")
            if "Access Denied" in body or "Just a moment" in body:
                raise Blocked(f"浏览器打开被拒：{url}")
            return pg
        except Exception:
            pg.close()
            raise

    def links(self, url):
        pg = self._open(url)
        a = pg.eval_on_selector_all(
            "a", "els=>els.map(e=>[e.href, (e.innerText||'').trim()]).filter(x=>x[0]&&x[1].length>12)")
        pg.close()
        return a

    def text(self, url, limit=20000):
        pg = self._open(url, wait=4000)
        try:
            t = pg.inner_text("main") if pg.query_selector("main") else pg.inner_text("body")
            return t[:limit]
        finally:
            pg.close()

    def read_rules(self, exchange, url, limit=40000):
        """渲染公开规则页。调用方须先做域名 allowlist 检查，最终地址再次校验。"""
        from evidence import official

        if not official(exchange, url, telegram=False):
            raise ValueError("非本站公开规则链接")
        pg = self._open(url, wait=5000, exchange=exchange)
        try:
            # Bybit 的文末规则在滚动后才挂载，不能只截取首屏。只滚动，不点击或提交表单。
            for _ in range(3):
                if not official(exchange, pg.url, telegram=False):
                    raise Blocked("规则页跳转到非官方域名")
                pg.mouse.wheel(0, 1000)
                pg.wait_for_timeout(1300)
            final = pg.url
            if not official(exchange, final, telegram=False):
                raise Blocked("规则页跳转到非官方域名")
            body = pg.locator("body").evaluate(
                "(el,n)=>el.innerText.slice(0,n)", limit, timeout=10000
            )
            if len(body.strip()) < 80:
                raise Blocked("浏览器未取得规则正文")
            anchors = pg.eval_on_selector_all(
                "a",
                "els=>els.map(e=>e.href).filter(Boolean)",
            )
            links = []
            for href in anchors:
                if official(exchange, href, telegram=False) and href not in links:
                    links.append(href)
                if len(links) >= 30:
                    break
            return final, body, links
        finally:
            pg.close()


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
