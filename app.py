"""网页：活动列表与筛选、人工核实、运行记录、按周导出 Excel。

启动：.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8800
"""

import csv
import hmac
import io
import json
import re
import os
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode

from fastapi import FastAPI, Form, Request, HTTPException
from starlette.middleware.sessions import SessionMiddleware
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import config
import db
import export_xlsx
import newsflash
import worker
import events
import evidence
import weekly
from analyze import OK_CN, RESTRICTED_SCOPES, SCOPE_CN, _env

if os.getenv("PRODUCTION") == "1" and (
    not all(_env(k) for k in ("APP_USER", "APP_PASSWORD", "APP_SECRET"))
    or len(_env("APP_SECRET")) < 32
    or _env("COOKIE_SECURE") != "1"
):
    raise RuntimeError("生产环境必须设置登录凭据、至少32位签名密钥和安全 Cookie")
db.init()
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
T = Jinja2Templates(directory=str(config.BASE / "templates"))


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


app.add_middleware(
    SessionMiddleware,
    secret_key=_env("APP_SECRET") or "dev-only-change-me",
    session_cookie="jp_session",
    max_age=14 * 86400,
    same_site="lax",
    https_only=_env("COOKIE_SECURE") == "1",
)


def _safe_next(nxt):
    return nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/login")
def login_page(req: Request, next: str = "/", err: str = ""):
    return T.TemplateResponse(
        req, "login.html", dict(next=_safe_next(next), err=err, configured=bool(_env("APP_PASSWORD")))
    )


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
    t = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>', t
    )
    return Markup(t)


T.env.filters["md"] = _md_inline
T.env.globals["domain"] = weekly.domain


def source_status():
    """侧边栏状态灯：最近一次运行里各交易所来源的结果。ok / manual / fail / none"""
    with db.conn() as c:
        last = c.execute("SELECT log FROM runs WHERE status!='running' ORDER BY id DESC LIMIT 40").fetchall()
    logs = [json.loads(r["log"]) for r in last]
    out = []
    for e in config.EXCHANGES:
        xs = next(
            (
                items
                for log in logs
                if (items := [x for x in log if x["exchange"] == e and not x["source"].startswith("规则")])
            ),
            [],
        )
        if any("失败" in x["status"] for x in xs):
            st = "fail"
        elif any(x["status"] != "成功" or not x["n"] for x in xs):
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
    m = monday_of(datetime.now(events.BJ).date())
    return [m - timedelta(weeks=i) for i in range(0, 8)]


def week_of(value):
    return monday_of(events.day(value) or datetime.now(events.BJ).date())


@app.get("/")
@app.get("/activities")
def activities(
    req: Request,
    week: str = "",
    only: str = "",
    tab: str = "",
    exchange: str = "",
    q: str = "",
    region: str = "",
    range: str = "",
    date_from: str = "",
    date_to: str = "",
    status: str = "",
    ru: str = "",
    ua: str = "",
    both: str = "",
):
    home = req.url.path == "/" and not only
    wk = week_of(week)
    if tab not in (*events.LABELS, "changes", "all"):
        tab = {"ruua": "confirmed", "all": "all", "futures": "global"}.get(
            only, "confirmed" if home else "global"
        )
    with db.conn() as c:
        all_rows = events.rows(c, include_excluded=True)
        news = c.execute(
            "SELECT * FROM newsflashes WHERE tags!='' ORDER BY created_at DESC LIMIT 4"
        ).fetchall()
    groups = events.snapshot(wk, all_rows)
    data = groups.get(tab, [])
    if tab in ("all", "excluded") or (range and tab != "changes"):
        data = [
            x
            for x in all_rows
            if x["state"] == tab
            or (tab == "all" and x["state"] != "excluded")
            or (tab == "global" and x["state"] != "excluded" and x["is_futures"] and x["featured"])
        ]
        if range == "ongoing":
            data = [x for x in data if x["phase"] == "进行中"]
        elif range in ("7", "30", "90", "custom"):
            b = datetime.now(events.BJ).date()
            a, b = (
                (events.day(date_from) or date.min, events.day(date_to) or date.max)
                if range == "custom"
                else (b - timedelta(days=int(range) - 1), b)
            )
            data = [x for x in data if events.day(x["start_at"]) and a <= events.day(x["start_at"]) <= b]
    for field, value in [
        ("exchange", exchange),
        ("region_scope", region),
        ("status", status),
        ("ru_ok", "yes" if both == "1" else ru),
        ("ua_ok", "yes" if both == "1" else ua),
    ]:
        if value:
            data = [x for x in data if x[field] == value]
    if q:
        data = [
            x
            for x in data
            if q.casefold()
            in " ".join(
                str(x[k]) for k in ("name_cn", "title", "summary", "mechanism", "product_line")
            ).casefold()
        ]
    return T.TemplateResponse(
        req,
        "monitor.html",
        dict(
            home=home,
            active="index" if home else ("activities" if tab == "global" else "ruua"),
            rows=data,
            groups=groups,
            tab=tab,
            wk=wk,
            weeks=weeks(),
            news=news,
            labels=events.LABELS,
            exchanges=config.EXCHANGES,
            f=req.query_params,
            running=worker.busy("collector", "research"),
        ),
    )


