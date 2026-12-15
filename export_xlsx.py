"""按周导出 Excel（四个 sheet，沿用周报格式）。"""
import json
import re
from datetime import date, datetime, timedelta

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

import config
import db
from analyze import OK_CN, RESTRICTED_SCOPES, SCOPE_CN

HEAD = ['活动名称（RU）', '活动名称（EN or CN）', '交易所', '地区', '活动对象', '活动开始', '活动结束', '活动周期',
        '活动链接', '活动目标', '入口/导向页面', '活动机制', '产品线', '任务类型', '用户门槛', '奖励类型',
        '奖池总额（USDT等值）', '奖池分布方式', '任务详情', '激励策略归纳', '活动分析小结', '核实情况', '证据']
RU_HEAD = ['交易所', '活动名称（原文）', '活动名称（中文）', '限定地区', '俄罗斯', '乌克兰', '活动开始', '活动结束',
           '奖池', '活动机制', '证据', '活动链接', '其他链接', '核实情况']
NO_PAGE = "无独立活动页（活动在 Telegram 群 / 机器人内进行）"

HFILL = PatternFill("solid", fgColor="1F3864")
HFONT = Font(bold=True, color="FFFFFF", name="Microsoft YaHei", size=10)
BFONT = Font(name="Microsoft YaHei", size=10)
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def week_bounds(monday: date):
    return monday, monday + timedelta(days=6)


