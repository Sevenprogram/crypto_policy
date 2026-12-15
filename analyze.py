"""分析层：关键词预筛 → 抓详情 → AI 抽取（Claude / OpenAI 兼容）或规则兜底。

AI_PROVIDER=claude 走 Anthropic 原生接口（可用 ANTHROPIC_BASE_URL 指向中转站）；
AI_PROVIDER=openai 走 OpenAI 兼容 Chat Completions 接口 /v1/chat/completions；
AI_PROVIDER=openai_responses 走 OpenAI Responses 接口 /v1/responses；
以上 OpenAI 协议均可用 OPENAI_BASE_URL 指向中转站；
换其他供应商：实现一个带 analyze(row, detail, terms) -> dict 的类，在 get_analyzer() 里注册即可。
"""
import json
import os
import re
from typing import Literal

from dotenv import dotenv_values
from pydantic import BaseModel, Field

import config
from collectors.common import Blocked, check, client, html_to_text

RU_UA_CHANNELS = {"binance_ru", "Binance_UA_official", "BybitRussian_News", "bybitukrainiannews",
                  "okx_ru", "okx_ukraine", "bitget_ukraine"}
RESTRICTED_SCOPES = {"ru_only", "ua_only", "ru_ua", "cis", "ca_ua"}
SCOPE_CN = {"global": "全球（按交易所受限国家条款）", "ru_only": "仅俄罗斯", "ua_only": "仅乌克兰",
            "ru_ua": "仅俄罗斯+乌克兰", "cis": "独联体（可能含乌克兰）", "ca_ua": "中亚+乌克兰",
            "other_regional": "其他地区限定（不含俄乌）", "unclear": "不明确"}
OK_CN = {"yes": "可参与", "no": "不可参与", "unclear": "待核实"}


def _has(text, kws):
    t = text.lower()
    return any(k in t for k in kws)


def prefilter(row):
    extra = json.loads(row["extra"] or "{}")
    blob = f"{row['title'] or ''}\n{row['text'] or ''}"
    camp = _has(blob, config.CAMPAIGN_KW)
    if extra.get("channel") in RU_UA_CHANNELS and camp:
        return "region"
    if camp and _has(blob, config.REGION_KW):
        return "region"
    if camp and _has(blob, config.FUTURES_KW):
        return "futures"
    if row["source"] != "telegram" and camp:
        return "campaign"      # 官网活动栏目里的活动，标题未必写“合约”，也送去判断
    return "skip"


# ---------------- 详情正文 ----------------

def _flatten_binance(node, out):
    if isinstance(node, dict):
        if node.get("node") == "text":
            out.append(node.get("text", ""))
        if node.get("tag") in ("p", "li", "tr", "h2", "h3"):
            out.append("\n")
        for ch in node.get("child", []):
            _flatten_binance(ch, out)


def fetch_detail(row, br=None):
    """返回正文文本；被拒绝时抛 Blocked。"""
    if row["source"] == "telegram" or row["exchange"] in ("Bitunix", "WEEX"):
        return row["text"] or ""
    url = row["url"]
    if row["exchange"] == "Binance":
        code = url.rstrip("/").split("/")[-1]
        with client() as c:
            d = check(c.get("https://www.binance.com/bapi/composite/v1/public/cms/article/detail/query"
                            f"?articleCode={code}")).json()["data"]
        out = []
        _flatten_binance(json.loads(d["body"]), out)
        return re.sub(r"\n\s*\n+", "\n", "".join(out)).strip()[:20000]
    if row["source"] == "browser":
        if br is None:
            return ""
        return br.text(url)
    with client() as c:
        h = check(c.get(url)).text
    text = html_to_text(h)
    if len(text) < 800:     # 前端渲染的页面：正文在内嵌 JSON 里
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', h, re.S)
        if m:
            text += "\n" + html_to_text(m.group(1).replace("\\u003c", "<").replace("\\u003e", ">"))
    return text[:20000]


_DATE = re.compile(r"(20\d\d)[-/.](\d\d)[-/.](\d\d)(?:[ T](\d\d:\d\d))?")


def date_from_detail(text):
    """来源列表没给日期时，从详情页开头找发布日期。"""
    m = _DATE.search((text or "")[:2500])
    if not m:
        return None
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}T{m.group(4) or '00:00'}:00Z"


# ---------------- 结构化输出 ----------------

