# Jungle Trading —— 个人量化交易工作台

网页交互按[16 项本地检查清单](docs/ui-checklist.md)维护。[页面核验记录](docs/ui-audit.md)列出了持仓、日 K、信号中心、回测、研究和账户页面的检查结果与本地复测方法。

持仓编辑器的新草稿只在当前页面临时保留，离开前请保存。旧版本留下的本机草稿仍可恢复或丢弃。自动刷新在编辑和查看详情时会暂停。回测页面保留本机主动选股与最近十条摘要，公用设备可清空历史。双均线参数扫描需手动启动。

一个 all in one 的 A 股量化交易仓库，Web 工作台与量化研究模块统一在 `app/` 包下：

| 子系统 | 位置 | 形态 | 用途 |
|---|---|---|---|
| **持仓工作台** | `app/main.py` + `app/services/` | FastAPI Web 应用（端口 8090） | 持仓追踪、实时行情、K线分析、AI 策略报告、回测 API |
| **量化研究模块** | `app/quant/` | Python 包 + 交互式 CLI | 多策略信号扫描、统一日线回测引擎、筹码/箱体分析 |

两者共享同一份 `requirements.txt`、同一个仓库根目录 `.env` 和同一份 `.gitignore`。

---

## 功能特性

### 持仓工作台（`app/main.py`）

- 📊 **持仓清单** 支持按仓位、日涨跌、最新价、名称、代码和风险排序。点击表头可切换升降序，手机上可用“排序方式”和方向按钮。浏览器记住选择，默认按仓位从高到低排列，缺失值始终排在最后。清单不展示金额与盈亏，打开编辑器后才读取本金、总资产、股数和成本。
- 📈 **持仓管理** —— 多只股票持仓，腾讯财经实时行情每 15 分钟自动刷新
- 🔍 **技术分析** —— 自绘 SVG K线图、MA5/10/20/60 均线系统、量比
- 📰 **消息面** —— 东方财富公告自动抓取
- ⚠️ **风控系统** —— 自动计算仓位风险、风险复查提示、单票风险等级
- 🤖 **AI 策略报告** —— 读取 `reports/` 下的 Markdown 报告并在页面展示
- 🔬 **策略回测** —— 通过 `/backtest` 使用 Backtrader 和信号同源回测。Zipline 和 vnpy 适配器尚未接入数据源。
- 📊 **日 K 图**（`/charts`）可切换日 K、60 分钟、120 分钟。切股和刷新页面保留所选周期，图表指标按当前周期计算。分时行情来自新浪 60 分钟原始数据，未另做复权。120 分钟线分上午（09:30–11:30）和下午（13:00–15:00）合成，成交量相加。时间为北京时间的收线时刻，正在形成的最新一根标为“未收线”。已结束的半日缺少任一小时则不合成，停牌和节假日可能提示行情滞后。可点“刷新行情”重新取数。
- **持仓与筹码更新**。持仓清单和 K 线图各有独立的自动刷新开关。前台图表默认在交易时段每 15 分钟检查一次，回看历史或拖动时暂停。持仓日 K 等收盘行情确认，分钟图可显示未收线数据。图中筹码按当前周期整段成交量估算，随新 K 线重算。持仓股数与成本由用户维护。
- **走势 × 波动**在日 K 下显示日线与 30 分钟分类、HV20/HV60、波动率分位、ATR14 和预警。日线不足 30 根时显示数据不足。30 分钟行情缺失时保留日线分析。展开图表下的“持仓与股票池扫描”可查看全池分类并跳转到对应日 K。
- 📡 **量化信号中心**（`/quant`）在综合扫描中按股票合并信号、趋势和箱体，标记持仓。保留各单项扫描、筹码分布、大盘点金和量化实验室。
- **筹码分布扫描**。固定股票池在北京时间周一至周五 15:45 起按计划重扫，页面重新加载后可查看结果。全市场粗筛按需扫描。上次扫描时间和每只股票的行情日期分别显示，停牌或行情延迟时可能不同。
- 🔬 **研究中心**（`/research`）—— 基金经理跟踪 / 东财模拟组合排行 / 资金流向背离 / 央行流动性仪表板 / 估值分析
- **资金背离**。净流入占比 = 该股当日累计净流入额 ÷ 该股当日累计成交额 × 100%。东方财富取主力净流入额，新浪备用源取新浪净流入额。筛选以原始比值超过 1.5% 为准，表格四舍五入至两位小数。

央行流动性口径：逆回购与买断式逆回购共用同一事件账，招标预告与主交易公告按执行日、期限去重，未执行预告不计入投放、到期或余额。名义到期日遇非交易日顺延到下一交易日；日明细、净投放、存量、未来到期和最近 5 个交易日窗口均由同一事件账计算，未来到期不计入历史净额与累计。MLF 不计入本面板；旧口径缓存通过独立缓存版本失效并自动重抓。

### 量化研究模块（`app/quant/`）

- 入口：`python -m app.cli`（交互式菜单：1-8 扫描，9 回测，10 筹码分析）
- 扫描模式：股票池模式（默认 8 只，见 `app/quant/config.py` 的 `STOCK_LIST`）/ 全量 A 股模式（菜单按 `S` 切换）
- 8 个策略引擎 + 1 个评分 Mixin（`app/quant/strategies/`）：