@app.get("/item/{item_id}")
def item_page(req: Request, item_id: int, event: int = 0):
    with db.conn() as c:
        r = c.execute(
            "SELECT i.*, k.* FROM items i LEFT JOIN campaigns k ON k.item_id=i.id WHERE i.id=?", (item_id,)
        ).fetchone()
        if not r:
            return go("/")
        related = c.execute(
            """SELECT e.* FROM events e JOIN event_items m ON e.id=m.event_id
                                WHERE m.item_id=? AND e.merged_into IS NULL ORDER BY e.id""",
            (item_id,),
        ).fetchall()
        ev = (
            next((e for e in related if e["id"] == event), None)
            if event
            else (related[0] if related else None)
        )
        if event and not ev:
            raise HTTPException(404, "活动已合并或不属于该原文")
        members = (
            c.execute(
                "SELECT i.* FROM items i JOIN event_items m ON m.item_id=i.id WHERE m.event_id=?", (ev["id"],)
            ).fetchall()
            if ev
            else [r]
        )
        member_ids = [x["id"] for x in members]
        docs = events.docs(c, member_ids)
        archived = c.execute(
            f"SELECT * FROM documents WHERE current=0 AND item_id IN ({','.join('?' * len(member_ids))}) "
            "ORDER BY id DESC LIMIT 20", member_ids,
        ).fetchall()
        history = (
            c.execute(
                "SELECT * FROM event_log WHERE event_id=? ORDER BY id DESC LIMIT 30", (ev["id"],)
            ).fetchall()
            if ev
            else []
        )
    r = dict(r)
    if ev:
        for key in events.FIELDS:
            r[key] = ""
        r.update(json.loads(ev["payload"]))
        r["edited"] = ev["locked"]
        if ev["state"] == "pending":
            r["status"] = "待核实"
    r["id"] = item_id
    extra = json.loads(r["extra"] or "{}")
    return T.TemplateResponse(
        req,
        "item.html",
        dict(
            r=r,
            extra=extra,
            terms=config.load_terms().get(r["exchange"]),
            ev=ev,
            members=members,
            related=related,
            docs=docs,
            archived=archived,
            history=history,
            labels=events.LABELS,
            active="ruua" if ev and ev["state"] in ("confirmed", "pending", "task") else "activities",
        ),
    )


EDITABLE = [
    "name_cn",
    "start_at",
    "end_at",
    "pool",
    "audience",
    "goal",
    "entry",
    "mechanism",
    "product_line",
    "task_type",
    "reward_type",
    "pool_dist",
    "task_detail",
    "strategy",
    "threshold",
    "region_scope",
    "region_quote",
    "ru_ok",
    "ua_ok",
    "summary",
    "status",
    "notes",
    "period",
    "basis",
    "explanation",
    "part",
]


