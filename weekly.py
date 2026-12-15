"""竞品周报（俄乌）：AI 联网搜索 → 程序读原文逐条核实 → 只用核实过的事实写周报。

流程（和人工写周报的做法一致）：
1. 搜索：按主题让模型联网搜索这一周的事件，每条事实必须带来源链接。
   站内已采集的快讯（俄 / 乌主题）和合约活动作为线索一起给模型。
2. 核实：程序自己去打开每个来源链接读正文（被人机验证挡住的不绕过），
   再让模型对照原文判断“这句话原文里有没有”，并摘出原句。
   原文读不到时，让模型换个查询再联网搜一次找佐证。
   官方来源支持，或两个不同网站都支持 → 已核实；只有一个来源 → 单一来源；没有 → 不写进周报。
3. 写作：只用已核实 / 单一来源的事实写精简周报；来源链接和核实情况由程序生成，不让模型自己写链接。

命令行：python weekly.py 2026-12-07   （参数是周一日期，默认上一周）
"""
import json
import re
import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

import config
import db
from analyze import _env, _flatten_binance, _json_from_text
from collectors.common import Blocked, check, client, html_to_text

LOCK = threading.Lock()

# 搜索主题（只看俄乌，不含波兰）：每个主题拆成 2-3 个窄方向分别搜，一次只搜一个方向更稳定
TOPICS = [
    ("ru_reg", "俄罗斯监管", [
        "Bank of Russia, Ministry of Finance, State Duma and government decisions, laws and bills on crypto: taxes "
        "(including VAT on USDT / stablecoins), rules for retail and non-resident investors, criminal liability for "
        "illegal crypto exchange, advertising bans, access to foreign exchanges.",
        "Crypto trading inside Russia: Moscow Exchange (MOEX) and SPB Exchange crypto trading and crypto futures / "
        "perpetuals, banks and brokers (Sber, VTB, T-Bank, Alfa) — launch dates, volumes, client numbers.",
    ]),
    ("ua_reg", "乌克兰监管", [
        "Ukraine virtual assets law (bill 10225-d): Verkhovna Rada, president signature, NSSMC secondary rules, "
        "licensing of exchanges, crypto taxation.",
        "Ukraine National Bank, NSSMC, tax service, cyber police or SBU actions involving crypto exchanges, P2P "
        "trading, card payments or fraud schemes.",
    ]),
    ("sanctions", "制裁与跨境", [
        "EU sanctions against Russia that concern crypto: sanctions packages, crypto service providers in Kyrgyzstan "
        "or other third countries, the A7A5 rouble stablecoin.",
        "US Treasury OFAC / FinCEN or UK actions against Russia-linked crypto exchanges or services (Garantex, Grinex, "
        "MEXC, A7), and exchanges restricting Russian users because of sanctions.",
    ]),
    ("rivals", "竞品在俄乌的动作", [
        "Binance, Bybit, OKX, Bitget in Russia, Ukraine or the CIS: restrictions, exits, licences, local payment "
        "methods, P2P changes, partnerships, Russian- or Ukrainian-language campaigns.",
        "MEXC, Gate, KuCoin, HTX, WhiteBIT, BloFin, WEEX, LBank, Bitunix in Russia, Ukraine or the CIS: restrictions, "
        "licences, payment methods, P2P changes, partnerships, Russian- or Ukrainian-language campaigns.",
    ]),
    ("futures", "竞品合约动作", [
        "Binance and Bybit futures this week: newly listed perpetual contracts (stock, ETF, index, commodity, new "
        "tokens), leverage or fee changes, large futures trading campaigns with prize pools. Use official "
        "announcement pages.",
        "OKX and Bitget futures this week: newly listed perpetual contracts (stock, ETF, index, commodity), leverage "
        "or fee changes, large futures trading campaigns with prize pools. Use official announcement pages.",
        "MEXC, Gate, KuCoin futures this week: newly listed stock / commodity perpetuals, futures trading campaigns "
        "with large prize pools (amount, dates, rules). Use official announcement pages or press releases.",
    ]),
]
TOPIC_CN = {k: n for k, n, _ in TOPICS}
SUBTASKS = [(k, n, brief) for k, n, briefs in TOPICS for brief in briefs]

