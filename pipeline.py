"""一次完整运行：采集所有来源 → 入库 → 预筛 → 抓详情 → 分析。命令行：python pipeline.py"""
import json
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone

import config
import db
import newsflash
from analyze import (AnalyzerAuthError, AnalyzerRateLimitError, RulesAnalyzer, date_from_detail,
                     fetch_detail, get_analyzer, prefilter)
from collectors import REGISTRY
from collectors.browser import Browser
from collectors.common import Blocked

LOCK = threading.Lock()


def _log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def collect(log):
    br = None
    try:
        for name, ex, fn, needs_br in REGISTRY:
            t0 = time.time()
            try:
                if needs_br:
                    if not config.USE_BROWSER:
                        log.append(dict(source=name, exchange=ex, status="跳过", n=0, new=0, msg="未启用浏览器"))
                        continue
                    if br is None:
                        br = Browser().__enter__()
                    rows = fn(br)
                else:
                    try:
                        rows = fn()
                    except (Blocked, ValueError, KeyError):
                        raise
                    except Exception:      # 网络偶发断连：等几秒重试一次
                        time.sleep(5)
                        rows = fn()
                with db.conn() as c:
                    new = sum(1 for r in rows if db.upsert_item(c, r))
                log.append(dict(source=name, exchange=ex, status="成功", n=len(rows), new=new,
                                msg=f"{time.time() - t0:.1f}s"))
                _log(f"{name}: {len(rows)} 条，新 {new}")
            except Blocked as e:
                log.append(dict(source=name, exchange=ex, status="被拒绝→人工", n=0, new=0, msg=str(e)[:200]))
            except Exception as e:
                log.append(dict(source=name, exchange=ex, status="失败", n=0, new=0,
                                msg=f"{type(e).__name__}: {str(e)[:200]}"))
            time.sleep(1)   # 低频
    finally:
        if br:
            br.__exit__(None, None, None)


def analyze_pending(log, limit=None, item_ids=None):
    limit = limit or config.AI_MAX_PER_RUN
    terms = config.load_terms()
    analyzer, note = get_analyzer()
    if note:
        log.append(dict(source="AI 分析", exchange="", status="提示", n=0, new=0, msg=note))
    since = (datetime.now(timezone.utc) - timedelta(days=config.LOOKBACK_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.conn() as c:
        for r in c.execute("SELECT * FROM items WHERE prefilter IS NULL").fetchall():
            c.execute("UPDATE items SET prefilter=? WHERE id=?", (prefilter(r), r["id"]))
        if item_ids:
            rows = c.execute(f"SELECT * FROM items WHERE id IN ({','.join('?' * len(item_ids))})",
                             item_ids).fetchall()
        else:
            rows = c.execute("SELECT * FROM items WHERE analyzed=0 AND prefilter!='skip' AND published_at>=? "
                             "ORDER BY date_is_first_seen ASC, prefilter='futures' DESC, prefilter='region' DESC, published_at DESC LIMIT ?",
                             (since, limit)).fetchall()
    done = fail = 0
    br = None
    try:
        for r in rows:
            try:
                if r["source"] == "browser" and br is None and config.USE_BROWSER:
                    br = Browser().__enter__()
                detail = r["detail"]
                if not detail:
                    try:
                        detail = fetch_detail(r, br)
                    except Blocked as e:
                        detail = ""
                        _log(f"详情被拒 {r['url']}: {e}")
                    with db.conn() as c:
                        c.execute("UPDATE items SET detail=? WHERE id=?", (detail, r["id"]))
                        if r["date_is_first_seen"] and (pub := date_from_detail(detail)):
                            c.execute("UPDATE items SET published_at=?, date_is_first_seen=0 WHERE id=?", (pub, r["id"]))
                            if pub < since and not item_ids:
                                c.execute("UPDATE items SET prefilter='old' WHERE id=?", (r["id"],))
                                continue
                try:
                    d = analyzer.analyze(r, detail, terms)
                except AnalyzerAuthError as e:
                    log.append(dict(source="AI 分析", exchange="", status="失败", n=0, new=0,
                                    msg=f"AI 凭证无效，改用规则模式：{str(e)[:120]}"))
                    analyzer = RulesAnalyzer()
                    d = analyzer.analyze(r, detail, terms)
                except AnalyzerRateLimitError:
                    log.append(dict(source="AI 分析", exchange="", status="提示", n=0, new=0,
                                    msg="AI 限流，剩余条目下次再分析"))
                    break
                with db.conn() as c:
                    db.save_campaign(c, r["id"], d, analyzer.name)
                done += 1
                _log(f"分析 {r['exchange']} | {r['title'][:50]}")
            except Exception as e:
                fail += 1
                _log(f"分析失败 {r['id']}: {type(e).__name__} {e}")
    finally:
        if br:
            br.__exit__(None, None, None)
    log.append(dict(source="AI 分析", exchange="", status="成功" if not fail else "部分失败",
                    n=len(rows), new=done, msg=f"分析器 {analyzer.name}，失败 {fail}"))


def is_running():
    """本进程在跑，或别的进程（cron / 命令行）30 分钟内开始的运行还没结束。"""
    if LOCK.locked():
        return True
    since = (datetime.now(timezone.utc) - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.conn() as c:
        return bool(c.execute("SELECT 1 FROM runs WHERE status='running' AND started_at>=?", (since,)).fetchone())


def run(skip_collect=False):
    db.init()
    if is_running() or not LOCK.acquire(blocking=False):
        return None
    try:
        db.init()
        with db.conn() as c:
            run_id = c.execute("INSERT INTO runs(started_at,status,log) VALUES(?,?,?)",
                               (db.now_iso(), "running", "[]")).lastrowid
        log = []
        status = "ok"
        try:
            if not skip_collect:
                collect(log)
            try:
                res = newsflash.sync()
                if res:
                    st = {"ok": "成功", "partial": "部分失败"}.get(res["status"], "失败")
                    log.append(dict(source="深潮快讯", exchange="", status=st, n=res["fetched"],
                                    new=res["inserted"],
                                    msg=f"命中俄乌波 {res['matched']} 条；{res['msg'][:160]}"))
            except Exception as e:
                log.append(dict(source="深潮快讯", exchange="", status="失败", n=0, new=0,
                                msg=f"{type(e).__name__}: {str(e)[:160]}"))
            analyze_pending(log)
            if any(x["status"] in ("失败", "部分失败") for x in log):
                status = "partial"
        except Exception:
            status = "error"
            log.append(dict(source="运行", exchange="", status="失败", n=0, new=0, msg=traceback.format_exc()[-500:]))
        with db.conn() as c:
            c.execute("UPDATE runs SET finished_at=?, status=?, log=? WHERE id=?",
                      (db.now_iso(), status, json.dumps(log, ensure_ascii=False), run_id))
        return run_id
    finally:
        LOCK.release()


if __name__ == "__main__":
    rid = run(skip_collect="--analyze-only" in sys.argv)
    print("run", rid)
