"""用已存证的活动和 OMP 点评生成周报；不读取快讯或调用模型。"""

import json
import sys
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

import db
import events

TOPIC_CN = dict(
    confirmed="俄乌限定",
    task="限定子任务",
    pending="待核实",
    changes="规则与核实变化",
    futures="全球合约精选",
    rivals="竞品动态",
    ru_reg="俄罗斯监管",
    ua_reg="乌克兰监管",
    sanctions="制裁与跨境",
)
STATUS_CN = dict(
    verified="原文支持",
    single="案例参考",
    pending="待核实",
    unsupported="未通过",
    out_of_week="周外",
    unreadable="不可读",
)


def domain(url):
    return urlsplit(url).hostname or "来源"


def generate(wk):
    wk -= timedelta(days=wk.weekday())
    groups = events.snapshot(wk)
    now = db.now_iso()
    sections, insights = [], []
    lines = [
        f"# BingX 俄乌竞品周报 · {wk} 至 {wk + timedelta(days=6)}",
        "",
        f"本周新确认俄乌限定活动 {len(groups['confirmed'])} 场。全球案例为选摘。",
    ]
    with db.conn() as c:
        rid = c.execute(
            """INSERT INTO reports(week,status,started_at,finished_at,model,step,log)
            VALUES(?,'ok',?,?,'活动快照','已生成','仅引用活动库，未调用外部模型。')""",
            (str(wk), now, now),
        ).lastrowid
        c.execute("INSERT INTO report_snapshots VALUES(?,?)", (rid, events.dump(groups)))
        for key in ("confirmed", "task", "changes", "pending", "global"):
            title = TOPIC_CN["futures" if key == "global" else key]
            section = dict(title=title, items=[])
            if not groups[key] and key != "confirmed":
                continue
            lines.extend(["", "## " + title])
            if not groups[key]:
                section["items"].append(dict(headline="本周", text="未确认到俄乌限定活动", fact_ids=[]))
                lines.append("本周未确认到俄乌限定活动。")
            for r in groups[key]:
                headline = r["name_cn"]
                if not headline.casefold().startswith(r["exchange"].casefold()):
                    headline = f"{r['exchange']} · {headline}"
                text = r["summary"] or r["mechanism"] or "详见来源"
                url = r["url"] or ""
                quote = ""
                status = "pending"
                if key == "confirmed":
                    status, url, quote = "verified", r["evidence_url"], r["region_quote"]
                    explanation = r["explanation"].rstrip(" 。.")
                    text = f"{r['scope']}（{r['basis']}）· {explanation}。{text}"
                elif key == "global":
                    status = "single"
                else:
                    text = r["reason"]
                if key in ("confirmed", "global") and r["strategy"]:
                    insights.append(f"{headline}：{r['strategy']}")
                checks = [dict(url=url, quote=quote, supports="yes" if quote else "partial")]
                stamp = (
                    r["confirmed_at"]
                    if key == "confirmed"
                    else (
                        r["published_at"]
                        if key == "global"
                        else r["updated_at"]
                        if key == "changes"
                        else r["first_seen"]
                    )
                )
                fid = c.execute(
                    """INSERT INTO report_facts(report_id,topic,date,headline,claim,final_claim,urls,checks,status,note)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (
                        rid,
                        "futures" if key == "global" else key,
                        str(events.day(stamp)),
                        headline,
                        text,
                        text,
                        events.dump([url]),
                        events.dump(checks),
                        status,
                        f"活动 #{r['id']} · 版本 {r['revision']}",
                    ),
                ).lastrowid
                section["items"].append(dict(headline=headline, text=text, fact_ids=[fid]))
                lines.append(f"- **{headline}**：{text} [{fid}]({url})")
                if quote:
                    lines.append("  > " + events.norm(quote))
            sections.append(section)
        if insights:
            lines.extend(["", "## 运营建议", *["- " + i for i in insights]])
        c.execute(
            "UPDATE reports SET content=?,markdown=? WHERE id=?",
            (events.dump(dict(sections=sections, insights=insights)), "\n".join(lines), rid),
        )
    return rid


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
    today = datetime.now(events.BJ).date()
    wk = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else today - timedelta(days=today.weekday() + 7)
    rid = generate(wk)
    r, _ = load(rid)
    print(r["markdown"] or r["log"])
