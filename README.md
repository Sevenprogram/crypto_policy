# 竞品监控 · 俄乌限定、全球合约精选、俄乌波快讯

俄乌活动不限产品，先找明确的参加资格，再分析任务和奖励。全球合约只挑有参考价值的案例，不检查是否收齐。深潮快讯独立采集、分类和导出，不调用模型，也不作为活动周报的模型输入。

## 上线前先看

- **备份后再启动。** 首次启动任一进程都会初始化数据库。`items`、旧 `campaigns`、历史周报与人工记录保留。新增独立活动、消息关联、证据版本和作业表，重新计算预筛，规则初筛可补分析。旧地区标签进入待核实，不直接当成已确认。
- 先停旧服务和旧定时任务。在单机本地磁盘运行 SQLite，多个容器须挂载同一个 `data/`，不要复制运行中的数据库主文件充当备份。
- 所有时刻以北京时间安排。周一至周日，主表按首次确认时间，待核实按发现时间，全球案例按来源发布时间。缺失起止时间不判定为进行中。上周的快照不会被本周更新覆盖。
- 旧的 `AI_PROVIDER`、`NEWS_AI_*`、`SCHEDULE_AT` 等不再控制生产流程。先轮换曾公开过的密钥，**只在服务端配置**，不要把 `.env`、部署说明或实际数据打包进镜像。

## 本地验证

Python 3.14，创建虚拟环境后安装 `requirements.txt`。首次安装可从 `.env.example` 建立 `.env`，已有文件只增补需要的字段。`APP_USER`、`APP_PASSWORD`、`APP_SECRET` 均应设置；本机 HTTP 调试使用 `COOKIE_SECURE=0`。运行 Chrome 采集需要安装相应浏览器。

```bash
.venv/bin/python -B -m unittest discover -v
sqlite3 -readonly data/monitor.sqlite '.backup /tmp/monitor-preview.sqlite'
export DB_PATH=/tmp/monitor-preview.sqlite OMP_ENABLED=0
.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8800
```

另开终端设置相同 `DB_PATH` 和 `OMP_ENABLED` 后运行 `.venv/bin/python worker.py all` 消费手动任务。`all` 是本地串行模式，不自动创建定时任务。浏览器访问 `http://127.0.0.1:8800`。没有旧库时可省略备份，使用一个新的空目录下的 `DB_PATH`。不要将测试数据混入生产目录。

### 验证活动分析接口

OMP 与原活动分析共用 `OPENAI_BASE_URL`（完整 HTTPS API 根地址，通常以 `/v1` 结尾）及 `OPENAI_API_KEY`。不读取 `A1_API_KEY` 或快讯凭据，无默认中转地址。终端同名环境变量优先于 `.env`。测试和生产使用相同的接口与模型，`analysis` 是项目内部的配置名。

- `.venv/bin/python -c 'import research; print(research.available())'`：离线检查配置、开关、额度设置和 OMP 可执行文件，不验证密钥是否有效。
- `.venv/bin/python omp_trial.py --ping`：真实请求，只发测试提示；独立试跑不经过生产开关及每日计数，可能产生费用。`401` 时先核实接口与密钥是否配套，切勿向其他中转试发密钥。

## 服务器部署

1. 将程序解压至独立的英文路径，例如 `/opt/competitor-monitor`。不要直接覆盖已有服务目录或数据。部分 Docker 构建工具在中文路径下会报 `non-printable ASCII characters`。在项目目录按 `.env.example` 补齐登录账号、密码和随机签名密钥（至少 32 位）。仅通过提供 HTTPS 的反向代理访问 `127.0.0.1:8800`，Compose 强制使用安全 Cookie。建议再限制公司网络或 VPN 访问。
2. 若有旧数据，先在独立目录保存一致性备份、条款和历史导出。首次试运行建议用副本并设置 `OMP_ENABLED=0`。将数据库置于 `data/monitor.sqlite`，条款为 `data/exchange_terms.json`。
3. 检查配置、构建、启动。不要同时保留旧版 cron 或旧 Web 进程内调度。

```bash
docker compose config --quiet
docker compose build
docker compose up -d
docker compose ps
docker compose logs --tail=30 research news collector reports scheduler
```

4. 先登录检查「运行记录」和「俄乌限定 → 待核实」。确认目标主机可以读取官方活动详情及 Telegram 公开频道。核对分析平台账单、额度和访问授权后，在 `.env` 填入 `OPENAI_BASE_URL` 和 `OPENAI_API_KEY`，设置 `OMP_ENABLED=1`，初测可设 `OMP_DAILY_LIMIT=3`。执行 `docker compose up -d research`。在「原始条目」挑少数俄乌活动排队分析，逐条对照来源及期次。
5. 通过后再按需要调大调用上限。运行页检查任务、来源返回、实际 token 用量与重点告警。连续观察至少一周，确认周报、快讯和备份。`docker compose config` 不带 `--quiet` 可能输出实际密钥，不要把结果贴到聊天或日志。

