"""网页：活动列表与筛选、人工核实、运行记录、按周导出 Excel。

启动：.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8800
"""
import csv
import hmac
import io
import json
import re
import threading
import time
import traceback
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode

from fastapi import FastAPI, Form, Request
from starlette.middleware.sessions import SessionMiddleware
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import config
import db
import export_xlsx
import newsflash
import pipeline
import weekly
from analyze import OK_CN, RESTRICTED_SCOPES, SCOPE_CN, _env

db.init()
T = Jinja2Templates(directory=str(config.BASE / "templates"))


def _scheduler():
    """可选：网站进程内每天定时跑（服务器上更推荐用 cron 调 pipeline.py）。"""
    last = None
    while True:
        now = datetime.now()
        if now.strftime("%H:%M") == config.SCHEDULE_AT and last != now.date():
            last = now.date()
            pipeline.run()
        time.sleep(30)


def _newsflash_scheduler():
    """快讯增量监听：每 NEWSFLASH_INTERVAL_MIN 分钟同步一次（按上次成功时间计算下次到期）。"""
    interval = max(60, config.NEWSFLASH_INTERVAL_MIN * 60)
    while True:
        try:
            last = newsflash.last_sync_at()
            now = datetime.now(timezone.utc)
            due = 0.0 if not last else max(0.0, interval - (now - last).total_seconds())
            if due > 0:
                time.sleep(min(due, 300))
                continue
            newsflash.sync()
        except Exception:
            traceback.print_exc()
        time.sleep(5)


@asynccontextmanager
async def lifespan(_app):
    if config.SCHEDULE_AT:
        threading.Thread(target=_scheduler, daemon=True).start()
    if config.NEWSFLASH_INTERVAL_MIN > 0:
        threading.Thread(target=_newsflash_scheduler, daemon=True).start()
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


# ---------- 登录（部署到服务器必须开）----------
# 账号密码在 .env：APP_USER / APP_PASSWORD；APP_SECRET 用来签名登录 cookie。
# 服务器走 HTTPS 时在 .env 设 COOKIE_SECURE=1。
PUBLIC_PATHS = ("/login", "/static/", "/healthz")
_FAILS = {}  # ip -> [失败时间戳]，10 分钟内最多 5 次


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    if path.startswith(PUBLIC_PATHS) or request.session.get("user"):
        return await call_next(request)
    if request.method == "GET":
        nxt = path + (("?" + request.url.query) if request.url.query else "")
        return go("/login?" + urlencode({"next": nxt}))
    return Response("请先登录", status_code=401)


app.add_middleware(SessionMiddleware, secret_key=_env("APP_SECRET") or "dev-only-change-me",
                   session_cookie="jp_session", max_age=14 * 86400, same_site="lax",
                   https_only=_env("COOKIE_SECURE") == "1")


def _safe_next(nxt):
    return nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/login")
def login_page(req: Request, next: str = "/", err: str = ""):
    return T.TemplateResponse(req, "login.html", dict(next=_safe_next(next), err=err,
                                                      configured=bool(_env("APP_PASSWORD"))))


@app.post("/login")
def login(req: Request, username: str = Form(""), password: str = Form(""), next: str = Form("/")):
    ip = req.client.host if req.client else "?"
    now = time.time()
    fails = [t for t in _FAILS.get(ip, []) if now - t < 600]
    if len(fails) >= 5:
        return go("/login?" + urlencode({"next": next, "err": "尝试次数太多，请 10 分钟后再试"}))
    user, pwd = _env("APP_USER") or "", _env("APP_PASSWORD") or ""
    if pwd and hmac.compare_digest(username, user) and hmac.compare_digest(password, pwd):
        _FAILS.pop(ip, None)
        req.session.clear()
        req.session["user"] = user
        return go(_safe_next(next))
    _FAILS[ip] = fails + [now]
    return go("/login?" + urlencode({"next": next, "err": "账号或密码不对"}))


@app.post("/logout")
def logout(req: Request):
    req.session.clear()
    return go("/login")
app.mount("/static", StaticFiles(directory=str(config.BASE / "static")), name="static")
T.env.globals.update(OK_CN=OK_CN, SCOPE_CN=SCOPE_CN, RESTRICTED=RESTRICTED_SCOPES)
T.env.globals["delta6"] = timedelta(days=6)


def _cycle_days(start, end):
    """活动周期：起止日期（UTC 字符串）之间含首尾的天数。"""
    try:
        a, b = date.fromisoformat((start or "")[:10]), date.fromisoformat((end or "")[:10])
        return f"{(b - a).days + 1} 天" if b >= a else ""
    except ValueError:
        return ""


T.env.globals["cycle_days"] = _cycle_days


def _dt(v):
    """'2026-12-10T08:00:00Z' / '2026-12-10 08:00' → '12-10 08:00'"""
    v = (v or "").replace("T", " ").rstrip("Z")
    return v[5:16] if len(v) >= 16 else (v[5:10] if len(v) >= 10 else v)


def _dt8(v):
    """UTC ISO → 北京时间 'MM-DD HH:MM'。"""
    try:
        d = datetime.fromisoformat((v or "").replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=8)))
        return d.strftime("%m-%d %H:%M")
    except ValueError:
        return _dt(v)


