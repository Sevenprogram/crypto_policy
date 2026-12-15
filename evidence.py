"""受控读取官方原文。入口和每一跳重定向都必须属于同一家交易所。"""

import html
import json
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode

import httpx

import config
from collectors.common import Blocked, check, html_to_text

DOMAINS = {
    "Binance": ("binance.com",),
    "Bybit": ("bybit.com",),
    "OKX": ("okx.com",),
    "Bitget": ("bitget.com",),
    "MEXC": ("mexc.com",),
    "Gate": ("gate.com", "gate.io"),
    "KuCoin": ("kucoin.com",),
    "HTX": ("htx.com",),
    "BloFin": ("blofin.com",),
    "WEEX": ("weex.com", "weexsupport.zendesk.com"),
    "LBank": ("lbank.com",),
    "Bitunix": ("bitunix.com",),
    "WhiteBIT": ("whitebit.com",),
}


def official(exchange, url, telegram=True):
    try:
        u = urlsplit(url or "")
        host = u.hostname or ""
        if u.scheme != "https" or u.netloc.lower() != host or not re.fullmatch("[a-z0-9.-]+", host):
            return False
        if host == "t.me" and telegram:
            match = re.fullmatch(r"/(?:s/)?([A-Za-z0-9_]+)/\d+/?", u.path)
            return bool(
                match and match[1].lower() in {ch.lower() for ch in config.TELEGRAM.get(exchange, [])}
            )
        extra_hosts = {"Bybit": {"i.bybit.com"}}
        return host in extra_hosts.get(exchange, set()) or any(
            host
            in (
                d,
                "www." + d,
                "app." + d,
                "support." + d,
                "announcements." + d,
                "help." + d,
                "campaign." + d,
                "events." + d,
            )
            for d in DOMAINS.get(exchange, ())
        )
    except ValueError:
        return False


def clean(url):
    u = urlsplit(html.unescape(html.unescape(url.strip())))
    params = [
        (k, v)
        for k, v in parse_qsl(u.query, keep_blank_values=True)
        if not k.lower().startswith(("utm_", "_dp", "ref", "aff", "invite"))
    ]
    return urlunsplit((u.scheme, u.netloc.lower(), u.path, urlencode(params), ""))


def links(row):
    raw = json.loads(row["extra"] or "{}").get("links", [])
    urls = ([row["url"]] if row["source"] != "telegram" else []) + raw
    out = []
    for url in urls:
        if not official(row["exchange"], url, telegram=False):
            continue
        url = clean(url)
        if url not in out and len(urlsplit(url).path.strip("/")) > 3:
            out.append(url)
    return out[:8]


class Anchors(HTMLParser):
    def __init__(self, exchange, base):
        super().__init__()
        self.base, self.exchange, self.urls = base, exchange, []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        link = urljoin(self.base, dict(attrs).get("href") or "")
        if official(self.exchange, link, False) and re.search(
            r"campaign|activit|promot|competition|rules|event|announcement|article|terms", link, re.I
        ):
            url = clean(link)
            if url != self.base and url not in self.urls:
                self.urls.append(url)


def read(exchange, url):
    with httpx.Client(timeout=12, headers={"User-Agent": config.UA}, follow_redirects=False) as client:
        for _ in range(4):
            if not official(exchange, url, False):
                raise Blocked("规则页跳转到未登记域名")
            with client.stream("GET", url) as r:
                if r.is_redirect:
                    url = clean(urljoin(url, r.headers["location"]))
                    continue
                if r.status_code in (401, 403, 451):
                    raise Blocked(f"受限 {r.status_code}")
                r.raise_for_status()
                content = bytearray()
                for chunk in r.iter_bytes():
                    content.extend(chunk)
                    if len(content) > 3_000_000:
                        raise ValueError("页面超过大小限制")
                page = check(httpx.Response(200, content=bytes(content), request=r.request)).text
                parser = Anchors(exchange, url)
                parser.feed(page)
                body = html_to_text(page, 40000)
                if len(body) < 80:
                    raise ValueError("未取得规则正文")
                return url, body, parser.urls[:12]
    raise ValueError("重定向过多")


_RULE_CUES = re.compile(
    r"eligib|qualif|terms|conditions|rules|who can|available only|eligible only|\bonly users|"
    r"участ|услов|правил|доступн|только для|лише для|умови|правила|можуть брати|"
    r"тільки для|仅限|参与资格|活动规则",
    re.I,
)

def read_research(exchange, url):
    """优先静态读取；正文缺少规则线索或静态读取失败时才尝试受控浏览器。"""
    if not official(exchange, url, telegram=False):
        raise ValueError("非本站公开规则链接")
    static_error = None
    static_result = None
    try:
        static_result = read(exchange, url)
        if _RULE_CUES.search(static_result[1]):
            return (*static_result, "http")
    except Blocked:
        # 不能用浏览器重试已被拒绝的页面或跟进站外跳转。
        raise
    except Exception as exc:
        static_error = exc
    if not config.USE_BROWSER:
        if static_error:
            raise static_error
        return (*static_result, "http_no_rule_cue")
    try:
        from collectors.browser import Browser

        with Browser() as browser:
            final, body, urls = browser.read_rules(exchange, url)
        if not _RULE_CUES.search(body) and not re.search(
            r"russia|ukraine|росси|росі|укра[иї]н|俄罗斯|乌克兰", body, re.I
        ):
            raise ValueError("渲染页未发现资格或地域规则线索")
        return final, body, urls, "browser"
    except Exception as browser_error:
        if static_error:
            raise ValueError(
                f"静态读取和浏览器读取均未成功：{type(static_error).__name__}/{type(browser_error).__name__}"
            ) from None
        # 静态正文可用但未见规则线索时保留该原文，状态会由证据校验标为待核实。
        return (*static_result, "http_no_rule_cue")