class Analysis(BaseModel):
    is_campaign: bool = Field(description="是否面向用户的有奖活动（上新币、维护、分红结算、规则调整等公告为 false）")
    is_futures: bool = Field(description="活动是否包含合约（永续/交割/合约跟单/合约网格/股票合约/CFD）任务或奖励")
    name_cn: str = Field(description="活动名称的简体中文译名")
    name_orig: str = Field(description="活动原文名称（保留原语言）")
    start_at: str = Field(description="活动开始时间，格式 YYYY-MM-DD HH:MM，换算成 UTC；未写明则空字符串")
    end_at: str = Field(description="活动结束时间，同上；未写明则空字符串")
    tz_note: str = Field(description="原文时区写法，如“UTC+8”；没有写空字符串")
    audience: str = Field(description="活动对象，如：新用户 / 合约新用户 / 全体用户 / VIP，中文")
    goal: str = Field(description="活动目标，中文短句，如：拉合约首单 + 召回沉睡用户 + 推 TradFi 永续；原文没明说就按任务推断，不写营销口号")
    entry: str = Field(description="入口 / 导向页面，中文，如：公告 → 活动页报名 / Telegram 帖 → 机器人表单 / 活动页直接参与")
    mechanism: str = Field(description="活动机制，中文一两句：任务、排行、抽奖、空投、返佣等")
    product_line: str = Field(description="产品线，中文，如：合约（USDⓈ-M 永续）/ 合约（股票永续、TradFi）/ CFD / 跟单 / 现货 / 混合（现货+合约）")
    task_type: str = Field(description="任务类型，中文，如：累计交易量达标 / 交易量排名 / 每日交易 / 首单 / 入金 / 邀请好友 / 价格预测 / 抽奖")
    reward_type: str = Field(description="奖励类型，中文，如：USDT 现金券、仓位体验金、实物、代币")
    pool: str = Field(description="奖池总额原文数字与币种，如“100,000 USDC”；未写明写“未公布”")
    pool_dist: str = Field(description="奖池分布方式，中文，如：按名次固定奖励 / 按交易量占比瓜分 / 固定金额先到先得 / 按社区交易量解锁")
    task_detail: str = Field(description="任务详情，中文：各档任务、门槛、奖励、名额与关键时间，尽量保留原文数字")
    threshold: str = Field(description="参与门槛，中文，如：KYC、合约交易量≥500 USDT")
    strategy: str = Field(description="激励策略归纳，中文一句话：这套活动在用什么打法，如“小额多名额拉合约首单”“奖池随社区交易量解锁控制预算”")
    region_scope: Literal["global", "ru_only", "ua_only", "ru_ua", "cis", "ca_ua",
                          "other_regional", "unclear"] = Field(
        description="活动本身的地区范围。只有原文明确写了只限某些国家/地区才选限定类；"
                    "global 表示活动对全体用户开放、只受交易所受限国家条款约束")
    region_quote: str = Field(description="证据：活动规则原文中写明哪些用户可以参加/不能参加的原句（原语言照抄），"
                                            "例如“Ексклюзивно для української аудиторії”“only available for users from "
                                            "Central Asia and Ukraine”“禁止以下地区用户参与：…”；规则没有写地区限制则写空字符串")
    ru_ok: Literal["yes", "no", "unclear"] = Field(description="俄罗斯用户能否参与")
    ua_ok: Literal["yes", "no", "unclear"] = Field(description="乌克兰用户能否参与（除被占领地区外）")
    summary: str = Field(description="中文活动小结，80 字以内")


SYSTEM = """你是加密货币交易所竞品分析助手，为 BingX 合约运营整理竞品活动。输入是一条交易所公告或 Telegram 帖子，输出结构化字段。

规则：
1. 只根据给出的原文和交易所条款判断，原文没写的信息写空字符串或“未公布”，不要猜。
2. 俄、乌资格的判断顺序：先看活动条款有没有写地区限制；没写就按该交易所的受限国家条款。
2a. region_quote（证据）只填活动规则原文里写明哪些用户可以参加 / 不能参加的原句，照抄原语言；活动规则没写任何地区限制就留空字符串，不要用交易所条款或其他说明代替。交易所受限国家条款只用来判断 ru_ok / ua_ok，不要写进 region_quote。
3. region_scope 只在原文明确写了“仅限/只对某国或地区用户”时才选限定类（例如“Ексклюзивно для української аудиторії”“only available for users from Central Asia and Ukraine”“для пользователей из СНГ”）。来自俄语/乌克兰语频道本身不等于限定，但频道社群内的互动抽奖（评论、表单、订阅频道）通常只面向该语种社群，可选 ru_only/ua_only 并在依据里说明。
4. 时间换算成 UTC；原文是 UTC+8 就减 8 小时。
5. 所有中文字段用简体中文，简洁，不写营销口号。
6. 输出字段对应周报的 23 列模板：goal（活动目标）、entry（入口/导向页面）、product_line（产品线）、task_type（任务类型）、pool_dist（奖池分布方式）、task_detail（任务详情，保留各档数字与名额）、strategy（激励策略归纳）。原文没写明的不要编，写空字符串；能从任务规则直接读出的（如按交易量瓜分、先到先得）可以如实归纳。
7. product_line 只在活动确实涉及合约（永续 / 交割 / 股票永续 / TradFi / CFD / 合约跟单 / 链上永续）时写合约类；纯现货活动写“现货”。"""