| 策略 | 引擎类 | 思路（一句话） |
|---|---|---|
| 突破回踩 | `BreakoutPullbackEngine` | 箱体突破后回踩确认、放量启动（OBV 等指标过滤） |
| 均值回归+周期共振 | `MeanReversionEngine` | 触及半年/年线支撑 + RSI<25 超卖 + MACD 底背离 |
| 主力吸筹 | `AccumulationEngine` | 日线趋势过滤 + 60分钟吸筹评分（0-100）+ 突破确认 + 筹码集中度过滤 |
| 双均线交叉 | `MaCrossEngine` | 金叉买/死叉卖，均线参数按 vol60/ER120 自适应分档（与量化实验室共享分档阈值，扫描时按最新档位回看） |
| 筹码单峰密集 | `ChipSinglePeakEngine` | 博主5条件（90%集中度<12%、主峰占比>18%、次峰/主峰<0.5、60日换手>80%、60日振幅<30%）首次满足即入场 |
| 产业链动量滞后 | `LeadLagEngine` | 下游 PCB 龙头带量启动后，上游覆铜板存在 2-5 日动量滞后，左侧潜伏 |
| 铜价配对交易 | `PairTradingEngine` | 沪铜跌破 20 日线（成本释放）+ 生益处箱体下沿 + 铜/股价 Ratio 偏离 -2σ |
| 聪明资金追踪 | `SmartMoneyEngine` | 主力连续 3 日净流入 + 融资余额断崖 >15%（杠杆清洗）+ 跌破布林下轨 |

> `accumulation_scoring.py` 不是独立策略，是从 `accumulation.py` 拆出的五大吸筹评分因子 Mixin（低位承接30/主力吸货25/OBV资金流20/量能吸筹15/RSI修复10），供主力吸筹引擎复用。
>
> **注册表差异（以代码为准）**：Web 信号下拉只列 `app/quant/strategies/__init__.py` 的 `STRATEGY_REGISTRY` 4 项（breakout/mean_reversion/accumulation/ma_cross）；`chip_single_peak` 不在信号下拉，它注册在回测入口 `app/quant/backtesting/runner.py`（`--strategy chip_single_peak`），筹码方向在 `/quant` 页有独立「筹码分布」tab（`ChipDistributionAnalyzer` 集中度评分扫描 + 单股分布图，与引擎的 5 条件信号口径不同）；`lead_lag`/`pair`/`smart` 为独立引擎类，经 CLI 菜单（`python -m app.cli` 选项 2/3/4）调用，未进上述两个注册表。

- 统一回测：收盘出信号 → 次日开盘成交，含手续费、印花税、滑点、止损/移动止损/止盈/跳空止损/最长持仓期
  - 自研日线引擎按开盘价估值，停牌时沿用最近收盘价。开盘买单只使用隔夜可用现金和空余仓位，当天卖出释放的资金和仓位从下一交易日起可用。
- 数据源级联：磁盘缓存（`cache/`）→ Tushare → 东方财富 → 新浪财经 → 腾讯财经（自动降级重试）

---

## 快速启动

```bash
cd jungle-trading

# 安装全部依赖（Web + 量化一份清单）
pip install -r requirements.txt

# 1) 启动 Web 工作台
python scripts/run.py
# 访问 http://localhost:8090/login

# 2) 量化信号扫描 / 回测（另一个终端，仓库根目录执行）
python -m app.cli        # 交互式菜单：1-8 扫描，9 回测，10 筹码分析
```

### 账号与邀请码

启动前在服务器环境中设置管理员密码 `SITE_PASSWORD`，可通过 `SITE_USERNAME` 指定管理员用户名（默认 `admin`）。原管理员仍可直接登录。线上使用 HTTPS，登录会话有效 8 小时。登录及注册只通过表单提交，不支持在链接中传递密码或邀请码。

1. 管理员在首页导航打开「邀请与成员」，点击「生成邀请码」。每个邀请码有效 24 小时，只能用一次。完整邀请码只在生成时显示，请立即复制并私下发送给受邀人。
2. 受邀人在登录页点击「使用邀请码注册」，填写邀请码、用户名、密码和确认密码。注册成功后自动进入研究中心。成员可以使用五个研究模块，不可查看或编辑管理员持仓、读取账户和报告、执行量化任务或管理邀请。
3. 管理员可撤销未使用的邀请，也可禁用成员并使其现有会话失效。重新启用后需重新登录。

服务在启动时为 SQLite 添加成员、邀请码和成员会话表。管理员会话沿用旧表。邀请码仅存摘要，成员密码使用带随机盐的 scrypt，密码运算每个进程最多同时执行两次。备份数据库时请同时保护账号和会话信息。

### 登录与注册限流

- 应用按每个进程分别计数。每个来源 IP 的登录和注册提交突发额度分别为 10 次和 5 次，每分钟各补充 10 次和 5 次。两者合计每进程突发 30 次、每秒补充 5 次。请求过多返回 HTTP 429，客户端按 `Retry-After` 等待。
- 登录和注册表单最大 8 KiB，接收正文最多 8 秒。每个 IP 最多同时提交 3 个表单，每个进程最多同时处理 12 个。其他动态请求另有限额。相同的研究数据请求会共用正在进行的抓取。成员手动刷新时，最近 30 秒的快照可复用。
- 反向代理应转发正确的公开 Host，只信任已配置的代理来源。生产部署还需将[入口限流配置](deploy/nginx/README.md)接入 Nginx，并在上游配置流量清洗及源站访问限制。应用内限流无法处理源站带宽被占满的情况。

单独跑回测（两种方式都可以，均在仓库根目录执行）：

```bash
python -m app.quant.backtesting.runner --strategy breakout --start-date 20240101
python app/quant/backtesting/runner.py --strategy mean_reversion --symbols 601366,300823
```

### Tushare Token（可选）

不配也能跑（自动走东方财富等免费源）。要启用 Tushare，在仓库根目录建 `.env` 填入 token，程序启动时自动加载：

```bash
cp .env.example .env   # 然后把 your_token_here 换成真实 token
```

---

## 项目结构

