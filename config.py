"""全局配置：交易所、数据来源、关键词。改这里即可增减来源。"""
import json
import os
from pathlib import Path

from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")

DB_PATH = Path(os.getenv("DB_PATH", BASE / "data" / "monitor.sqlite"))
EXPORT_DIR = DB_PATH.parent / 'exports'

# 研究进程必须明确启用。限制按北京时间自然日、跨进程共享。
OMP_ENABLED = os.getenv('OMP_ENABLED', '0') == '1'
OMP_WEB_SEARCH = os.getenv('OMP_WEB_SEARCH', '0') == '1'
OMP_DAILY_LIMIT = max(0, int(os.getenv('OMP_DAILY_LIMIT', '20')))
OMP_BATCH_SIZE = max(1, min(15, int(os.getenv('OMP_BATCH_SIZE', '5'))))
GLOBAL_SAMPLE = max(0, int(os.getenv('GLOBAL_SAMPLE', '8')))
NEWS_AI_ENABLED = False

# 采集
LOOKBACK_DAYS = int(os.getenv("LOOKBACK_DAYS", "10"))
USE_BROWSER = os.getenv("USE_BROWSER", "1") == "1"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

EXCHANGES = ["Binance", "Bybit", "OKX", "Bitget", "MEXC", "Gate", "KuCoin",
             "HTX", "BloFin", "WEEX", "LBank", "Bitunix", "WhiteBIT"]

# 各交易所受限国家口径（来自周报核实结果，可在网页“交易所条款”里改）
TERMS_FILE = DB_PATH.parent / 'exchange_terms.json'


def load_terms():
    source = TERMS_FILE if TERMS_FILE.exists() else BASE / 'data' / 'exchange_terms.json'
    if not source.exists():
        source = BASE / 'default_terms.json'
    return json.loads(source.read_text(encoding="utf-8")) if source.exists() else {x: {} for x in EXCHANGES}


# Telegram 公开频道（t.me/s 预览页，无需登录）
# 全球官方频道 + 俄语 / 乌克兰语官方频道（俄乌限定活动常只发在后者）
TELEGRAM = {
    "Binance": ["Binance_Announcements", "binance_ru", "Binance_UA_official"],
    "Bybit": ["bybit_announcements", "BybitRussian_News", "bybitukrainiannews"],
    "OKX": ["OKXAnnouncements", "okx_ru", "okx_ukraine"],
    "Bitget": ["Bitget_Announcements", "bitget_ukraine"],
    "MEXC": ["mexcofficialnews"],
    "Gate": ["gateio_en"],
    "KuCoin": ["Kucoin_News"],
    "HTX": ["HTX_Announcements"],
    "BloFin": ["BloFin_Announcements"],
    "WEEX": ["WEEX_Official"],
    "LBank": ["LBankNews"],
    "WhiteBIT": ["WhiteBIT"],
}

# Telegram 每个频道最多往前翻多少页（每页约 20 条；翻到 LOOKBACK_DAYS 之前就停）
TELEGRAM_MAX_PAGES = int(os.getenv("TELEGRAM_MAX_PAGES", "10"))

# 程序拿不到、必须人工查的来源（反爬 / 人机验证 / 按地区屏蔽，一律不绕过）
MANUAL_SOURCES = [
    ("Gate", "https://www.gate.com/zh/announcements/activities", "Akamai 对自动程序返回 Access Denied"),
    ("BloFin", "https://blofin.com/en/support", "Cloudflare 人机验证；TG 频道自 2026-04 起不更新"),
    ("WhiteBIT", "https://whitebit.com/trading-competition", "Cloudflare 人机验证（TG 频道照常采集）"),
    ("OKX", "https://www.okx.com/ru/help/section/announcements-latest-events", "网页按 IP 显示美国站、不出列表（TG 频道照常采集）"),
    ("Bybit", "https://api.bybit.com", "官方 API 按国家屏蔽；改用公告页内嵌数据"),
]