def _ok_from_terms(region_text, country):
    line = next((l for l in region_text.splitlines() if l.startswith(country)), "")
    if "不可参与" in line:
        return "no"
    if "可参与" in line:
        return "yes"
    return "unclear"


class RulesAnalyzer:
    name = "rules"

    def analyze(self, row, detail, terms):
        blob = f"{row['title']}\n{detail or row['text'] or ''}"
        extra = json.loads(row["extra"] or "{}")
        t = terms.get(row["exchange"], {"region": "", "basis": ""})
        st = extra.get("start_date_timestamp")
        en = extra.get("end_date_timestamp")
        from collectors.common import iso
        region_hit = _has(blob, config.REGION_KW) or extra.get("channel") in RU_UA_CHANNELS
        return dict(
            is_campaign=int(_has(blob, config.CAMPAIGN_KW)), is_futures=int(_has(blob, config.FUTURES_KW)),
            name_cn="", name_orig=row["title"],
            start_at=(iso(st) or "")[:16].replace("T", " "), end_at=(iso(en) or "")[:16].replace("T", " "),
            tz_note="UTC" if st else "", audience="", goal="", entry="",
            mechanism="", product_line="", task_type="", reward_type="", pool="", pool_dist="",
            task_detail="", strategy="", threshold="",
            region_scope="unclear" if region_hit else "global", region_quote="",
            ru_ok=_ok_from_terms(t["region"], "俄罗斯"), ua_ok=_ok_from_terms(t["region"], "乌克兰"),
            summary="（规则模式：未调用 AI，字段需人工补充）")


class AnalyzerAuthError(Exception):
    """AI 凭证无效 / 无权限。"""


class AnalyzerRateLimitError(Exception):
    """AI 限流或额度不足。"""


def _user_prompt(row, detail, terms):
    t = terms.get(row["exchange"], {"region": "未录入", "basis": ""})
    extra = json.loads(row["extra"] or "{}")
    return (f"交易所：{row['exchange']}\n来源：{row['source']} {extra.get('channel', '')}\n"
            f"链接：{row['url']}\n发布时间（UTC）：{row['published_at']}\n"
            f"来源自带起止时间戳：{extra.get('start_date_timestamp')} / {extra.get('end_date_timestamp')}\n"
            f"该交易所受限国家条款：\n{t['region']}\n依据：{t['basis']}\n\n"
            f"标题：{row['title']}\n正文：\n{(detail or row['text'] or '')[:18000]}")


def _finalize(d):
    d = dict(d)
    d["is_campaign"] = int(bool(d.get("is_campaign")))
    d["is_futures"] = int(bool(d.get("is_futures")))
    return d


def _json_from_text(text):
    """从模型文本里取出 JSON（容忍 ```json 代码块和前后说明）。"""
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", t, re.S)
        if not m:
            raise RuntimeError("AI 返回内容不是 JSON")
        return json.loads(m.group(0))


def _env(name):
    return dotenv_values(config.BASE / ".env").get(name) or os.getenv(name)


class NewsAnalysis(BaseModel):
    summary: str = Field(description="中文一句话概括这条快讯的核心事实，60 字以内，不写营销口号")
    impact: str = Field(description="对加密交易所 / 俄乌波用户的影响或关注点，60 字以内；没有明确影响写空字符串")
    level: Literal["高", "中", "低"] = Field(
        description="与加密交易所俄乌波业务的关联度：高=直接影响交易/合规/支付，中=间接相关，低=一般资讯")


