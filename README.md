# MiniCPM 投标响应表 Agent

面向软件与信息化投标编制的研究项目。目标是导入招标文件和企业产品资料，编制带出处的技术响应表，支持补件重核、人工确认及可编辑原表导出。

**当前为研究与评测阶段。仓库包含样本、解析与推理脚本、原始评测结果、研究报告和开发路线图；前端、应用后端、Agent补件流程及Word导出尚未实现。** 路线图中的工作日为估算，并非已完成进度。

## 从这里开始

| 内容 | 文件 |
| --- | --- |
| 开发路线图 | [HTML](outputs/01a1aa44-9102-79b0-9f1a-f4a2b2d978cb/投标响应表Agent开发路线图.html) · [结构化计划](research/product/roadmap.v0.1.json) |
| 产品定位与竞品证据 | [报告](outputs/01a1aa44-9102-79b0-9f1a-f4a2b2d978cb/投标产品定位-证据与切口选择.html) · [证据数据](research/product/positioning_evidence.json) |
| 专用OCR补测 | [报告](outputs/01a1aa44-9102-79b0-9f1a-f4a2b2d978cb/MiniCPM-OCR补测对比报告.html) · [对比数据](research/ocr/comparison.json) |
| 标准样本与评测工作表 | [Excel](outputs/01a1aa44-9102-79b0-9f1a-f4a2b2d978cb/投标标准样本与模型评测.xlsx) |
| 标准记录及固定评测题 | [样本](research/data/standard_samples.v0.1.json) · [44题评测集](research/data/benchmark.v0.1.json) |
| 公开标书来源 | [来源、下载地址与哈希](research/sources/sources.json) |

HTML报告需在克隆仓库后用浏览器打开；GitHub文件页主要显示源码。报告中的部分运行路径保留了原实验机器的绝对路径，用于记录当时环境。

## 已有实验与限制

- 两份公开标书共181页；标准记录492条，包含业务条款组和原编号技术条目，不能等同于全部原子义务。
- MiniCPM-OCR 1.0 F16已处理181页、1813个区域，其中63个表格区域。
- 固定条款题：原生文本接MiniCPM5-2B为27/30；专用OCR输出接同一2B模型为26/30。
- OCR后合成材料核对题为1/4，主体角色、型号、条件与缺失材料的判断仍需改进。
- 全文自动抽取121条候选中，59条短摘能在至少一个声明页定位。候选需要来源绑定与人工复核，不能直接作为已核验的投标响应。

上述为2026年11月5日保存的特定样本、模型和运行配置结果。材料题使用合成资料；未验证真实用户节时效果、付费需求或独立商业定位。两份标书均已用于调试，不能作为未见测试集。

## 目录

```text
research/sources/       公开标书PDF及来源
research/data/          标准样本、固定评测集、冻结清单与初轮汇总
research/scripts/       样本构建、模型下载、OCR、评测与报告脚本
research/runs/          各模型评测的提示、原始输出和运行记录
research/ocr/           专用OCR配置、逐页结果、全文、对比及来源核查
research/product/       产品研究证据与路线图JSON
outputs/               HTML报告和Excel工作表
```

## 查看与复核

无需运行模型即可查看已保存结果。使用Python启动本地文件服务：

```sh
python3 -m http.server 8000 --bind 127.0.0.1
```

在浏览器进入 `http://127.0.0.1:8000/outputs/`，打开报告目录。路线图可由已有JSON式数据定义重新生成：

```sh
python3 research/scripts/build_roadmap.py
```

推理实验依赖Apple Silicon上的MLX，或本地llama.cpp服务，以及专用OCR SDK与版面模型。版本、模型修订和SHA256见 [OCR运行来源记录](research/ocr/runtime_provenance.json)、[环境快照](research/ocr/environment.freeze.txt)和[配置](research/ocr/effective_config.json)。模型下载脚本位于 `research/scripts/download_*.py`，运行前需检查脚本中的输出目录和固定修订；下载权重不会随仓库上传。

`ocr_staged.py` 提供 `layout`、`prepare`、`infer` 三个阶段；`run_benchmark.py` 与 `run_ocr_benchmark.py` 保存提示、模型原始输出和评分。已有运行记录是历史证据；重新实验应使用新的运行名称，保留冻结输入。当前尚未提供一键安装或跨平台运行保证。

## 上传范围

保留逐页OCR文本、区域JSON、模型输出和实验配置。模型权重、本地运行环境、Node依赖、页面渲染与裁切缓存、工作表检查转储不纳入Git。公开标书及模型、第三方文档的权利归各自权利人；本仓库未为这些第三方材料另行授予许可。