# 官方来源：一个官方页面支持即可算已核实
OFFICIAL_DOMAINS = (
    "cbr.ru", "minfin.gov.ru", "duma.gov.ru", "moex.com", "spbexchange.ru", "kremlin.ru", "government.ru",
    "rada.gov.ua", "bank.gov.ua", "nssmc.gov.ua", "president.gov.ua", "kmu.gov.ua", "tax.gov.ua",
    "europa.eu", "consilium.europa.eu", "treasury.gov", "fincen.gov", "ofac.treasury.gov", "federalregister.gov",
    "binance.com", "bybit.com", "okx.com", "bitget.com", "mexc.com", "gate.com", "gate.io", "kucoin.com",
    "htx.com", "whitebit.com", "blofin.com", "weex.com", "lbank.com", "bitunix.com",
)

STATUS_CN = {"verified": "已核实", "single": "单一来源", "unsupported": "未通过", "out_of_week": "不在本周",
             "unreadable": "原文读不到"}

SEARCH_SYSTEM = """你是加密交易所 BingX 合约运营的竞品与监管研究员，负责找出指定一周内（UTC）俄罗斯、乌克兰市场相关的真实事件。

规则：
1. 必须联网搜索，至少换 4 种查询（英文、俄文、乌克兰文都要用到）再下结论；优先官方来源（央行、议会、交易所公告页），其次是可靠媒体。
2. 只要事件发生日期在给定周内的事实；旧闻、预告里没发生的事、评论观点都不要。
3. 每条事实写清楚谁、哪天、做了什么、关键数字；数字必须来自你打开过的来源，不要估算。
4. 每条事实给出 1-3 个能直接打开的来源链接（具体文章页，不要首页或搜索页）。
5. 不要列日常运维公告：资金费率间隔调整、维护、拆股 / 并股导致的下架重上、个别币种杠杆微调等。
6. 不涉及波兰市场。确实没有找到就返回空列表，不要凑数。最多 6 条。

只输出一个 JSON 对象，不要 Markdown 代码块，格式：
{"facts":[{"date":"YYYY-MM-DD","headline":"中文短标题（15 字内）","claim":"中文事实陈述，含日期和关键数字","urls":["https://..."]}]}"""

VERIFY_SYSTEM = """你是事实核查员。给你一条事实陈述和几个来源网页的正文，逐个判断该来源是否支持这条陈述。

规则：
1. supports：yes = 原文明确写了陈述里的关键事实和数字；partial = 原文支持主要事实但有数字 / 日期 / 主体对不上；no = 原文没有或相矛盾。
2. quote：从原文里摘一句最能支持（或反驳）的原句，保留原语言，不超过 300 字；没有就留空。
3. event_date：原文显示的事件发生日期（YYYY-MM-DD），看不出就留空。
4. corrected_claim：用中文改写成原文能完全支持的说法（去掉原文没有的数字和细节）；完全支持就原样返回。
5. 只根据给出的正文判断，不要用自己的知识补充。

只输出一个 JSON 对象，不要 Markdown 代码块，格式：
{"sources":[{"url":"...","supports":"yes|partial|no","quote":"..."}],"event_date":"","corrected_claim":"..."}"""

RECHECK_SYSTEM = """你是事实核查员。联网搜索，找一个能直接支持下面这条陈述的来源页面（不要用题目里已给的链接所在的网站）。
只输出一个 JSON 对象，不要 Markdown 代码块：
{"supported":"yes|partial|no","url":"https://...","quote":"原文原句（保留原语言，300 字内）","event_date":"YYYY-MM-DD 或空"}"""