```
jungle-trading/
├── app/                            # ===== 统一应用包 =====
│   ├── main.py                     # FastAPI 主应用：页面路由 + 回测 API + 定时刷新
│   ├── cli.py                      # 量化交互式扫描菜单（原 fi_quant/main.py）
│   ├── models/database.py          # SQLite：account / positions / reports 三张表
│   ├── services/                   # Web 服务层
│   │   ├── market.py               # 行情：腾讯实时 / 百度K线 / 东财公告
│   │   ├── portfolio.py            # 持仓计算与风控
│   │   ├── reports.py              # Markdown 报告读取
│   │   ├── backtest.py             # Backtrader 回测
│   │   ├── zipline_backtest.py     # Zipline 回测
│   │   └── vnpy_service.py         # vnpy 实盘/回测
│   └── quant/                      # ===== 量化研究模块（原 fi_quant） =====
│       ├── config.py               # StrategyConfig：策略参数与默认股票池
│       ├── core/                   # Signal / SignalFrame / StrategyBase 抽象基类
│       ├── data/                   # fetcher（级联取数+股票池）/ providers / cache
│       ├── strategies/             # 8 个策略引擎 + accumulation_scoring（吸筹评分 Mixin）
│       ├── backtesting/            # engine（统一回测引擎）+ runner（CLI 入口）
│       └── utils/                  # 箱体识别 / 筹码分布 / 趋势过滤 + reporting（共享报告输出）
├── scripts/                        # 17 个脚本，完整清单见下方「scripts/ 脚本清单」
│   ├── run.py                      # 启动 uvicorn（端口 8090，--reload）
│   └── refresh.py                  # 手动刷新全部持仓行情（crontab 用）
├── tests/                          # pytest 离线回归、Node 前端回归与网络冒烟测试
│   ├── test_pboc_ledger.py         # 央行统一事件账离线回放
│   ├── research_pboc_refresh.test.cjs # 央行前端窗口与刷新回归
│   └── test_backtest.py            # 回测服务冒烟测试（走网络，见「测试与自检」）
├── archive/
│   └── fi_quant_backtest_legacy.py # 旧版引擎留档（无引用，勿改）
├── static/  templates/             # 前端资源（Jinja2 + 原生 JS + SVG K线）
├── reports/                        # AI 策略报告（YYYYMMDD_ai_report.md）
├── data/                           # SQLite 运行时库（gitignored）+ 4 个入库 json/jsonl 快照（见「data/ 目录说明」）
├── cache/                          # 行情磁盘缓存（gitignored，自动重建）
├── backtest_results/               # 回测结果输出（gitignored）
├── .env.example                    # Tushare token 模板
└── requirements.txt                # 统一依赖清单
```

### scripts/ 常用脚本

以当前代码为准盘点；除标注外均在仓库根目录执行，`python` 指 `/opt/hermes-agent/.venv/bin/python`。

| 脚本 | 用途 | 走网络 | 运行命令 |
|---|---|---|---|
| `deploy_guard.py` | 发布前检查、快进更新、匿名检查登录入口 | 是（Git 远端或指定站点） | `python scripts/deploy_guard.py check --repo .` |
| `run.py` | 启动 uvicorn Web 服务（端口 8090，--reload） | 否（启动本身；服务运行时拉行情） | `python scripts/run.py` |
| `refresh.py` | 刷新持仓有效报价与确认收盘的日 K，保留较新的本地行情。未收到有效报价时返回非零退出码 | 是（腾讯行情及日 K） | `python scripts/refresh.py` |
| `refresh_etf.py` | 定时刷新 ETF 申购净流入（份额法，沪深交易所官方数据），写 `data/etf_flow.json`、`data/etf_share_snap.json` | 是（akshare/httpx 交易所接口） | `python scripts/refresh_etf.py` |
| `test_ma_cross.py` | ma_cross 离线单元自检（合成数据，断言齐全，ALL OK 退出码 0） | 否 | `python scripts/test_ma_cross.py` |
| `multi_backtest.py` | 多策略同股票池同口径横向对比回测（T+1、无未来函数），输出 `reports/multi_backtest_<date>.json` | 是（腾讯日K） | `python scripts/multi_backtest.py [策略名…]`（BT_DAYS 可调） |
| `martin_pullback_backtest.py` | Martin Luk 回调买法日线近似版回测复刻 | 是（腾讯日K） | `python scripts/martin_pullback_backtest.py` |
| `martin_pullback_15m.py` | 同策略 15 分钟版（日线定背景+分钟择时，无未来函数；新浪 15m 上限约 3 个月） | 是（新浪分钟+腾讯日线） | `python scripts/martin_pullback_15m.py` |
| `martin_fit_analysis.py` | Martin 策略适配性分析：24 只代表股按 regime/波动/价格打标签分组 | 是（腾讯日K） | `python scripts/martin_fit_analysis.py` |
| `sweep_compare.py` | 股票池多策略对比扫描，输出 HTML+CSV 到仓库上级目录 | 是（新浪分钟/腾讯日线） | `python scripts/sweep_compare.py 60m\|30m\|15m\|1d` |
| `sweep_regime.py` | 带走势分类的全池扫描（分类匹配策略 vs 统一策略），输出 CSV+HTML | 是（新浪分钟/腾讯日线） | `python scripts/sweep_regime.py 1d\|60m` |
| `sweep_boll_60m.py` | 布林带 60 分钟全池扫描（结果写 `backtest_results/`，自动建目录） | 是（新浪分钟） | `python scripts/sweep_boll_60m.py` |
| `chip_peak_sanity.py` | 单股筹码峰 sanity check（新浪日K+流通股本+峰切割） | 是（新浪） | `python scripts/chip_peak_sanity.py` |
| `chip_scan_market.py` | 全A股筹码 5 条件流式扫描（低内存版，断点续跑；股票池文件经 CHIP_UNIV 指定，默认 /tmp） | 是（新浪） | `python scripts/chip_scan_market.py [workers]` |
| `chip_download_klines.py` | 全量池日K下载器（旧版，已被 chip_scan_market 替代；全量留内存曾致 OOM，勿用于大池） | 是（新浪） | `python scripts/chip_download_klines.py` |
| `quant_pipeline.py` | 量化管线 CLI。ingest 只更新行情库，run 默认自适应，传入 fast slow 时使用固定参数 | 是（级联取数） | `python scripts/quant_pipeline.py [ingest\|run] [fast slow]` |
| `build_breadth_seed.py` | 将研究所得 breadth_daily.csv 转成情绪广度种子缓存，避免重复拉取长历史 | 是（akshare 拉一次成分股列表） | `python scripts/build_breadth_seed.py <breadth_daily.csv路径>` |
| `data_maintenance.py` | data/ 文件体检、过期缓存备份清理与白名单快照提交辅助；默认 dry-run | 否 | `python scripts/data_maintenance.py [--apply] [--commit-snapshots]` |
| `pboc_bo_live_check.py` | 在线核查央行买断式逆回购公告列表、正文解析与已知锚点，失败非零退出 | 是（央行官网） | `python scripts/pboc_bo_live_check.py` |