# ---------- 深潮 TechFlow 7x24h 快讯 ----------
# 官网页面用的公开列表接口（www 站有 Cloudflare 人机验证，api 子域直接返回 JSON）
TECHFLOW_API = os.getenv("TECHFLOW_API", "https://api.techflowpost.com/api/client/newsflashes")
TECHFLOW_SITEMAP = os.getenv("TECHFLOW_SITEMAP", "https://www.techflowpost.com/news-sitemap.xml")
NEWSFLASH_INTERVAL_MIN = int(os.getenv("NEWSFLASH_INTERVAL_MIN", "30"))  # 0 = 关闭快讯定时
NEWSFLASH_PAGE_SIZE = int(os.getenv("NEWSFLASH_PAGE_SIZE", "50"))
NEWSFLASH_MAX_PAGES = int(os.getenv("NEWSFLASH_MAX_PAGES", "4"))        # 增量每轮最多回看多少页（50 条/页）
NEWSFLASH_KEYWORD_PAGES = int(os.getenv("NEWSFLASH_KEYWORD_PAGES", "10"))  # 关键词补漏最多翻多少页（遇到已入库即停）
NEWSFLASH_BACKFILL = os.getenv("NEWSFLASH_BACKFILL", "1") == "1"        # 首次/关键词变化时按关键词回填历史
NEWSFLASH_BACKFILL_MAX_PAGES = int(os.getenv("NEWSFLASH_BACKFILL_MAX_PAGES", "50"))  # 回填安全上限（100 条/页）

# 主题筛选：每个主题命中的关键词
# 中文按子串；英文 / 俄文按整词（忽略大小写）。
# 说明：白俄罗斯 含“俄罗斯”会被归入俄罗斯主题，与深潮站内搜索口径一致。
NEWSFLASH_TOPICS = {
    "俄罗斯": ["俄罗斯", "俄国", "俄方", "俄军", "俄乌", "普京", "莫斯科", "克里姆林宫",
              "卢布", "国家杜马", "白俄罗斯", "明斯克", "俄新社", "塔斯社", "俄气", "俄油",
              "俄铝", "俄航", "俄联邦", "俄国防部", "俄央行", "俄外交部",
              "russia", "russian", "moscow", "putin", "kremlin",
              "росси", "рф", "москв", "путин", "кремл"],
    "乌克兰": ["乌克兰", "基辅", "泽连斯基", "乌军", "乌方", "乌东", "俄乌",
              "ukraine", "ukrainian", "kyiv", "kiev", "zelensky", "zelenskyy",
              "украин", "киев", "зеленск"],
    "波兰": ["波兰", "华沙", "poland", "warsaw", "польш", "варшав"],
}

# 关键词预筛：命中才送 AI，省钱
FUTURES_KW = [
    "futures", "perpetual", "perp", "contract", "usdt-m", "coin-m", "leverage", "copy trad",
    "tradfi", "cfd", "stock futures", "copy trading",
    "stock perp", "фьючерс", "фʼючерс", "ф'ючерс", "ф’ючерс", "бессрочн", "контракт", "плеч", "копитрейд",
    "дериватив", "合约", "永续", "股票合约",
]
# 重点俄乌官方频道的奖励型社群活动补漏词。只提高调查优先级，不代表资格判定。
REGIONAL_REWARD_KW = [
    "usdt", "btc", "eth", "winner", "winners", "lucky", "comment", "comments",
    "reply", "replies", "answer", "answers", "draw", "randomly select", "giveaway",
    "розыгрыш", "победител", "комментар", "ответ", "участвуй", "переможц",
    "коментар", "відповід", "розіграш", "приз", "奖", "评论", "留言", "抽取",
]

CAMPAIGN_KW = [
    "share", "win", "reward", "prize", "pool", "bonus", "airdrop", "voucher", "campaign", "event",
    "contest", "competition", "challenge", "carnival", "fest", "giveaway", "raffle", "lucky", "quiz",
    "розыгрыш", "розыгр", "приз", "наград", "конкурс", "бонус", "акци", "акці", "промо", "турнир", "турнір",
    "розіграш", "нагород", "винагород", "квиз", "квіз", "прогноз",
    "奖", "活动", "瓜分",
]
REGION_KW = [
    "russia", "ukraine", "russian", "ukrainian", "cis", "central asia", "kazakhstan",
    "росси", "рф", "снг", "украин", "україн", "казахстан", "только для", "ексклюзивно", "эксклюзивно",
    "俄", "乌克兰", "独联体",
]
