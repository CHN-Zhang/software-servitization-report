# Mandol 超长记忆增强

中国科学院大学 · 面向对象程序设计课程大作业 · 方向 2.3 · 张高翔 2024K8009915030

**[实验报告（PDF）](Mandol-Submission/report/Mandol.pdf) · [答辩幻灯片（PPTX）](Mandol-Submission/presentation/Mandol.pptx) · [完整提交目录](Mandol-Submission/) · [专项测试记录](Mandol-Submission/verification/test.log)**

长期对话中，同一条配置可能被反复确认，也可能随时间发生变化。比如生产环境的连接池上限从 100 调到 200 后，系统既要能回答当前值，也要能查到调整前的值。我在 [Mandol](https://github.com/AgentCombo/Mandol) 的分层记忆构建流程中，分别处理了三个问题。

- **如何保留历史版本**　将事实绑定到原文证据，按对象、环境和日期组织版本，区分已生效配置和未来计划。
- **如何减少重复记忆**　通过统一策略接口替换合并算法。新记录需要与组内每条记录兼容，持续写入时优先复查受新记录影响的候选。
- **如何限制常驻正文**　按需启用冷热分层，比较 LRU、LFU 和临界重构在不同访问模式下的表现。

## 实验结果

三组实验使用合成数据，分别验证问答、合并和连续访问。各行的对照条件不同。

| 实验 | 对照方法 | 改进方法 | 主要结果与代价 |
| --- | --- | --- | --- |
| A · 配置问答 | 原版摘要 | 混合事实抽取，提供 L1 和 L2 证据 | 480 个字段中答对数从 226 增至 357，准确率从 47.08% 提高到 74.38%。逻辑 Token 增加 52.7% |
| B · 摘要合并 | 原版开启去重 | 混合策略 | 120 对摘要中，误合并从 40 对降至 0 对，漏合并从 0 对增至 10 对 |
| C · 连续写入 | 普通混合 | 自适应混合 | 稳定热点下关闭分层，容量参数为 4,096 字符，模型复核从 860 次降至 122 次 |
| C · 热层容量 | 原版 L1 与 BM25 | 自适应混合与 LFU | 稳定热点下热层正文峰值从 53,498 降至 4,096 字符，读取 P95 从 1.41 ms 升至 75.37 ms |

冷层仍需保存正文和索引，热层字符数的下降不能直接折算为总存储节省。实验条件、失败案例和消融结果见[报告第四章](Mandol-Submission/report/Mandol.pdf#page=21)。

## 快速复核

从仓库根目录进入 `Mandol-Submission`。这一步只使用 Python 3.12 标准库，直接核对已有得分和统计表，无需联网、安装项目依赖或配置密钥。

```powershell
cd Mandol-Submission
python reproduce.py verify
```

后续命令均在 `Mandol-Submission` 目录中执行。请保留 Python 默认的断言检查。

复核脚本用汇总表中的两位小数计算 P95 倍率，显示 53.45。报告第 4.4 节使用原始读取记录计算，75.3688 ÷ 1.4144 约为 53.3。两种结果的差异来自舍入顺序。

## 本地测试和离线重放

以下命令使用 Windows PowerShell、Git 与 64 位 Python 3.12。依赖清单来自测试环境 Python 3.12.14，首次安装需要软件源。无需激活虚拟环境。

```powershell
py -3.12 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt
& $py reproduce.py test
& $py reproduce.py short
& $py reproduce.py long
& $py reproduce.py ablate
```

| 入口 | 检查范围 | 预期结果 |
| --- | --- | --- |
| test | 事实流水线、合并流程、扩展策略和自适应合并 | 53 项专项测试通过 |
| short | 12 组合成数据，含原版隔离进程 | 输出 Offline fixture only |
| long | 稳定热点、6 批写入、7 种配置 | 7 次运行、336 次读取 |
| ablate | 临时解压实验 C，复用模型响应 | 8 行统计与原表一致 |

短、长离线试跑仅验证执行流程。长实验结果写入已忽略的 mandol-coursework/results/。如需再次从头试跑，请在干净副本中运行。ablate 在临时目录重放，不覆盖已提交的表格。

## 正式实验与数据

正式实验使用合成输入，种子为 20270117，模型为 qwen3.8-flash。原始记录保存在 [run-AB.zip](Mandol-Submission/verification/run-AB.zip) 与 [run-C.zip](Mandol-Submission/verification/run-C.zip)，包括输入、调用响应、运行配置和指标。压缩包内部保留相对于 `Mandol-Submission/`的路径。复核不需要手动解压。若要检查旧记录，请解压到独立目录，防止缓存影响复跑。

只有显式追加 `--api` 才会启动远程实验。以下操作会产生模型费用。请先核对脚本中的服务地址，在当前会话安全配置 DASHSCOPE_API_KEY，勿将密钥写入仓库。使用干净副本以免已有缓存影响结果。

```powershell
& $py reproduce.py short --api
& $py reproduce.py long --api
```

两条命令分别运行 120 组短实验和 42 组长实验。服务版本和运行环境可能改变答案与延迟。表格中的逻辑调用量不能直接折算为实际账单。

## 目录与版本

| 路径 | 用途 |
| --- | --- |
| [Mandol/src/mandol/auto_builder](Mandol-Submission/Mandol/src/mandol/auto_builder) | 分层构建、事实抽取、合并策略、增量索引和缓存 |
| [Mandol/tests](Mandol-Submission/Mandol/tests) | 项目测试，报告使用其中四个文件 |
| [Mandol/examples](Mandol-Submission/Mandol/examples) | 示例与探索性原型，部分示例另需模型或服务 |
| [mandol-coursework](Mandol-Submission/mandol-coursework) | 第 1.4 节统计的五个实验脚本及依赖 bench_long.py、run_pipeline38.py |
| [verification](Mandol-Submission/verification) | 逐组得分、汇总表、原始记录与复核脚本 |
| [baseline/pack](Mandol-Submission/baseline/pack) | 上游基线的 Git 对象包及索引，供原版对照使用 |
| [report/source](Mandol-Submission/report/source) | 在该目录使用 Windows 字体和 XeLaTeX 连续编译两次 Mandol.tex |

上游基线为 [6d7af4f004e1b311fb5c93d3e14fab90677942d8](https://github.com/AgentCombo/Mandol/commit/6d7af4f004e1b311fb5c93d3e14fab90677942d8)，沿用 [Apache 2.0 许可证](Mandol-Submission/Mandol/LICENSE)。课程改动分布见 [scope.csv](Mandol-Submission/verification/scope.csv)。scope.py 是当时在原开发仓库运行的统计脚本，依赖当时的未跟踪状态，直接在提交目录运行会改变统计口径。请使用 verify 复核快照。

复现入口 [reproduce.py](Mandol-Submission/reproduce.py) 通过临时裸仓库读取原版对象，无需切换分支或另行克隆上游项目。报告的 [LaTeX 源码](Mandol-Submission/report/source/Mandol.tex)与配图一同保存在提交目录中。

## 其他课程作业与阶段材料

- [软件服务化调研报告（Word）](report.docx) · 分析软件服务化后的架构、交付方式与商业模式。
- [作业 1 · 图书馆借还书 UML 建模](Assignment1/README.md) · 学生、图书和管理员的类设计。
- [作业 2 · 汽车类的多角度 UML 建模](Assignment2/README.md) · 从厂家、车主和交通管理机构三个角度建模。
- [Mandol 阶段材料](Mandol-coursework/README.md) · 保留早期方案、课堂汇报和组件实验记录，结课版本见 [Mandol-Submission](Mandol-Submission/)。
