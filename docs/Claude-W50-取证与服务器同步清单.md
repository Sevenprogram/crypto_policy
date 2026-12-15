# Claude W50：实际采集路径与服务器同步清单

核查对象：Claude 会话 `8bac2fb0-9254-4f8d-8899-17a6bcb49973` 的本地 JSONL。仅统计第 915 行「请你获取上周的吧」到第 2205 行下一条用户请求之前。第 2181 行交付 `BingX竞品分析_合约_俄乌_2026-12-07至12-13.xlsx`。时间按原日志 UTC，首末工具调用为 2026-12-13 19:45:34 至 20:28:24。模型字段 `claude-opus-5-5`，客户端版本字段 `2.1.345`。这是日志记录的标识，不代表能确认底层服务商或复用其授权。

## 一、工具调用，不是安装清单

只计 `tool_use` / `server_tool_use`，按 ID 对重复历史去重。共 139 次顶层调用。调用不等于抓取成功，浏览器批量操作也不等于页面数。

| 工具 | 次数 | 作用 |
|---|---:|---|
| Bash | 59 | Python、curl、grep、材料落盘、历史脚本复用、制表及检查，非 59 个独立来源 |
| mcp__Claude_Browser__browser_batch | 54 | 批量导航、等待、点击、执行网页脚本、提取正文等 |
| mcp__Claude_Browser__javascript_tool | 11 | 单独调用网页脚本 |
| mcp__Claude_Browser__navigate / get_page_text / computer | 2 / 2 / 1 | 单独导航、读取文本、查看局部画面 |
| mcp__ccd_turn__update_plan / wrap_up | 4 / 1 | 计划和收尾，不是数据源 |
| Write / Read / SendUserFile | 2 / 2 / 1 | 生成脚本、检查截图、交付文件 |
| WebSearch / WebFetch / Skill / Agent | 0 / 0 / 0 / 0 | 此段没有这些顶层调用 |

浏览器合计 70 次顶层调用。54 个批次里声明了 193 个子动作（74 次 JavaScript、72 次导航、35 次 computer、6 次正文提取、6 次 find），不重复加到 139 次中。第 1594–1595 行有批次失败；第 1601 行改从网页取得俄语目录。不能由 `Claude_Browser` 这个工具命名空间断定底层是哪个可安装的 MCP 包、Chrome 扩展或 Playwright 实现。

整份会话去重后有 16 次 WebSearch，14 次在上一阶段，另 2 次在后来选型 Pi / OMP 时。第 2305 行才有 `Skill: claude-api`，用于后续开发，不是这份周报的调查依赖。没有证据表明 W50 使用了独立 Telegram MCP、付费搜索 API、Playwright MCP 或专用竞品 Skill。该结论针对调用记录，不是对全机安装状态的推断。

## 二、来源与证据链

| 日志行号 | 实际行为 | 迁移要点 |
|---|---|---|
| 941、962、974、1029、1724–1738 | 从旧会话、上周脚本提取接口、入口和渠道 | W50 是有历史入口的增量调查，不能与完全无入口的全网盲测直接算召回率。固化来源清单，不上传历史聊天记录。 |
| 981、997、1001、1319 | `fetch_api.py` 和 `bn.py` 用 Python 调用 curl，尝试 Binance、OKX、Bitget、KuCoin、Bybit 等接口；读 Binance 公告正文 | 请求过不等于成功。Binance 目录 93、48 分别取得 19、7 条窗口内材料。现有 `collectors/api.py` 的 Binance 列表只取 93。 |
| 1505、1509、1521、1538 | `tgweek.py` 读公开 `t.me/s/频道`，按 `before` 翻页，最多 8 页；俄乌关键词初筛；`post.py` 按帖子 ID+1 取原帖全文和外链 | 无需从 Claude 复制 Telegram 登录态。首组 10 个频道输出 296 行，含 `incrypted`、`incrypted_ua`、`WhiteBIT`；其中 7 个重点频道合计 132 行。不是 296 场活动，也不代表跨频道去重。 |
| 1538、1577、2089 | Binance 乌语频道 7963、7970 两帖，提取活动页地址、正文并写入周报 | 此段没有导航至这两个活动页的记录，不能说 Claude 当时已逐字核验整场官方条款。后来程序另取官网原文才作严格核验。 |
| 1065、1077、1550–1572、1906、1943 | 查看 Bybit 俄语公告、Bitget 页面和任务标签，提取 Telegram 外链及页面 Rules | 1943 的 Bitget 规则指向中亚和乌克兰，不是乌克兰专属。地区语言、宣传受众、特定任务和整场限制分开。 |
| 2041–2117、2134、2144、2155、2168、2181 | 复用上周 Python 报表脚本；通过 Bash 调用 xlsx 目录的 `recalc.py` 检查 45 个公式；openpyxl、HTML 与无头 Chrome 截图后交付 | 属于输出检查，不是采集环节。不能把 `Skill` 调用数为 0 理解为完全没用技能目录里的脚本。 |