NEWS_SYSTEM = """你是加密货币交易所（BingX）的竞品与舆情分析助手，负责解读深潮 TechFlow 7x24h 快讯，重点关注俄罗斯、乌克兰、波兰市场以及加密交易所的合规、支付、制裁、监管、产品动态。

规则：
1. 只根据给出的快讯标题和摘要概括，不要编造事实。
2. summary 用简体中文，一句话说清核心事实（谁、做了什么），60 字以内。
3. impact 说明这条消息对加密交易所或俄乌波用户的影响 / 关注点，60 字以内；看不出影响就留空字符串，不要硬凑。
4. level：高 = 直接影响交易所合规 / 支付 / 制裁 / 重大监管；中 = 间接相关（行业动态、竞品动作）；低 = 一般资讯。
5. 不写营销口号，不用“据悉”“值得一提”等套话。"""


def _news_prompt(row):
    return (f"标题：{row['title']}\n摘要：{row['abstract'] or ''}\n分类：{row['category'] or ''}\n"
            f"来源：{row['source'] or ''}\n命中主题：{row['tags'] or ''}\n"
            f"发布时间（UTC）：{row['created_at']}")


def _json_system(system, schema):
    return (system + "\n\n只输出一个 JSON 对象，不要输出 Markdown 代码块或任何解释。"
            "JSON 必须满足以下 Schema：\n" + json.dumps(schema.model_json_schema(), ensure_ascii=False))


class ClaudeAnalyzer:
    def __init__(self, model=None, key=None, base=None):
        import anthropic
        self.model = model or config.AI_MODEL
        key = key or _env("ANTHROPIC_API_KEY")
        base = base or _env("ANTHROPIC_BASE_URL") or "https://api.anthropic.com"
        if not key:
            raise RuntimeError("未配置 ANTHROPIC_API_KEY（.env），本次改用规则模式")
        self._anthropic = anthropic
        self.client = anthropic.Anthropic(api_key=key, base_url=base)
        self.name = f"claude:{self.model}"

    def _parse(self, system, user, schema, max_tokens=16000):
        anthropic = self._anthropic
        kw = dict(model=self.model, max_tokens=max_tokens,
                  system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                  messages=[{"role": "user", "content": user}],
                  output_config={"effort": config.AI_EFFORT}, output_format=schema)
        try:
            if config.AI_FALLBACKS:
                resp = self.client.beta.messages.parse(betas=["server-side-fallback-2026-07-01"],
                                                       fallbacks="default", **kw)
            else:
                resp = self.client.messages.parse(**kw)
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
            raise AnalyzerAuthError(str(e)) from e
        except anthropic.RateLimitError as e:
            raise AnalyzerRateLimitError(str(e)) from e
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            raise RuntimeError(f"AI 未给出结果（stop_reason={resp.stop_reason}）")
        return resp.parsed_output.model_dump()

    def analyze(self, row, detail, terms):
        return _finalize(self._parse(SYSTEM, _user_prompt(row, detail, terms), Analysis))

    def analyze_news(self, row):
        return self._parse(NEWS_SYSTEM, _news_prompt(row), NewsAnalysis, max_tokens=2000)


class OpenAIAnalyzer:
    """OpenAI 兼容接口（/v1/chat/completions）：OpenAI 官方或 one-api / new-api 等中转站。"""

    def __init__(self, model=None, key=None, base=None):
        import openai
        self.model = model or config.AI_MODEL
        key = key or _env("OPENAI_API_KEY")
        base = base or _env("OPENAI_BASE_URL") or "https://api.openai.com/v1"
        if not key:
            raise RuntimeError("未配置 OPENAI_API_KEY（.env），本次改用规则模式")
        self._openai = openai
        self.client = openai.OpenAI(api_key=key, base_url=base, timeout=180, max_retries=1)
        self.name = f"openai:{self.model}"

    def _result(self, resp, schema):
        if not getattr(resp, "choices", None):
            raise RuntimeError("AI 未返回 choices")
        msg = resp.choices[0].message
        if getattr(msg, "refusal", None):
            raise RuntimeError(f"AI 拒答：{msg.refusal[:80]}")
        parsed = getattr(msg, "parsed", None)
        if parsed is not None:
            return parsed.model_dump()
        return schema.model_validate(_json_from_text(msg.content)).model_dump()

    def _parse(self, system, user, schema):
        oa = self._openai
        try:
            resp = self.client.chat.completions.parse(
                model=self.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format=schema)
            return self._result(resp, schema)
        except (oa.AuthenticationError, oa.PermissionDeniedError) as e:
            raise AnalyzerAuthError(str(e)) from e
        except oa.RateLimitError as e:
            raise AnalyzerRateLimitError(str(e)) from e
        except Exception:
            pass   # 中转站/模型不支持 json_schema 结构化输出时，退回纯 JSON 文本
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": _json_system(system, schema)},
                          {"role": "user", "content": user}])
        except (oa.AuthenticationError, oa.PermissionDeniedError) as e:
            raise AnalyzerAuthError(str(e)) from e
        except oa.RateLimitError as e:
            raise AnalyzerRateLimitError(str(e)) from e
        return self._result(resp, schema)

    def analyze(self, row, detail, terms):
        return _finalize(self._parse(SYSTEM, _user_prompt(row, detail, terms), Analysis))

    def analyze_news(self, row):
        return self._parse(NEWS_SYSTEM, _news_prompt(row), NewsAnalysis)