### 自动部署接入

合并代码不会更改服务器上的定时任务。首次接入时先暂停原有任务，从已核对的提交中将 `scripts/deploy_guard.py` 单独放到工作树外。这样旧部署即使尚未包含此文件，也能先检查再更新。脚本只依赖 Python 3.10 及以上版本、标准库和 Git。

1. 确认目标目录的 `origin`、分支和现场备份。设置 `GUARD` 为上述脚本路径，`APP_DIR` 为工作树根目录。运行 `python "$GUARD" check --repo "$APP_DIR"`。它会拉取远端引用，列出本地修改、冲突及其他未跟踪文件，成功时向标准输出写入目标提交 SHA。工作树保持原样。
2. 核对回滚遗留文件的内容和来源。只将确认属于回滚的文件按原相对路径备份到工作树外，核对副本后再隔离，重新执行检查。保留 `.env`、持仓数据库、运行数据和未确认的文件。不要批量清理或强制重置工作树。已跟踪的 ETF 快照如有变动也会阻止更新，需单独核对。
3. 定时任务应在同一把部署锁内依次执行下列步骤。示例中的 `RESTART` 是运维已经验证过的服务重启脚本路径。拉取、冲突检测、快进或版本核对失败时，立即退出并保留当前服务。首次发布可为 `check` 额外指定 `--expected` 和审核过的完整提交 SHA。

```bash
set -eu
: "${GUARD:?}" "${APP_DIR:?}" "${RESTART:?}"
target=$(python "$GUARD" check --repo "$APP_DIR") || exit 1
python "$GUARD" sync --repo "$APP_DIR" --expected "$target" || exit 1
"$RESTART" || exit 1
python "$GUARD" health --url http://127.0.0.1:8090 --attempts 10 || exit 1
```

按实际监听地址调整端口。验活只对新版生效，要求匿名访问首页返回 303 且跳转至 `/login`，随后登录页返回 200 并包含登录表单。验活失败时应告警并检查服务日志。工具不自动回滚，也不修改计划任务。首次人工发布成功并复核运行版本后再恢复定时任务。

### data/ 目录说明

并非纯 SQLite：运行时数据库与入库快照并存。

- **运行时 SQLite**：`data/jungle.db`（持仓、账户、报告、邀请与登录会话，gitignored，`scripts/refresh.py` 首次运行自动创建）；量化实验室另有 `data/jungle.duckdb*`（gitignored）。
- **入库 json/jsonl 快照（4 个，git 跟踪）**：
  - `astock_universe.json` —— 全A股票池快照（代码/名称/现价/流通市值/换手率），筹码扫描脚本的股票池输入（脚本默认读 /tmp 副本，经 CHIP_UNIV 环境变量指向）
  - `etf_flow.json` —— ETF 申购净流入最新结果（研究中心资金流页读取）
  - `etf_share_snap.json` —— 深交所 ETF 份额每日快照（官方无历史接口，滚动存盘对比算净流入）
  - `chip_scan_20261030.jsonl` —— 2026-10-30 全A筹码 5 条件扫描结果快照（每行一股：集中度/主峰/换手/振幅/信号统计，历史留档）
- **运行时扫描缓存（gitignored）**：`regime_scan.json`、`research_*.json`、`quant_scan_*.json`、`pipeline_result.json` 等，当日有效、可再生。

## 数据流

```
行情源              Web 工作台                        量化模块
──────             ──────────                        ────────
腾讯实时 ─┐        ┌─ services/market.py ──► positions 表   ┌─ quant/data/providers.py（Tushare/东财/新浪/腾讯）
百度K线 ──┼──────► │                    └─► index 页面    │      └─► cache/ 磁盘缓存 + 内存缓存
东财公告 ─┘        ├─ portfolio.py ──► 风控/盈亏          ├─ quant/strategies/*.py ─► SignalFrame
                   ├─ reports.py ──► reports 表           ├─ quant/backtesting/engine.py ─► 成交/资金曲线
Tushare ──┐        └─ backtest*.py ◄─ /backtest API       └─ quant/backtesting/runner.py ─► backtest_results/
akshare ──┴──────► quant/data/fetcher.py（级联降级，缓存命中即跳过网络）
```

---

## 指标口径（KDJ / MACD）

技术指标口径说明（`app/services/market.py`）：

