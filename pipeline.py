"""活动任务。只分析模式绝不抓取页面或同步快讯。"""

import json
import sys
import time
from datetime import datetime

import config
import db
import research
from analyze import RU_UA_CHANNELS
from collectors import REGISTRY
from collectors.browser import Browser
from collectors.common import Blocked


def _log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def collect(log, regional_only=False):
    br = None
    try:
        for name, ex, fn, needs_br in REGISTRY:
            if regional_only and name.removeprefix("TG @") not in RU_UA_CHANNELS:
                continue
            t0 = time.time()
            try:
                if needs_br:
                    if not config.USE_BROWSER:
                        log.append(
                            dict(source=name, exchange=ex, status="跳过", n=0, new=0, msg="未启用浏览器")
                        )
                        continue
                    if br is None:
                        br = Browser().__enter__()
                    rows = fn(br)
                else:
                    try:
                        rows = fn()
                    except (Blocked, ValueError, KeyError):
                        raise
                    except Exception:  # 网络偶发断连：等几秒重试一次
                        time.sleep(5)
                        rows = fn()
                with db.conn() as c:
                    new = sum(1 for r in rows if db.upsert_item(c, r))
                log.append(
                    dict(
                        source=name,
                        exchange=ex,
                        status="成功" if rows else "空返回",
                        n=len(rows),
                        new=new,
                        msg=f"{time.time() - t0:.1f}s",
                    )
                )
                _log(f"{name}: {len(rows)} 条，新 {new}")
            except Blocked as e:
                log.append(dict(source=name, exchange=ex, status="被拒绝→人工", n=0, new=0, msg=str(e)[:200]))
            except Exception as e:
                log.append(
                    dict(
                        source=name,
                        exchange=ex,
                        status="失败",
                        n=0,
                        new=0,
                        msg=f"{type(e).__name__}: {str(e)[:200]}",
                    )
                )
            time.sleep(1)  # 低频
    finally:
        if br:
            br.__exit__(None, None, None)


def analyze_pending(log, limit=None, item_ids=None, online=False, regional_only=False, recheck=False):
    if recheck and online:
        research.revisit(log)
        if research.available():
            if config.OMP_WEB_SEARCH:
                try:
                    research.search_web(log)
                except (ValueError, TypeError, RuntimeError) as exc:
                    log.append(dict(exchange="", source="俄乌自主搜索", n=0, new=0, status="未完成", msg=type(exc).__name__))
            try:
                research.discover(log)
            except (ValueError, TypeError, RuntimeError) as exc:
                log.append(
                    dict(exchange="", source="独立发现", n=0, new=0, status="未完成", msg=type(exc).__name__)
                )
    rows = research.candidates(item_ids, regional_only, recheck)[:limit]
    done = 0
    if not rows:
        note = "没有新的待处理材料"
    elif not research.available():
        note = "OMP 未启用、分析接口配置不全或无调用额度，已保留材料"
    else:
        note = "仅使用存量原文" if not online else "俄乌优先，全球仅精选"
        for n in range(0, len(rows), config.OMP_BATCH_SIZE):
            try:
                done += research.batch(rows[n : n + config.OMP_BATCH_SIZE], log, online)
            except research.HeldRequest as e:
                note = str(e)
                continue
            except RuntimeError as e:
                note = str(e)[:150]
                break
            except (ValueError, KeyError, TypeError) as e:
                note = f"结果校验失败：{type(e).__name__}，未写入该批"
    log.append(
        dict(
            source="OMP",
            exchange="",
            n=len(rows),
            new=done,
            msg=note,
            status="成功" if done == len(rows) else "未完成",
        )
    )


def run(skip_collect=False, collect_only=False, online=None, **options):
    db.init()
    with db.conn() as c:
        rid = c.execute(
            "INSERT INTO runs(started_at,status,log) VALUES(?,'running','[]')", (db.now_iso(),)
        ).lastrowid
    log, status = [], "error"
    try:
        if not skip_collect:
            collect(log, options.get("regional_only", False))
        if not collect_only:
            analyze_pending(log, online=not skip_collect if online is None else online, **options)
        status = "partial" if any(x["status"] not in ("成功", "跳过") for x in log) else "ok"
        return rid
    finally:
        with db.conn() as c:
            c.execute(
                "UPDATE runs SET finished_at=?,status=?,log=? WHERE id=?",
                (db.now_iso(), status, json.dumps(log, ensure_ascii=False), rid),
            )


if __name__ == "__main__":
    print(
        "run",
        run(
            skip_collect="--analyze-only" in sys.argv,
            collect_only="--collect-only" in sys.argv,
            regional_only="--regional" in sys.argv,
        ),
    )
