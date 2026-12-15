"""SQLite 作业领取和独立调度。Web 只投递任务。"""

import argparse
import json
import sqlite3
import threading
import time
import uuid
from datetime import date, datetime, timedelta

import config
import db
from events import BJ, dump

ROLES = {
    "collect": "collector",
    "regional": "collector",
    "analyze": "research",
    "research": "research",
    "news": "news",
    "weekly": "reports",
    "backup": "reports",
}
LABELS = {
    "collect": "活动采集",
    "regional": "俄乌增量",
    "analyze": "只分析",
    "research": "核实与分析",
    "news": "快讯同步",
    "weekly": "生成周报",
    "backup": "一致性备份",
}


def enqueue(task, payload=None, slot=None):
    with db.conn() as c:
        return c.execute(
            """INSERT OR IGNORE INTO jobs(role,task,payload,slot,created,state)
                            VALUES(?,?,?,?,?,'queued')""",
            (ROLES[task], task, dump(payload or {}), slot, db.now_iso()),
        ).rowcount


def busy(*roles):
    with db.conn() as c:
        return bool(
            c.execute(
                f"SELECT 1 FROM jobs WHERE state IN ('queued','running') AND role IN ({','.join('?' * len(roles))})",
                roles,
            ).fetchone()
        )


def alerts(c):
    warnings = []
    if (
        config.NEWSFLASH_INTERVAL_MIN
        and not c.execute(
            "SELECT 1 FROM newsflash_runs WHERE status='ok' AND datetime(started_at)>datetime('now','-60 minutes')"
        ).fetchone()
    ):
        warnings.append("快讯近 60 分钟没有成功同步记录")
    if c.execute(
        "SELECT 1 FROM jobs WHERE role='research' AND state IN ('running','queued') AND datetime(created)<datetime('now','-6 hours')"
    ).fetchone():
        warnings.append("活动核实已积压超过 6 小时")
    if (
        config.OMP_DAILY_LIMIT
        and c.execute(
            "SELECT count(*) FROM omp_calls WHERE day=?", (str(datetime.now(BJ).date()),)
        ).fetchone()[0]
        >= config.OMP_DAILY_LIMIT * 0.8
    ):
        warnings.append("今日模型调用已达上限的 80%")
    last = c.execute("SELECT state FROM jobs WHERE task='backup' ORDER BY id DESC LIMIT 1").fetchone()
    if last and last[0] == "failed":
        warnings.append("最近一次备份失败")
    history = {}
    for row in c.execute("SELECT log FROM runs WHERE status!='running' ORDER BY id DESC LIMIT 20"):
        for x in json.loads(row["log"] or "[]"):
            if x["source"].startswith("TG @"):
                history.setdefault(x["source"][4:], []).append(x["status"])
    from analyze import RU_UA_CHANNELS

    broken = [ch for ch in RU_UA_CHANNELS if len(history.get(ch, [])) >= 2 and "成功" not in history[ch][:2]]
    if broken:
        warnings.append("连续两次未取到内容：" + ", ".join(sorted(broken)))
    return warnings


def schedule(now=None):
    now = now or datetime.now(BJ)
    today = now.date()
    with db.conn() as c:
        for table in ("runs", "newsflash_runs"):
            c.execute(
                f"UPDATE {table} SET status='error',finished_at=? WHERE status='running' AND datetime(started_at)<datetime('now','-3 hours')",
                (db.now_iso(),),
            )
    if config.NEWSFLASH_INTERVAL_MIN > 0:
        enqueue("news", slot=f"news:{int(now.timestamp()) // (60 * config.NEWSFLASH_INTERVAL_MIN)}")
    enqueue("regional", slot=f"region:{today}:{now.hour // 2}")
    if now.hour >= 7:
        enqueue("collect", slot=f"global:{today}")
    for hour in (8, 18):
        if now.hour >= hour:
            enqueue("research", {"regional_only": True, "recheck": True}, f"recheck:{today}:{hour}")
    if now.weekday() == 0 and now.hour >= 9:
        enqueue("weekly", {"week": str(today - timedelta(days=7))}, f"weekly:{today}")
    if now.hour >= 3:
        enqueue("backup", slot=f"backup:{today}")