T.env.filters["dt"] = _dt
T.env.filters["dt8"] = _dt8


def _md_inline(v):
    """周报正文：先转义，再把 **加粗** 和 [文字](链接) 变成 HTML。"""
    from markupsafe import Markup, escape
    t = str(escape(v or ""))
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>', t)
    return Markup(t)


T.env.filters["md"] = _md_inline
T.env.globals["domain"] = weekly.domain


def source_status():
    """侧边栏状态灯：最近一次运行里各交易所来源的结果。ok / manual / fail / none"""
    manual = {ex for ex, _, _ in config.MANUAL_SOURCES if ex in ("Gate", "BloFin", "WhiteBIT")}
    with db.conn() as c:
        last = c.execute("SELECT log FROM runs WHERE status!='running' ORDER BY id DESC LIMIT 1").fetchone()
    log = json.loads(last["log"]) if last else []
    out = []
    for e in config.EXCHANGES:
        xs = [x for x in log if x["exchange"] == e]
        if any("失败" in x["status"] for x in xs):
            st = "fail"
        elif e in manual:
            st = "manual"
        elif xs:
            st = "ok"
        else:
            st = "none"
        out.append((e, st))
    return out


T.env.globals["source_status"] = source_status


def newsflash_status():
    """侧边栏快讯来源状态：(状态, 文案)。ok / manual / fail / none"""
    with db.conn() as c:
        r = c.execute("SELECT * FROM newsflash_runs ORDER BY id DESC LIMIT 1").fetchone()
    if not r:
        return "none", "快讯：尚未同步"
    when = _dt8(r["started_at"])
    if r["status"] == "running":
        return "manual", "快讯：同步中…"
    if r["status"] == "error":
        return "fail", f"快讯：上次同步失败（{when}）"
    if r["status"] == "partial":
        return "manual", f"快讯：上次部分失败（{when}）"
    return "ok", f"快讯：{when} 已同步"


T.env.globals["newsflash_status"] = newsflash_status


def go(url):
    return RedirectResponse(url, status_code=303)


def monday_of(d: date):
    return d - timedelta(days=d.weekday())


def weeks():
    m = monday_of(date.today())
    return [m - timedelta(weeks=i) for i in range(0, 8)]


def news_ai_ready():
    """快讯分析模型是否已配置（NEWS_AI_API_KEY 优先，否则看对应供应商的 key）。"""
    from dotenv import dotenv_values
    import os
    env = dotenv_values(config.BASE / ".env")
    if env.get("NEWS_AI_API_KEY") or os.getenv("NEWS_AI_API_KEY"):
        return True
    prov = config.NEWS_AI_PROVIDER
    if prov == "claude":
        k = "ANTHROPIC_API_KEY"
    elif prov in ("openai", "openai_responses", "responses"):
        k = "OPENAI_API_KEY"
    else:
        return False
    return bool(env.get(k) or os.getenv(k))


def ai_ready():
    from dotenv import dotenv_values
    import os
    env = dotenv_values(config.BASE / ".env")
    if config.AI_PROVIDER == "claude":
        k = "ANTHROPIC_API_KEY"
    elif config.AI_PROVIDER in ("openai", "openai_responses", "responses"):
        k = "OPENAI_API_KEY"
    else:
        return False
    return bool(env.get(k) or os.getenv(k))


def _day(v):
    try:
        return date.fromisoformat((v or "")[:10])
    except ValueError:
        return None