**时间口径**：原 Telegram 脚本截取时间串前 19 位再比较，窗口是 `[2026-12-06 21:00, 2026-12-14 00:00)`，没有转换为北京时间。公告脚本还从 12 月 3 日提前回看。重跑时应分别统计候选发现时间、原帖时间与官方活动期。历史帖子 `bybitukrainiannews/6246` 在北京时间 12 月 14 日 00:16，不能只按帖子编号差异判定漏采。

## 三、服务器同步与验收

本清单基于本地工作区，不表示已部署。目标是复现数据路径和证据标准，不是复制 Claude 的桌面环境。

1. 同步完整项目和依赖锁定文件。确认部署端使用包含最新变更的同一提交；不要只拉旧分支。`Dockerfile` 基于 Python 3.14，`requirements.txt` 包含 httpx 0.29.0、Playwright 1.66.0、openpyxl 3.1.5。镜像安装 Chromium 与系统依赖，`research` 目标另装 OMP 18.2.0。主机上装过 OMP 不等于容器内可用。
2. `config.py` 登记 7 个重点频道：`binance_ru`、`Binance_UA_official`、`BybitRussian_News`、`bybitukrainiannews`、`okx_ru`、`okx_ukraine`、`bitget_ukraine`。`collectors/telegram.py` 用 httpx 读取公开预览并翻页。当前不是 Claude 的完整渠道表，现阶段优先保证官方地区频道。
3. `collectors/__init__.py`、`collectors/api.py`、`collectors/browser.py`、`evidence.py` 负责公开目录、官方域名及重定向校验、动态渲染、滚动及正文读取。现有浏览器不是任意操作 Agent，尚不等于 Claude 对每个站点逐一操作标签页、执行临时 JS。确认服务器出口能真实取得正文；受限记待核实，不绕过。
4. `research.py`、`omp_trial.py`、`omp/models.yml`、`omp/competitor-research.md`、`events.py` 负责选页、模型、资格核验。研究规范是系统指令，不是自动加载的原生 Skill。单独配置服务端 `.env`；不要同步本机 `.env`、聊天日志、浏览器配置、凭据、`.venv` 或桌面临时脚本。数据库如需迁移，用一致性备份，先保护服务器现有数据。
5. 先令 `OMP_ENABLED=0`、`OMP_WEB_SEARCH=0`、`USE_BROWSER=1`，检查公开来源、Chromium 及快讯；再单独启用 `OMP_ENABLED=1`，按预算设置 `OMP_DAILY_LIMIT`。只在 research 服务注入 `OPENAI_BASE_URL`、`OPENAI_API_KEY`。`OMP_WEB_SEARCH` 是额外补漏，不是公告、Telegram 和官网取证的开关。
6. 验收以同一历史样本为准：两场 Binance 找到逐字匹配的整场条款；Bybit 独联体及乌克兰、Bitget 中亚及乌克兰均不得进入俄乌专属主表。活动过期或下架区分存档回放与线上复查；快讯流程模型调用数应为 0。另记录每个频道的连接失败、空结果和有效结果，不能以服务启动成功代替验收。

参照：[资格核验对比](W50-活动资格对比.md) · [OMP 付费盲测](W50-OMP付费盲测.md)。
