# FinanceBench 复测

在项目的 `eval/` 目录运行。当前只准备了数据和离线检查。五题试跑与全量运行均需手动启动。评测代码只在单独的 Python 进程里运行。

## 本地准备

本机已建好虚拟环境、锁定题库并缓存 84 份 PDF。在新环境中使用 Python 3.11 以上版本和 macOS 或 Linux，进入 `eval/` 后执行以下命令。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -B run.py prepare --pdfs
```

`prepare` 使用 GitHub 公开文件和 tiktoken 官方词表。省略 `--pdfs` 时只下载元数据和词表，C 组再按需取 PDF。数据源为 [FinanceBench 固定提交](https://github.com/patronus-ai/financebench/tree/cc39aeb4afdf33909ee1412188bf89035950c2eb)，题目和文档信息按 doc_name 连接。下载后对照 Git 树验证 blob 哈希。题库保留标准答案、证据摘录、数据集原始页码与证据整页原文。页码沿用原值，不把 PDF 页序、纸面印刷页和 SEC HTML 片段编号互相替代。

```bash
.venv/bin/python -B run.py dry-run
.venv/bin/python -B check_offline.py
```

两个命令均阻断网络连接。前者核对题库、显示五题预览和本地长度估计、输出评分表。后者用合成的 SEC 与模型响应在临时目录演练五题，检查真实后端路由、提示词、断点、限额、UTC 换日、退避、上下文检查和人工备注保护。模拟数据不会写入正式账本。无模型调用，估算长度无法替代实际 usage。

## 试跑、确认和续跑

在本目录的 `.env` 中，将密钥填在 `OPENAI_API_KEY=` 后面并保存。已有的非空环境变量优先。仅 pilot 和 full 会读取密钥。请勿分享密钥或将它写入命令行。`.env` 和 `runs/` 已由 Git 忽略。可在同一文件另起一行填写 SEC_USER_AGENT=项目名 联系邮箱，或在终端设置 `SEC_USER_AGENT` 为项目名及真实联系邮箱，供原工具向 SEC 发请求。以下示例适用于 macOS zsh。

```bash
read 'SEC_USER_AGENT?SEC 项目名和联系邮箱: '
export SEC_USER_AGENT
export DAILY_TOKEN_QUOTA=2500000
.venv/bin/python -B run.py pilot
.venv/bin/python -B run.py report
```

**pilot 会产生真实请求**。固定取分层顺序中前 5 道 10-K，校验覆盖三种题型。E 每题三轮，B 和 A 各一轮。E 每轮可能有关键词生成与回答两次请求，也可能直接返回。report 根据成功试跑的 usage 展示各组单次请求平均量、按每题每轮用量外推的总量和所需额度日。E 按 112 道可能适用的题估算，实际取决于匹配、模型调用次数和材料长度。各组天数独立向上取整，无法直接相加作为准确工期。

**查看真实试跑结果、费用与选报情况，确认后才执行全量**。全量会复用试跑已完成的题。缺少同版本五题记录或明确确认参数时拒绝全量。

```bash
.venv/bin/python -B run.py full --confirm-full
```

随时按 Ctrl+C 中断。恢复时原样重复同一命令。E → B → A → C 按组执行。固定种子 20260317，每种题型各 50 题，组内随机，30 批每批 5 题按 2/2/1 轮换。E 的覆盖缺口会改变实际可答样本比例。试跑与全量共用账本，同一版本下按题号、组别、轮次跳过已完成项，E 的关键词和回答也分别保存，防止中断后重复调用已落盘阶段。遇到无法确认服务端是否完成的外部中断时，保留预留用量，恢复可能重发该未落盘阶段。只有一个进程能写账本。

C 默认关闭。若确定要跑，先自行提供一个 UTF-8 文件，每行一个题库原始 ID，共 30–50 个不同 ID，保持该文件固定。全量和续跑都加同一个参数。

```bash
.venv/bin/python -B run.py full --confirm-full --c-ids chosen.txt
.venv/bin/python -B run.py report --c-ids chosen.txt
```

## 各组输入和网页路径

- E 模拟用户已选对文件。只按 `filings.json` 中事先核对的公司 CIK、表单、PDF 封面期末日期和已知 SEC 文件编号，在网页原有的 /companies 和 /filings 列表中核对唯一对应项，再将选报参数、原题和空检索词送到原 /ask。没有基于题目猜公司或选择相近文件的步骤。财年和期末年份各自保留，例如强生 FY2022 期末是 2023-01-01。公司改名时以 CIK 识别。人工映射仍需实际列表核对。工具不支持 10-Q、8-K、Earnings，或列表没有唯一匹配时记录 coverage_gap，按题号去重，独立于人工判定。网络异常保留进度后停止，不算覆盖缺口。
- 网页差异限于评测驱动与观测。运行的是当前工作区的 `local-app/serve.py` 和依赖，非 Render 远程实例。用内存中的 GET/POST 请求调用原处理器，省去浏览器、网络监听和试用登录。SEC 仍用原客户端，补充 429/5xx 退避。模型传输层固定快照、关闭自动截断、记录请求和响应；原检索词生成、检索参数、提示词、规则分支和最终网页答复都沿用原实现。E 读取所选 SEC HTML，FinanceBench 为 PDF，版式、页面位置及文件内容可能不同。对缺失印刷页码保留 null 和原片段链接。E 不使用标准答案、证据页或 PDF 全文。D 已合并进 E。
- B 使用题库提供的全部证据整页文本，相同文档同页去重。A 只发送原题。C 按 PDF 页序拼接 pypdf 提取的全文，不做 OCR；空文本页或超长会显式记录 skipped 和原因。B、C 先放材料，最后统一追加 `Answer this question: {question}`。A 仅有这行。三个组都不传参考答案。C 只对指定子集运行一次。
- 当前工具使用 Responses API，检查到的请求没有 web_search、file_search 或其他托管工具。评测拒绝新增工具参数，记录 hosted_tools。未调用 Evals 或微调接口。

## 参数与额度

[官方模型页](https://developers.openai.com/api/docs/models/gpt-5.4-mini)列出快照 `gpt-5.4-mini-2026-03-17`、400,000 上下文和 none/low/medium/high/xhigh 推理档位。固定 reasoning.effort=none，不传 temperature 或 top_p。E 沿用原关键词 60、回答 400 的输出上限，A/B/C 为 400。显式 store=false、truncation=disabled。完整请求体及模型原始输出按请求记录。[Responses 参数](https://developers.openai.com/api/reference/resources/responses/methods/create) · [推理用量定义](https://developers.openai.com/api/docs/guides/reasoning)

DAILY_TOKEN_QUOTA 默认 2,500,000，80% 为 2,000,000。按 UTC 日期记录。每次请求前先用 o200k_base 检查上下文，再按文本 UTF-8 字节数、512 个封装余量和最大输出做保守预留。超过日上限时停止并提示“请在 UTC 0 点后继续”。单个请求预留超过一整日上限时单独提示。成功后以 usage.total_tokens 核销，等于 input_tokens + output_tokens，推理 token 已包含在 output_tokens 内，并单列在 output_tokens_details.reasoning_tokens 中。跨日请求按两天保守记账。每次 429/5xx 重试前重新检查额度，最多六次尝试，间隔 1、2、4、8、16 秒。无 usage 的失败或中断保留当日预留。仅统计本机同一账本，无法看到其他程序、其他机器和账户实际免费余额。不要删除或并行复制账本。

## 结果文件

- `data/schedule.jsonl` 是带批次、原始证据和文档元数据的完整清单。原件在 `pdfs/`。
- `runs/requests.jsonl` 在首个正式事件时产生。reserve、response、error、selection、result 逐条追加并同步到磁盘。用版本、题号、组别、轮次和 request_id 关联。response 包含完整 payload、原始输出、检索片段、文件名、页码、usage、耗时和 UTC 时间。result 保留网页实际输出与引用。出现 incomplete、backend_error、skipped 时在账本查详情，不自动计入答错。
- `runs/<版本>/manifest.json` 固定源文件摘要、种子和模型。评测或网页源码变化会创建独立版本，日额度仍共享。精确复现需要保留对应代码及数据，SEC 列表和模型输出本身可能变化。
- 同目录的 `selection.csv` 每题每轮一行，提供目标公司、财年、期末、实际公司、CIK、表单、期末、编号、SEC 链接、PDF 链接、格式和状态。可筛选 completed 抽查 10 个不同题号。`gaps.csv` 是按题去重的覆盖缺口。首次离线只有文档类型可确认，尚未连接 SEC 的条目标记 pending。
- `E-1.csv`、`E-2.csv`、`E-3.csv`、`B-1.csv`、`A-1.csv` 和可选的 `C-1.csv` 每个文件都是用户指定的九列。按原始题号关联，未运行或无回答时模型回答留空，查 selection.csv 和账本区分原因。后三列留给人工，重新导出按题号保留。导入电子表格时将文本列设为文本，避免工具自动转为日期或公式。评测过程中请勿同时编辑 CSV。