@app.get("/")
def overview(req: Request, week: str = ""):
    """首页数据总览：按统计周（上周 / 这周）展示活动与快讯的获取量，以及俄乌波兰相关数量。"""
    # 兼容旧列表链接：/?only=ruua 等列表参数转到活动列表页（week 只切换本页统计周，不跳转）
    if any(k in req.query_params for k in ("only", "exchange", "ru", "ua", "both", "status", "q", "range",
                                           "date_from", "date_to")):
        return RedirectResponse("/activities?" + req.url.query, status_code=303)
    today = date.today()
    this_mon = monday_of(today)
    last_mon = this_mon - timedelta(weeks=1)
    try:
        wk = monday_of(date.fromisoformat(week)) if week else last_mon
    except ValueError:
        wk = last_mon
    if wk not in (this_mon, last_mon):
        wk = last_mon
    wk_end = wk + timedelta(days=6)
    week_mode = "this" if wk == this_mon else "last"
    week_word = "这周" if week_mode == "this" else "上周"

    def _in_week(r, a, b):
        d = export_xlsx.campaign_date(r)
        return bool(d and a <= d <= b)

    with db.conn() as c:
        items_total = c.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        camps = c.execute("SELECT k.*, i.published_at FROM campaigns k JOIN items i ON i.id=k.item_id").fetchall()
        last = c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        pending = c.execute("SELECT COUNT(*) FROM items WHERE analyzed=0 AND prefilter!='skip'").fetchone()[0]
        nf_total = c.execute("SELECT COUNT(*) FROM newsflashes").fetchone()[0]
        nf_matched = c.execute("SELECT COUNT(*) FROM newsflashes WHERE tags!=''").fetchone()[0]
        nf_last = c.execute("SELECT * FROM newsflash_runs WHERE status IN ('ok','partial') "
                            "ORDER BY id DESC LIMIT 1").fetchone()
        # 快讯按北京时间日期统计（与「快讯监控」页展示口径一致）
        nf_daily = {r["d"]: (r["n"], r["m"] or 0) for r in c.execute(
            "SELECT date(created_at, '+8 hours') d, COUNT(*) n, "
            "SUM(CASE WHEN tags!='' THEN 1 ELSE 0 END) m FROM newsflashes "
            "WHERE date(created_at, '+8 hours') BETWEEN ? AND ? GROUP BY d",
            (wk.isoformat(), wk_end.isoformat())).fetchall()}
        nf_week_tabs = []
        for lbl, w in (("上周", last_mon), ("这周", this_mon)):
            we = w + timedelta(days=6)
            r = c.execute("SELECT COUNT(*) n, SUM(CASE WHEN tags!='' THEN 1 ELSE 0 END) m FROM newsflashes "
                          "WHERE date(created_at, '+8 hours') BETWEEN ? AND ?",
                          (w.isoformat(), we.isoformat())).fetchone()
            nf_week_tabs.append(dict(label=lbl, wk=w.isoformat(), on=(wk == w),
                                     n=r["n"] or 0, m=r["m"] or 0))
        nf_topics = []
        for t in config.NEWSFLASH_TOPICS:
            n = c.execute("SELECT COUNT(*) FROM newsflashes WHERE tags LIKE ?", (f"%{t}%",)).fetchone()[0]
            nw = c.execute("SELECT COUNT(*) FROM newsflashes WHERE tags LIKE ? "
                           "AND date(created_at, '+8 hours') BETWEEN ? AND ?",
                           (f"%{t}%", wk.isoformat(), wk_end.isoformat())).fetchone()[0]
            nf_topics.append(dict(name=t, count=n, week=nw))

    live = [r for r in camps if r["status"] != "排除"]

    def _act(rows):
        fut = [r for r in rows if r["is_futures"]]
        return dict(
            total=len(rows), futures=len(fut),
            ruua=sum(1 for r in rows if r["region_scope"] in RESTRICTED_SCOPES),
            unclear=sum(1 for r in rows if r["region_scope"] == "unclear"),
            by_scope=[(k, n) for k, n in
                      ((k, sum(1 for r in rows if r["region_scope"] == k))
                       for k in ("ru_only", "ua_only", "ru_ua", "cis", "ca_ua", "unclear")) if n],
            ru_yes=sum(1 for r in fut if r["ru_ok"] == "yes"),
            ru_no=sum(1 for r in fut if r["ru_ok"] == "no"),
            ru_unclear=sum(1 for r in fut if r["ru_ok"] not in ("yes", "no")),
            ua_yes=sum(1 for r in fut if r["ua_ok"] == "yes"),
            ua_no=sum(1 for r in fut if r["ua_ok"] == "no"),
            ua_unclear=sum(1 for r in fut if r["ua_ok"] not in ("yes", "no")),
            both_yes=sum(1 for r in fut if r["ru_ok"] == "yes" and r["ua_ok"] == "yes"),
            pending=sum(1 for r in rows if r["status"] == "待核实"),
        )

    wk_live = [r for r in live if _in_week(r, wk, wk_end)]
    wk_fut = [r for r in wk_live if r["is_futures"]]
    act = dict(**_act(wk_live), raw=items_total, cum=_act(live))

    nf_cur = next(t for t in nf_week_tabs if t["on"])
    nf = dict(total=nf_total, matched=nf_matched, pct=round(nf_matched * 100 / nf_total) if nf_total else 0,
              week_total=nf_cur["n"], week_matched=nf_cur["m"],
              week_pct=round(nf_cur["m"] * 100 / nf_cur["n"]) if nf_cur["n"] else 0,
              topics=nf_topics, last=nf_last)

    # 顶部周切换：上周 / 这周（切换整页统计与两张柱状图）
    week_tabs = [dict(label=lbl, wk=w, wk_end=w + timedelta(days=6), on=(wk == w), live=(w == this_mon),
                      n=sum(1 for r in live if r["is_futures"] and _in_week(r, w, w + timedelta(days=6))),
                      url=f"/?week={w.isoformat()}")
                 for lbl, w in (("上周", last_mon), ("这周", this_mon))]

    # 每日合约活动数柱状图：可切上周 / 这周（按活动开始日期，没有则按发布日期）
    tabs = [dict(label=lbl, wk=w.isoformat(), on=(wk == w),
                 n=sum(1 for r in wk_fut if _in_week(r, w, w + timedelta(days=6))))
            for lbl, w in (("上周", last_mon), ("这周", this_mon))]
    cols = []
    for i in (0, 1, 2, 3, 4, 5, 6):
        d = wk + timedelta(days=i)
        cols.append(dict(label="一二三四五六日"[i], date=f"{d:%m/%d}",
                         n=sum(1 for r in wk_fut if export_xlsx.campaign_date(r) == d),
                         today=(d == today)))
    chart = dict(cols=cols, tabs=tabs, max=max([c["n"] for c in cols] + [1]),
                 total=sum(c["n"] for c in cols), wk=wk, wk_end=wk_end,
                 is_this=(wk == this_mon))

    # 每日快讯数柱状图（全部 / 其中相关），与活动图共用上周 / 这周切换
    nf_cols = []
    for i in (0, 1, 2, 3, 4, 5, 6):
        d = wk + timedelta(days=i)
        n, m = nf_daily.get(d.isoformat(), (0, 0))
        nf_cols.append(dict(label="一二三四五六日"[i], date=f"{d:%m/%d}", n=n, m=m, today=(d == today)))
    nf_chart = dict(cols=nf_cols, tabs=nf_week_tabs, max=max([c["n"] for c in nf_cols] + [1]),
                    total=sum(c["n"] for c in nf_cols), matched=sum(c["m"] for c in nf_cols),
                    wk=wk, wk_end=wk_end, is_this=(wk == this_mon))
    return T.TemplateResponse(req, "overview.html", dict(
        act=act, nf=nf, chart=chart, nf_chart=nf_chart, last=last, pending=pending,
        running=pipeline.is_running(), week_tabs=week_tabs, week_mode=week_mode, week_word=week_word,
        wk=wk, wk_end=wk_end, wk_iso=wk.isoformat(), day_index=today.weekday() + 1,
        today_md=f"{today:%m/%d}", weekday_cn="一二三四五六日"[today.weekday()],
        active="index", page_title="数据总览"))