def campaign_date(r):
    """周归属：活动开始日期；没有就用发布日期。"""
    s = (r["start_at"] or "")[:10] or (r["published_at"] or "")[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def all_campaigns(include_excluded=False):
    """全部活动（跨所有时间），同一交易所同一中文名去重（官网 + TG 重复）。"""
    with db.conn() as c:
        rows = c.execute("SELECT i.*, k.* FROM campaigns k JOIN items i ON i.id=k.item_id "
                         "WHERE k.is_campaign=1").fetchall()
    out = [r for r in rows if include_excluded or r["status"] != "排除"]
    seen, uniq = set(), []
    for r in sorted(out, key=lambda r: (r["exchange"], r["source"] == "telegram", r["published_at"])):
        k = (r["exchange"], re.sub(r"\W+", "", (r["name_cn"] or r["title"] or "").lower()))
        if k in seen and k[1]:
            continue
        seen.add(k)
        uniq.append(r)
    return uniq


def rows_for_week(monday: date, include_excluded=False):
    a, b = week_bounds(monday)
    with db.conn() as c:
        rows = c.execute("SELECT i.*, k.* FROM campaigns k JOIN items i ON i.id=k.item_id "
                         "WHERE k.is_campaign=1").fetchall()
    out = [r for r in rows if (d := campaign_date(r)) and a <= d <= b
           and (include_excluded or r["status"] != "排除")]
    # 同一交易所、同一中文名只留一条（官网 + TG 重复）
    seen, uniq = set(), []
    for r in sorted(out, key=lambda r: (r["exchange"], r["source"] == "telegram", r["published_at"])):
        k = (r["exchange"], re.sub(r"\W+", "", (r["name_cn"] or r["title"] or "").lower()))
        if k in seen and k[1]:
            continue
        seen.add(k)
        uniq.append(r)
    return uniq


def _days(r):
    try:
        s = datetime.fromisoformat(r["start_at"])
        e = datetime.fromisoformat(r["end_at"])
        return f"{(e - s).days + 1} 天"
    except (TypeError, ValueError):
        return ""


def _style(ws, widths, header_row=1):
    for cell in ws[header_row]:
        cell.fill, cell.font, cell.border = HFILL, HFONT, BORDER
        cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
    for row in ws.iter_rows(min_row=header_row + 1):
        for cell in row:
            cell.font, cell.border = BFONT, BORDER
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w
    ws.freeze_panes = ws.cell(header_row + 1, 2)


def build(monday: date):
    a, b = week_bounds(monday)
    rows = rows_for_week(monday)
    fut = [r for r in rows if r["is_futures"]]
    ru = [r for r in rows if r["region_scope"] in RESTRICTED_SCOPES]
    wb = Workbook()

    ws = wb.active
    ws.title = "合约活动"
    ws.append(HEAD)
    order = {e: i for i, e in enumerate(config.EXCHANGES)}
    for r in sorted(fut, key=lambda r: (order.get(r["exchange"], 99), r["start_at"] or "")):
        # 列顺序与周报 23 列模板一致：活动目标 / 入口 / 产品线 / 任务类型 / 奖池分布 / 任务详情 / 激励策略
        ws.append([
            r["name_orig"] if r["lang"] == "ru" else "", r["name_cn"] or r["title"], r["exchange"],
            SCOPE_CN.get(r["region_scope"], ""), r["audience"] or "", r["start_at"], r["end_at"], _days(r),
            r["url"] if r["source"] != "telegram" else NO_PAGE, r["goal"] or "",
            r["entry"] or (r["url"] if r["source"] != "telegram" else NO_PAGE), r["mechanism"] or "",
            r["product_line"] or ("合约" if r["is_futures"] else ""), r["task_type"] or "",
            r["threshold"] or "", r["reward_type"] or "", r["pool"] or "", r["pool_dist"] or "",
            r["task_detail"] or "", r["strategy"] or "", r["summary"] or "",
            f"{r['status']}（{r['analyzer']}）" + (f"\n{r['notes']}" if r["notes"] else ""),
            r["region_quote"] or ""])
    _style(ws, [22, 36, 10, 14, 16, 16, 16, 8, 30, 10, 30, 40, 8, 10, 24, 18, 18, 12, 40, 12, 40, 18, 50])

    w2 = wb.create_sheet("俄乌限定活动")
    w2.append(RU_HEAD)
    for r in ru:
        extra = json.loads(r["extra"] or "{}")
        is_tg = r["source"] == "telegram"
        official = [l for l in extra.get("links", []) if not l.startswith("https://t.me")]
        other = [r["url"]] if is_tg else []
        other += [l for l in extra.get("links", []) if l.startswith("https://t.me")]
        w2.append([r["exchange"], r["name_orig"] or r["title"], r["name_cn"], SCOPE_CN.get(r["region_scope"]),
                   OK_CN.get(r["ru_ok"]), OK_CN.get(r["ua_ok"]), r["start_at"], r["end_at"], r["pool"],
                   r["mechanism"], r["region_quote"],
                   (official[0] if is_tg and official else (NO_PAGE if is_tg else r["url"])),
                   "\n".join(other), r["status"]])
    _style(w2, [10, 36, 30, 16, 10, 10, 16, 16, 16, 40, 40, 34, 34, 10])

    w3 = wb.create_sheet("覆盖范围与核实说明")
    w3.append(["交易所", "本周新上线合约活动", "本周采集来源与结果", "说明"])
    with db.conn() as c:
        last = (c.execute("SELECT * FROM runs WHERE status IN ('ok','partial') ORDER BY id DESC LIMIT 1").fetchone()
                or c.execute("SELECT * FROM runs WHERE status!='running' ORDER BY id DESC LIMIT 1").fetchone())
    run_log = json.loads(last["log"]) if last else []
    manual_why = {ex: why for ex, _, why in config.MANUAL_SOURCES}
    manual_url = {ex: url for ex, url, _ in config.MANUAL_SOURCES}
    for ex in config.EXCHANGES:
        ex_rows = [x for x in run_log if x.get("exchange") == ex]
        n_fut = sum(1 for r in fut if r["exchange"] == ex)
        src = "；".join(
            f"{x['source']} {x['status']} {x['n']} 条" + (f"（新 {x['new']}）" if x.get("new") else "")
            + (f"：{x['msg']}" if x["status"] in ("失败", "被拒绝→人工") and x.get("msg") else "")
            for x in ex_rows) or "最近一次运行记录里没有该交易所的来源"
        note = (f"网页需人工补查（{manual_why[ex]}）：{manual_url[ex]}" if ex in manual_why else "")
        w3.append([ex, f"{n_fut} 个", src[:1200], note[:600]])
    for x in run_log:
        if not x.get("exchange") and x.get("source"):
            w3.append([x["source"], "—", f"{x['status']} {x.get('n', 0)} 条 / 新 {x.get('new', 0)}",
                       (x.get("msg") or "")[:600]])
    w3.append(["口径", "—", f"统计周：{a} 至 {b}（按活动开始日期，没有则按发布日期）",
               "只统计合约活动；俄乌资格先看活动条款，没写则按交易所受限国家条款；AI 结果为草稿，核实情况列标“已核实”的才经过人工确认。"])
    _style(w3, [14, 16, 90, 60])

    w4 = wb.create_sheet("总结与建议")
    w4.append(["项目", "内容"])
    w4.append(["统计周", f"{a} 至 {b}"])
    w4.append(["口径", "只看合约活动（含 CFD、TradFi / 股票永续、链上永续、跟单；现货合约混合的也收录并在产品线注明）；"
                      "只算开始日期在本周的（按 UTC）；俄乌资格先看活动条款，没写则按交易所受限国家条款。"])
    per_ex = [(ex, sum(1 for r in fut if r["exchange"] == ex)) for ex in config.EXCHANGES]
    per_ex = [(ex, n) for ex, n in per_ex if n]
    global_n = sum(1 for r in fut if r["region_scope"] == "global")
    w4.append(["整体情况", f"本周新上线合约相关活动共 {len(fut)} 个："
                           + ("、".join(f"{ex} {n}" for ex, n in per_ex) or "无")
                           + f"。其中全球活动 {global_n} 个，俄乌限定 / 地区待核实 {len(ru)} 个。"])
    w4.append(["合约活动数", len(fut)])
    for ex, n in per_ex:
        w4.append([f"　{ex}", n])

    def _elig_summary(field):
        yes = [r for r in fut if r[field] == "yes"]
        no = [r for r in fut if r[field] == "no"]
        unc = [r for r in fut if r[field] not in ("yes", "no")]

        def _exs(rs):
            cnt = {}
            for r in rs:
                cnt[r["exchange"]] = cnt.get(r["exchange"], 0) + 1
            return "、".join(f"{e} {n}" for e, n in sorted(cnt.items(), key=lambda x: -x[1]))

        return (f"可参与 {len(yes)} 个" + (f"（{_exs(yes)}）" if yes else "")
                + f"；不可参与 {len(no)} 个" + (f"（{_exs(no)}）" if no else "")
                + f"；待核实 {len(unc)} 个" + (f"（{_exs(unc)}）" if unc else ""))

    w4.append(["俄罗斯能否参与", _elig_summary("ru_ok")])
    w4.append(["乌克兰能否参与", _elig_summary("ua_ok")])
    w4.append(["俄乌都可参与", sum(1 for r in fut if r["ru_ok"] == "yes" and r["ua_ok"] == "yes")])
    w4.append(["俄乌限定活动", len(ru)])
    w4.append(["待人工核实", sum(1 for r in rows if r["status"] == "待核实")])
    w4.append(["建议", "（请运营根据本周活动补充：对标打法、奖池量级、可借鉴的门槛设计）"])
    _style(w4, [20, 110])

    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = config.EXPORT_DIR / f"BingX竞品分析_合约_俄乌_{a:%Y-%m-%d}至{b:%m-%d}.xlsx"
    wb.save(path)
    return path
