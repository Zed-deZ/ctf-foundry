# CTF Foundry 技术报告

这份中文报告按 2026 年 12 月 28 日的工作区实现整理，覆盖 env-v1 题包合成、独立评测和下游监督微调采样。完整报告为 [CTF-Foundry-Technical-Report.pdf](CTF-Foundry-Technical-Report.pdf)。

| 页码 | 内容 | 可编辑图稿 |
| --- | --- | --- |
| 1 | 摘要与四角色框架总览 | [图 1](figures/01-overview.svg) |
| 2 | 题包目录和公开环境的构建 | [图 2](figures/02-package.svg) |
| 3 | 四个角色的输入输出、六项检查与版本选择 | [图 3](figures/03-review.svg) |
| 4 | 独立采样、会话重建与数据划分 | [图 4](figures/04-sampling.svg) |
| 5 | 两批任务的评审、冻结和盲解统计 | [图 5](figures/05-results.svg) |

[五张图的矢量合订版](CTF-Foundry-Figures.pdf) 按图号排列，每页一图。每张图另附 SVG、PDF、PNG 三种格式。SVG 保留文字对象，使用 Noto Sans CJK SC 和 DejaVu Sans Mono。PDF 嵌入字体，可直接用于论文。PNG 宽 3600 像素，适合插入汇报材料。

## 依据与口径

- 合成和评测依据工作区中的 `scripts/synth_env.py`、`scripts/evolution.py`、`contracts/PACKAGE.md`、`foundry/challenge.py` 和 `foundry/session.py`。下游依据 `scripts/sft_sample.py`、`scripts/sft_engine.py`、`scripts/sft_export.py` 和 `scripts/sft_verify.py`。文中的调用次数是实现默认值或所述批次的计划值。
- 统计采用数字取证与综合任务两个已结束批次。每批计划和结果均含 167 个题号，题号集合完全相符，两批没有重复题号。统计按文件内容计数，目录名末尾的数字不作为样本量。
- “完成过评审”指至少有一个已评审候选。“触发过演化”指至少一次演化决策。按题号计为 137/242，按候选版本计为 174/447。复核计 22 次，不作为新的候选版本。
- 冻结后独立盲解的通过率为 141/220。最后评审的轮次和最终采用的版本轮次分别见 `last_round` 和 `selected_round`。达到上限的两题均从第 3 轮选回了第 0 轮的版本。
- 独立采样计划从历次合成的 635 道去重题目中选取 30 题。该计划的 17、12、1 三项计数描述其源题包的历史盲解状态。本文没有使用在途批次的增量结果。
- [汇总数据与输入文件指纹](data/summary.json) 仅含统计量、来源批次和摘要值。没有打包原始题包、会话、密钥或私有答案。
- 论文版式和绘图参考 Xiaomi LLM-Core 的 [MiMo-V2.6 技术报告](https://arxiv.org/pdf/2610.11959#page=11) 第 9、11 页。所有图形和数值均来自本项目。

## 源文件

[report.tex](report.tex) 是可编辑正文。使用 TeX Live、XeLaTeX、xeCJK、XCharter、TeX Gyre Heros、Noto CJK 和 DejaVu Sans Mono 编排。在本目录运行 `sh src/build.sh` 即可从随附的矢量图重新排版，无需在合成仓库内执行命令。

[src/overview.py](src/overview.py) 定义图 1 的线稿、图标和配色。[src/figures.py](src/figures.py) 复用这些图形元素，统一生成五张图。图 5 的数量和占比均从随附的统计摘要计算。[src/render.py](src/render.py) 用 librsvg 与 Cairo 生成矢量 PDF 和 PNG。本机可执行 `sh src/build.sh --redraw` 重新绘制全部图形，渲染环境为 Python 3.8、PyGObject、PyCairo 和 librsvg。直接手改 SVG 后，只运行渲染脚本和排版脚本即可保留改动。更新图稿后，运行 `pdfunite figures/0[1-5]-*.pdf CTF-Foundry-Figures.pdf` 可刷新纯图版。

[统计脚本](src/measure.py) 可在本工作区原目录结构下复算。它只读打开两个已结束批次的计划与结果以及下游试点计划，写入报告目录下的统计摘要。默认排版过程无需执行此脚本。
