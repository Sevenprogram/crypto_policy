"""本地关键词只决定优先级，不判定活动资格。"""

import json
import os
import re

import config

RU_UA_CHANNELS = {
    "binance_ru",
    "Binance_UA_official",
    "BybitRussian_News",
    "bybitukrainiannews",
    "okx_ru",
    "okx_ukraine",
    "bitget_ukraine",
}
RESTRICTED_SCOPES = {"ru_only", "ua_only", "ru_ua"}
SCOPE_CN = {
    "global": "非俄乌专属",
    "ru_only": "仅俄罗斯",
    "ua_only": "仅乌克兰",
    "ru_ua": "仅俄罗斯+乌克兰",
    "cis": "独联体（可能含乌克兰）",
    "ca_ua": "中亚+乌克兰",
    "other_regional": "其他地区或多国",
    "unclear": "待核实",
}
OK_CN = {"yes": "可参与", "no": "不可参与", "unclear": "待核实"}


def _has(text, kws):
    t = text.lower()
    return any(
        re.search(r"(?<![a-z])" + re.escape(k) + r"s?(?![a-z])", t) if k.isascii() else k in t for k in kws
    )


def prefilter(row):
    extra = json.loads(row["extra"] or "{}")
    blob = f"{row['title'] or ''}\n{row['text'] or ''}"
    camp = _has(blob, config.CAMPAIGN_KW)
    focused_channel = extra.get("channel", "").lower() in {x.lower() for x in RU_UA_CHANNELS}
    # 社群抽奖常用“评论/回答 + 奖品”表达，不一定含 campaign/competition 等词。
    reward_post = _has(blob, config.REGIONAL_REWARD_KW)
    # 俄语活动目录只是优先调查的线索，不是参赛资格。短链不可读时仍可从目录核实。
    bybit_ru = (row["source"] == "html" and row["exchange"] == "Bybit" and row["lang"] == "ru")
    if (focused_channel or bybit_ru) and (camp or reward_post):
        return "region"
    if camp and _has(blob, config.REGION_KW):
        return "region"
    if camp and _has(blob, config.FUTURES_KW):
        return "futures"
    if row["source"] != "telegram" and camp:
        return "campaign"  # 官网活动栏目里的活动，标题未必写“合约”，也送去判断
    return "skip"


def _env(name):
    return os.getenv(name)