@app.get("/activities")
def activities(req: Request, week: str = "", exchange: str = "", only: str = "futures", ru: str = "",
               ua: str = "", both: str = "", status: str = "", q: str = "", range: str = "",
               date_from: str = "", date_to: str = ""):
    today = date.today()
    this_mon = monday_of(today)
    last_mon = this_mon - timedelta(weeks=1)
    try:
        wk = monday_of(date.fromisoformat(week)) if week else last_mon       # 默认上一周
    except ValueError:
        wk = last_mon
    week_mode = "this" if wk == this_mon else ("last" if wk == last_mon else "older")

    # 时间筛选：默认按统计周；可选近 N 天 / 进行中 / 自定义日期（跨全部活动，按活动开始日期，没有则按发布日期）
    range = range if range in ("7", "30", "90", "ongoing", "custom") else ""
    range_mode = bool(range)
    range_label = ""
    if range_mode:
        rows = export_xlsx.all_campaigns(include_excluded=True)
        if range == "custom":
            d_from = _day(date_from) or (today - timedelta(days=29))
            d_to = _day(date_to) or today
            if d_from > d_to:
                d_from, d_to = d_to, d_from
            date_from, date_to = d_from.isoformat(), d_to.isoformat()
            rows = [r for r in rows if (d := export_xlsx.campaign_date(r)) and d_from <= d <= d_to]
            range_label = f"自定义日期 {d_from:%m/%d} – {d_to:%m/%d}"
        elif range == "ongoing":
            def _ongoing(r):
                sd = export_xlsx.campaign_date(r)
                ed = _day(r["end_at"])
                if sd is None or sd > today:
                    return False
                if ed is not None:
                    return ed >= today
                return sd >= today - timedelta(days=30)   # 未公布结束时间：开始 30 天内算进行中
            rows = [r for r in rows if _ongoing(r)]
            range_label = "进行中（开始 ≤ 今天 ≤ 结束；未公布结束时间按开始 30 天内算）"
        else:
            n = int(range)
            d_from, d_to = today - timedelta(days=n - 1), today
            rows = [r for r in rows if (d := export_xlsx.campaign_date(r)) and d_from <= d <= d_to]
            range_label = f"近 {n} 天开始（{d_from:%m/%d} – {d_to:%m/%d}）"
    else:
        rows = export_xlsx.rows_for_week(wk, include_excluded=True)

    live = [r for r in rows if r["status"] != "排除"]
    fut = [r for r in live if r["is_futures"]]
    prev = 0 if range_mode else sum(1 for r in export_xlsx.rows_for_week(wk - timedelta(days=7))
                                    if r["is_futures"])

    def _ongoing(r):
        d = export_xlsx.campaign_date(r)
        ed = _day(r["end_at"])
        if d is None or d > today:
            return False
        if ed is not None:
            return ed >= today
        return d >= today - timedelta(days=30)

    ongoing_n = sum(1 for r in fut if _ongoing(r))
    scope_counts = {
        "global": sum(1 for r in fut if r["region_scope"] == "global"),
        "restricted": sum(1 for r in fut if r["region_scope"] in RESTRICTED_SCOPES),
        "unclear": sum(1 for r in fut if r["region_scope"] == "unclear"),
        "other": sum(1 for r in fut if r["region_scope"] not in ("global", "unclear", *RESTRICTED_SCOPES)),
    }
    stats = dict(
        futures=len(fut), total=len(live), ongoing=ongoing_n,
        ru_yes=sum(1 for r in fut if r["ru_ok"] == "yes"),
        ruua=sum(1 for r in live if r["region_scope"] in RESTRICTED_SCOPES),
        pending=sum(1 for r in live if r["status"] == "待核实"),
        verified=sum(1 for r in live if r["status"] == "已核实"),
        ru_no=sum(1 for r in fut if r["ru_ok"] == "no"),
        ua_yes=sum(1 for r in fut if r["ua_ok"] == "yes"),
        ua_no=sum(1 for r in fut if r["ua_ok"] == "no"),
        ru_open=[e for e in config.EXCHANGES if any(r["exchange"] == e and r["ru_ok"] == "yes" for r in fut)],
        prev=prev,
        scope_counts=scope_counts,
        ruua_by_ex=[(e, n) for e in config.EXCHANGES
                    if (n := sum(1 for r in live if r["exchange"] == e and r["region_scope"] in RESTRICTED_SCOPES))],
        by_ex=sorted(((e, sum(1 for r in fut if r["exchange"] == e)) for e in config.EXCHANGES),
                     key=lambda x: -x[1]))
    stats["max_ex"] = max([n for _, n in stats["by_ex"]] + [1])
    stats["scope_total"] = max(sum(scope_counts.values()), 1)

    # 俄乌限定页专用统计（口径：地区范围为俄 / 乌 / 独联体限定，或地区待核实）
    ruua_scope = [r for r in live if r["region_scope"] in RESTRICTED_SCOPES or r["region_scope"] == "unclear"]
    stats_ruua = dict(
        total=len(ruua_scope),
        restricted=sum(1 for r in ruua_scope if r["region_scope"] in RESTRICTED_SCOPES),
        unclear=sum(1 for r in ruua_scope if r["region_scope"] == "unclear"),
        ru_yes=sum(1 for r in ruua_scope if r["ru_ok"] == "yes"),
        ru_no=sum(1 for r in ruua_scope if r["ru_ok"] == "no"),
        ru_unclear=sum(1 for r in ruua_scope if r["ru_ok"] not in ("yes", "no")),
        ua_yes=sum(1 for r in ruua_scope if r["ua_ok"] == "yes"),
        ua_no=sum(1 for r in ruua_scope if r["ua_ok"] == "no"),
        ua_unclear=sum(1 for r in ruua_scope if r["ua_ok"] not in ("yes", "no")),
        pending=sum(1 for r in ruua_scope if r["status"] == "待核实"),
        verified=sum(1 for r in ruua_scope if r["status"] == "已核实"),
        ru_open=[e for e in config.EXCHANGES if any(r["exchange"] == e and r["ru_ok"] == "yes" for r in ruua_scope)],
        by_scope=[(k, n) for k, n in
                  ((k, sum(1 for r in ruua_scope if r["region_scope"] == k))
                   for k in ("ru_only", "ua_only", "ru_ua", "cis", "ca_ua", "unclear")) if n],
        by_ex=[(e, n) for e, n in
               sorted(((e, sum(1 for r in ruua_scope if r["exchange"] == e)) for e in config.EXCHANGES),
                      key=lambda x: -x[1]) if n],
    )
    stats_ruua["max_ex"] = max([n for _, n in stats_ruua["by_ex"]] + [1])
    stats_ruua["max_scope"] = max([n for _, n in stats_ruua["by_scope"]] + [1])

    if exchange:
        rows = [r for r in rows if r["exchange"] == exchange]
    if only == "futures":
        rows = [r for r in rows if r["is_futures"]]
    elif only == "ruua":
        rows = [r for r in rows if r["region_scope"] in RESTRICTED_SCOPES or r["region_scope"] == "unclear"]
    if ru:
        rows = [r for r in rows if r["ru_ok"] == ru]
    if ua:
        rows = [r for r in rows if r["ua_ok"] == ua]
    if both:
        rows = [r for r in rows if r["ru_ok"] == "yes" and r["ua_ok"] == "yes"]
    if status:
        rows = [r for r in rows if r["status"] == status]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in f"{r['title']} {r['name_cn']} {r['summary']}".lower()]
    order = {e: i for i, e in enumerate(config.EXCHANGES)}
    rows.sort(key=lambda r: (order.get(r["exchange"], 99), r["start_at"] or r["published_at"]))
    with db.conn() as c:
        last = c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        pending = c.execute("SELECT COUNT(*) FROM items WHERE analyzed=0 AND prefilter!='skip'").fetchone()[0]

    filters = dict(exchange=exchange, only=only, ru=ru, ua=ua, both=both, status=status, q=q,
                   range=range, date_from=date_from, date_to=date_to)

    def mkurl(**over):
        """活动列表链接：保留当前筛选条件，可覆盖 week / only / exchange / range 等。"""
        d = dict(week=wk.isoformat(), **filters)
        d.update(over)
        return "/activities?" + urlencode({k: v for k, v in d.items() if v})

    def fut_n(w):
        return sum(1 for r in export_xlsx.rows_for_week(w) if r["is_futures"])

    # 顶部周切换 Tab：上周 / 这周（固定两个），看更早的周时再补一个“更早”Tab
    week_tabs = [dict(mode=m, label=lbl, wk=w, wk_end=w + timedelta(days=6), n=fut_n(w),
                      url=mkurl(week=w.isoformat(), range="", date_from="", date_to=""),
                      on=(not range_mode and wk == w), live=(m == "this"))
                 for m, lbl, w in (("last", "上周", last_mon), ("this", "这周", this_mon))]
    if week_mode == "older":
        week_tabs.append(dict(mode="older", label="更早", wk=wk, wk_end=wk + timedelta(days=6), n=fut_n(wk),
                              url=mkurl(), on=not range_mode, live=False))
    older_weeks = [w for w in weeks()[2:] if w != wk]
    if week_mode == "older" and wk not in older_weeks:
        older_weeks = [wk, *older_weeks]

    week_word = "所选范围" if range_mode else {"this": "这周", "last": "上周"}.get(week_mode, "该周")
    is_ruua_page = only == "ruua"
    ctx = dict(
        rows=rows, wk=wk, wk_end=wk + timedelta(days=6), exchanges=config.EXCHANGES,
        f=dict(**filters), last=last, running=pipeline.is_running(), pending=pending,
        manual=config.MANUAL_SOURCES, stats=stats, stats_ruua=stats_ruua, ai_ready=ai_ready(),
        week_tabs=week_tabs, older_weeks=older_weeks, week_mode=week_mode,
        range_mode=range_mode, range_label=range_label,
        date_from_val=date_from, date_to_val=date_to,
        week_word=week_word, scope_word=week_word + "，",
        today_md=f"{today:%m/%d}", weekday_cn="一二三四五六日"[today.weekday()],
        day_index=today.weekday() + 1, mkurl=mkurl,
        page_title="俄乌限定活动" if is_ruua_page else "活动列表",
        page_h1="俄乌限定活动" if is_ruua_page else "竞品活动列表")

    if is_ruua_page:
        ctx.update(active="ruua", is_ruua_page=True)
        return T.TemplateResponse(req, "ruua.html", ctx)

    ctx.update(active="activities", is_ruua_page=False)
    return T.TemplateResponse(req, "list.html", ctx)


