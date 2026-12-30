# 第二天交接 · 2026-12-23

## 从 OOPhomework 根目录运行

~~~powershell
.\mandol-coursework\run_day2.ps1
.\.venv-mandol\Scripts\python.exe mandol-coursework/day2_qa.py --strategy traditional --budget 1024
Push-Location Mandol
$env:PYTHONPATH="src"
..\.venv-mandol\Scripts\python.exe -c "import faiss,runpy; runpy.run_module('examples.day2_scale',run_name='__main__')" --output ../tmp/scale_repeat.json
Pop-Location
~~~

使用项目已有 Python 3.12 虚拟环境。回归入口预加载 FAISS。QA 每次创建独立目录，可换用 none、safe_v1 和更小预算。规模实验支持 --sizes 100 500、--task relations、--repeats 20。默认每组一次，不估计 P95。

## 从图读取证据

~~~python
from mandol.consolidation.versions import QueryContext, QueryMode
reader = builder.make_retriever()
q = QueryContext("atlas_team", "Atlas API", "config_value", "ttl",
                 mode=QueryMode.AS_OF, as_of="2026-11-15")
result = reader.retrieve(q, query="访问令牌有效期", token_budget=1024)
print(result.text, result.source_uids, result.omitted_count)
~~~

builder 为配置 fact_scope_id 的 HighLevelMemoryBuilder。重载后使用新图构建 builder，写入后重新获取快照。当前检索只查询已验证的结构化事实。调用者明确给出主体、属性、模式和条件，词面重合用于排序。版本按完整 JSON 行装入，预算只覆盖返回文本。默认以 UTF-8 字节计数，传入 builder.make_retriever(token_counter=lambda s: len(encoding.encode(s))) 可按指定分词器计数。遗漏记录时须提示信息不完整。

## 证据和边界

结果在 mandol-coursework/results/day2_verified。169 项测试及 43 个子测试通过。Atlas 四段会话，固定提取器、词面向量、真实图与索引，按检索值去重后与预设序列比较。关闭时间过滤将所有模式切换为历史查询。1024 字节下完整组 5/5，无时间过滤 1/5。300 字节下完整组 4/5，历史需 451 字节。图保存重载前后文本、证据及计数一致。L1 与结构化事实都取自 L0，不能将此问答分数归因于 L1 策略。

规模实验只测合成 L1 批处理，四策略五档规模。每十条含一条重复及一条大小写变体。混合策略模型调用预算为零。字节数包含记录内元数据，不含外部审计、图和索引。单次耗时仅供诊断。下一步在独立复核样本上验证，分离真实模型费用、完整图大小与检索延迟。
