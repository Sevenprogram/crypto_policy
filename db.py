"""SQLite 存储：原始条目 items、分析结果 campaigns、运行记录 runs。"""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY,
  exchange TEXT NOT NULL,
  source TEXT NOT NULL,          -- api / html / browser / telegram
  source_key TEXT NOT NULL UNIQUE,
  title TEXT,
  url TEXT,
  published_at TEXT,             -- UTC ISO；来源不给日期时 = 首次发现时间
  date_is_first_seen INTEGER DEFAULT 0,
  lang TEXT,
  text TEXT,                     -- 列表摘要或 TG 全文
  detail TEXT,                   -- 打开详情页拿到的正文
  extra TEXT,                    -- 来源自带的结构化字段（JSON）
  prefilter TEXT,                -- futures / region / campaign / skip
  analyzed INTEGER DEFAULT 0,
  first_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS campaigns (
  item_id INTEGER PRIMARY KEY REFERENCES items(id),
  is_campaign INTEGER, is_futures INTEGER,
  name_cn TEXT, name_orig TEXT,
  start_at TEXT, end_at TEXT, tz_note TEXT,
  audience TEXT, mechanism TEXT, reward_type TEXT, pool TEXT, threshold TEXT,
  goal TEXT, entry TEXT, product_line TEXT, task_type TEXT, pool_dist TEXT, task_detail TEXT, strategy TEXT,
  region_scope TEXT,   region_quote TEXT,             -- 证据：活动规则原文中写明哪些用户可参加/不可参加的原句
  ru_ok TEXT, ua_ok TEXT,
  summary TEXT,
  analyzer TEXT,                 -- claude:<model> / rules
  status TEXT DEFAULT '待核实',   -- 待核实 / 已核实 / 排除
  notes TEXT,
  edited INTEGER DEFAULT 0,      -- 人工改过就不再被 AI 覆盖
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY,
  started_at TEXT, finished_at TEXT,
  status TEXT,                   -- running / ok / partial / error
  log TEXT                       -- JSON：每个来源的结果
);
CREATE TABLE IF NOT EXISTS newsflashes (
  id INTEGER PRIMARY KEY,        -- 深潮快讯 ID
  slug TEXT,
  title TEXT NOT NULL,
  abstract TEXT,
  source TEXT,                   -- 原文来源（如 Reuters / 金十数据）
  source_url TEXT,               -- 原文链接
  tf_url TEXT,                   -- 深潮快讯链接
  category TEXT,                 -- 加密动态 / 股市观察 / AI前沿 …
  created_at TEXT,               -- 发布时间（UTC ISO）
  tags TEXT NOT NULL DEFAULT '', -- 命中主题，逗号分隔：俄罗斯,乌克兰,波兰
  matched TEXT,                  -- 命中的关键词（JSON）
  origin TEXT,                   -- feed（最新列表）/ keyword（关键词补漏或回填）
  first_seen TEXT NOT NULL,
  ai_summary TEXT,               -- 快讯 AI 一句话要点
  ai_impact TEXT,                -- 快讯 AI 影响 / 关注点
  ai_level TEXT,                 -- 高 / 中 / 低
  ai_analyzed INTEGER DEFAULT 0, -- 快讯 AI 是否已分析
  ai_analyzer TEXT,              -- 快讯分析器标识，如 openai-responses:<model>
  ai_updated_at TEXT
);
CREATE TABLE IF NOT EXISTS newsflash_runs (
  id INTEGER PRIMARY KEY,
  started_at TEXT, finished_at TEXT,
  status TEXT,                   -- running / ok / partial / error
  fetched INTEGER DEFAULT 0,     -- 本轮拉取条数
  inserted INTEGER DEFAULT 0,    -- 新增条数
  matched INTEGER DEFAULT 0,     -- 新增中命中主题的条数
  msg TEXT
);
CREATE TABLE IF NOT EXISTS newsflash_meta (
  key TEXT PRIMARY KEY,
  value TEXT
);
CREATE TABLE IF NOT EXISTS reports (    -- 竞品周报（联网搜索 + 核实）
  id INTEGER PRIMARY KEY,
  week TEXT,                     -- 周一日期
  status TEXT,                   -- running / ok / error
  started_at TEXT, finished_at TEXT,
  model TEXT, step TEXT, log TEXT,
  content TEXT,                  -- 模型写的结构化周报 JSON
  markdown TEXT                  -- 最终周报（含核实情况和来源）
);
CREATE TABLE IF NOT EXISTS report_facts (
  id INTEGER PRIMARY KEY,
  report_id INTEGER,
  topic TEXT, date TEXT, headline TEXT,
  claim TEXT,                    -- 搜索阶段模型给出的陈述
  final_claim TEXT,              -- 核实后按原文修正的陈述
  urls TEXT,                     -- 搜索给出的来源 JSON
  checks TEXT,                   -- 每个来源的核实结果 JSON
  status TEXT,                   -- pending / verified / single / unsupported / out_of_week / unreadable
  note TEXT
);
CREATE INDEX IF NOT EXISTS idx_rf_report ON report_facts(report_id);
CREATE INDEX IF NOT EXISTS idx_items_pub ON items(published_at);
CREATE INDEX IF NOT EXISTS idx_items_ex ON items(exchange);
CREATE INDEX IF NOT EXISTS idx_nf_created ON newsflashes(created_at);
CREATE INDEX IF NOT EXISTS idx_nf_tags ON newsflashes(tags);
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES items(id), url TEXT NOT NULL,
  body TEXT NOT NULL, captured TEXT NOT NULL, kind TEXT NOT NULL, current INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS active_doc_kind ON documents(item_id,url,kind) WHERE current=1;
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, exchange TEXT NOT NULL, anchor INTEGER NOT NULL REFERENCES items(id),
  payload TEXT NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL, first_seen TEXT NOT NULL,
  confirmed_at TEXT, updated_at TEXT NOT NULL, locked INTEGER NOT NULL DEFAULT 0,
  revision INTEGER NOT NULL DEFAULT 1, merged_into INTEGER REFERENCES events(id)
);
CREATE TABLE IF NOT EXISTS event_items (
  event_id INTEGER NOT NULL REFERENCES events(id), item_id INTEGER NOT NULL REFERENCES items(id),
  PRIMARY KEY(event_id,item_id)
);
CREATE INDEX IF NOT EXISTS by_item ON event_items(item_id);
CREATE TABLE IF NOT EXISTS event_log (
  id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES events(id), at TEXT NOT NULL,
  actor TEXT NOT NULL, action TEXT NOT NULL, snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS processed (item_id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS region_leads (
  item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE, found_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS omp_calls (
  id INTEGER PRIMARY KEY, digest TEXT UNIQUE, started TEXT NOT NULL, day TEXT NOT NULL, status TEXT,
  usage TEXT, result TEXT, task TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, role TEXT NOT NULL, task TEXT NOT NULL, payload TEXT NOT NULL, slot TEXT UNIQUE,
  created TEXT NOT NULL, heartbeat TEXT, owner TEXT, state TEXT NOT NULL, attempts INTEGER DEFAULT 0, note TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS active_task ON jobs(task,payload) WHERE state IN ('queued','running');
CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY, applied TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS terms_history (
  id INTEGER PRIMARY KEY, saved TEXT NOT NULL, content TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS report_snapshots (report_id INTEGER PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS worker_status (role TEXT PRIMARY KEY, heartbeat TEXT NOT NULL, note TEXT);
"""


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA journal_mode=WAL")
    try:
        yield c
        c.commit()
    finally:
        c.close()


NEWSFLASH_AI_COLS = {
    "ai_summary": "TEXT",
    "ai_impact": "TEXT",
    "ai_level": "TEXT",
    "ai_analyzed": "INTEGER DEFAULT 0",
    "ai_analyzer": "TEXT",
    "ai_updated_at": "TEXT",
}

# 对齐周报 23 列模板后加的字段（活动目标 / 入口 / 产品线 / 任务类型 / 奖池分布 / 任务详情 / 激励策略）
CAMPAIGN_EXTRA_COLS = {
    "goal": "TEXT",
    "entry": "TEXT",
    "product_line": "TEXT",
    "task_type": "TEXT",
    "pool_dist": "TEXT",
    "task_detail": "TEXT",
    "strategy": "TEXT",
}


def init():
    with conn() as c:
        c.executescript(SCHEMA)
        # 同机多个服务可同时首次启动，旧列检测与补列必须在一个写事务内。
        c.execute("BEGIN IMMEDIATE")
        # 旧库补列（快讯 AI 分析字段是后加的）
        have = {r["name"] for r in c.execute("PRAGMA table_info(newsflashes)")}
        for col, typ in NEWSFLASH_AI_COLS.items():
            if col not in have:
                c.execute(f"ALTER TABLE newsflashes ADD COLUMN {col} {typ}")
        # 保留旧列；另存非空依据以便追溯。
        ccols = {r["name"] for r in c.execute("PRAGMA table_info(campaigns)")}
        for col, typ in CAMPAIGN_EXTRA_COLS.items():
            if col not in ccols:
                c.execute(f"ALTER TABLE campaigns ADD COLUMN {col} {typ}")
        if "region_basis" in ccols:
            c.execute(
                "CREATE TABLE IF NOT EXISTS campaigns_legacy_basis("
                "item_id INTEGER PRIMARY KEY, region_basis TEXT, backed_up_at TEXT)"
            )
            c.execute(
                "INSERT OR IGNORE INTO campaigns_legacy_basis(item_id, region_basis, backed_up_at) "
                "SELECT item_id, region_basis, ? FROM campaigns WHERE region_basis IS NOT NULL AND region_basis!=''",
                (now_iso(),),
            )
        from events import migrate

        migrate(c)


def upsert_item(c, it):
    """新条目返回 id；同一来源变更则归档旧材料并重新排队。"""
    row = c.execute("SELECT * FROM items WHERE source_key=?", (it["source_key"],)).fetchone()
    if row:
        text = it.get("text") or row["text"]
        title = it.get("title") or row["title"]
        url = it.get("url") or row["url"]
        extra = json.dumps(it.get("extra") or {}, ensure_ascii=False)
        if (text, title, url, extra) != (row["text"], row["title"], row["url"], row["extra"]):
            from events import document, invalidate

            document(c, row["id"], row["url"], raw_body(row), "source")
            c.execute("UPDATE documents SET current=0 WHERE item_id=? AND current=1", (row["id"],))
            c.execute(
                "UPDATE items SET title=?,text=?,url=?,extra=?,detail=NULL,prefilter=NULL,analyzed=0 WHERE id=?",
                (title, text, url, extra, row["id"]),
            )
            invalidate(c, row["id"], "原始消息或链接发生变化")
            document(c, row["id"], url, raw_body(dict(title=title, text=text, detail=None)), "source")
        return None
    seen = now_iso()
    pub = it.get("published_at") or seen
    cur = c.execute(
        "INSERT INTO items(exchange,source,source_key,title,url,published_at,date_is_first_seen,lang,text,extra,first_seen)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            it["exchange"],
            it["source"],
            it["source_key"],
            it.get("title"),
            it.get("url"),
            pub,
            0 if it.get("published_at") else 1,
            it.get("lang"),
            it.get("text"),
            json.dumps(it.get("extra") or {}, ensure_ascii=False),
            seen,
        ),
    )
    return cur.lastrowid


def raw_body(row):
    return "\n".join(x for x in (row["title"], row["text"], row["detail"]) if x)


def save_campaign(c, item_id, d, analyzer):
    old = c.execute("SELECT edited FROM campaigns WHERE item_id=?", (item_id,)).fetchone()
    if old and old["edited"]:
        return
    cols = [
        "is_campaign",
        "is_futures",
        "name_cn",
        "name_orig",
        "start_at",
        "end_at",
        "tz_note",
        "audience",
        "mechanism",
        "reward_type",
        "pool",
        "threshold",
        "goal",
        "entry",
        "product_line",
        "task_type",
        "pool_dist",
        "task_detail",
        "strategy",
        "region_scope",
        "region_quote",
        "ru_ok",
        "ua_ok",
        "summary",
    ]
    vals = [d.get(k) for k in cols]
    c.execute(
        f"INSERT INTO campaigns(item_id,{','.join(cols)},analyzer,updated_at) VALUES(?,{','.join('?' * len(cols))},?,?)"
        f" ON CONFLICT(item_id) DO UPDATE SET {','.join(f'{k}=excluded.{k}' for k in cols)},"
        " analyzer=excluded.analyzer, updated_at=excluded.updated_at",
        [item_id, *vals, analyzer, now_iso()],
    )
    c.execute("UPDATE items SET analyzed=1 WHERE id=?", (item_id,))