- **KDJ**（`calc_kdj`）：全历史滑动窗口递推 RSV→K→D，国内通达信口径
  `K=2/3·K+1/3·RSV`、`D=2/3·D+1/3·K`（默认 9,3,3），初值 K=D=50。
  旧实现仅从倒数第 9 根开始迭代、之前全部历史完全不参与，已修复。
  验证基准为**全历史递推参考实现**（repro §P1-3 `kdj_full`，误差 0）；
  注意 talib.STOCH 默认对 RSV 做 SMA(3) 平滑（美式 KDJ），与国内递推口径
  设计上不同源，末端数值不可直接互相对照。
- **MACD**（`calc_macd`）：EMA 平滑系数采用标准 `alpha = 2/(N+1)`（12/26/9），
  以 **talib 为基准**，长历史（≥250 根）末端 DIF/DEA 与 `talib.MACD` 对照
  误差 <1e-6（本实现首值播种、talib 前 N 均值播种，差值随历史长度指数衰减）。
  MACD 柱为国内行情软件惯例 `(DIF-DEA)×2`（talib 返回的 hist 不×2，对照时仅比 DIF/DEA）。

---

## API 一览

登录、注册和所有业务页面支持 `HEAD`，与 `GET` 使用相同的访问权限和跳转规则。首页的 `HEAD` 不刷新持仓或行情。登录和注册入口支持末尾斜线，表单可以直接提交到两种路径。

根目录的 `robots.txt` 指示守规爬虫跳过全站，兼容地址 `/robot.txt` 返回相同规则。页面附带 `X-Robots-Tag: noindex, nofollow`。被禁止抓取的网址可能仍出现在搜索结果中。私有内容继续由登录、权限校验和限流保护。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET / HEAD | `/robots.txt`、`/robot.txt` | 公开的爬虫规则 |
| GET / HEAD | `/docs`、`/docs/oauth2-redirect`、`/redoc`、`/openapi.json` | 管理员接口文档与 OpenAPI 描述 |
| GET / HEAD / POST | `/login` | 登录表单和提交 |
| GET / HEAD / POST | `/register` | 受邀注册 |
| POST | `/logout` | 注销当前会话 |
| GET / POST | `/admin/invitations` | 管理员查看或生成邀请码 |
| POST | `/admin/invitations/{id}/revoke` | 撤销未使用的邀请 |
| POST | `/admin/members/{id}/disable`、`/admin/members/{id}/enable` | 禁用或启用成员 |
| GET | `/` | 管理员工作台，成员跳转到研究中心 |
| GET | `/?update=1` | 维护模式（更新持仓） |
| GET | `/api/positions/edit-data` | 登录后打开编辑器时按需读取持仓和账户数据 |
| POST | `/api/positions/manual` | 保存整份持仓，须带上编辑接口返回的 `revision`，缺少或过期返回 409 |
| POST | `/api/lab/run` | 手动运行量化任务。使用 JSON 对象，模式为 `adaptive` 或 `fixed`，整数周期需满足 2 ≤ fast < slow ≤ 250 |
| GET | `/api/reports/strategies?date=YYYY-MM-DD` | 获取 AI 策略报告 |
| GET | `/backtest` | 回测页面 |
| GET | `/api/backtest/strategies` | 列出可用回测策略 |
| POST | `/api/backtest/run` | 运行单个回测。页面优先用此接口展示第一项结果 |
| POST | `/api/backtest/batch` | 请求体为 1 至 6 个单次回测参数对象组成的数组。按输入顺序返回，单项错误保留在对应位置 |
| GET | `/charts?code=600001&period=120m` | 查看指定股票的图表，`period` 支持 `1d`（默认）、`60m`、`120m` |
| GET | `/api/positions/{code}/kline` | 持仓 K 线，`period` 同上。`refresh=1` 检查日 K 更新或重新取分钟行情，分钟图不写持仓 |
| GET | `/api/charts/{code}/kline` | 股票池和信号入口的只读图表，`period` 同上。两种分钟周期在同一分钟共用行情，`refresh=1` 可重新取数 |
| GET | `/api/charts/{code}/regime` | 当前标的的日 K 与 30 分钟联合分析，分钟行情缓存 10 分钟 |
| GET | `/api/regime/holdings` | 仅更新持仓清单的走势分类和筛选 |
| GET | `/regime` | 兼容旧链接，跳转至 `/charts#position-regime` 并展开扫描 |
| GET | `/api/regime/latest?refresh=1` | 全池走势分类（盘中缓存 15 分钟，收盘后重新获取。缓存文件为 `data/regime_scan.json`） |
| GET | `/research` | 研究中心入口（基金/排行/资金流/央行/估值 5 子页） |
| GET | `/api/research/{funds\|rankings\|moneyflow\|pboc\|valuation}?refresh=1` | 研究数据接口（当日缓存；央行旧版本缓存自动失效） |
| GET | `/api/etf-moneyflow` | ETF 资金流向数据 |
| GET | `/quant` | 量化信号中心页 |
| GET | `/api/quant/strategies` | 可扫描策略列表 |
| GET | `/api/quant/overview` | 查看指定组合的进度和结果，不启动任务 |
| POST | `/api/quant/overview` | 启动综合扫描，同组合运行期间重复点击复用原任务 |
| POST | `/api/quant/overview/stop` | 按组合和 `runId` 停止，仅保留本轮已发布部分 |
| GET | `/api/quant/signals?strategy=breakout&refresh=1` | 策略信号扫描（近30天，当日缓存） |
| GET | `/api/quant/trend?mode=strong&refresh=1` | 全池趋势过滤（strong/oversold；宽松模式已从扫描入口移除） |
| GET | `/api/quant/sentiment?refresh=1` | 大盘点金，主动刷新用 `refresh=1`，后续轮询只传 `poll=1` |
| GET | `/api/quant/box?refresh=1` | 全池箱体检测 |
| GET | `/api/quant/chip?refresh=1` | 全池筹码集中度扫描 |
| GET | `/api/quant/chip/detail?symbol=600183` | 单股筹码分布明细（画图数据） |