| 服务 | 工作 |
| --- | --- |
| app | 登录、查询、人工核实、合并拆分、任务投递、下载 |
| scheduler | 创建定时任务。快讯默认 30 分钟、俄乌频道每两小时、普通来源每天 07:00、俄乌定向发现与复查每天 08:00 和 18:00、周一 09:00 出上周报告、每日 03:00 备份 |
| collector | 复用 `collectors/` 的公告接口、公开网页、浏览器和 Telegram 频道，完成后投递研究任务 |
| research | 唯一注入分析接口地址和密钥的服务，使用 OMP 18.2.0 与 `analysis/gpt-6.2-sol`；模型不可用时保留原始资料 |
| news | 深潮列表增量、关键词补录、站点地图备用、标题和摘要重分类，独立于活动和模型 |
| reports | 从同一活动快照生成 Markdown 和四表 Excel，执行一致性备份，旧报告仍可查看 |

## 研究与核实

`research.py` 让 OMP 从登记的俄乌频道和俄语公告目录选线索，从已收录的官方链接中挑选规则页。重点频道的奖励、获奖者、评论/回答抽奖线索会额外进入预筛，避免只依赖“campaign/比赛”等固定词。官方 Bybit `i.bybit.com` 短链仅作为入口，重定向每一跳仍须属于交易所官方域名。静态正文缺规则线索时，按需回退到受控 Playwright 浏览器；仅 HTTPS、官方主页面导航、限制正文长度，遇地区限制、登录或人机验证不绕过。浏览器读取来源会记入运行记录。

这不是开放式全网搜索，也不启用 OMP 任意工具、Shell、文件访问或直接数据库写入。每批最多选择五个链接、两轮；调查口径由 [竞品活动调查规范](omp/competitor-research.md) 注入研究模型。模型只获得本批公开资料摘录，不发送人工备注、快讯或数据库文件；结果须经结构验证和证据校验后才能写入。

- `OMP_BATCH_SIZE` 默认 5（旧 `.env` 中的显式配置优先），单次 OMP 最多运行 300 秒，另留 20 秒退出时间；超时不会自动重试，`GLOBAL_SAMPLE` 默认 8，设为 0 可不选全球案例。`OMP_DAILY_LIMIT` 默认 20，按北京时间统计新 OMP 调用，包含发现、选页和分析；不是中转账单金额硬限额，金额上限需在分析平台配置。相同请求复用结果。异常请求须先核对账单，再到「运行记录」允许下次重试；进行中的调用十分钟内不能释放。
- 俄乌主表只收整场限定，须关联同一期官方原文、完整资格原句、中文释义、限制对象、期次和两国资格。自动匹配只接受保守的明确句式，其余交人工。频道语言、多国区域、宣传受众、奖励子任务不算整场限定。人工补录应保留官方地址和完整原文，更新前先确认期次。
- 在活动详情中复核、合并同一期的重复消息或拆出不同活动。合并保留主活动字段，旧记录与关联日志留存，双方需复核。原文变化会使先前确认转待核实，人工编辑不会被模型覆盖。页面显示时间保留来源精度；没有明确日期时查看时间原句。
- 活动详情可查看最近 20 份已失效材料，仅当前材料可参与核实。「交易所条款」修改时自动保存修改前的版本，可按时间查阅。平台通用条款不会用来推断某一场活动的报名资格。
- 「只分析已有材料」不会抓网页或同步快讯。「生成周报」不另调模型，复用已保存的策略分析。报告详情的「同版 Excel」下载固定快照，首页导出反映当前数据库。旧报告没有可追溯的历史 Excel 快照。

## 故障与恢复

`data/backups/` 每天存放通过 `quick_check` 的 SQLite 备份和条款副本。另行安排异机复制、保留周期及磁盘监控。告警目前显示在运行页。长期运行时请接入主机已有的监控和值守渠道。因网络或调用限制失败的任务看运行详情；心跳超时五分钟的作业最多领取三次。

恢复时先 `docker compose stop`，将整个 `data/` 保留到独立目录（含日志、导出、WAL 及后续人工修改）。从备份恢复到**新目录**的 `monitor.sqlite` 和 `exchange_terms.json`，校验 `sqlite3 data/monitor.sqlite 'PRAGMA quick_check;'`，保持 OMP 关闭，先启动 app 检查，再恢复其他进程。回退旧版本用迁移前副本和旧镜像，避免旧版自动任务把快讯送入模型。单纯模型故障只需关闭 OMP，无需回滚数据库。

离线验收用 `test_monitor.py`、`test_omp_trial.py`，详见 [开发计划](docs/竞品监控升级与部署计划.md)。`omp_trial.py` 是针对特定旧快照的单独付费实验，非日常调度入口。
