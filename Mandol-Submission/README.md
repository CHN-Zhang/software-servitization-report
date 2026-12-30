# Mandol 超长记忆增强

中国科学院大学 · 面向对象程序设计 · 方向 2.3 · 张高翔 2024K8009915030

[实验报告（PDF）](report/Mandol.pdf) · [答辩幻灯片](presentation/Mandol.pptx) · [报告源码](report/source/Mandol.tex) · [专项测试记录](verification/test.log)

我在 [Mandol](https://github.com/AgentCombo/Mandol) 的分层构建流程中扩展了事实抽取、版本查询、摘要合并和冷热分层。事实路径保留原文证据，摘要路径按组检查兼容性，并按写入压力调整复查范围。两条路径分别评估。

## 快速复核

在仓库根目录运行下列命令。只需 Python 3.12 标准库，不访问网络，不要求 API 密钥。请保留默认的 Python 断言检查。

```powershell
python reproduce.py verify
```

复核脚本检查已有得分及统计表。实验 A 的原版和混合抽取双层证据分别答对 226 和 357 个字段，共 480 个。实验 B 中，原版开启去重误合并 40 对，混合策略误合并 0 对、漏合并 10 对。实验 C 在稳定热点、4,096 字符参数下，普通混合与自适应混合分别复核 860 和 122 次。另启用 LFU 后热层峰值为 4,096 字符，读取 P95 为 75.37 ms。热层字符数不代表总存储占用。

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

正式实验使用合成输入，种子为 20270117，模型为 qwen3.8-flash。原始记录保存在 [run-AB.zip](verification/run-AB.zip) 与 [run-C.zip](verification/run-C.zip)，包括输入、调用响应、运行配置和指标。压缩包内部保留相对于仓库根目录的路径。复核不需要手动解压。若要检查旧记录，请解压到独立目录，防止缓存影响复跑。

只有显式追加 `--api` 才会启动远程实验。以下操作会产生模型费用。请先核对脚本中的服务地址，在当前会话安全配置 DASHSCOPE_API_KEY，勿将密钥写入仓库。使用干净副本以免已有缓存影响结果。

```powershell
& $py reproduce.py short --api
& $py reproduce.py long --api
```

两条命令分别运行 120 组短实验和 42 组长实验。服务版本和运行环境可能改变答案与延迟。表格中的逻辑调用量不能直接折算为实际账单。

## 目录与版本

| 路径 | 用途 |
| --- | --- |
| [Mandol/src/mandol/auto_builder](Mandol/src/mandol/auto_builder) | 分层构建、事实抽取、合并策略、增量索引和缓存 |
| [Mandol/tests](Mandol/tests) | 项目测试，报告使用其中四个文件 |
| [Mandol/examples](Mandol/examples) | 示例与探索性原型，部分示例另需模型或服务 |
| [mandol-coursework](mandol-coursework) | 第 1.4 节统计的五个实验脚本及依赖 bench_long.py、run_pipeline38.py |
| [verification](verification) | 逐组得分、汇总表、原始记录与复核脚本 |
| [baseline/pack](baseline/pack) | 上游单次浅克隆的 Git 对象包及索引，供原版对照使用 |
| [report/source](report/source) | 在该目录使用 Windows 字体和 XeLaTeX 连续编译两次 Mandol.tex |

上游基线为 [6d7af4f004e1b311fb5c93d3e14fab90677942d8](https://github.com/AgentCombo/Mandol/commit/6d7af4f004e1b311fb5c93d3e14fab90677942d8)，沿用 [Apache 2.0 许可证](Mandol/LICENSE)。课程改动分布见 [scope.csv](verification/scope.csv)。scope.py 是当时在原开发仓库运行的统计脚本，依赖当时的未跟踪状态，直接在提交目录运行会改变统计口径。请使用 verify 复核快照。

这是用于课程评审的独立仓库。原项目的介绍和阶段文档保留了开发时期的路径及可选功能说明，运行本次实验请使用根目录入口。入口用临时裸仓库读取原版对象，避免切换分支，也不要求上游网络连接。无需对 Mandol 子目录另行初始化 Git。未附开发机虚拟环境、本地模型权重及上游网站工作目录。