@app.get("/item/{item_id}")
def item_page(req: Request, item_id: int):
    with db.conn() as c:
        r = c.execute("SELECT i.*, k.* FROM items i LEFT JOIN campaigns k ON k.item_id=i.id WHERE i.id=?",
                      (item_id,)).fetchone()
    if not r:
        return go("/")
    extra = json.loads(r["extra"] or "{}")
    return T.TemplateResponse(req, "item.html", dict(r=r, extra=extra, terms=config.load_terms().get(r["exchange"]),
                                                     active="activities"))


EDITABLE = ["name_cn", "start_at", "end_at", "pool", "audience", "goal", "entry", "mechanism",
            "product_line", "task_type", "reward_type", "pool_dist", "task_detail", "strategy",
            "threshold", "region_scope", "region_quote", "ru_ok", "ua_ok", "summary", "status", "notes"]


@app.post("/item/{item_id}")
async def item_save(req: Request, item_id: int):
    form = await req.form()
    vals = {k: (form.get(k) or "").strip() for k in EDITABLE}
    vals["is_futures"] = 1 if form.get("is_futures") else 0
    vals["is_campaign"] = 1 if form.get("is_campaign") else 0
    with db.conn() as c:
        if not c.execute("SELECT 1 FROM campaigns WHERE item_id=?", (item_id,)).fetchone():
            c.execute("INSERT INTO campaigns(item_id, analyzer) VALUES(?, 'manual')", (item_id,))
        sets = ",".join(f"{k}=?" for k in vals)
        c.execute(f"UPDATE campaigns SET {sets}, edited=1, updated_at=? WHERE item_id=?",
                  [*vals.values(), db.now_iso(), item_id])
    return go(f"/item/{item_id}?saved=1")


