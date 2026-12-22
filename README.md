# AI Disclosure Lab：10-K 年报问答工具与评测

> **English summary.** A question-answering tool for US 10-K filings (SEC filing retrieval + gpt-5.4-mini), and a controlled evaluation of it on the 112 10-K questions of the FinanceBench open sample. Given the gold evidence page, the model answered 17 of 20 anchor questions correctly, but the tool retrieved the right material for only 10.7% of questions, so retrieval was the bottleneck. Four tagged versions, each changing one variable, raised the real-run retrieval hit rate to 26.8%. In a blind, paired evaluation on 40 held-out questions, accuracy rose from 12.5% to 30.0%, while the wrong-answer rate rose from 0% to 15.0%. Full report (Chinese, with English abstract): [docs/evaluation-report.md](docs/evaluation-report.md).

## 一句话

一个基于美国上市公司 10-K 年报的问答工具，以及围绕它做的一套完整评测：先用对照实验找到瓶颈，再一次只改一个变量，逐版本改进，最后用盲评验证。

## 主要结果

| 指标 | 改进前 | 改进后 | 说明 |
| --- | --- | --- | --- |
| 给对证据页时模型的正确率 | — | 17/20（85%） | 说明模型读得懂、算得对 |
| 空回答 | 31/336 | 0/336 | v0 → v1，112 题 × 3 轮 |
| 检索命中 | 12/112（10.7%） | 30/112（26.8%） | v1 → v2-final 真实运行 |
| 盲评正确率 | 5/40（12.5%） | 12/40（30.0%） | 考试组 40 题，配对盲评 |
| 盲评错答率 | 0/40（0%） | 6/40（15.0%） | 同上 |

**最重要的发现**：检索改进让模型从"不敢答"变成"敢答"，正确数明显增加（8 题变好、1 题变差），但也有 6 题从拒答变成了错答。错答分析显示，原因主要是取回的材料不完整，以及表格行发给模型时缺少表头。在金融场景，一个错的数字比一句"找不到"更危险，所以下一步的首要目标是降低错答率。

![检索命中从 12 题升到 27 题](docs/retrieval-bridge.png)

## 工具是做什么的

用户选择一家公司和一份 10-K 年报，工具从 SEC 网页版年报中切分段落、检索相关内容，交给 gpt-5.4-mini 作答，并给出原文出处。

## 评测怎么做的

- **数据**：FinanceBench 公开样本 150 题（数据提交 `cc39aeb4`）。工具只支持 10-K，评测范围为其中 112 道 10-K 题，其余 38 题记为覆盖缺口。
- **对照分组**：A 组只给问题（测模型记忆），B 组给标准证据页（测读和算的上限），E 组运行工具本身（测产品真实表现）。
- **人工评分**：正确 / 错误 / 拒答 / 存疑四个标签，评分规则在报告中列明。
- **纪律**：一次只改一个变量；练习组 35 题用于开发，考试组 77 题在改动冻结前不查看；词表和过滤规则先审核、冻结再测试；版本对比采用盲评；评分文件改动前后记录 SHA-256。

完整方法、结果、错误分析和局限见 [评测报告](docs/evaluation-report.md)。

## 版本记录

每个版本都打了 git 标签，可以直接对比代码改动。

| 版本 | 标签 | 改了什么 | 效果 |
| --- | --- | --- | --- |
| v0 | `v0-baseline` | 初始版本 | 31/336 次空回答 |
| v1 | `v1-fixes` | 检索词校验、截断重试、SEC 读取重试 | 空回答降为 0，准确率不变 |
| v2-a | `v2-normalize-a` | 同义词与词形归一化（61 条通用财报词表） | 检索命中 12 → 14，单独效果不显著 |
| v2-b | `v2-lengthnorm-a` | BM25 长度校正（默认参数） | 命中 → 18，短表格行不再输给长段落 |
| v2-c | `v2-filter-a` | 排除页眉页脚、附件目录、纯表头碎片 | 命中 → 19，原命中丢失 0 题 |
| v2-final | `v2-final` | 每题取回 15 段（原为 6 段） | 命中 → 27（重放）/ 30（真实运行） |

检索命中数为 112 道 10-K 题中，正确证据进入取回段落的题数。v2-a 至 v2-c 用 v1 第 1 轮的原搜索词重放测得，只测检索，不调用模型。