def claim(role):
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute(
            """UPDATE jobs SET state=CASE WHEN attempts>=3 THEN 'failed' ELSE 'queued' END,
                  note='上次执行超时',owner=NULL WHERE role=? AND state='running'
                  AND datetime(heartbeat)<datetime('now','-5 minutes')""",
            (role,),
        )
        if c.execute("SELECT 1 FROM jobs WHERE role=? AND state='running'", (role,)).fetchone():
            return None
        row = c.execute(
            "SELECT * FROM jobs WHERE role=? AND state='queued' ORDER BY id LIMIT 1", (role,)
        ).fetchone()
        if not row:
            return None
        owner = uuid.uuid4().hex
        c.execute(
            "UPDATE jobs SET state='running',owner=?,heartbeat=?,attempts=attempts+1 WHERE id=?",
            (owner, db.now_iso(), row["id"]),
        )
        return dict(row) | {"owner": owner}


def backup():
    root = config.DB_PATH.parent / "backups"
    root.mkdir(exist_ok=True)
    target = root / f"monitor-{datetime.now(BJ):%Y%m%d-%H%M%S}.sqlite"
    with db.conn() as c:
        out = sqlite3.connect(target.with_suffix(".tmp"))
        try:
            c.backup(out)
            if out.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("备份检查失败")
        finally:
            out.close()
    target.with_suffix(".tmp").replace(target)
    target.with_suffix(".json").write_text(dump(config.load_terms()), encoding="utf-8")
    return target.name


def execute(task, args):
    if task == "news":
        import newsflash

        result = newsflash.sync()
        if not result or result["status"] == "error":
            raise RuntimeError("快讯未完成，请查看同步记录")
        return result["msg"]
    if task == "weekly":
        import weekly

        return f"周报 #{weekly.generate(date.fromisoformat(args['week']))}"
    if task == "backup":
        return backup()
    import pipeline

    if task in ("regional", "collect"):
        rid = pipeline.run(collect_only=True, regional_only=task == "regional")
        enqueue("research", {"regional_only": task == "regional"})
    else:
        rid = pipeline.run(skip_collect=True, online=task == "research", **args)
    return f"运行 #{rid}"


def step(role):
    note = "运行中"
    if role == "research":
        from research import available

        note = "OMP 就绪" if available() else "OMP 未启用、分析接口配置不全或无调用额度"
    with db.conn() as c:
        c.execute("INSERT OR REPLACE INTO worker_status VALUES(?,?,?)", (role, db.now_iso(), note))
    job = claim(role)
    if not job:
        return False
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(30):
            with db.conn() as c:
                c.execute(
                    "UPDATE jobs SET heartbeat=? WHERE id=? AND owner=?",
                    (db.now_iso(), job["id"], job["owner"]),
                )
                c.execute("UPDATE worker_status SET heartbeat=? WHERE role=?", (db.now_iso(), role))

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        state, note = "done", execute(job["task"], json.loads(job["payload"]))
    except Exception as e:
        state, note = (
            "failed",
            type(e).__name__ + (": " + str(e)[:150] if isinstance(e, RuntimeError) else ""),
        )
    finally:
        stop.set()
    with db.conn() as c:
        c.execute(
            "UPDATE jobs SET state=?,note=?,heartbeat=? WHERE id=? AND owner=?",
            (state, note[:400], db.now_iso(), job["id"], job["owner"]),
        )
    print(job["task"], state, note[:160], flush=True)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=["scheduler", "all", *sorted(set(ROLES.values()))])
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    db.init()
    while True:
        if args.role == "scheduler":
            schedule()
        else:
            for role in sorted(set(ROLES.values())) if args.role == "all" else [args.role]:
                step(role)
        if args.once:
            break
        time.sleep(30 if args.role == "scheduler" else 2)
