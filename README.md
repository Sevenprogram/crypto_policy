# 竞品监控 · 合约 · 俄乌 · 快讯

每天自动采集 13 家交易所的活动公告和 Telegram 频道，用 AI 抽取活动信息、判断俄罗斯/乌克兰用户能否参与，网页上筛选、人工核实，按周导出与周报同格式的 Excel（4 个 sheet）。

另外每 30 分钟增量采集深潮 TechFlow 7×24h 快讯，并筛出与俄罗斯 / 乌克兰 / 波兰相关的快讯，在网页“快讯监控”里查看。

## 本地运行（Mac）

```bash
cd 竞品监控
.venv/bin/python pipeline.py          # 采集 + 分析一轮（约 3–10 分钟）
.venv/bin/uvicorn app:app --port 8800 # 打开 http://127.0.0.1:8800
```

网页不需要登录，默认只监听本机；对外访问请用反代 + IP 白名单 / 公司 VPN 控制。

### 打开 AI 分析
在 `.env` 填 `ANTHROPIC_API_KEY=...`（Claude Console 里创建），然后在网页点“只分析待分析条目”。
不填 key 时用关键词规则模式：能分出合约/地区相关条目，但中文名、起止时间、奖池等字段要人工补。
费用控制：`AI_MAX_PER_RUN` 限制每轮最多分析多少条；只有关键词预筛命中的条目才送 AI。

## 数据来源

| 交易所 | 方式 |
|---|---|
| Binance | 公告接口 + TG @Binance_Announcements @binance_ru @Binance_UA_official |
| KuCoin | 公告接口（英/俄）+ TG @Kucoin_News |
| Bitget | 公告接口 + TG（含乌克兰频道 @bitget_ukraine） |
| Bitunix / WEEX | 帮助中心（Zendesk）接口；WEEX 另有 TG @WEEX_Official |
| Bybit | 公告页内嵌数据（官方 API 按国家屏蔽；英文站 / 俄语站分开请求、分页往前翻）+ 俄/乌 TG |
| LBank | 活动栏目网页 + TG @LBankNews |
| MEXC / HTX | 无头 Chrome 打开活动页（MEXC 含活动列表与合约标签页）+ TG |
| Gate | TG @gateio_en（官网 Akamai 拦截，人工补查） |
| OKX | TG @OKXAnnouncements @okx_ru @okx_ukraine（官网按 IP 显示美国站，不出列表） |
| BloFin / WhiteBIT 网页 | **人工补查**：Cloudflare 人机验证，按规定不绕过；BloFin TG 已停更、WhiteBIT 走 TG |

Telegram 频道用 `t.me/s/<频道>` 公开预览页采集，每页约 20 条，会带 `?before=<帖子ID>` 往前翻到 `LOOKBACK_DAYS` 之前（最多 `TELEGRAM_MAX_PAGES` 页，默认 10），超出窗口的帖子不入库。

交易所受限国家口径在网页“交易所条款”里维护（存在 `data/exchange_terms.json`）。

## 活动列表页的筛选

活动列表（`/activities`）工具栏支持以下筛选，可叠加使用：

| 筛选 | 参数 | 说明 |
|---|---|---|
| 合约 / 俄乌限定 / 全部 | `only=futures\|ruua\|all` | 页签，切换统计口径 |
| 交易所 | `exchange=Binance` | 13 家中任选一家，或从右侧“各交易所合约活动数”点行筛选 |
| 时间范围 | `range=7\|30\|90\|ongoing\|custom` | 按活动开始日期筛选：近 N 天开始、进行中（开始 ≤ 今天 ≤ 结束）、自定义日期（配 `date_from` / `date_to`，如 `2026-11-01`） |
| 俄罗斯资格 | `ru=yes\|no\|unclear` | 可参与 / 不可参与 / 待核实 |
| 乌克兰资格 | `ua=yes\|no\|unclear` | 可参与 / 不可参与 / 待核实 |
| 俄乌都可参与 | `both=1` | 勾选后只保留俄罗斯、乌克兰**同时**为“可参与”的活动（可与上面两个下拉叠加） |
| 核实状态 | `status=待核实\|已核实\|排除` | 人工核实进度 |
| 关键词 | `q=USDT` | 活动名称、币种、摘要全文匹配 |
| 统计周 | `week=2026-12-07` | 周一为起点；不选时间范围时按周统计，页面顶部可切“上周 / 这周 / 更早” |

时间范围模式下统计跨全部活动（不局限于某一周），因此“导出周报”只对按统计周视图有效；页面上有“清除时间筛选”链接一键切回。

## 活动字段与周报导出（对齐 Claude 周报口径）

活动字段按此前 Claude 周报的 23 列模板落库，AI 分析（`analyze.py` 的 `Analysis`）与人工核实表单（`/item/{id}`）都覆盖这些字段：