@app.post("/item/{item_id}/reanalyze")
def item_reanalyze(item_id: int):
    with db.conn() as c:
        c.execute("UPDATE campaigns SET edited=0 WHERE item_id=?", (item_id,))
    log = []
    pipeline.analyze_pending(log, item_ids=[item_id])
    return go(f"/item/{item_id}")


@app.post("/run")
def run_now(analyze_only: str = Form("")):
    if not pipeline.is_running():
        threading.Thread(target=pipeline.run, kwargs=dict(skip_collect=bool(analyze_only)), daemon=True).start()
        time.sleep(0.5)
    return go("/runs")


# 运行记录分两类：活动获取（runs 表）/ 快讯获取（newsflash_runs 表）
RUN_TYPES = (("activity", "活动获取"), ("newsflash", "快讯获取"))


@app.get("/runs")
def runs(req: Request, type: str = "activity"):
    if type not in dict(RUN_TYPES):
        type = "activity"
    with db.conn() as c:
        counts = {
            "activity": c.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
            "newsflash": c.execute("SELECT COUNT(*) FROM newsflash_runs").fetchone()[0],
        }
        act_runs, nf_runs = [], []
        if type == "newsflash":
            nf_runs = c.execute("SELECT * FROM newsflash_runs ORDER BY id DESC LIMIT 20").fetchall()
        else:
            rs = c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 20").fetchall()
            act_runs = [dict(r) | {"log": json.loads(r["log"] or "[]")} for r in rs]
    return T.TemplateResponse(req, "runs.html", dict(
        type=type, run_types=[(k, lbl, counts[k]) for k, lbl in RUN_TYPES],
        runs=act_runs, nf_runs=nf_runs,
        running=pipeline.is_running() if type == "activity" else newsflash.is_running(),
        active='runs'))