## 仓库结构

```text
├─ local-app/      网页后端与页面（serve.py）
├─ prototype/      SEC 年报下载、切段、过滤、检索，以及同义词表
├─ research/       作答调试、网页评测脚本、测试
├─ eval/           FinanceBench 评测脚本（A/B/E 分组、用量控制、选报映射）
├─ docs/           评测报告与图表
├─ results/        评测结果汇总（CSV）
├─ render.yaml     Render 部署配置
└─ .env.example    需要配置的环境变量（只有变量名）
```

## 快速开始

以下命令从仓库根目录执行，适用于 macOS 或 Linux。本地验证使用 Python 3.14。

**1. 安装依赖并创建本地配置**

```bash
python3 --version
python3 -m venv .venv
.venv/bin/python -m pip install -r eval/requirements.txt
cp -n .env.example eval/.env
```

仅运行本地预览和离线测试时，`eval/.env` 可以留空。进行真实评测前，在该文件中填写 `OPENAI_API_KEY` 和 `SEC_USER_AGENT`。后者使用项目名称和你能收信的地址，例如 `AI Disclosure Lab contact@example.com`（请换成自己的联系地址）。网页进程单独启动，从终端环境读取配置。

**2. 启动本地网页**

```bash
.venv/bin/python -B local-app/serve.py --port 8000
```

在浏览器打开 <http://127.0.0.1:8000/>。这个命令启动本地预览。使用实际的 SEC 搜索时，在终端环境设置 `SEC_USER_AGENT`。按 Ctrl+C 停止网页服务。

**3. 准备题库并运行离线测试**

```bash
.venv/bin/python -B eval/run.py prepare
PYTHONPATH=prototype:research:local-app:eval .venv/bin/python -B -m unittest test_edgar_retry test_search_passages test_answer_truncation test_keyword_validation test_passage_filter test_basic_auth
.venv/bin/python -B eval/check_offline.py
.venv/bin/python -B eval/run.py dry-run
```

`prepare` 会下载固定版本的公开题库和分词词表。后三条是本地检查，均无需 API key。

**4. 运行真实评测（需要 API key）**

```bash
.venv/bin/python -B eval/run.py pilot
.venv/bin/python -B eval/run.py report
```

先试跑五道题并查看用量。确认后再运行全量（需要 API key）：

```bash
.venv/bin/python -B eval/run.py full --confirm-full
```

评测记录保存在 `eval/runs/`。中断后重复同一条命令可继续。

需要的环境变量见 `.env.example`：

- `OPENAI_API_KEY`：OpenAI API 密钥
- `SEC_USER_AGENT`：SEC 要求的联系信息（访问 EDGAR 时必须提供）
- `BASIC_AUTH_USERNAME`、`BASIC_AUTH_PASSWORD`：网页公开部署时的访问账号，本地模式可不设

## 在线演示

工具部署在 Render 上。为了控制 API 用量，网页设置了访问账号，如需试用请联系作者。

## 数据与许可

- 代码采用 MIT 许可，见 [LICENSE](LICENSE)。
- 评测数据来自 [FinanceBench](https://github.com/patronus-ai/financebench)（Patronus AI），许可为 CC BY-NC 4.0。本仓库不包含其原始 PDF 和完整题库，请从原始仓库下载，并使用数据提交 `cc39aeb4`。`research/evaluation-cases.json` 中引用的少量题目同样来自 FinanceBench。
- SEC 年报为公开文件，运行时从 EDGAR 下载，本仓库不附带缓存。

## 局限

样本小（考试组 40 题），只有一名评分者，只覆盖 10-K，最终版本只运行了一轮。数字的方向可信，具体幅度需要更大样本确认。详见报告"局限"一节。 评测脚本按年份查询并按申报编号核对年报。112 道 10-K 题中，有 26 题的年报未出现在网页默认列表，按报告期结束年份筛选后均可选到，详见评测报告。

## 分工

- **我**：提出工具需求，设计评测问题和分组，制定评分规则，完成全部人工评分，审核同义词表和过滤规则，决定每一步改什么、是否保留。
- **Codex（AI 编程助手）**：按需求编写和修改代码，运行评测脚本，生成统计表。
- **Claude（AI 助手）**：协助设计评测流程、解读结果，完善发给 Codex 的指令，起草评测报告。
