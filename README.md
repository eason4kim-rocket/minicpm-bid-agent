# MiniCPM 投标响应表 Agent

面向软件与信息化投标编制的**纯本地、证据驱动型 Agent 工作台**。导入招标文件（PDF）与企业产品/资质资料（Word / PDF / TXT / JSON），逐条提取要求并绑定招标原件红框坐标，核对缺材料与型号/主体/参数冲突，支持补件触发**局部重核**、人工门禁确认及按招标原表字段导出可编辑 Word（`.docx`）与审计台账（`.xlsx`）。

**当前已完成 M0–M4 核心可运行版本（位于 `app/`）及本地 `MiniCPM-OCR 1.0` + `MiniCPM5-15B-A2.5B` 实机联调与 44 题对比评测。** 真实客户试用与商业付费需求（M5）仍待验证；内置演示企业资料明确标注为合成资料，不代表真实企业资质。

---

## 参赛背景

本项目为 OpenBMB 发起的 **MiniCPM 火种计划 S2** 准备，活动主题为“MiniCPM × Agent，下一步你来造！”（[官方 S2 页面](https://openbmb.cn/spark-program)）。

选题从已有 [ClaimLedger](https://github.com/eason4kim-rocket/ClaimLedger) 的证据核对与交付门禁思路延伸到高责任投标响应表：

> **读标书（OCR/版面定位） → 提取要求并绑定原文坐标 → 匹配企业资料与规则校验 → 发现缺口/冲突 → 补件局部重核 → 人工确认门禁 → 按已知模板字段导出可编辑 Word**

核心设计原则：**绝不乱编承诺**——模型只依据已核验的企业事实起草响应，缺材料、旧型号混入、关联公司主体不符、照抄招标原文或草稿型号漂移均由确定性规则与门禁拦截；修改补件仅重算受影响行，响应内容或任一证据字段变化都会使旧确认自动失效转待复核，无关人工编辑完整保留。

---

## 快速运行（3 步本地启动）

### 第 1 步：安装 Python 依赖（Python 3.11+）

```sh
git clone https://github.com/eason4kim-rocket/minicpm-bid-agent.git
cd minicpm-bid-agent
pip install -e ./app
```

### 第 2 步：（推荐）启动本地 `MiniCPM5-15B-A2.5B` 推理服务

在 24GB 内存 Mac（Apple Silicon）上，`MiniCPM5-15B-A2.5B-Q4_K_M.gguf`（8.49 GiB，激活参数 2.5B）实测提示词约 **382 tok/s**、生成约 **36 tok/s**。

从 [Hugging Face](https://huggingface.co/openbmb/MiniCPM5-15B-A2.5B-GGUF) 或 [ModelScope](https://modelscope.cn/models/OpenBMB/MiniCPM5-15B-A2.5B-GGUF) 下载 `MiniCPM5-15B-A2.5B-Q4_K_M.gguf` 至 `research/models/minicpm5-15b-a2.5b-gguf/`，再启动 `llama-server`（需 `llama.cpp >= b12847`）：

```sh
llama-server \
  -m research/models/minicpm5-15b-a2.5b-gguf/MiniCPM5-15B-A2.5B-Q4_K_M.gguf \
  --host 127.0.0.1 --port 18849 --alias MiniCPM5-15B-A2.5B \
  -ngl 99 -fa on --min-p 0 -c 16384 --jinja
```

> 若暂不下载权重，工作台仍可直接运行（自动使用仓库内 181 页 `MiniCPM-OCR 1.0` 缓存 + 确定性规则引擎，界面右上角会如实标注当前运行模式，绝不伪造模型调用）。

### 第 3 步：启动本地工作台并体验

```sh
PYTHONPATH=app/src python3 -m bid_agent.server
```

浏览器打开 **`http://127.0.0.1:8790`**，即可体验：
1. **上传电子文本型招标书 `.pdf` 与企业资料（`.docx/.pdf/.txt`）**，或一键打开内置公开标书案例（**河南 6 列核心演示 9 条 / 河南全量 89 条 / 陕西 8 列跨模板回归**）；自定义扫描页当前只标记为待 OCR，不会执行在线识别；
2. 点击任意要求查看**真实招标 PDF 红框裁图**（区分 PDF 页序与印刷页码）、企业匹配事实、规则告警与「AI 重写草稿」；
3. 点击 **「+ 补件重核」** 依次导入内置补件 1/2/3 或上传自定义 `.docx/.pdf/.txt`，观察 Agent **仅重算受影响行、保留无关人工编辑、响应或证据更新自动失效旧确认**；
4. 确认所有条目解锁交付门禁，按两种已知模板结构化生成可在 Word/WPS 中继续编辑的 **`.docx`**（河南 6 列合并表头 `HN-F02` / 陕西 8 列横向 `SX-F01`）、**审计台账 `.xlsx`** 与 **待补材料清单 `.md`**。

运行自动化端到端与正确性回归测试（覆盖 M1–M4 核心验收、PDF/DOCX 上传闭环、确认快照、数值缺证据、原文短摘、截断警示和补件原件哈希）：

```sh
PYTHONPATH=app/src pytest -v app/tests/test_m1_m4_e2e.py
```

---

## 模型与 Agent 如何分工

| 层级 | 负责组件 | 职责边界 | 状态 |
| --- | --- | --- | --- |
| **专用 OCR 与版面定位** | `MiniCPM-OCR 1.0 F16` + `PP-DocLayoutV3`（电子 PDF 同步支持 `PyMuPDF` 坐标切片） | 识别扫描页、区域 `bbox` 坐标与表格结构，保留原文与 `l/1` 疑似误识警示 | 181 页全量实测 + 在线裁图已落地 |
| **语义抽取与 grounded 起草** | **`MiniCPM5-15B-A2.5B` (Q4_K_M)**（兼容 `MiniCPM5-2B`） | 从自由文本/Word/PDF 补件中结构化抽取企业事实，基于已核验事实起草非照抄响应 | 已在 24GB Mac 实机接入并通过 44 题评测 |
| **确定性规则与防幻觉校验** | `app/src/bid_agent/rules.py` | 来源片段 ID 校验、印刷页码分离、型号/主体/年限/四件套校验、数值缺证据拦截、防照抄（≥85% 拦截）、**草稿型号漂移拦截** | 已落地并通过自动化测试 |
| **持久化 Agent 状态机** | `app/src/bid_agent/agent.py` + SQLite WAL | 缺口分诊、补件依赖追踪与**局部重核**、响应与完整证据快照失效检查、导出门禁 | 已落地 |
| **已知模板结构化导出** | `app/src/bid_agent/exporters.py` | 河南 6 列合并表头 `HN-F02` & 陕西 8 列横向 `SX-F01` 可编辑 `.docx`、审计台账 `.xlsx`、SHA-256 清单；非任意原表解析或逐像素复刻 | 结构已落地，视觉验收待做 |

---

## 冻结 44 题实测对比：`MiniCPM5-2B` vs `MiniCPM5-15B-A2.5B`

使用完全相同的冻结 44 题评测集（[benchmark.v0.1.json](research/data/benchmark.v0.1.json)）、完全相同的 `MiniCPM-OCR 1.0 F16` 识别文本输入（不含原 PDF 文本层）与同一严格评分脚本，对比两代本地模型：

| 评测维度 | 题数 | `MiniCPM5-2B` (BF16) | **`MiniCPM5-15B-A2.5B` (Q4_K_M)** | 变化与工程启示 |
| --- | --- | --- | --- | --- |
| **固定条款 QA (`text_qa`)** | 30 | `26/30`（字段 `60/65`；中位 `2.51s`） | **`29/30`**（字段 **`64/65`**；中位 **`2.48s`**） | 准确区分 36 个月基础维护与 6 年 3 分加分质保（`HN-Q09`），延迟反而更低 |
| **合成材料核对 (`evidence_decision`)** | 4 | `1/4`（字段 `2/5`） | **`4/4` 全对**（字段 **`5/5`**；中位 `2.45s`） | **25% → 100%**，主体角色、型号与缺件组合全判断准确 |
| **视觉页题 (`vision_qa`, OCR 后)** | 4 | `3/4`（字段 `10/11`） | **`3/4`**（字段 `10/11`） | 与 2B 持平；仅 `SX-V01` 将印刷第 95 页误答为 PDF 第 97 页 |
| **条款抽取 (`requirement_extraction`)** | 6 | 输出 26 条（OCR 原文命中 `26/26`，单一 JSON `2/6`） | 输出 **35 条**（OCR 命中 **`33/35`**，单一 JSON **`6/6`**） | 输出条目数增加，JSON 更稳定；未做 gold 条款语义匹配，**不据此宣称召回率或覆盖率提升** |
| **38 道客观题总准确度** | 38 | `30/38`（78.9%，字段 `72/81`） | **`36/38`（94.7%，字段 `79/81`）** | **+15.8% 跃升** |
| **44 题单一合法 JSON 率** | 44 | `31/44`（70.5%） | **`44/44`（100%）** | 零解析报错 |

> **诚实的工程发现（为何仍必须由 Agent 规则与门禁兜底）**：
> 1. 无外层 JSON Schema 语法强制时，`MiniCPM5-15B-A2.5B` 直接输出了扁平的业务字段 JSON，省略了外层 `{"result": ..., "source_pages": [...]}` 包装（因此严格接口项 `integration_pass` 为 `0/38`）；同时在 `SX-V01` 仍混淆了印刷页码 95 与 PDF 页序 97，且在实机起草中偶发型号字符漂移（如将 `XH-YB-V3.2` 简写为 `XH-YB-V2`）。
> 2. 这直接验证了本项目的核心架构价值：**由 `MiniCPM-OCR` 与 `MiniCPM5-15B-A2.5B` 负责识别、抽取与业务判断，而页码出处绑定、四件套查漏、防照抄与型号防漂移必须由程序确定性规则 + 持久化状态机 + 人工门禁刚性兜底。**

完整原始输出与对比数据见 [comparison_vs_2b.json](research/runs/minicpm-ocr-f16-plus-minicpm5-15b-a2.5b-q4/comparison_vs_2b.json) 与 [results.jsonl](research/runs/minicpm-ocr-f16-plus-minicpm5-15b-a2.5b-q4/results.jsonl)。

---

## 目录结构

```text
app/                    可运行本地应用（FastAPI 后端、规则引擎、Agent 状态机、Word/Excel 导出、单文件离线 UI 与测试）
research/sources/       两份公开招标书 PDF 及来源哈希（共 181 页）
research/data/          492 条标准样本、44 题冻结评测集与基线汇总
research/ocr/           MiniCPM-OCR 1.0 全量逐页结果、对比与误差观察记录
research/runs/          各模型（V4.7-1B / 5-2B / 5-15B-A2.5B）原始提示与评测输出
research/scripts/       样本构建、OCR 流水线与基准评测脚本
research/product/       竞品定位证据与开发路线图 JSON
outputs/                前期研究 HTML 报告与 Excel 工作表
```

## 查看历史研究报告

```sh
python3 -m http.server 8000 --bind 127.0.0.1
```

访问 `http://127.0.0.1:8000/outputs/` 即可浏览历史 HTML 报告（路线图、竞品定位、OCR 补测对比与两份标书 OCR 全文）。

## 范围与局限声明

- 两份公开招标书（河南软件、陕西设备）已用于基准与工作台开发，不能作为未见测试集。
- 自定义上传电子 PDF 使用 PyMuPDF 文本块与确定性条款切分；扫描页尚未接入应用内实时 OCR。上传项目默认最多解析 45 条要求，本地模型单轮最多接收 30 个要求编号及企业正文前 4000 字，达到限制时会在 Agent 时间线明确警示，结果不得视为完整条款清单。
- Word 导出是对河南、陕西两种已知模板的字段、列序与表头结构化复建；尚未完成 Word/WPS 实际渲染、长表分页及任意原表视觉保真验收。
- 内置企业产品白皮书、业绩与质保承诺函均为明确标注的**合成演示资料**，不得冒充真实资质。
- 本仓库不上传模型权重（`*.gguf` / `*.safetensors`）、本地运行时数据库（`app/.runtime/`）及缓存；公开标书与第三方模型权利归各自权利人所有。
