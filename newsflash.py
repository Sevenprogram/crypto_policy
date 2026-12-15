"""深潮快讯：增量、补录和关键词分类，不使用模型。"""

import hashlib
import json
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import httpx

import config
import db
from collectors.common import iso

LOCK = threading.RLock()
TOPICS = list(config.NEWSFLASH_TOPICS)


def _compile(terms):
    parts = []
    for t in terms:
        if re.fullmatch(r"[A-Za-z]+", t):
            # 英文按整词匹配：避免 polish 命中普通英文词
            parts.append(rf"(?<![A-Za-z]){re.escape(t)}(?![A-Za-z])")
        elif re.fullmatch(r"[А-Яа-яЁё]+", t):
            # 俄文按词首前缀匹配：росси 可命中 Россия / России / российский 等变格
            parts.append(rf"(?<![А-Яа-яЁё]){re.escape(t)}")
        else:
            parts.append(re.escape(t))
    return re.compile("|".join(parts), re.I)


_PATTERNS = {topic: _compile(terms) for topic, terms in config.NEWSFLASH_TOPICS.items()}


def classify(*texts):
    """返回 (命中主题列表, {主题: [命中词]})。"""
    s = " ".join(t or "" for t in texts)
    tags, matched = [], {}
    for topic, pat in _PATTERNS.items():
        hits = sorted({m.group(0).lower() for m in pat.finditer(s)})
        if hits:
            tags.append(topic)
            matched[topic] = hits
    return tags, matched


def _topic_fp(topic):
    """主题关键词指纹：关键词增删后指纹变化，会触发该主题重新回填。"""
    return hashlib.sha1("|".join(sorted(config.NEWSFLASH_TOPICS[topic])).encode("utf-8")).hexdigest()[:12]


def _log(msg):
    print(f"[{datetime.now():%H:%M:%S}] [快讯] {msg}", flush=True)