### 信号、趋势、箱体和筹码综合扫描

在「信号中心 → 综合扫描」选择范围、策略和趋势模式，再点「开始扫描」。进度和结果由服务器保存，关掉网页后仍可回来查看。全市场首次需要逐只取行情，想先看持仓可选股票池。仅管理员可查看、启动和停止任务。

- 默认全市场扫描核对新浪沪深京 A 股名单和总数，含 ST。取不全时明确提示使用本地沪深快照，可能漏掉新股、包含退市股票。两种名单都不可用时报告错误。原单项的扩展范围仍是成交额前 300 粗筛，最多展示 200 条。
- 全市场和策略股票池都优先处理持仓，并补上名单外的持仓，例如 ETF。查询时按六位代码匹配当前持仓清单，包含清单中的零数量行。编辑持仓后刷新即可更新标记，新增且未在上次结果中的代码需要重扫。页面只读代码和名称，不取数量、成本或盈亏。
- 每只股票共享日线。信号显示近 30 个上海自然日内所选策略最近一次触发，主力吸筹单独使用 60 分钟线。趋势按所选模式判断，箱体按日线检测。三项命中表示近期有信号、最新趋势通过且有箱体，不要求同日，也包含卖出信号。未通过筹码校验的信号只展示证据，不算命中。数据缺失和未命中分开显示。北交所暂不提供日 K 与回测跳转。
- 参数通过查询串传递。`scope` 可选 `market` 或 `pool`，`strategy` 可选 `breakout`、`mean_reversion`、`ma_cross` 或 `accumulation`，`mode` 可选 `strong` 或 `oversold`。可用 `held=1`、`query` 或 `match=all|any|signal|trend|box|triple|shift|error` 筛选。筛选覆盖全部已处理的结果，`page` 从 1 开始，每页 50 只。
- 同时只跑一组综合扫描，最多四只并发。每个组合的上次进度和结果保存在独立的 `data/quant_overview.sqlite3` 中，重新启动该组合时替换。行情缓存在 `cache/overview/`，每个代码和周期保留一份，按上海日期、盘前、盘中 15 分钟和收盘时段区分。长时间扫描期间不同股票的取数时间可能不同，请核对每行的行情日期。

### 上方筹码向主峰集中（估算）

在综合扫描中选「上方筹码向主峰集中」（`match=shift`），可叠加「只看持仓」。持仓优先，同组按变化幅度降序。筹码独立于原三项命中统计。旧扫描没有这项数据，升级后请重新扫描。展开行可查看两天占比及原因，进入「筹码分布」也能直接输入六位代码。只读查询返回 `shiftCount` 和 `shiftEligible`，分别为整轮已触发和可判定的数量。

1. 使用腾讯前复权日线和逐日换手率。以当日前连续 60 至 120 根有效日线建立分布，按各日高低价之间的三角分布分配成交，一字板或极窄日归入最近一档。历史权重为当日换手率乘以其后各日未换手比例的连乘，归一化后得到前一交易日的分布。
2. 当日分布 = 前日分布 × (1 − 当日换手率) + 当日成交分布 × 当日换手率。两日共用价格网格，固定以当日最高密度档上下 2% 为峰内，超过上沿为上方。这里的固定区间与原集中度评分使用的主峰 ±2 个标准差不同。
3. 收盘价在峰内、上方占比减少和峰内占比增加都达到 3 个百分点才触发。同步变化取两项的较小值，下限为零。比如上方减少 4 个百分点、峰内增加 6 个百分点，同步变化为 4 个百分点。2% 和 3 个百分点是本项目的初始筛选参数，没有经过预测收益验证。
4. 按上海时间最近已收盘工作日判断。盘中只展示估算，收盘后请重扫。停牌或法定节假日可能使行情早于预期，此时仅供回看。近期换手率缺失、为零或超过 100% 且无法形成连续有效窗口时，旧模型仍可画近似分布，不产生新信号。盘中和历史扫描请核对标的行情日。