活动名称（RU / 原语言）、活动名称（中文）、交易所、地区、活动对象、活动开始、活动结束、活动周期、活动链接、活动目标 `goal`、入口/导向页面 `entry`、活动机制 `mechanism`、产品线 `product_line`、任务类型 `task_type`、用户门槛 `threshold`、奖励类型 `reward_type`、奖池总额 `pool`、奖池分布方式 `pool_dist`、任务详情 `task_detail`、激励策略归纳 `strategy`、活动分析小结 `summary`、核实情况 `status`、证据 `region_quote`。

- 活动列表（`/activities`）表格列：交易所、活动（名称 + 小结 + 对象/门槛）、产品线 / 任务、时间（UTC，含周期天数）、奖池、地区、俄、乌、核实、来源；点活动进入 `/item/{id}` 查看全部字段、修改并保存（人工改过的条目不会被 AI 覆盖）。
- 导出（`/export?week=周一日期`，`export_xlsx.py`）4 个 sheet：
  1. **合约活动**：23 列与周报模板一致（最后两列为 核实情况 / 证据）；旧数据缺的字段留空。
  2. **俄乌限定活动**：只列地区限定或待核实的活动（交易所 / 原文名 / 中文名 / 限定地区 / 俄 / 乌 / 起止 / 奖池 / 机制 / 证据 / 活动链接 / 其他链接 / 核实情况）。
  3. **覆盖范围与核实说明**：按 13 家交易所逐行给出「本周新上线合约活动」数量、本周各采集来源的结果（条数 / 新增 / 失败原因）与人工补查说明，末尾附口径。
  4. **总结与建议**：统计周、口径、整体情况（各交易所数量、全球 / 俄乌限定）、俄罗斯 / 乌克兰能否参与（可参与 / 不可参与 / 待核实及对应交易所）、俄乌都可参与数、待人工核实、建议。

## 首页、活动列表与俄乌限定页

- 数据总览（`/`，模板 `overview.html`）：顶部「上周 / 这周」页签（`/?week=周一日期`，默认上周）切换整页统计周，卡片数字与两张柱状图同步切换，卡片备注保留累计值——活动监控：获取活动数（含合约活动数、累计值、累计采集条目数）、俄乌限定活动数及分类型、俄罗斯 / 乌克兰可参与数（合约活动口径，点击分别跳到 `/activities?week=…&only=futures&ru=yes` / `&ua=yes`；乌克兰卡片附“俄乌都可参与”数量）、每日合约活动数柱状图（按活动开始日期，没有则按发布日期）；快讯监控：获取快讯数、相关快讯数及占比、俄罗斯 / 乌克兰 / 波兰各自条数、每日快讯数柱状图（全部 / 其中相关，按北京时间日期）。卡片与列表按钮都带上当前 `week`，点进去看到的是同一周。
- 活动列表（`/activities`，模板 `list.html`）：按统计周 / 时间范围查看合约活动或全部活动，带筛选、核实入口与周报导出；带 `only=ruua` 参数时渲染俄乌限定模板。旧的 `/?only=ruua` 等带参链接会 303 跳转到 `/activities` 并保留参数。
- 俄乌限定（`/activities?only=ruua`，独立模板 `ruua.html`）：只看地区范围为俄 / 乌 / 独联体限定或待核实的活动——俄乌限定数、俄罗斯 / 乌克兰可参与数、待核实进度、俄乌资格速览、限定类型与交易所分布，以及限定活动列表（交易所 / 时间范围 / 俄罗斯资格 / 乌克兰资格 / 俄乌都可参与 / 状态 / 关键词筛选）。

## 快讯监控（深潮 TechFlow 7×24h 快讯）

- 数据源：`https://api.techflowpost.com/api/client/newsflashes`（深潮快讯页同款公开 JSON 接口；官网 www 页有 Cloudflare 人机验证，api 子域直接返回数据，不绕过验证）。
- 增量：每轮拉最新列表（从新到旧），整页都已入库就停。用 `newsflash_meta.feed_watermark` 记录连续覆盖到的最旧 ID；一轮翻到页数上限还没追平会记断点 `feed_backlog_before`，下一轮从断点继续补到水位为止，停机久了也不会漏。列表接口失败时自动降级到官网 `news-sitemap.xml`（只覆盖近两天、无摘要，后续列表会补全）。
- 补漏：每轮再用 `俄罗斯` / `乌克兰` / `波兰` 三个关键词拉取，逐页翻到某页全部已入库为止。
- 回填：按主题记录关键词指纹（`backfill:<主题>`），首次运行或 `NEWSFLASH_TOPICS` 关键词有增删时，自动按接口 total 回填该主题全部历史（约 500 条），无需手动清库。
- 筛选：标题 + 摘要按主题关键词匹配（见 `config.py` 的 `NEWSFLASH_TOPICS`）：中文按子串，英文按整词（避免 polish 误报），俄文按词首前缀（覆盖变格）；一条可同时命中多个主题，“俄乌”同时归俄罗斯与乌克兰；“俄罗斯”主题包含“白俄罗斯”，与深潮站内搜索口径一致。
- 调度：网站进程内每 30 分钟自动同步一次（`NEWSFLASH_INTERVAL_MIN=30`，设为 `0` 关闭）。不想依赖网站进程时，用 cron 代替：
  ```bash
  */30 * * * * cd /path/竞品监控 && .venv/bin/python newsflash.py >> data/cron.log 2>&1
  # 强制重新回填历史
  .venv/bin/python newsflash.py --backfill
  # 只跑快讯 AI 分析
  .venv/bin/python newsflash.py --analyze-only
  ```