@app.get("/items")
def all_items(req: Request, exchange: str = "", pf: str = "", q: str = ""):
    sql, args = "SELECT * FROM items WHERE 1=1", []
    if exchange:
        sql += " AND exchange=?"; args.append(exchange)
    if pf:
        sql += " AND prefilter=?"; args.append(pf)
    if q:
        sql += " AND (title LIKE ? OR text LIKE ?)"; args += [f"%{q}%", f"%{q}%"]
    with db.conn() as c:
        rows = c.execute(sql + " ORDER BY published_at DESC LIMIT 300", args).fetchall()
    return T.TemplateResponse(req, "items.html", dict(rows=rows, exchanges=config.EXCHANGES,
                                                      f=dict(exchange=exchange, pf=pf, q=q), active='items'))


@app.post("/items/analyze")
async def items_analyze(req: Request):
    ids = [int(x) for x in (await req.form()).getlist("ids")]
    if ids and not pipeline.is_running():
        threading.Thread(target=pipeline.analyze_pending, args=([],), kwargs=dict(item_ids=ids), daemon=True).start()
    return go("/items")


@app.get("/terms")
def terms_page(req: Request):
    return T.TemplateResponse(req, "terms.html", dict(terms=config.load_terms(), active="terms"))


@app.post("/terms")
async def terms_save(req: Request):
    form = await req.form()
    terms = config.load_terms()
    for ex in terms:
        terms[ex]["region"] = (form.get(f"region_{ex}") or "").strip()
        terms[ex]["basis"] = (form.get(f"basis_{ex}") or "").strip()
    config.TERMS_FILE.write_text(json.dumps(terms, ensure_ascii=False, indent=1), encoding="utf-8")
    return go("/terms?saved=1")


NF_PAGE_SIZE = 50


def _nf_filters(scope, topic, days, q):
    """快讯列表 / 导出的公共筛选条件，返回 (WHERE 子句, 参数)。"""
    where, args = [], []
    if scope != "all":
        where.append("tags != ''")
    if topic:
        where.append("tags LIKE ?")
        args.append(f"%{topic}%")
    if days and days.isdigit():
        since = (datetime.now(timezone.utc) - timedelta(days=int(days))).strftime("%Y-%m-%dT%H:%M:%SZ")
        where.append("created_at >= ?")
        args.append(since)
    if q:
        where.append("(title LIKE ? OR abstract LIKE ? OR source LIKE ?)")
        args += [f"%{q}%"] * 3
    return (" WHERE " + " AND ".join(where)) if where else "", args


@app.get("/newsflash")
def newsflash_page(req: Request, topic: str = "", scope: str = "matched", q: str = "",
                   days: str = "", page: int = 1):
    where, args = _nf_filters(scope, topic, days, q)
    since7 = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.conn() as c:
        filtered_total = c.execute("SELECT COUNT(*) FROM newsflashes" + where, args).fetchone()[0]
        pages = max(1, (filtered_total + NF_PAGE_SIZE - 1) // NF_PAGE_SIZE)
        page = min(max(1, page), pages)
        rows = c.execute("SELECT * FROM newsflashes" + where +
                         " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                         [*args, NF_PAGE_SIZE, (page - 1) * NF_PAGE_SIZE]).fetchall()
        total = c.execute("SELECT COUNT(*) FROM newsflashes").fetchone()[0]
        matched_total = c.execute("SELECT COUNT(*) FROM newsflashes WHERE tags!=''").fetchone()[0]
        recent7 = c.execute("SELECT COUNT(*) FROM newsflashes WHERE tags!='' AND created_at>=?",
                            (since7,)).fetchone()[0]
        counts = {t: c.execute("SELECT COUNT(*) FROM newsflashes WHERE tags LIKE ?",
                               (f"%{t}%",)).fetchone()[0] for t in config.NEWSFLASH_TOPICS}
        counts7 = {t: c.execute("SELECT COUNT(*) FROM newsflashes WHERE tags LIKE ? AND created_at>=?",
                                (f"%{t}%", since7)).fetchone()[0] for t in config.NEWSFLASH_TOPICS}
        last_ok = c.execute("SELECT * FROM newsflash_runs WHERE status IN ('ok','partial') "
                            "ORDER BY id DESC LIMIT 1").fetchone()
        nf_runs = c.execute("SELECT * FROM newsflash_runs ORDER BY id DESC LIMIT 8").fetchall()
        pending_ai = c.execute("SELECT COUNT(*) FROM newsflashes WHERE tags!='' AND ai_analyzed=0").fetchone()[0]
    next_at = None
    if config.NEWSFLASH_INTERVAL_MIN > 0 and last_ok and last_ok["started_at"]:
        try:
            next_at = (datetime.fromisoformat(last_ok["started_at"].replace("Z", "+00:00"))
                       + timedelta(minutes=config.NEWSFLASH_INTERVAL_MIN)).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            next_at = None
    export_qs = urlencode({k: v for k, v in dict(scope=scope, topic=topic, days=days, q=q).items() if v})
    return T.TemplateResponse(req, "newsflash.html", dict(
        rows=rows, topics=list(config.NEWSFLASH_TOPICS), topic=topic, scope=scope, q=q, days=days,
        page=page, pages=pages, filtered_total=filtered_total, export_qs=export_qs,
        total=total, matched_total=matched_total, recent7=recent7, counts=counts, counts7=counts7,
        last_ok=last_ok, next_at=next_at, nf_runs=nf_runs, running=newsflash.is_running(),
        pending_ai=pending_ai, news_ai_ready=news_ai_ready(), news_ai_model=config.NEWS_AI_MODEL,
        news_ai_enabled=newsflash.ai_enabled(),
        interval=config.NEWSFLASH_INTERVAL_MIN, active="newsflash"))


@app.get("/newsflash/export")
def newsflash_export(topic: str = "", scope: str = "matched", q: str = "", days: str = ""):
    """按当前筛选条件导出快讯 CSV（UTF-8 BOM，Excel 直接打开不乱码）。"""
    where, args = _nf_filters(scope, topic, days, q)
    with db.conn() as c:
        rows = c.execute("SELECT * FROM newsflashes" + where +
                         " ORDER BY created_at DESC, id DESC LIMIT 10000", args).fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["发布时间(UTC)", "发布时间(北京时间)", "主题", "标题", "摘要", "来源", "分类",
                "原文链接", "深潮链接", "AI要点", "AI影响", "AI级别"])
    for r in rows:
        w.writerow([r["created_at"] or "", _dt8(r["created_at"]), r["tags"] or "", r["title"] or "",
                    r["abstract"] or "", r["source"] or "", r["category"] or "", r["source_url"] or "",
                    r["tf_url"] or "", r["ai_summary"] or "", r["ai_impact"] or "", r["ai_level"] or ""])
    name = f"techflow_newsflash_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/newsflash/sync")