公开行情无法识别卖方原持仓成本，换手也可能包含反复交易。上方减少和峰内增加同时出现只能说明估算分布变化，无法证明同一批股票从上方卖出并在峰内换手。成本分布和留存权重思路参考[长桥证券筹码说明](https://longbridge.com/nz/zh-CN/support/topics/marketoverview/fcmbsz)与[Grinblatt 和 Han 的参考价格模型](https://www.nber.org/system/files/working_papers/w8734/w8734.pdf#page=23)。腾讯日线换手率单位参照 [AKShare 1.20.36 更新说明](https://github.com/akfamily/akshare/blob/main/docs/changelog.md#v1-20-36)和[接口实现](https://github.com/akfamily/akshare/blob/main/akshare/index/index_stock_zh.py#L443-L482)。

### 大盘点金的信号与缓存

- 首次无快照时，`indexPreview=true` 表示可并行请求 `/api/quant/sentiment?preview=1` 查看最近 90 根指数日线。预览仅显示价格，不参与信号计算。正式结果独立于股票池扫描队列，`poll=1` 每次最多异步等待 4 秒。刷新后返回近 3 年和近 5 年有效广度、力道覆盖天数。东财力道数据仅约 120 日，历史信号随可用数据重新计算，属于历史模拟。

- 默认沿用阳谱规则。收盘价从 MA20 下方回到均线或上方，且阳谱 ≥45、机构力道为正时记为金手指。跌破 MA20、阳谱 ≤55 且力道为负时记为银手指。同向只记首次。资金流覆盖前或整段不可用时，阳谱门槛分别为 ≥50 和 ≤50。覆盖期内个别日期缺报，或已有广度序列但当日缺值时，跳过当天。广度整段不可用时，页面会提示改用指数上涨日占比。
- 可选「趋势确认（实验）」独立使用指数收盘价。上穿 MA20 时仍低于 MA120 且比 5 个交易日前高，记为金手指。反向条件记为银手指。每次符合条件的穿越各记一次。切换时复用已返回的数据。
- 盘中只展示行情，15 点后刷新确认。以信号日收盘到第 20 个交易日收盘的方向计分，金看涨、银看跌，平盘双方都不算命中。统计只纳入已经到期的样本。近 3 年、5 年按同一序列截取，并列出所有可评估交易日的基线。信号窗口可能重叠，置信区间仅供参考。
- 正式图表保留新浪上证指数历史日线。腾讯行情与历史末日的日期、收盘价匹配后，才补入缺少的新交易日。腾讯当日行情须有与末根日线匹配的 15 点或更晚的报价时间才能确认收盘。即使计算在 15 点之后完成，未确认的当日数据也只展示，不纳入信号或回测。
- `asOf` 是指数日期，`indexTime` 是可核对的腾讯报价时间，`generatedAt` 是本次计算开始时间。`forceAsOf` 和 `breadth.asOf` 分别表示资金流和广度截至日。休市或行情源迟到时保留真实日期，不补造当日行情。持有成分股列表时，即使广度历史缺口过大或回补失败，仍尝试更新当日广度。`breadth.historyGapDays` 报告缺失天数，缺口后需积累 5 个有效交易日才恢复原规则确认。
- `status=scanning` 的首包可能带上次快照 `preview`，页面继续轮询到 `ready` 或 `error`。`refreshAfterSeconds` 表示缓存剩余秒数。按上海时间，工作日盘中每分钟检查，开盘、午休后开市、收盘和跨日重新检查。收盘后首小时或数据未齐时每 5 分钟重试，之后仍使用腾讯补点时每 30 分钟核对一次新浪历史。页面隐藏时暂停，回来时补检。计算跨过有效期会标明 `expired=true` 并自动重试。

## 定时任务（可选）

```bash
# 交易日 9:30-15:00 每15分钟刷新行情（路径换成你的仓库实际位置）
*/15 9-14 * * 1-5 cd /path/to/jungle-trading && python scripts/refresh.py
*/15 15 * * 1-5 cd /path/to/jungle-trading && python scripts/refresh.py
```

## 数据维护（scripts/data_maintenance.py）

`data/` 目录的统一维护入口：**默认 dry-run 只出体检报告，加 `--apply` 才真正动盘**。

```bash
# 体检：列出 data/ 每个文件的分类、体积、mtime、git 跟踪状态、过期判定（只读）
python3 scripts/data_maintenance.py

# 清理过期缓存（mtime 超 --max-age-days 天，默认 7）——删除前整文件备份到
# /root/backups/data-maint-<时间戳>/，回滚 = 从备份目录 copy 回 data/
python3 scripts/data_maintenance.py --apply

# 快照提交辅助：白名单快照（etf_flow.json / etf_share_snap.json）有 diff 时
# 使用 git commit --only 单独提交有变化的白名单快照，保留其他暂存文件，不执行推送
python3 scripts/data_maintenance.py --apply --commit-snapshots
```

**何时跑**：感觉 data/ 变胖、或想把服务每晚刷新的 ETF 快照落库时手动跑一次；也可挂 cron（尚未配置，由维护者决定节奏）。

**三类文件的处置规则**：

| 分类 | 文件 | 处置 |
|---|---|---|
| 快照 snapshot | `etf_flow.json`、`etf_share_snap.json`（git 跟踪，`scripts/refresh_etf.py` 每晚定时刷） | 永不删除；`--commit-snapshots` 可自动 chore(data) 提交 |
| 缓存 cache | `regime_scan.json`、`research_*.json`、`quant_scan_*.json`、`pipeline_result.json`、`valuation_*.pkl`（全部 gitignore，服务按需自动重建） | mtime 超期才清，清理前备份 |
| 保护 protected | `jungle.db`（持仓 SQLite）、`jungle.duckdb*`（量化底座）、`quant_overview.sqlite3*`（综合扫描）、`astock_universe.json`、`chip_scan_*.jsonl` | **任何模式绝不触碰** |

未登记进白名单的新文件只出现在报告里并提示人工核实生成方，工具永不自动清理。分类白名单与生成代码逐一对应（见脚本 docstring 的文件→producer 证据表）；新增数据文件时同步更新脚本内 `SNAPSHOT_GLOBS / CACHE_GLOBS / PROTECTED_GLOBS`。

## 量化实验室的回测口径

在「量化实验室 → 模拟本金与交易费用」调整本次手动回测的假设。固定均线与自适应模式采用同一套计费规则。定时任务使用默认值。升级前的快照仍可查看，重新运行后才有分项成本。

| 参数 | 默认值 | 含义 |
|---|---|---|
| `initial_cash` | 100000 | 每只标的独立模拟的本金，单位为元 |
| `commission_bps` | 5 | 买卖各按成交额万分之五计全佣，包含规费，不额外加经手费和证管费 |
| `min_commission` | 5 | 单笔佣金下限，单位为元 |
| `slippage_bps` | 10 | 单边滑点万分之十，买入价上调、卖出价下调 |
| `transfer_included` | `none` | 佣金已含过户费的市场，可选 `none`、`sh`、`sz`、`both` |

费率是模拟假设，请按实际交割单设置。`POST /api/lab/run` 接受可选的 `costs` 对象，字段如上。命令行也可传入同样的假设。

```sh
python scripts/quant_pipeline.py run --cash 100000 --commission-bps 5 --min-commission 5 --slippage-bps 10 --transfer-included none
```

- 沪深 A 股按成交日计费。卖出印花税自 2023 年 8 月 28 日起为万分之五，此前按千分之一。双向过户费自 2022 年 4 月 29 日起为万分之零点一，此前按万分之零点二。佣金已含的部分不再另扣。普通场内 ETF 二级买卖不另收这两项。[上交所交易费用](https://one.sse.com.cn/onething/gptz/) · [财政部印花税公告](https://www.mof.gov.cn/jrttts/202308/t20230828_3904235.htm) · [过户费调整](https://jrj.sh.gov.cn/SCDT197/20220429/f715759a877b4158812eb6df70ccb49e.html) · [深交所场内基金指南](https://investor.szse.cn/warning/activities/fundIntroduction/t20210104_584079.html)
- 自适应模式只用截至每个收盘日的 60 日年化波动率和最近 120 根收盘价的效率系数选参。样本不足时使用 10/30。快线在慢线上方时持有，下方时空仓，相等时不调仓。信号在下一根有效日线开盘执行，跳过无效价格和零成交量的日期。
- 本池按 100 股或份的整数倍买入。先用含滑点的成交额计算佣金、印花税及过户费，各项分别四舍五入至分，现金不足一手跳过买入。滑点已计入成交价，不重复扣款。买入持有基准从首个有效开盘开始，使用相同成本和本金。
- 净收益、年化收益、最大回撤等取自费后权益曲线，年化按 252 个交易日计算。平仓胜率只计实际卖出。未平仓部分按期末收盘估值，不预扣卖出费用。同股数毛收益按实际成交股数加回费用和滑点，便于核对差额。
- 本模型使用行情源提供的日线（可能为复权行情），按滑点模拟成交，不模拟涨跌停排队、部分成交、融资利息、分红税或逐笔券商舍入差异。历史模拟未经样本外验证。

## 测试与自检

仓库没有 pytest.ini / pyproject.toml，但 `tests/test_*.py` 可由 pytest 直接收集，前端回归使用 Node 内置测试运行器。日常改代码优先跑离线测试，再按需跑网络冒烟。

- **Python 离线回归**：`python -m pytest tests/ -q`。央行修复的专项回归可单独运行 `python -m pytest tests/test_pboc_parse.py tests/test_pboc_ledger.py -q`，覆盖公告解析、预告去重、有效到期日顺延、最近 5 个交易日窗口及已知日期对账。完整测试依赖以 `requirements.txt` 为准；精简环境若缺 duckdb/vectorbt 等重依赖，应先补齐依赖，不要把 import 失败当作测试通过。
- **Node 前端离线回归**：`node --test tests/*.test.cjs`，覆盖央行刷新、逐日来源明细与持仓清单交互。
- **ma_cross 独立自检**：`python scripts/test_ma_cross.py` —— 合成数据、无网络；stub 掉 vectorbt/duckdb 冷导入，仅需 numpy/pandas。全部通过打印 `ALL OK` 且退出码 0。
- **走网络冒烟**：`python tests/test_backtest.py` —— 拉 603629 日K（百度股市通，403 时自动降级腾讯）→ 跑 ma/macd 两个 Backtrader 回测并打印指标。取数失败或任一策略失败时退出码为 1。pytest 默认使用合成日线验证两个策略，不访问网络。上游数据源失败 2 次即停，勿反复重试。
- **央行官网在线核查**：`python scripts/pboc_bo_live_check.py`，真抓公告并断言解析锚点；上游失败会非零退出，不使用静默兜底。
- **单策略回测冒烟（走网络）**：`python -m app.quant.backtesting.runner --strategy <名> --start-date 20240101`，走 quant/data 级联取数，结果写 `backtest_results/`。

## 维护说明

新版持仓编辑器在保存时校验账户和持仓版本。报价变化不会造成冲突。升级前已打开的编辑器请刷新后重新打开。其他客户端先 GET `/api/positions/edit-data`，提交完整清单时原样带上 `revision`。若收到 409，请重新读取最新内容并核对差异，避免用旧清单覆盖其他窗口的更新。

量化实验室只统计本次取得行情并完成回测的标的。部分失败可在 `failed` 字段核对，全部失败时保留上次结果。日 K 筹码图按每日成交量估算，量化筹码分析另计换手衰减。

- **更新持仓**：访问维护模式 → 点「更新持仓」→ 输入代码/数量/成本价
- **添加 AI 报告**：在 `reports/` 下创建 `YYYYMMDD_ai_report.md`，页面自动识别
- **初始化持仓**：首次启动只自动建库建表，不再写入示例持仓；请通过维护模式手动录入真实持仓

## 已知事项

- Backtrader 在路由内加载。缺少依赖时对应回测返回 503，信号同源策略仍可使用。Zipline 和 vnpy 尚未接入回测数据源，不列入可选策略。
- 百度股市通 K 线接口已开启风控（403），K 线自动降级到腾讯财经前复权数据，行为透明无需配置
- 腾讯 fqkline 分钟参数已失效（param error），分钟数据（60m/30m/15m）走新浪 `CN_MarketDataService.getKLineData` 源，单次约 1023 根（60 分钟约 13 个月）
- 东方财富分钟数据在新版 akshare 中迁移到 `stock_zh_a_hist_min_em`，providers 已适配；东财对单 IP 有频率限制，触发后自动降级新浪源
- akshare 依赖 py_mini_racer（V8），其引擎池不支持并发初始化，多线程首次调用会直接 FATAL 崩溃进程——providers 中所有 akshare 调用统一经 `_AK_LOCK` 串行化
- `app/quant/backtesting/` 目录名与 PyPI 上的 `backtesting` 包同名，避免 `pip install backtesting` 到同一环境
- 数据库为单文件 SQLite（`data/`），适合个人单机使用，勿多进程并发写；`scripts/refresh.py` 首次运行会自动建库建表