WRITE_SYSTEM = """你是 BingX 合约运营，写《BingX 俄乌市场竞品动态周报》。只能使用给出的事实（每条有编号），不要补充任何没给出的事实、数字或推测。

格式和写法：
1. 两个板块：“一、俄乌市场”（俄罗斯监管、乌克兰监管、制裁、竞品在俄乌的动作）和“二、竞品合约动作”。某板块没有事实就不输出这个板块。
2. 每个条目：headline 是小标题（10-18 字，概括结论，纯文字不要加 ** 符号）；text 是 1-3 句正文。同一件事的多条事实合并成一个条目。
3. 日期写成 12.8 这种格式，关键日期和数字用 **加粗**。
4. 机构、法案、产品名第一次出现时加一句话括注，例如“NSSMC（乌克兰证券委）”。
5. 简洁：不写套话，不写“据悉”“值得一提”，不写“名额有限，先到先得”。
6. 对运营没有参考价值的事实（日常运维公告、和俄乌及合约业务都无关的事）直接不写。
7. 标为“单一来源”的事实可以写，但不要写成确定的大结论。
8. insights 写 2-3 条对 BingX 合约运营的启示，每条一句，必须基于上面的事实。
9. fact_ids 填该条目用到的事实编号。

只输出一个 JSON 对象，不要 Markdown 代码块，格式：
{"sections":[{"title":"一、俄乌市场","items":[{"headline":"...","text":"...","fact_ids":[1,2]}]}],"insights":["..."]}"""


# ---------------- 工具 ----------------

def _client():
    import openai
    return openai.OpenAI(api_key=_env("OPENAI_API_KEY"), base_url=_env("OPENAI_BASE_URL") or None,
                         timeout=600, max_retries=2)


def _ask(system, user, search=False):
    """调用 Responses 接口；search=True 时打开联网搜索工具。返回解析好的 JSON。"""
    kw = dict(model=config.REPORT_AI_MODEL, instructions=system, input=user)
    if search:
        kw["tools"] = [{"type": "web_search"}]
    resp = _client().responses.create(**kw)
    return _json_from_text(resp.output_text)