@app.post("/item/{item_id}")
async def item_save(req: Request, item_id: int):
    form = await req.form()
    eid = int(form.get("event") or 0)
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        item = c.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if not item:
            raise HTTPException(404)
        prior = c.execute(
            """SELECT e.* FROM events e JOIN event_items m ON e.id=m.event_id
                             WHERE e.id=? AND m.item_id=? AND merged_into IS NULL""",
            (eid, item_id),
        ).fetchone()
        if eid and (not prior or str(prior["revision"]) != form.get("revision")):
            raise HTTPException(409, "活动已更新，请刷新后重试")
        if (
            not eid
            and c.execute(
                """SELECT 1 FROM events e JOIN event_items m ON e.id=m.event_id
                                  WHERE m.item_id=? AND merged_into IS NULL""",
                (item_id,),
            ).fetchone()
        ):
            raise HTTPException(409, "已有活动，请刷新后重试")
        data = json.loads(prior["payload"]) if prior else {}
        data.update({k: (form.get(k) or "").strip() for k in EDITABLE})
        data.update(
            is_campaign=int("is_campaign" in form),
            is_futures=int("is_futures" in form),
            featured="featured" in form,
            analyzer="manual",
            edited=1,
            regional=True,
            conflict=False,
        )
        if data["region_scope"] not in SCOPE_CN or data["status"] not in ("已核实", "排除", "待核实"):
            raise HTTPException(422, "核实状态或区域不正确")
        if any(data[k] and not events.day(data[k]) for k in ("start_at", "end_at")):
            raise HTTPException(422, "活动日期请使用 YYYY-MM-DD 或 ISO 时间")
        ids = [m[0] for m in c.execute("SELECT item_id FROM event_items WHERE event_id=?", (eid,))] or [
            item_id
        ]
        source = events.source_document(c, item)
        data["doc_id"] = int(form["doc_id"]) if form.get("doc_id") else source
        if form.get("proof_body") or form.get("proof_url"):
            url, body = (form.get("proof_url") or "").strip(), (form.get("proof_body") or "").strip()
            if not evidence.official(item["exchange"], url) or not body:
                raise HTTPException(422, "需要同一家交易所的官方链接和对应原文")
            data["doc_id"] = events.document(c, item_id, url, body, "manual")
        eid = events.save(c, ids, data, "manual", eid or None)
    return go(f"/item/{item_id}?event={eid}&saved=1")


@app.post("/events/{eid}/regroup")
def regroup(eid: int, revision: int = Form(...), other: int = Form(0), detach: int = Form(0)):
    try:
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            anchor = events.regroup(c, eid, revision, other, detach)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    return go(f"/item/{anchor}?event={eid}")


@app.post("/item/{item_id}/reanalyze")
def reanalyze(item_id: int):
    worker.enqueue("research", {"item_ids": [item_id]})
    return go("/runs")


@app.post("/run")
def run_now(analyze_only: str = Form(""), regional: str = Form("")):
    worker.enqueue("analyze" if analyze_only else ("regional" if regional else "collect"))
    return go("/runs")


# 运行记录分两类：活动获取（runs 表）/ 快讯获取（newsflash_runs 表）
RUN_TYPES = (("activity", "活动获取"), ("newsflash", "快讯获取"))


@app.post("/calls/{cid}/release")
def release(cid: int):
    with db.conn() as c:
        c.execute(
            """UPDATE omp_calls SET status='released',digest=NULL WHERE id=? AND
                  (status='unknown' OR (status='started' AND datetime(started)<datetime('now','-10 minutes')))""",
            (cid,),
        )
    return go("/runs")


@app.get("/runs")
def runs(req: Request, type: str = "activity"):
    if type not in dict(RUN_TYPES):
        type = "activity"
    with db.conn() as c:
        jobs = c.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 12").fetchall()
        alerts = worker.alerts(c)
        usage = c.execute(
            "SELECT id,started,task,status,usage,error FROM omp_calls ORDER BY status IN ('started','unknown') DESC,id DESC LIMIT 30"
        ).fetchall()
        engine = c.execute(
            "SELECT note FROM worker_status WHERE role='research' AND datetime(heartbeat)>=datetime('now','-2 minutes')"
        ).fetchone()
        calls = c.execute(
            "SELECT count(*) FROM omp_calls WHERE day=?", (str(datetime.now(events.BJ).date()),)
        ).fetchone()[0]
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
    return T.TemplateResponse(
        req,
        "runs.html",
        dict(
            type=type,
            run_types=[(k, lbl, counts[k]) for k, lbl in RUN_TYPES],
            runs=act_runs,
            nf_runs=nf_runs,
            running=worker.busy("collector", "research") if type == "activity" else worker.busy("news"),
            jobs=jobs,
            usage=usage,
            tasks=worker.LABELS,
            alerts=alerts,
            engine=engine[0] if engine else "未检测到研究进程",
            calls=calls,
            daily=config.OMP_DAILY_LIMIT,
            active="runs",
        ),
    )


@app.get("/items")
def all_items(req: Request, exchange: str = "", pf: str = "", q: str = ""):
    sql, args = "SELECT * FROM items WHERE 1=1", []
    if exchange:
        sql += " AND exchange=?"
        args.append(exchange)
    if pf:
        sql += " AND prefilter=?"
        args.append(pf)
    if q:
        sql += " AND (title LIKE ? OR text LIKE ?)"
        args += [f"%{q}%", f"%{q}%"]
    with db.conn() as c:
        rows = c.execute(sql + " ORDER BY published_at DESC LIMIT 300", args).fetchall()
    return T.TemplateResponse(
        req,
        "items.html",
        dict(rows=rows, exchanges=config.EXCHANGES, f=dict(exchange=exchange, pf=pf, q=q), active="items"),
    )