def _meta_get(c, key):
    r = c.execute("SELECT value FROM newsflash_meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else None


def _meta_set(c, key, value):
    c.execute(
        "INSERT INTO newsflash_meta(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )


def _meta_del(c, key):
    c.execute("DELETE FROM newsflash_meta WHERE key=?", (key,))


def _backfill_state(c, topic):
    v = _meta_get(c, f"backfill:{topic}")
    if not v:
        return None
    try:
        return json.loads(v)
    except ValueError:
        return None


def last_sync_at():
    """最近一次成功（或部分成功）同步的开始时间（UTC datetime）；没同步过返回 None。"""
    with db.conn() as c:
        r = c.execute(
            "SELECT started_at FROM newsflash_runs WHERE status IN ('ok','partial') ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not r or not r["started_at"]:
        return None
    try:
        return datetime.fromisoformat(r["started_at"].replace("Z", "+00:00"))
    except ValueError:
        return None


def is_running():
    if LOCK.locked():
        return True
    since = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.conn() as c:
        return bool(
            c.execute(
                "SELECT 1 FROM newsflash_runs WHERE status='running' AND started_at>=?", (since,)
            ).fetchone()
        )


def _get(client, params):
    last = None
    for i in range(3):
        try:
            r = client.get(config.TECHFLOW_API, params=params, timeout=25)
            r.raise_for_status()
            j = r.json()
            if not isinstance(j.get("data"), list):
                raise ValueError("接口返回格式异常")
            return j
        except Exception as e:  # 网络偶发断连：等几秒重试
            last = e
            time.sleep(1.2 * (i + 1))
    raise last


def _row(it):
    cid = int(it["id"])
    slug = (it.get("slug") or "").strip()
    cat = it.get("category") or {}
    return dict(
        id=cid,
        slug=slug,
        title=(it.get("title") or "").strip(),
        abstract=(it.get("abstract") or "").strip(),
        source=(it.get("source") or "").strip(),
        source_url=(it.get("url") or "").strip(),
        tf_url=f"https://www.techflowpost.com/newsletter/{cid}/{slug}"
        if slug
        else f"https://www.techflowpost.com/newsletter/{cid}",
        category=(cat.get("name") or "").strip() if isinstance(cat, dict) else "",
        created_at=iso(it.get("created_at")) or "",
    )


def _store(c, it, origin, fallback_topic=None):
    """仅以当前正文分类。关键词搜索、站点地图不能覆盖已取得的列表版本。"""
    row = _row(it)
    if not row["title"]:
        return False, False
    tags, matched = classify(row["title"], row["abstract"])
    old = c.execute(
        "SELECT title, abstract, source, source_url, category, created_at, tags, matched, origin "
        "FROM newsflashes WHERE id=?",
        (row["id"],),
    ).fetchone()
    if old:
        if origin == "sitemap" or (old["origin"] == "feed" and origin != "feed"):
            return False, False
        sets, vals = (
            ["tags=?", "matched=?", "origin=?"],
            [",".join(tags), json.dumps(matched, ensure_ascii=False), origin],
        )
        if (row["title"], row["abstract"]) != (old["title"], old["abstract"]):
            sets.extend(
                [
                    "ai_summary=NULL",
                    "ai_impact=NULL",
                    "ai_level=NULL",
                    "ai_analyzed=0",
                    "ai_updated_at=NULL",
                    "ai_analyzer=NULL",
                ]
            )
        # 深潮修正标题/摘要时同步更新；sitemap 降级入库的条目也会在后续列表里补全摘要
        for k in ("title", "abstract", "source", "source_url", "category", "created_at"):
            if (row[k] or k == "abstract") and row[k] != (old[k] or ""):
                sets.append(f"{k}=?")
                vals.append(row[k])
        if sets:
            c.execute(f"UPDATE newsflashes SET {', '.join(sets)} WHERE id=?", [*vals, row["id"]])
        return False, False
    c.execute(
        "INSERT INTO newsflashes(id,slug,title,abstract,source,source_url,tf_url,category,created_at,"
        "tags,matched,origin,first_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            row["id"],
            row["slug"],
            row["title"],
            row["abstract"],
            row["source"],
            row["source_url"],
            row["tf_url"],
            row["category"],
            row["created_at"],
            ",".join(tags),
            json.dumps(matched, ensure_ascii=False),
            origin,
            db.now_iso(),
        ),
    )
    return True, bool(tags)


def _pull_feed(client):
    """最新列表增量。

    feed_watermark 记录“连续覆盖到的最旧 ID”（首次运行/老库升级时建立）。
    一轮翻到页数上限还没追平就记下断点 feed_backlog_before，下轮从断点继续，
    一直补到接上 watermark 为止，不会越界去拉全部历史。
    """
    page_size = config.NEWSFLASH_PAGE_SIZE
    with db.conn() as c:
        wm = _meta_get(c, "feed_watermark")
        if wm is None:  # 老库升级：以已入库的最旧列表条目作为水位
            row = c.execute("SELECT MIN(id) AS m FROM newsflashes WHERE origin='feed'").fetchone()
            wm = row["m"] if row and row["m"] else None
            if wm is not None:
                _meta_set(c, "feed_watermark", wm)
        backlog = _meta_get(c, "feed_backlog_before")
    watermark = int(wm) if wm else None
    catchup = bool(backlog)
    page = 1
    if catchup:
        with db.conn() as c:
            newer = c.execute(
                "SELECT COUNT(*) FROM newsflashes WHERE origin='feed' AND id > ?", (int(backlog),)
            ).fetchone()[0]
        # 估算断点所在页（向前留一页余量）；落在已入库区间会继续往后翻到断点
        page = max(1, newer // page_size)
    fetched = inserted = matched = 0
    new_pages = 0
    scanned = 0
    max_scan = config.NEWSFLASH_MAX_PAGES + 8 if catchup else config.NEWSFLASH_MAX_PAGES
    caught_up = hit_cap = False
    oldest = processed_min = None
    while scanned < max_scan:
        scanned += 1
        j = _get(client, {"page": page, "page_size": page_size})
        data = j["data"]
        if not data:
            if page == 1:
                raise ValueError("列表首页为空，未推进水位")
            caught_up = True
            break
        fetched += len(data)
        page_ids = [int(x["id"]) for x in data]
        page_min = min(page_ids)
        processed_min = page_min if processed_min is None else min(processed_min, page_min)
        reached = watermark is not None and page_min <= watermark
        with db.conn() as c:
            known = c.execute(
                f"SELECT count(*) FROM newsflashes WHERE origin='feed' AND id IN ({','.join('?' * len(data))})",
                page_ids,
            ).fetchone()[0]
            for it in data:
                is_new, hit = _store(c, it, "feed")
                if is_new:
                    inserted += 1
                    if hit:
                        matched += 1
        if known == len(data):
            if catchup and new_pages == 0 and not reached and len(data) >= page_size:
                page += 1  # 还在已入库区间，继续往前翻到断点
                time.sleep(0.25)
                continue
            caught_up = True
            break
        new_pages += 1
        if len(data) < page_size or reached:
            caught_up = True
            break
        page += 1
        if new_pages >= config.NEWSFLASH_MAX_PAGES:
            oldest = page_min
            hit_cap = True
            break
        time.sleep(0.25)
    with db.conn() as c:
        if watermark is None and processed_min is not None:
            _meta_set(c, "feed_watermark", processed_min)  # 首次建立水位
        if hit_cap and oldest:
            _meta_set(c, "feed_backlog_before", oldest)
        elif caught_up and backlog:
            _meta_del(c, "feed_backlog_before")
    return fetched, inserted, matched


def _pull_keyword(client, topic, page_size, max_pages, full=False, origin="keyword"):
    """按关键词拉取。full=True 按接口 total 翻完（回填）；否则翻到某页全部已入库即停（补漏）。"""
    fetched = inserted = matched = 0
    total_pages = None
    for page in range(1, max_pages + 1):
        j = _get(client, {"keyword": topic, "page": page, "page_size": page_size})
        data = j["data"]
        if not data:
            break
        if total_pages is None:
            total_pages = max(1, (int(j.get("total") or len(data)) + page_size - 1) // page_size)
        fetched += len(data)
        new_on_page = 0
        with db.conn() as c:
            for it in data:
                is_new, hit = _store(c, it, origin, fallback_topic=topic)
                if is_new:
                    new_on_page += 1
                    inserted += 1
                    if hit:
                        matched += 1
        if not full and new_on_page == 0:
            break
        if page >= total_pages or len(data) < page_size:
            break
        time.sleep(0.25)
    return fetched, inserted, matched


_SM_NS = {
    "sm": "http://www.sitemaps.org/schemas/sitemap/0.9",
    "news": "http://www.google.com/schemas/sitemap-news/0.9",
}


def _parse_sitemap(xml_text):
    """解析官网 news-sitemap.xml：只要中文站 /newsletter/<id>/<slug> 条目。"""
    out = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for u in root.findall("sm:url", _SM_NS):
        loc = (u.findtext("sm:loc", "", _SM_NS) or "").strip()
        m = re.match(r"https://www\.techflowpost\.com/newsletter/(\d+)/([^/?#]+)/?$", loc)
        if not m:
            continue
        title = (u.findtext("news:news/news:title", "", _SM_NS) or "").strip()
        pub = (u.findtext("news:news/news:publication_date", "", _SM_NS) or "").strip()
        if title:
            out.append(
                {
                    "id": int(m.group(1)),
                    "slug": m.group(2),
                    "title": title,
                    "abstract": "",
                    "source": "",
                    "url": "",
                    "category": None,
                    "created_at": pub,
                }
            )
    return out


def _pull_sitemap(client):
    """API 失败时的兜底：官网 news-sitemap.xml（只覆盖近两天，无摘要，后续列表会补全）。"""
    r = client.get(config.TECHFLOW_SITEMAP, timeout=25)
    r.raise_for_status()
    fetched = inserted = matched = 0
    for it in _parse_sitemap(r.text):
        fetched += 1
        with db.conn() as c:
            is_new, hit = _store(c, it, "sitemap")
        if is_new:
            inserted += 1
            if hit:
                matched += 1
    return fetched, inserted, matched


def ai_enabled():
    return False


def sync(force_backfill=False):
    """同步一轮。返回 dict(id,status,fetched,inserted,matched,msg)；已有同步在跑则返回 None。"""
    db.init()
    if is_running() or not LOCK.acquire(blocking=False):
        return None
    run_id = None
    stats = dict(fetched=0, inserted=0, matched=0)
    notes = []
    status = "ok"
    try:
        with db.conn() as c:
            run_id = c.execute(
                "INSERT INTO newsflash_runs(started_at,status,msg) VALUES(?,?,?)",
                (db.now_iso(), "running", ""),
            ).lastrowid
        with httpx.Client(headers={"User-Agent": config.UA, "Accept": "application/json"}) as client:
            # 1) 最新列表增量；失败则降级到官网 sitemap
            try:
                f, i, m = _pull_feed(client)
                stats["fetched"] += f
                stats["inserted"] += i
                stats["matched"] += m
                notes.append(f"最新列表 拉取 {f} / 新增 {i} / 命中 {m}")
            except Exception as e:
                status = "partial"
                notes.append(f"最新列表失败：{type(e).__name__}: {str(e)[:120]}")
                try:
                    f, i, m = _pull_sitemap(client)
                    stats["fetched"] += f
                    stats["inserted"] += i
                    stats["matched"] += m
                    notes.append(f"降级 sitemap 拉取 {f} / 新增 {i} / 命中 {m}")
                except Exception as e2:
                    notes.append(f"sitemap 降级失败：{type(e2).__name__}: {str(e2)[:100]}")

            # 2) 关键词补漏（逐页翻到遇到已入库条目为止）
            for topic in TOPICS:
                try:
                    f, i, m = _pull_keyword(
                        client,
                        topic,
                        page_size=config.NEWSFLASH_PAGE_SIZE,
                        max_pages=config.NEWSFLASH_KEYWORD_PAGES,
                    )
                    stats["fetched"] += f
                    stats["inserted"] += i
                    stats["matched"] += m
                    notes.append(f"{topic}补漏 +{i}")
                except Exception as e:
                    status = "partial"
                    notes.append(f"{topic}补漏失败：{type(e).__name__}: {str(e)[:80]}")

            # 3) 回填：按主题判断（首次或关键词有变化时重跑）
            for topic in TOPICS:
                fp = _topic_fp(topic)
                with db.conn() as c:
                    st = _backfill_state(c, topic)
                need = force_backfill or (config.NEWSFLASH_BACKFILL and (not st or st.get("fp") != fp))
                if not need:
                    continue
                try:
                    f, i, m = _pull_keyword(
                        client,
                        topic,
                        page_size=100,
                        max_pages=config.NEWSFLASH_BACKFILL_MAX_PAGES,
                        full=True,
                        origin="keyword",
                    )
                    stats["fetched"] += f
                    stats["inserted"] += i
                    stats["matched"] += m
                    notes.append(f"{topic}回填 拉取 {f} / 新增 {i}")
                    with db.conn() as c:
                        _meta_set(
                            c,
                            f"backfill:{topic}",
                            json.dumps({"at": db.now_iso(), "fp": fp, "total": f}, ensure_ascii=False),
                        )
                except Exception as e:
                    status = "partial"
                    notes.append(f"{topic}回填失败：{type(e).__name__}: {str(e)[:80]}")

        msg = "；".join(notes)
        with db.conn() as c:
            c.execute(
                "UPDATE newsflash_runs SET finished_at=?, status=?, fetched=?, inserted=?, matched=?, msg=? "
                "WHERE id=?",
                (db.now_iso(), status, stats["fetched"], stats["inserted"], stats["matched"], msg, run_id),
            )
        _log(
            f"#{run_id} {status} 拉取 {stats['fetched']} 新增 {stats['inserted']} 命中 {stats['matched']} | {msg}"
        )
        return dict(id=run_id, status=status, msg=msg, **stats)
    except Exception as e:
        err = f"{type(e).__name__}: {str(e)[:300]}"
        if run_id:
            with db.conn() as c:
                c.execute(
                    "UPDATE newsflash_runs SET finished_at=?, status='error', fetched=?, inserted=?, "
                    "matched=?, msg=? WHERE id=?",
                    (db.now_iso(), stats["fetched"], stats["inserted"], stats["matched"], err, run_id),
                )
        _log(f"#{run_id} error {err}")
        return dict(id=run_id, status="error", msg=err, **stats)
    finally:
        LOCK.release()


if __name__ == "__main__":
    import sys

    if "--analyze-only" in sys.argv:
        sys.exit("快讯仅做关键词分类，不支持模型分析")
    else:
        res = sync(force_backfill="--backfill" in sys.argv)
        print(json.dumps(res, ensure_ascii=False, indent=2) if res else "已有同步在运行")
