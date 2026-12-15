"""按周导出 Excel（四个 sheet，沿用周报格式）。"""

import uuid
from datetime import date, datetime, timedelta

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

import config
import events
from analyze import OK_CN

HEAD = [
    "活动名称（RU）",
    "活动名称（EN or CN）",
    "交易所",
    "地区",
    "活动对象",
    "活动开始",
    "活动结束",
    "活动周期",
    "活动链接",
    "活动目标",
    "入口/导向页面",
    "活动机制",
    "产品线",
    "任务类型",
    "用户门槛",
    "奖励类型",
    "奖池总额（原单位）",
    "奖池分布方式",
    "任务详情",
    "激励策略归纳",
    "活动分析小结",
    "核实情况",
    "证据",
]
RU_HEAD = [
    "交易所",
    "活动名称（原文）",
    "活动名称（中文）",
    "限定地区",
    "俄罗斯",
    "乌克兰",
    "活动开始",
    "活动结束",
    "奖池",
    "活动机制",
    "证据",
    "活动链接",
    "其他链接",
    "核实情况",
]
NO_PAGE = "无独立活动页（活动在 Telegram 群 / 机器人内进行）"

HFILL = PatternFill("solid", fgColor="1F3864")
HFONT = Font(bold=True, color="FFFFFF", name="Microsoft YaHei", size=10)
BFONT = Font(name="Microsoft YaHei", size=10)
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def week_bounds(monday: date):
    return monday, monday + timedelta(days=6)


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


def build(monday, groups=None):
    groups = groups if groups is not None else events.snapshot(monday)
    wb = Workbook()
    ws = wb.active
    ws.title = "全球合约案例精选"
    ws.append(HEAD + ["活动编号"])
    for r in groups["global"]:
        ws.append(
            [
                r["name_orig"],
                r["name_cn"],
                r["exchange"],
                "案例选摘",
                r["audience"],
                r["start_at"],
                r["end_at"],
                _days(r),
                r["url"],
                r["goal"],
                r["entry"],
                r["mechanism"],
                r["product_line"],
                r["task_type"],
                r["threshold"],
                r["reward_type"],
                r["pool"],
                r["pool_dist"],
                r["task_detail"],
                r["strategy"],
                r["summary"],
                "参考",
                r["url"],
                r["id"],
            ]
        )
    ru = wb.create_sheet("俄乌限定活动")
    ru.append(RU_HEAD + ["限制对象", "中文释义", "核对时间 UTC", "活动编号", "期次"])
    for r in groups["confirmed"]:
        ru.append(
            [
                r["exchange"],
                r["name_orig"],
                r["name_cn"],
                r["scope"],
                OK_CN[r["ru_ok"]],
                OK_CN[r["ua_ok"]],
                r["start_at"],
                r["end_at"],
                r["pool"],
                r["mechanism"],
                r["region_quote"],
                r["url"],
                r["evidence_url"],
                r["status"],
                r["basis"],
                r["explanation"],
                r["updated_at"],
                r["id"],
                r["period"],
            ]
        )
    proof = wb.create_sheet("俄乌核实依据与待确认")
    proof.append(
        [
            "活动编号",
            "交易所",
            "活动名",
            "分类",
            "原因",
            "资格原句（已确认）",
            "链接",
            "版本",
            "记录时间 UTC",
            "期次",
            "限制对象",
            "中文释义",
            "待核实引文",
        ]
    )
    for key in ("confirmed", "pending", "task", "changes"):
        for r in groups[key]:
            proof.append(
                [
                    r["id"],
                    r["exchange"],
                    r["name_cn"],
                    events.LABELS.get(key, "变更"),
                    r["reason"],
                    r["region_quote"] if r["state"] == "confirmed" else "",
                    r["evidence_url"] or r["url"],
                    r["revision"],
                    r["updated_at"],
                    r["period"],
                    r["basis"],
                    r["explanation"],
                    r["region_quote"] if r["state"] != "confirmed" else "",
                ]
            )
    summary = wb.create_sheet("总结与建议")
    summary.append(["统计周（北京）", "新确认限定活动", "新增待核实", "限定子任务", "全球案例选摘"])
    summary.append([str(monday), *[len(groups[k]) for k in ("confirmed", "pending", "task", "global")]])
    for r in groups["confirmed"] + groups["global"]:
        if r["strategy"]:
            summary.append([r["exchange"], r["name_cn"], r["strategy"]])
    for sheet in wb:
        _style(sheet, [max(14, min(50, len(str(h.value)) * 3 + 5)) for h in sheet[1]])
        sheet.sheet_view.showGridLines = False
        sheet.row_dimensions[1].height = 30
        for row in sheet.iter_rows(min_row=2):
            sheet.row_dimensions[row[0].row].height = 78
        for h in sheet[1]:
            if any(
                word in h.value
                for word in (
                    "名称",
                    "引文",
                    "原句",
                    "活动名",
                    "中文释义",
                    "原因",
                    "链接",
                    "策略",
                    "小结",
                    "机制",
                    "详情",
                )
            ):
                sheet.column_dimensions[h.column_letter].width = 42
        sheet.auto_filter.ref = sheet.dimensions
        for row in sheet.iter_rows():
            for cell in row:
                if cell.data_type == "f":
                    cell.data_type = "s"
                if isinstance(cell.value, str) and cell.value.startswith("https://"):
                    cell.hyperlink = cell.value
    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = config.EXPORT_DIR / f"竞品活动_{monday}_{uuid.uuid4().hex[:10]}.xlsx"
    wb.save(path)
    return path