@app.post("/items/analyze")
async def items_analyze(req: Request):
    ids = [int(x) for x in (await req.form()).getlist("ids")]
    if ids:
        worker.enqueue("research", {"item_ids": sorted(set(ids))})
    return go("/runs")


@app.get("/terms")
def terms_page(req: Request, version: int = 0):
    with db.conn() as c:
        versions = c.execute("SELECT id,saved FROM terms_history ORDER BY id DESC").fetchall()
        if version:
            row = c.execute("SELECT content FROM terms_history WHERE id=?", (version,)).fetchone()
            if not row:
                raise HTTPException(404, "未找到历史条款")
            terms = json.loads(row[0])
        else:
            terms = config.load_terms()
    return T.TemplateResponse(req, "terms.html", dict(
        terms=terms, active="terms", versions=versions, version=version,
    ))


@app.post("/terms")
async def terms_save(req: Request):
    form = await req.form()
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        terms = config.load_terms()
        before = events.dump(terms)
        for ex in terms:
            for field in ("region", "basis"):
                key = f"{field}_{ex}"
                if key in form:
                    terms[ex][field] = form[key].strip()
        if before != events.dump(terms):
            c.execute("INSERT INTO terms_history(saved,content) VALUES(?,?)", (db.now_iso(), before))
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=config.TERMS_FILE.parent,
                                             delete=False) as tmp:
                json.dump(terms, tmp, ensure_ascii=False, indent=1)
            os.replace(tmp.name, config.TERMS_FILE)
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
def newsflash_page(
    req: Request, topic: str = "", scope: str = "matched", q: str = "", days: str = "", page: int = 1
):
    where, args = _nf_filters(scope, topic, days, q)
    since7 = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.conn() as c:
        filtered_total = c.execute("SELECT COUNT(*) FROM newsflashes" + where, args).fetchone()[0]
        pages = max(1, (filtered_total + NF_PAGE_SIZE - 1) // NF_PAGE_SIZE)
        page = min(max(1, page), pages)
        rows = c.execute(
            "SELECT * FROM newsflashes" + where + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            [*args, NF_PAGE_SIZE, (page - 1) * NF_PAGE_SIZE],
        ).fetchall()
        total = c.execute("SELECT COUNT(*) FROM newsflashes").fetchone()[0]
        matched_total = c.execute("SELECT COUNT(*) FROM newsflashes WHERE tags!=''").fetchone()[0]
        recent7 = c.execute(
            "SELECT COUNT(*) FROM newsflashes WHERE tags!='' AND created_at>=?", (since7,)
        ).fetchone()[0]
        counts = {
            t: c.execute("SELECT COUNT(*) FROM newsflashes WHERE tags LIKE ?", (f"%{t}%",)).fetchone()[0]
            for t in config.NEWSFLASH_TOPICS
        }
        counts7 = {
            t: c.execute(
                "SELECT COUNT(*) FROM newsflashes WHERE tags LIKE ? AND created_at>=?", (f"%{t}%", since7)
            ).fetchone()[0]
            for t in config.NEWSFLASH_TOPICS
        }
        last_ok = c.execute(
            "SELECT * FROM newsflash_runs WHERE status IN ('ok','partial') ORDER BY id DESC LIMIT 1"
        ).fetchone()
        nf_runs = c.execute("SELECT * FROM newsflash_runs ORDER BY id DESC LIMIT 8").fetchall()
    next_at = None
    if config.NEWSFLASH_INTERVAL_MIN > 0 and last_ok and last_ok["started_at"]:
        try:
            next_at = (
                datetime.fromisoformat(last_ok["started_at"].replace("Z", "+00:00"))
                + timedelta(minutes=config.NEWSFLASH_INTERVAL_MIN)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            next_at = None
    export_qs = urlencode({k: v for k, v in dict(scope=scope, topic=topic, days=days, q=q).items() if v})
    return T.TemplateResponse(
        req,
        "newsflash.html",
        dict(
            rows=rows,
            topics=list(config.NEWSFLASH_TOPICS),
            topic=topic,
            scope=scope,
            q=q,
            days=days,
            page=page,
            pages=pages,
            filtered_total=filtered_total,
            export_qs=export_qs,
            total=total,
            matched_total=matched_total,
            recent7=recent7,
            counts=counts,
            counts7=counts7,
            last_ok=last_ok,
            next_at=next_at,
            nf_runs=nf_runs,
            running=worker.busy("news") or newsflash.is_running(),
            interval=config.NEWSFLASH_INTERVAL_MIN,
            active="newsflash",
        ),
    )


@app.get("/newsflash/export")
def newsflash_export(topic: str = "", scope: str = "matched", q: str = "", days: str = ""):
    """按当前筛选条件导出快讯 CSV（UTF-8 BOM，Excel 直接打开不乱码）。"""
    where, args = _nf_filters(scope, topic, days, q)
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM newsflashes" + where + " ORDER BY created_at DESC, id DESC LIMIT 10000", args
        ).fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            "发布时间(UTC)",
            "发布时间(北京时间)",
            "主题",
            "标题",
            "摘要",
            "来源",
            "分类",
            "原文链接",
            "深潮链接",
            "采集方式",
        ]
    )
    for r in rows:
        w.writerow(
            [
                r["created_at"] or "",
                _dt8(r["created_at"]),
                r["tags"] or "",
                r["title"] or "",
                r["abstract"] or "",
                r["source"] or "",
                r["category"] or "",
                r["source_url"] or "",
                r["tf_url"] or "",
                r["origin"],
            ]
        )
    name = f"techflow_newsflash_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    return Response(
        "\ufeff" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.post("/newsflash/sync")
