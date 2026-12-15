"""采集器注册表：名称 → (交易所, 函数, 是否需要浏览器)。"""
from functools import partial

from config import TELEGRAM
from . import api, browser, telegram

REGISTRY = [
    ("Binance 公告接口", "Binance", api.binance, False),
    ("KuCoin 公告接口", "KuCoin", api.kucoin, False),
    ("Bitget 公告接口", "Bitget", api.bitget, False),
    ("Bitunix 帮助中心接口", "Bitunix", api.bitunix, False),
    ("Bybit 公告页", "Bybit", api.bybit, False),
    ("LBank 活动栏目", "LBank", api.lbank, False),
    ("WEEX 帮助中心接口", "WEEX", api.weex, False),
    ("MEXC 活动页（浏览器）", "MEXC", browser.mexc, True),
    ("HTX 活动页（浏览器）", "HTX", browser.htx, True),
]
for ex, chans in TELEGRAM.items():
    for ch in chans:
        REGISTRY.append((f"TG @{ch}", ex, partial(telegram.channel, ex, ch), False))