class OpenAIResponsesAnalyzer(OpenAIAnalyzer):
    """OpenAI Responses 协议（/v1/responses）：OpenAI 官方或支持 Responses 的中转站。"""

    def __init__(self, model=None, key=None, base=None):
        import openai
        self.model = model or config.AI_MODEL
        key = key or _env("OPENAI_API_KEY")
        base = base or _env("OPENAI_BASE_URL") or "https://api.openai.com/v1"
        if not key:
            raise RuntimeError("未配置 OPENAI_API_KEY（.env），本次改用规则模式")
        self._openai = openai
        self.client = openai.OpenAI(api_key=key, base_url=base, timeout=180, max_retries=1)
        self.name = f"openai-responses:{self.model}"

    def _result(self, resp, schema):
        parsed = getattr(resp, "output_parsed", None)
        if parsed is not None:
            return parsed.model_dump() if hasattr(parsed, "model_dump") else dict(parsed)
        return schema.model_validate(_json_from_text(getattr(resp, "output_text", "") or "")).model_dump()

    def _parse(self, system, user, schema):
        oa = self._openai
        try:
            resp = self.client.responses.parse(model=self.model, instructions=system, input=user,
                                               text_format=schema)
            return self._result(resp, schema)
        except (oa.AuthenticationError, oa.PermissionDeniedError) as e:
            raise AnalyzerAuthError(str(e)) from e
        except oa.RateLimitError as e:
            raise AnalyzerRateLimitError(str(e)) from e
        except Exception:
            pass   # 中转站/模型不支持 text.format=json_schema 时，退回纯 JSON 文本
        try:
            resp = self.client.responses.create(model=self.model, instructions=_json_system(system, schema),
                                                input=user)
        except (oa.AuthenticationError, oa.PermissionDeniedError) as e:
            raise AnalyzerAuthError(str(e)) from e
        except oa.RateLimitError as e:
            raise AnalyzerRateLimitError(str(e)) from e
        return self._result(resp, schema)

    def analyze(self, row, detail, terms):
        return _finalize(self._parse(SYSTEM, _user_prompt(row, detail, terms), Analysis))

    def analyze_news(self, row):
        return self._parse(NEWS_SYSTEM, _news_prompt(row), NewsAnalysis)


_ANALYZERS = {"claude": ClaudeAnalyzer, "openai": OpenAIAnalyzer,
              "openai_responses": OpenAIResponsesAnalyzer, "responses": OpenAIResponsesAnalyzer}


def build_analyzer(provider, model, key=None, base=None):
    provider = (provider or "").lower()
    if provider not in _ANALYZERS:
        raise RuntimeError(f"未知的 AI_PROVIDER：{provider or '（空）'}")
    return _ANALYZERS[provider](model=model, key=key, base=base)


def get_analyzer():
    """活动分析器（AI_PROVIDER / AI_MODEL）。返回 (分析器, 提示信息)。AI 不可用时退回规则模式。"""
    prov = config.AI_PROVIDER
    if prov in _ANALYZERS:
        try:
            return build_analyzer(prov, config.AI_MODEL), ""
        except Exception as e:
            return RulesAnalyzer(), str(e)
    return RulesAnalyzer(), ""


def get_news_analyzer():
    """快讯分析器（NEWS_AI_PROVIDER / NEWS_AI_MODEL / NEWS_AI_API_KEY / NEWS_AI_BASE_URL）。

    返回 (分析器或 None, 提示信息)；未配置时返回 None，由调用方跳过快讯 AI 分析。
    """
    prov = config.NEWS_AI_PROVIDER
    if prov not in _ANALYZERS:
        return None, f"快讯 AI 未启用（NEWS_AI_PROVIDER={prov or '空'}）"
    try:
        return build_analyzer(prov, config.NEWS_AI_MODEL,
                              key=_env("NEWS_AI_API_KEY"), base=_env("NEWS_AI_BASE_URL")), ""
    except Exception as e:
        return None, str(e)