def newsflash_sync():
    worker.enqueue("news")
    return go("/newsflash")


@app.post("/reports/run")
def reports_run(week: str = Form("")):
    worker.enqueue("weekly", {"week": str(week_of(week))})
    return go("/reports")


@app.get("/reports")
def reports_page(req: Request):
    with db.conn() as c:
        rows = c.execute(
            "SELECT r.id, r.week, r.status, r.started_at, r.finished_at, r.model, r.step, "
            "(SELECT COUNT(*) FROM report_facts f WHERE f.report_id=r.id) n, "
            "(SELECT COUNT(*) FROM report_facts f WHERE f.report_id=r.id AND f.status='verified') v, "
            "(SELECT COUNT(*) FROM report_facts f WHERE f.report_id=r.id AND f.status='single') s "
            "FROM reports r ORDER BY r.id DESC LIMIT 30"
        ).fetchall()
    return T.TemplateResponse(
        req,
        "reports.html",
        dict(
            rows=rows,
            weeks=weeks(),
            default_week=weeks()[1],
            running=worker.busy("reports"),
            active="reports",
        ),
    )


@app.get("/reports/{rid}")
def report_page(req: Request, rid: int, show: str = "used"):
    r, facts = weekly.load(rid)
    if not r:
        return go("/reports")
    counts = {
        k: sum(f["status"] == k for f in facts)
        for k in ("verified", "single", "unsupported", "out_of_week", "unreadable", "pending")
    }
    shown = facts if show == "all" else [f for f in facts if f["status"] in ("verified", "single")]
    content = json.loads(r["content"]) if r["content"] else None
    used = {
        i
        for section in (content or {}).get("sections", [])
        for item in section["items"]
        for i in item.get("fact_ids", [])
    }
    shown = facts if show == "all" else [x for x in facts if x["id"] in used]
    return T.TemplateResponse(
        req,
        "report.html",
        dict(
            r=r,
            facts=facts,
            shown=shown,
            show=show,
            counts=counts,
            content=content,
            used=len(used),
            topic_cn=weekly.TOPIC_CN,
            status_cn=weekly.STATUS_CN,
            week_end=date.fromisoformat(r["week"]) + timedelta(days=6),
            active="reports",
        ),
    )


@app.get("/reports/{rid}/download")
def report_download(rid: int):
    r, _ = weekly.load(rid)
    if not r or not r["markdown"]:
        return go(f"/reports/{rid}")
    wk = date.fromisoformat(r["week"])
    name = f"BingX俄乌竞品周报_{wk:%Y-%m-%d}至{wk + timedelta(days=6):%m-%d}.md"
    from urllib.parse import quote

    return Response(
        r["markdown"],
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )


@app.get("/reports/{rid}/excel")
def frozen_excel(rid: int):
    with db.conn() as c:
        row = c.execute(
            "SELECT data,week FROM report_snapshots JOIN reports ON reports.id=report_id WHERE report_id=?",
            (rid,),
        ).fetchone()
    if not row:
        raise HTTPException(404)
    path = export_xlsx.build(date.fromisoformat(row["week"]), json.loads(row["data"]))
    return FileResponse(path, filename=path.name)


@app.get("/export")
def export(week: str):
    try:
        wk = date.fromisoformat(week)
    except ValueError:
        return go("/activities")
    path = export_xlsx.build(monday_of(wk))
    return FileResponse(path, filename=path.name)