def newsflash_sync():
    if not newsflash.is_running():
        threading.Thread(target=newsflash.sync, daemon=True).start()
        time.sleep(0.4)
    return go("/newsflash")


@app.post("/newsflash/analyze")
def newsflash_analyze():
    if newsflash.ai_enabled() and not newsflash.is_running():
        threading.Thread(target=newsflash.analyze_pending, daemon=True).start()
        time.sleep(0.3)
    return go("/newsflash")


@app.post("/newsflash/ai-toggle")
def newsflash_ai_toggle(enabled: str = Form("1")):
    newsflash.set_ai_enabled(enabled == "1")
    return go("/newsflash")


# ---------- 竞品周报（联网搜索 + 核实）----------

@app.get("/reports")
def reports_page(req: Request):
    with db.conn() as c:
        rows = c.execute("SELECT r.id, r.week, r.status, r.started_at, r.finished_at, r.model, r.step, "
                         "(SELECT COUNT(*) FROM report_facts f WHERE f.report_id=r.id) n, "
                         "(SELECT COUNT(*) FROM report_facts f WHERE f.report_id=r.id AND f.status='verified') v, "
                         "(SELECT COUNT(*) FROM report_facts f WHERE f.report_id=r.id AND f.status='single') s "
                         "FROM reports r ORDER BY r.id DESC LIMIT 30").fetchall()
    return T.TemplateResponse(req, "reports.html", dict(
        rows=rows, weeks=weeks(), default_week=weeks()[1], running=weekly.is_running(),
        ai_ok=bool(weekly._env("OPENAI_API_KEY")), model=config.REPORT_AI_MODEL, active="reports"))


@app.post("/reports/run")
def reports_run(week: str = Form("")):
    try:
        wk = monday_of(date.fromisoformat(week))
    except ValueError:
        wk = weeks()[1]
    if weekly.is_running():
        return go("/reports")
    rid = weekly.create(wk)
    threading.Thread(target=weekly.run, args=(rid,), daemon=True).start()
    time.sleep(0.3)
    return go(f"/reports/{rid}")


@app.get("/reports/{rid}")
def report_page(req: Request, rid: int, show: str = "used"):
    r, facts = weekly.load(rid)
    if not r:
        return go("/reports")
    counts = {k: sum(f["status"] == k for f in facts) for k in ("verified", "single", "unsupported",
                                                                 "out_of_week", "unreadable", "pending")}
    shown = facts if show == "all" else [f for f in facts if f["status"] in ("verified", "single")]
    content = json.loads(r["content"]) if r["content"] else None
    return T.TemplateResponse(req, "report.html", dict(
        r=r, facts=facts, shown=shown, show=show, counts=counts, content=content,
        topic_cn=weekly.TOPIC_CN, status_cn=weekly.STATUS_CN, week_end=date.fromisoformat(r["week"]) + timedelta(days=6),
        active="reports"))


@app.get("/reports/{rid}/download")
def report_download(rid: int):
    r, _ = weekly.load(rid)
    if not r or not r["markdown"]:
        return go(f"/reports/{rid}")
    wk = date.fromisoformat(r["week"])
    name = f"BingX俄乌竞品周报_{wk:%Y-%m-%d}至{wk + timedelta(days=6):%m-%d}.md"
    from urllib.parse import quote
    return Response(r["markdown"], media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@app.get("/export")
def export(week: str):
    try:
        wk = date.fromisoformat(week)
    except ValueError:
        return go("/activities")
    path = export_xlsx.build(wk)
    return FileResponse(path, filename=path.name)