- 每日 `pipeline.py` 也会顺带同步一次快讯。网页入口 `/newsflash`：按主题 / 时间范围 / 关键词筛选、分页（50 条/页）、自动刷新开关（每 60 秒）、导出 CSV（按当前筛选，UTF-8 BOM）、看同步记录、点“立即同步”；侧边栏显示快讯同步状态灯。
- 可调参数（`.env`）：`NEWSFLASH_INTERVAL_MIN`（默认 30）、`NEWSFLASH_PAGE_SIZE`（50）、`NEWSFLASH_MAX_PAGES`（增量每轮页数上限，4）、`NEWSFLASH_KEYWORD_PAGES`（补漏页数上限，10）、`NEWSFLASH_BACKFILL`（首次回填开关，1）、`NEWSFLASH_BACKFILL_MAX_PAGES`（回填安全上限，50 页 × 100 条）。

## 部署到服务器（Docker）

```bash
# 服务器上
git clone / 上传本目录
cp .env.example .env && vi .env      # 填 API key（可选）
docker compose up -d --build
# 每天 9:00 跑一轮（宿主机 crontab -e）
0 9 * * * cd /path/竞品监控 && docker compose exec -T app python pipeline.py >> data/cron.log 2>&1
```

对外访问用 Nginx/Caddy 反代到 127.0.0.1:8800 并开 HTTPS；建议再加 IP 白名单或公司 VPN。
注意：服务器所在国家会影响能拿到的数据（例如 OKX 按 IP 换站点、Bybit API 按国家屏蔽）。

## 两套 AI 模型配置
| 用途 | provider / model | key / base | 单轮上限 |
|---|---|---|---|
| 活动分析（公告 / TG 抽取） | `AI_PROVIDER` / `AI_MODEL` | `ANTHROPIC_API_KEY` 或 `OPENAI_API_KEY` + 对应 `*_BASE_URL` | `AI_MAX_PER_RUN` |
| 快讯分析（深潮 TechFlow） | `NEWS_AI_PROVIDER` / `NEWS_AI_MODEL` | `NEWS_AI_API_KEY` / `NEWS_AI_BASE_URL`（不填沿用左侧） | `NEWS_AI_MAX_PER_RUN` |

两套可以指向不同模型甚至不同中转站。快讯只分析命中俄 / 乌 / 波主题的条目，结果写入 `newsflashes` 的 `ai_summary / ai_impact / ai_level`，在「快讯监控」页展示；未配置快讯模型时只做关键词筛选，不影响采集。

快讯 AI 有总开关：`NEWS_AI_ENABLED=1/0`（`.env` 默认值），「快讯监控」页右上角的「快讯 AI」开关可随时切换（存 `newsflash_meta.ai_enabled`，优先于 `.env`）。关闭后不再调用 AI，命中判定只看关键词是否包含俄罗斯 / 乌克兰 / 波兰，同步与「分析快讯」按钮都会跳过 AI。

## 换 AI 供应商
- `AI_PROVIDER=claude`：Anthropic 原生接口，填 `ANTHROPIC_API_KEY`，中转站支持 Anthropic 协议时把地址填 `ANTHROPIC_BASE_URL`（注意 `AI_FALLBACKS=0` 可关掉中转站未必支持的 beta fallback）。
- `AI_PROVIDER=openai`：OpenAI 兼容 Chat Completions 接口 `/v1/chat/completions`，填 `OPENAI_API_KEY`、`OPENAI_BASE_URL`（到 `/v1`）、`AI_MODEL`。优先用 `response_format=json_schema` 结构化输出，不支持时自动退回纯 JSON 文本解析。
- `AI_PROVIDER=openai_responses`：OpenAI Responses 接口 `/v1/responses`，同样填 `OPENAI_API_KEY`、`OPENAI_BASE_URL`、`AI_MODEL`；优先 `text.format=json_schema`，不支持时退回纯 JSON 文本。
- `AI_PROVIDER=none`：只用关键词规则。
- 其他供应商：在 `analyze.py` 里实现一个带 `analyze(row, detail, terms) -> dict` 的类，在 `get_analyzer()` 注册。
