"""独立活动、版本化证据与各视图共用的统计口径。"""

import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

import db
import config
from analyze import RESTRICTED_SCOPES, SCOPE_CN, prefilter
from evidence import official

BJ = timezone(timedelta(hours=8))
LABELS = {
    "confirmed": "俄乌限定",
    "pending": "待核实",
    "task": "限定子任务",
    "other": "多国或非限定",
    "global": "合约精选",
    "excluded": "已排除",
}
FIELDS = (
    "name_cn name_orig start_at end_at pool audience goal entry mechanism product_line task_type "
    "reward_type pool_dist task_detail strategy threshold region_scope region_quote summary notes "
    "ru_ok ua_ok status is_campaign is_futures analyzer basis explanation period doc_id part featured"
).split()
ELIGIBLE = {"ru_only": ("yes", "no"), "ua_only": ("no", "yes"), "ru_ua": ("yes", "yes")}


def dump(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def day(value):
    if not value:
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        t = datetime.fromisoformat(value)
        return t.replace(tzinfo=t.tzinfo or timezone.utc).astimezone(BJ).date()
    except (ValueError, TypeError):
        return None


def phase(data, now=None):
    now = now or datetime.now(BJ)

    def edge(v, end=False):
        if not day(v):
            return None
        t = datetime.fromisoformat(v)
        if len(v) == 10:
            return t.replace(tzinfo=BJ) + timedelta(days=int(end))
        return t.replace(tzinfo=t.tzinfo or timezone.utc)

    a, b = edge(data.get("start_at")), edge(data.get("end_at"), True)
    if a and b and a >= b:
        return "时间待核实"
    if b and now >= b:
        return "已结束"
    if a and now < a:
        return "即将开始"
    return "进行中" if a and b else "时间待核实"


def log(c, eid, actor, action):
    event = dict(c.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone())
    event["items"] = [x[0] for x in c.execute("SELECT item_id FROM event_items WHERE event_id=?", (eid,))]
    c.execute(
        "INSERT INTO event_log(event_id,at,actor,action,snapshot) VALUES(?,?,?,?,?)",
        (eid, db.now_iso(), actor, action, dump(event)),
    )


def invalidate(c, item_id, reason):
    c.execute("DELETE FROM processed WHERE item_id=?", (item_id,))
    for row in c.execute(
        """SELECT e.id FROM events e JOIN event_items m ON e.id=m.event_id
                            WHERE m.item_id=? AND e.merged_into IS NULL AND e.state IN ('confirmed','task')""",
        (item_id,),
    ).fetchall():
        c.execute(
            "UPDATE events SET state='pending',reason=?,revision=revision+1,updated_at=? WHERE id=?",
            (reason, db.now_iso(), row["id"]),
        )
        log(c, row["id"], "system", reason)


def document(c, item_id, url, body, kind):
    url, body = url or "", body.strip()
    old = c.execute(
        "SELECT * FROM documents WHERE item_id=? AND url=? AND kind=? AND current=1", (item_id, url, kind)
    ).fetchone()
    if old:
        if old["body"] == body:
            return old["id"]
        c.execute("UPDATE documents SET current=0 WHERE id=?", (old["id"],))
        invalidate(c, item_id, "资格材料有更新，需重新核实")
    return c.execute(
        "INSERT INTO documents(item_id,url,body,kind,captured) VALUES(?,?,?,?,?)",
        (item_id, url, body, kind, db.now_iso()),
    ).lastrowid


def source_document(c, row):
    # 复查已经撤销的资料不能仅凭 items 中留存的旧正文重新生效。
    latest = c.execute(
        "SELECT current FROM documents WHERE item_id=? AND kind='source' ORDER BY id DESC LIMIT 1",
        (row["id"],),
    ).fetchone()
    if latest and not latest[0]:
        return None
    return document(c, row["id"], row["url"], db.raw_body(row), "source")


def rule_document(c, item_id, requested, final, body):
    if requested != final:
        old = c.execute(
            "UPDATE documents SET current=0 WHERE item_id=? AND url=? AND current=1",
            (item_id, requested),
        )
        if old.rowcount:
            invalidate(c, item_id, "规则页地址发生变化")
    return document(c, item_id, final, body, "official")


def docs(c, ids):
    return [
        dict(d)
        for d in c.execute(
            f"SELECT * FROM documents WHERE current=1 AND item_id IN ({','.join('?' * len(ids))}) ORDER BY id DESC",
            ids,
        )
    ]


def norm(s):
    return " ".join((s or "").split())


def judge(p, exchange, sources, manual=False):
    """模型的地区枚举只是提议。自动通过仅限可逐字定位的完整、明确句式。"""
    if p.get("status") == "排除" or not p.get("is_campaign"):
        return "excluded", "排除或非活动"
    scope = p.get("region_scope")
    if p.get("conflict"):
        return "pending", "同一期规则冲突"
    if scope not in RESTRICTED_SCOPES:
        if scope in ("cis", "ca_ua", "other_regional"):
            return "other", "多国活动不计俄乌限定"
        if scope == "unclear" and p.get("regional"):
            return "pending", "缺少明确的地域限制"
        return "other", "无俄乌限定依据"
    if (p.get("ru_ok"), p.get("ua_ok")) != ELIGIBLE[scope]:
        return "pending", "地区与两国资格不一致"
    doc = next((d for d in sources if d["id"] == p.get("doc_id")), None)
    quote = norm(p.get("region_quote"))
    if not doc or not official(exchange, doc["url"]) or not quote or quote not in norm(doc["body"]):
        return "pending", "需要同一期官方材料中的资格原句"
    if not all(norm(p.get(k)) for k in ("basis", "explanation", "period")):
        return "pending", "请补充期次标识、限制对象与中文释义"
    q = quote.casefold()
    ru = bool(re.search(r"росси|росі|\bрф\b|\brussia(?:n)?\b|俄罗斯", q))
    ua = bool(re.search(r"укра[иї]н|\bukrain(?:e|ian)\b|乌克兰", q))
    if (ru, ua) != tuple(v == "yes" for v in ELIGIBLE[scope]):
        return "pending", "原句中的国家与选择不符"
    if re.search(
        r"аудитор|audience|受众|\bcis\b|снг|казах|kazakh|poland|беларус|白俄罗斯|其他国家|中亚|独联体|except|exclude|not eligible|禁止|不得|不适用|不包括|не могут",
        q,
    ):
        return "pending", "宣传语、多国名单或排除条款不能证明专属资格"
    if not re.search(r"\bonly\b|exclusively|только|лише|виключно|исключительно|仅限|只限|仅面向|仅对", q):
        return "pending", "原句没有明确的排他条件"
    sentence = re.search(
        r"(?:^|[.!?。！？;；]\s*|\n)\s*" + re.escape(quote.rstrip(".。")).replace(r"\ ", r"\s+") + r"(?:[.。!?！？;；]|$)",
        doc["body"].strip(),
    )
    if not sentence:
        return "pending", "请引用完整资格句，不能截断名单"
    if p.get("part") == "task":
        return "task", "只限该子任务，不计入活动数"
    if p.get("part") != "event" or re.search(r"bonus|reward|prize|бонус|приз|奖励|奖池|子任务", q):
        return "pending", "需核实限制是否适用于整场活动"
    if manual:
        return ("confirmed", "人工核实") if p.get("status") == "已核实" else ("pending", "等待人工确认")
    # 保守识别完整句式，拒绝截短的多国名单、否定语境及广告受众。
    rules = (
        r"(?:this |the )?(?:campaign|promotion|event) is (?:open|available) only to (?:users|residents) (?:in|of|from) (?:russia|ukraine)(?: (?:and|or) (?:russia|ukraine))?",
        r"(?:活动|本活动)仅限(?:俄罗斯|乌克兰)(?:和乌克兰|和俄罗斯|或乌克兰|或俄罗斯)?(?:地区)?(?:用户|居民)参与",
        r"(?:本活动|活动)?(?:仅对|仅限)(?:认证地区为|居住在)(?:俄罗斯|乌克兰)(?:(?:或|和)(?:俄罗斯|乌克兰))?的用户(?:报名|开放|参与)",
        r"(?:ця )?(?:промоакція|акція) доступна лише для користувачів з (?:україни|росії)(?: (?:та|або) (?:україни|росії))?",
        r"(?:в акции могут участвовать только|участь в акції можуть брати лише) (?:пользователи|користувачі|жители|мешканці) (?:из |з )?(?:россии|украины|україни|росії)(?: (?:и|та|або) (?:россии|украины|україни|росії))?",
    )
    if (
        doc["kind"] == "manual"
        or not any(re.fullmatch(rule, q.rstrip(".。")) for rule in rules)
    ):
        return "pending", "已定位原句，需人工确认适用范围"
    return "confirmed", "官方原句匹配"


def save(c, ids, data, actor, eid=None, forced=None):
    ids = sorted(set(ids))
    items = c.execute(
        f"SELECT * FROM items WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id", ids
    ).fetchall()
    if not ids or len(items) != len(ids) or len({i["exchange"] for i in items}) != 1:
        raise ValueError("活动必须来自同一家交易所，且原文均存在")
    ex = items[0]["exchange"]
    now = db.now_iso()
    old = c.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone() if eid else None
    if eid and (not old or old["exchange"] != ex or old["merged_into"]):
        raise ValueError("活动已变更，请刷新")
    if old and old["locked"] and actor != "manual":
        return eid
    state, reason = forced or judge(data, ex, docs(c, ids), manual=actor == "manual")
    data["status"] = (
        ("已核实" if actor == "manual" else "原文支持")
        if state == "confirmed"
        else ("排除" if state == "excluded" else "待核实")
    )
    first = min(i["first_seen"] for i in items)
    confirmed = old["confirmed_at"] if old else None
    if state == "confirmed" and not confirmed:
        confirmed = now
    args = (dump(data), state, reason, confirmed, now, int(actor == "manual" or data.get("edited", False)))
    if old and old["state"] == state and old["payload"] == args[0] and old["reason"] == reason:
        previous = {m[0] for m in c.execute("SELECT item_id FROM event_items WHERE event_id=?", (eid,))}
        if set(ids) <= previous:
            return eid
    if old:
        c.execute(
            """UPDATE events SET payload=?,state=?,reason=?,confirmed_at=?,updated_at=?,locked=?,
                     revision=revision+1,first_seen=min(first_seen,?) WHERE id=?""",
            (*args, first, eid),
        )
    else:
        eid = c.execute(
            """INSERT INTO events(payload,state,reason,confirmed_at,updated_at,locked,exchange,anchor,first_seen)
                           VALUES(?,?,?,?,?,?,?,?,?)""",
            (*args, ex, ids[0], first),
        ).lastrowid
    c.executemany("INSERT OR IGNORE INTO event_items VALUES(?,?)", [(eid, i) for i in ids])
    log(c, eid, actor, reason)
    return eid


def migrate(c):
    if not c.execute("INSERT OR IGNORE INTO migrations VALUES('events-v1',?)", (db.now_iso(),)).rowcount:
        return
    for row in c.execute("SELECT * FROM items").fetchall():
        pf = prefilter(row)
        c.execute("UPDATE items SET prefilter=? WHERE id=?", (pf, row["id"]))
        old = c.execute("SELECT * FROM campaigns WHERE item_id=?", (row["id"],)).fetchone()
        if not old or (not old["is_campaign"] and not old["edited"]):
            continue
        p = dict(old)
        regional = p["region_scope"] in RESTRICTED_SCOPES or (
            pf == "region" and p["region_scope"] == "unclear"
        )
        p.update(
            regional=regional,
            featured=bool(p["is_futures"] and p["analyzer"] != "rules" and p["summary"]),
            part="event",
            doc_id=document(c, row["id"], row["url"], db.raw_body(row), "source"),
        )
        forced = (
            ("pending", "历史地区标签需要重新核实")
            if regional and p["status"] != "排除" and p["is_campaign"]
            else None
        )
        save(c, [row["id"]], p, "legacy", forced=forced)
    c.execute(
        "UPDATE items SET analyzed=0 WHERE id IN (SELECT item_id FROM campaigns WHERE analyzer='rules' AND edited=0)"
    )


def regroup(c, eid, revision, other=None, detach=None):
    current = c.execute(
        "SELECT * FROM events WHERE id=? AND merged_into IS NULL AND revision=?", (eid, revision)
    ).fetchone()
    if not current or bool(other) == bool(detach):
        raise ValueError("活动已变化或操作无效，请刷新")
    ids = {x[0] for x in c.execute("SELECT item_id FROM event_items WHERE event_id=?", (eid,))}
    p = json.loads(current["payload"])
    if other:
        second = c.execute("SELECT * FROM events WHERE id=? AND merged_into IS NULL", (other,)).fetchone()
        if not second or second["exchange"] != current["exchange"] or other == eid:
            raise ValueError("仅能合并同一交易所的两个有效活动")
        ids.update(x[0] for x in c.execute("SELECT item_id FROM event_items WHERE event_id=?", (other,)))
        c.execute("UPDATE events SET merged_into=?,revision=revision+1 WHERE id=?", (eid, other))
        log(c, other, "manual", f"合并至 #{eid}")
        action = f"合并活动 #{other}，请核实范围"
    else:
        if detach not in ids or len(ids) < 2:
            raise ValueError("只能拆分有多条原文的活动")
        ids.remove(detach)
        c.execute("DELETE FROM event_items WHERE event_id=? AND item_id=?", (eid, detach))
        c.execute("UPDATE events SET anchor=? WHERE id=?", (min(ids), eid))
        item = c.execute("SELECT * FROM items WHERE id=?", (detach,)).fetchone()
        new = save(
            c,
            [detach],
            dict(
                name_cn=item["title"],
                is_campaign=1,
                region_scope="unclear",
                regional=True,
                part="unknown",
                ru_ok="unclear",
                ua_ok="unclear",
            ),
            "manual",
            forced=("pending", f"从 #{eid} 拆出"),
        )
        if p.get("doc_id") not in {d["id"] for d in docs(c, list(ids))}:
            p.update(doc_id=None, region_quote="", explanation="")
        action = f"拆出活动 #{new}，请复核"
    save(c, list(ids), p, "manual", eid, forced=("pending", action))
    return min(ids)


def rows(c, include_excluded=False):
    result = []
    for r in c.execute("""SELECT e.*, i.url, i.title, i.published_at, d.url evidence_url, d.captured
            FROM events e JOIN items i ON i.id=e.anchor LEFT JOIN documents d ON d.id=json_extract(e.payload,'$.doc_id')
            WHERE e.merged_into IS NULL ORDER BY e.updated_at DESC,e.id DESC"""):
        if r["state"] == "excluded" and not include_excluded and not r["confirmed_at"]:
            continue
        p = json.loads(r["payload"])
        record = dict.fromkeys(FIELDS, "") | p | dict(r)
        record.pop("payload")
        record.update(
            name_cn=p.get("name_cn") or r["title"],
            phase=phase(p),
            scope=SCOPE_CN.get(p.get("region_scope"), "待核实"),
        )
        result.append(record)
    return result


def snapshot(monday, source=None):
    if source is None:
        with db.conn() as c:
            source = rows(c)

    def within(v):
        d = day(v)
        return d and monday <= d < monday + timedelta(days=7)

    groups = {k: [] for k in (*LABELS, "changes")}
    seen = set()
    samples = defaultdict(list)
    for r in source:
        state = r["state"]
        if (
            r["revision"] > 1
            and within(r["updated_at"])
            and (r["confirmed_at"] or state in ("task", "pending"))
        ):
            groups["changes"].append(r)
        if state == "excluded":
            continue
        if within(r["confirmed_at"] if state == "confirmed" else r["first_seen"]):
            groups[state].append(r)
        if not (r["featured"] and r["is_futures"] and within(r["published_at"])):
            continue
        # 同期旧数据无 ID 时只在精选区折叠，不据此合并正式活动。
        key = (r["exchange"], norm(r["name_cn"]).lower(), r["period"] or r["start_at"])
        if key not in seen:
            samples[r["exchange"]].append(r)
            seen.add(key)
    for index in range(config.GLOBAL_SAMPLE):
        for pool in samples.values():
            if index < len(pool) and len(groups["global"]) < config.GLOBAL_SAMPLE:
                groups["global"].append(pool[index])
    return groups