def clean_url(u):
    """去掉 utm 之类的跟踪参数。"""
    try:
        p = urlparse(u.strip())
        q = [(k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith("utm_")]
        return urlunparse(p._replace(query=urlencode(q), fragment=""))
    except ValueError:
        return u


def domain(u):
    d = (urlparse(u).hostname or "").lower()
    return d[4:] if d.startswith("www.") else d


def is_official(u):
    d = domain(u)
    return any(d == o or d.endswith("." + o) for o in OFFICIAL_DOMAINS)


def fetch_text(url):
    """读来源正文；人机验证 / 拒绝访问一律不绕过，返回 (正文, 说明)。
    站内已采集过的公告直接用库里的正文；Binance 公告页是脚本渲染的，走它自己的公告接口（和采集器一致）。"""
    with db.conn() as c:
        row = c.execute("SELECT text FROM items WHERE url=? OR url=?", (url, url.rstrip("/"))).fetchone()
    if row and len(row["text"] or "") > 300:
        return row["text"], ""
    try:
        with client() as c:
            m = re.search(r"binance\.com/[\w-]+/support/announcement/(?:detail/)?(?:[\w-]*-)?([0-9a-f]{32})", url)
            if m:
                d = check(c.get("https://www.binance.com/bapi/composite/v1/public/cms/article/detail/query"
                                f"?articleCode={m.group(1)}")).json()["data"]
                out = []
                _flatten_binance(json.loads(d["body"]), out)
                t = d.get("title", "") + "\n" + "".join(out)
                return (t, "") if len(t) > 200 else ("", "公告接口没有正文")
            r = check(c.get(url))
        ctype = r.headers.get("content-type", "html")
        if "pdf" in ctype or url.lower().endswith(".pdf"):
            return "", "PDF 文件，未读取"
        if "html" not in ctype:
            return "", "不是网页"
        t = html_to_text(r.text, limit=40000)
        if len(t) < 800:  # 前端渲染的页面：正文在内嵌 JSON 里
            nd = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
            if nd:
                t += "\n" + html_to_text(nd.group(1).replace("\\u003c", "<").replace("\\u003e", ">"), limit=40000)
        return (t, "") if len(t) > 200 else ("", "正文太短（可能需要脚本渲染）")
    except Blocked as e:
        return "", f"被拒绝：{str(e)[:60]}"
    except Exception as e:
        return "", f"{type(e).__name__}：{str(e)[:60]}"


def _excerpt(text, claim, n=7000):
    """正文太长时，截取和陈述里数字 / 关键词最相关的一段。"""
    if len(text) <= n:
        return text
    keys = re.findall(r"\d[\d.,]*|[A-Za-z]{4,}|[Ѐ-ӿ]{5,}", claim)
    best, best_score = 0, -1
    for start in range(0, len(text) - n + 1, 1500):
        seg = text[start:start + n]
        score = sum(seg.count(k) for k in keys)
        if score > best_score:
            best, best_score = start, score
    return text[best:best + n]


def _log(rid, msg):
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    with db.conn() as c:
        old = c.execute("SELECT log FROM reports WHERE id=?", (rid,)).fetchone()["log"] or ""
        c.execute("UPDATE reports SET log=?, step=? WHERE id=?", (old + line + "\n", msg[:80], rid))


# ---------------- 第 1 步：搜索 ----------------

def _leads(week, week_end):
    """站内线索：本周俄 / 乌主题快讯标题 + 本周合约活动。"""
    a, b = week.isoformat(), (week_end + timedelta(days=1)).isoformat()
    with db.conn() as c:
        nf = c.execute("SELECT created_at, title FROM newsflashes WHERE (tags LIKE '%俄罗斯%' OR tags LIKE '%乌克兰%') "
                       "AND created_at>=? AND created_at<? ORDER BY created_at DESC LIMIT 40", (a, b)).fetchall()
        camps = c.execute("SELECT i.exchange, i.url, COALESCE(NULLIF(k.name_cn,''), i.title) name, k.pool, k.start_at "
                          "FROM campaigns k JOIN items i ON i.id=k.item_id WHERE k.is_futures=1 AND k.status!='排除' "
                          "AND COALESCE(NULLIF(k.start_at,''), i.published_at)>=? "
                          "AND COALESCE(NULLIF(k.start_at,''), i.published_at)<? LIMIT 40", (a, b)).fetchall()
    news = "\n".join(f"- {r['created_at'][:10]} {r['title']}" for r in nf)
    acts = "\n".join(f"- {r['exchange']}：{r['name']}（奖池 {r['pool'] or '未写'}）{r['url']}" for r in camps)
    return news, acts


def search_topic(key, name, brief, week, week_end, news, acts):
    hint = ""
    if key in ("ru_reg", "ua_reg", "sanctions", "rivals") and news:
        hint = f"\n\n站内快讯里本周提到俄 / 乌的标题（只是线索，必须自己找到原始来源再写）：\n{news}"
    if key in ("futures", "rivals") and acts:
        hint += f"\n\n站内已采集到的本周合约活动（线索，可直接用其中的官方链接）：\n{acts}"
    user = (f"统计周（UTC）：{week.isoformat()} 至 {week_end.isoformat()}\n主题：{name}\n搜索方向：{brief}{hint}")
    data = _ask(SEARCH_SYSTEM, user, search=True)
    if not data.get("facts"):  # 偶尔模型只搜一两次就放弃，空结果再试一次
        data = _ask(SEARCH_SYSTEM, user + "\n\n上一次没有找到结果。请换不同的关键词和语言再仔细搜索一遍。", search=True)
    out = []
    for f in (data.get("facts") or [])[:6]:
        urls = []
        for u in f.get("urls") or []:
            u = clean_url(str(u))
            if u.startswith("http") and u not in urls:
                urls.append(u)
        if f.get("claim") and urls:
            out.append(dict(topic=key, date=str(f.get("date") or "")[:10], headline=str(f.get("headline") or "")[:40],
                            claim=str(f["claim"]), urls=urls[:3]))
    return out


# ---------------- 第 2 步：核实 ----------------

def _in_week(d, week, week_end):
    try:
        x = date.fromisoformat((d or "")[:10])
    except ValueError:
        return None
    return week <= x <= week_end


def verify_fact(f, week, week_end):
    """返回 (status, final_claim, checks, note)。"""
    checks, readable = [], []
    for u in f["urls"]:
        text, why = fetch_text(u)
        if text:
            readable.append((u, text))
        else:
            checks.append(dict(url=u, supports="unreadable", quote="", note=why))
    final, event_date = f["claim"], ""
    if readable:
        user = f"待核实陈述：{f['claim']}\n陈述里的日期：{f['date']}\n\n" + "\n\n".join(
            f"===== 来源 {i + 1}：{u} =====\n{_excerpt(t, f['claim'])}" for i, (u, t) in enumerate(readable))
        res = _ask(VERIFY_SYSTEM, user)
        srcs = res.get("sources") or []
        got = {s.get("url"): s for s in srcs}
        for i, (u, _) in enumerate(readable):
            s = got.get(u) or (srcs[i] if i < len(srcs) else {})
            checks.append(dict(url=u, supports=s.get("supports") or "no", quote=(s.get("quote") or "")[:300], note=""))
        final = res.get("corrected_claim") or f["claim"]
        event_date = res.get("event_date") or ""
    ok = [c for c in checks if c["supports"] in ("yes", "partial")]
    # 原文都读不到或都不支持：换个查询再联网找一次佐证（算一个来源）
    if not ok:
        try:
            used = ", ".join(domain(u) for u in f["urls"])
            res = _ask(RECHECK_SYSTEM, f"陈述：{f['claim']}\n日期：{f['date']}\n已给出的来源网站：{used}", search=True)
            if res.get("supported") in ("yes", "partial") and str(res.get("url", "")).startswith("http"):
                checks.append(dict(url=clean_url(res["url"]), supports=res["supported"],
                                   quote=(res.get("quote") or "")[:300], note="二次联网搜索找到（模型搜索结果，程序未读原文）"))
                event_date = event_date or res.get("event_date") or ""
                ok = [checks[-1]]
        except Exception as e:
            checks.append(dict(url="", supports="no", quote="", note=f"二次搜索失败：{type(e).__name__}"))
    if not ok:
        all_unreadable = all(c["supports"] == "unreadable" for c in checks if c["url"])
        return ("unreadable" if all_unreadable else "unsupported"), final, checks, ""
    if _in_week(event_date or f["date"], week, week_end) is False:
        return "out_of_week", final, checks, f"事件日期 {event_date or f['date']}"
    # 程序自己读到原文的才算硬证据；二次搜索只是模型的搜索结果，单独不能算“已核实”
    read_ok = [c for c in ok if not c.get("note")]
    domains = {domain(c["url"]) for c in ok}
    if read_ok and (any(is_official(c["url"]) and c["supports"] == "yes" for c in read_ok) or len(domains) >= 2):
        return "verified", final, checks, ""
    return "single", final, checks, ""


# ---------------- 第 3 步：写作 ----------------

def write_report(rid, week, week_end, facts):
    lines = []
    for f in facts:
        tag = "（单一来源）" if f["status"] == "single" else ""
        lines.append(f"[{f['id']}] {TOPIC_CN.get(f['topic'], f['topic'])} | {f['date']} | {f['final_claim']}{tag}")
    user = f"统计周（UTC）：{week.isoformat()} 至 {week_end.isoformat()}\n\n可用事实：\n" + "\n".join(lines)
    return _ask(WRITE_SYSTEM, user)


def _plain(t):
    return re.sub(r"\*+", "", str(t or "")).strip()


def to_markdown(r, content, facts):
    """周报正文 + 核实情况 + 来源（来源由程序按事实生成，不由模型写）。"""
    week = date.fromisoformat(r["week"])
    we = week + timedelta(days=6)
    by_id = {f["id"]: f for f in facts}
    out = [f"**BingX 俄乌市场 {week.year} 年 {week.month} 月 {week.day} 日-{we.month} 月 {we.day} 日竞品动态整体分析**", ""]
    for sec in content.get("sections") or []:
        out += [f"**{sec.get('title', '')}**", ""]
        for it in sec.get("items") or []:
            out += [f"**{_plain(it.get('headline'))}**：{it.get('text', '')}", ""]
    if content.get("insights"):
        out += ["**启示**：", ""] + [f"{i + 1}. {x}" for i, x in enumerate(content["insights"])] + [""]
    out += ["---", "", "**核实情况**", ""]
    used = [f for f in facts if f["status"] in ("verified", "single")]
    out.append(f"- 共找到 {len(facts)} 条候选事实，写进周报 {len(used)} 条"
               f"（已核实 {sum(f['status'] == 'verified' for f in facts)}，单一来源 {sum(f['status'] == 'single' for f in facts)}）。")
    for f in facts:
        if f["status"] == "single":
            out.append(f"- 单一来源：{f['final_claim']}")
    dropped = [f for f in facts if f["status"] not in ("verified", "single")]
    if dropped:
        out.append(f"- 没写进周报 {len(dropped)} 条：" + "；".join(
            f"{f['headline'] or f['claim'][:20]}（{STATUS_CN.get(f['status'], f['status'])}）" for f in dropped))
    out += ["", "**主要来源**", ""]
    for sec in content.get("sections") or []:
        for it in sec.get("items") or []:
            links = []
            for fid in it.get("fact_ids") or []:
                for c in by_id.get(fid, {}).get("checks", []):
                    if c["url"] and c["supports"] in ("yes", "partial") and c["url"] not in [x for _, x in links]:
                        links.append((domain(c["url"]), c["url"]))
            if links:
                out.append(f"- {_plain(it.get('headline'))}：" + "、".join(f"[{d}]({u})" for d, u in links))
    return "\n".join(out).strip() + "\n"


# ---------------- 主流程 ----------------

def is_running():
    if LOCK.locked():
        return True
    since = (datetime.now(timezone.utc) - timedelta(minutes=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.conn() as c:
        return bool(c.execute("SELECT 1 FROM reports WHERE status='running' AND started_at>=?", (since,)).fetchone())


def create(week):
    with db.conn() as c:
        cur = c.execute("INSERT INTO reports(week, status, started_at, model, step, log) VALUES(?,?,?,?,?,?)",
                        (week.isoformat(), "running", db.now_iso(), config.REPORT_AI_MODEL, "排队中", ""))
        return cur.lastrowid


def run(rid):
    if not LOCK.acquire(blocking=False):
        return
    try:
        with db.conn() as c:
            r = c.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
        week = date.fromisoformat(r["week"])
        week_end = week + timedelta(days=6)
        news, acts = _leads(week, week_end)

        # 1. 搜索
        _log(rid, f"第 1 步：按 {len(TOPICS)} 个主题、{len(SUBTASKS)} 个方向联网搜索（站内线索：快讯 {news.count(chr(10)) + bool(news)} 条、"
                  f"合约活动 {acts.count(chr(10)) + bool(acts)} 个）")
        cand, seen_urls = [], set()
        with ThreadPoolExecutor(4) as ex:
            futs = {ex.submit(search_topic, k, n, b, week, week_end, news, acts): f"{n} {i + 1}"
                    for i, (k, n, b) in enumerate(SUBTASKS)}
            for fu in futs:
                try:
                    got = fu.result()
                    # 不同方向可能搜到同一件事：来源链接和日期都相同的只留一条
                    new = [f for f in got if (tuple(sorted(f["urls"])), f["date"]) not in seen_urls]
                    for f in new:
                        seen_urls.add((tuple(sorted(f["urls"])), f["date"]))
                    cand += new
                    _log(rid, f"搜索「{futs[fu]}」：找到 {len(got)} 条" + (f"（去重后 {len(new)}）" if len(new) < len(got) else ""))
                except Exception as e:
                    _log(rid, f"搜索「{futs[fu]}」失败：{type(e).__name__} {str(e)[:120]}")
        with db.conn() as c:
            for f in cand:
                f["id"] = c.execute("INSERT INTO report_facts(report_id, topic, date, headline, claim, urls, status) "
                                    "VALUES(?,?,?,?,?,?,?)", (rid, f["topic"], f["date"], f["headline"], f["claim"],
                                                              json.dumps(f["urls"], ensure_ascii=False),
                                                              "pending")).lastrowid

        # 2. 核实
        _log(rid, f"第 2 步：逐条打开来源核实，共 {len(cand)} 条")

        def _one(f):
            try:
                st, final, checks, note = verify_fact(f, week, week_end)
            except Exception as e:
                st, final, checks, note = "unsupported", f["claim"], [], f"核实出错：{type(e).__name__} {str(e)[:80]}"
            with db.conn() as c:
                c.execute("UPDATE report_facts SET status=?, final_claim=?, checks=?, note=? WHERE id=?",
                          (st, final, json.dumps(checks, ensure_ascii=False), note, f["id"]))
            f.update(status=st, final_claim=final, checks=checks, note=note)
            return st

        done = 0
        with ThreadPoolExecutor(4) as ex:
            for st in ex.map(_one, cand):
                done += 1
                if done % 5 == 0 or done == len(cand):
                    _log(rid, f"已核实 {done} / {len(cand)} 条")
        stat = {k: sum(f["status"] == k for f in cand) for k in STATUS_CN}
        _log(rid, "核实结果：" + "，".join(f"{STATUS_CN[k]} {n}" for k, n in stat.items() if n))

        # 3. 写作
        usable = [f for f in cand if f["status"] in ("verified", "single")]
        if not usable:
            raise RuntimeError("没有通过核实的事实，周报没有生成")
        _log(rid, f"第 3 步：用 {len(usable)} 条核实过的事实写周报")
        content = write_report(rid, week, week_end, usable)
        md = to_markdown(r, content, cand)
        with db.conn() as c:
            c.execute("UPDATE reports SET status='ok', finished_at=?, content=?, markdown=? WHERE id=?",
                      (db.now_iso(), json.dumps(content, ensure_ascii=False), md, rid))
        _log(rid, "完成")
    except Exception as e:
        traceback.print_exc()
        with db.conn() as c:
            c.execute("UPDATE reports SET status='error', finished_at=? WHERE id=?", (db.now_iso(), rid))
        _log(rid, f"失败：{type(e).__name__} {str(e)[:200]}")
    finally:
        LOCK.release()


def load(rid):
    with db.conn() as c:
        r = c.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
        fs = c.execute("SELECT * FROM report_facts WHERE report_id=? ORDER BY id", (rid,)).fetchall()
    facts = []
    for f in fs:
        d = dict(f)
        d["urls"] = json.loads(f["urls"] or "[]")
        d["checks"] = json.loads(f["checks"] or "[]")
        facts.append(d)
    return r, facts


if __name__ == "__main__":
    db.init()
    today = date.today()
    wk = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else today - timedelta(days=today.weekday() + 7)
    rid = create(wk - timedelta(days=wk.weekday()))
    run(rid)
    r, _ = load(rid)
    print(r["markdown"] or r["log"])
