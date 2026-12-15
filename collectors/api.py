"""官方公开接口 + 普通网页（不需要浏览器）的采集器。"""
import json
import re
import time
from datetime import datetime, timedelta, timezone

from config import LOOKBACK_DAYS
from .common import Blocked, check, client, html_to_text, iso, item


def binance():
    out = []
    with client() as c:
        u = "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query?type=1&catalogId=93&pageNo=1&pageSize=50"
        d = check(c.get(u)).json()
        for cat in d["data"]["catalogs"]:
            for a in cat["articles"]:
                out.append(item("Binance", "api", f"binance:{a['code']}", a["title"],
                                f"https://www.binance.com/en/support/announcement/detail/{a['code']}",
                                a.get("releaseDate"), lang="en"))
    return out


def kucoin():
    out = []
    with client() as c:
        for lang in ("en_US", "ru_RU"):
            for typ in ("activities", "futures-announcements"):
                u = f"https://api.kucoin.com/api/v3/announcements?annType={typ}&lang={lang}&pageSize=50"
                d = check(c.get(u)).json()
                for a in (d.get("data") or {}).get("items", []):
                    out.append(item("KuCoin", "api", f"kucoin:{lang}:{a.get('annId') or a['annUrl']}",
                                    a["annTitle"], a["annUrl"], a.get("cTime"),
                                    text=a.get("annDesc") or "", lang=lang[:2]))
    return out


def bitget():
    out = []
    cutoff = (time.time() - LOOKBACK_DAYS * 86400) * 1000
    with client() as c:
        for typ in ("latest_news", "trading_competitions_promotions"):
            cursor = None
            for _ in range(8):     # 接口每页最多 10 条，用 cursor 往前翻
                u = f"https://api.bitget.com/api/v2/public/annoucements?language=en_US&annType={typ}&limit=10"
                d = check(c.get(u + (f"&cursor={cursor}" if cursor else ""))).json()
                rows = d.get("data") or []
                for a in rows:
                    out.append(item("Bitget", "api", f"bitget:{a['annId']}", a["annTitle"], a["annUrl"],
                                    a.get("cTime"), lang="en", extra={"sub": a.get("annSubType")}))
                if not rows or int(rows[-1]["cTime"]) < cutoff:
                    break
                cursor = rows[-1]["annId"]
                time.sleep(0.5)
    return out


def bitunix():
    out = []
    with client() as c:
        u = "https://support.bitunix.com/api/v2/help_center/en-us/articles.json?sort_by=created_at&sort_order=desc&per_page=80"
        d = check(c.get(u)).json()
        for a in d.get("articles", []):
            out.append(item("Bitunix", "api", f"bitunix:{a['id']}", a["title"], a["html_url"],
                            a.get("created_at"), text=html_to_text(a.get("body") or "", 15000), lang="en"))
    return out


def _dt(v):
    s = iso(v)
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def bybit_article_url(url, locale):
    base = "https://announcements.bybit.com"
    full = url if url.startswith("http") else base + url
    # 俄语栏目也会返回不带语言的 /article/，默认站点不一定包含该期规则。
    if locale == "ru-RU" and full.startswith(base + "/article/"):
        return base + "/ru-RU" + full[len(base):]
    return full


def bybit():
    """公告页内嵌的 __NEXT_DATA__（官方 API 对本机地区屏蔽，不绕过）。自带活动起止时间。

    英文站与俄语站分开请求：某一语言站被地区限制（403）只跳过该站，不影响另一种语言；
    每站按 page 往前翻，翻到 LOOKBACK_DAYS 之前就停。
    """
    out = []
    cutoff = datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)
    with client() as c:
        for loc in ("en", "ru-RU"):
            for page in range(1, 4):
                u = f"https://announcements.bybit.com/{loc}/?category=latest_activities&page={page}"
                try:
                    h = check(c.get(u)).text
                except Blocked:
                    break            # 该语言站被拒：跳过，另一种语言照常采
                m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', h, re.S)
                if not m:
                    break
                try:
                    lst = json.loads(m.group(1))["props"]["pageProps"]["articleInitEntity"]["list"]
                except (KeyError, TypeError, ValueError):
                    break
                if not lst:
                    break
                oldest = None
                for a in lst:
                    url = bybit_article_url(a["url"], loc)
                    extra = {k: a.get(k) for k in ("start_date_timestamp", "end_date_timestamp")}
                    pub = a.get("publish_time") or a.get("date_timestamp")
                    d = _dt(pub)
                    if d and (oldest is None or d < oldest):
                        oldest = d
                    if d and d < cutoff:       # 超出回看窗口的旧公告不要
                        continue
                    out.append(item("Bybit", "html", f"bybit:{loc}:{a.get('objectID') or url}", a["title"], url,
                                    pub, text=a.get("description") or "", lang=loc[:2], extra=extra))
                if oldest and oldest < cutoff:
                    break
                time.sleep(0.5)
    return out


def lbank():
    out = []
    with client() as c:
        h = check(c.get("https://www.lbank.com/support/sections/CO00000058")).text
        pat = (r'<a href="(/support/articles/\d+)"><span[^>]*>([^<]+)</span></a></div>'
               r'<div[^>]*data-article-publish-time="(\d+)"')
        for path, title, ts in re.findall(pat, h):
            out.append(item("LBank", "html", f"lbank:{path}", html_to_text(title), "https://www.lbank.com" + path,
                            ts, lang="en"))
    return out


def weex():
    """WEEX 帮助中心底层是 Zendesk，公开接口带发布时间和正文。"""
    out = []
    with client() as c:
        u = ("https://weexsupport.zendesk.com/api/v2/help_center/en-us/sections/18540506359065/articles.json"
             "?sort_by=created_at&sort_order=desc&per_page=50")
        d = check(c.get(u)).json()
        for a in d.get("articles", []):
            out.append(item("WEEX", "api", f"weex:{a['id']}", a["title"], f"https://www.weex.com/help/articles/{a['id']}",
                            a.get("created_at"), text=html_to_text(a.get("body") or "", 15000), lang="en"))
    return out
