# 分层事实记忆

面向软件项目中单值配置的跨会话记忆。原有分层流程默认不变。启用后按项目隔离证据，按主体、属性、环境组织版本。可同时生成原有事件和知识摘要。

## 离线演示

在 E:\OOPhomework 的 PowerShell 下运行。示例使用临时库，退出后自动清理。

```powershell
$env:PYTHONPATH = "Mandol/src"
.venv-mandol/Scripts/python.exe Mandol/examples/atomic_demo.py
```

## 在项目中启用

```python
from mandol.auto_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig

builder = HierarchicalAutoBuilder(config=HierarchicalBuilderConfig(
    fact_mode="rules", merge_scope_id="checkout", fact_db="checkout.db",
))
result = builder.run_full_pipeline(units, session_id="s1", session_date="2026-12-20",
                                   add_to_system=False)
if not result["success"]:
    raise RuntimeError(result["errors"])
view = builder.topic_memory.query("订单服务", "ttl", "prod", as_of="2026-12-20")
print(view["state"], view["values"])
```

units 为带稳定 UID 和原文的 MemoryUnit 列表。session_date 表示观测日，原文中明确的 ISO 日期表示生效日。新会话复用同一个数据库和项目名。通过 OrchestratorConfig 或 HighLevelMemoryBuildConfig 启用时给配置项增加 hierarchical_ 前缀，例如 hierarchical_fact_mode、hierarchical_merge_scope_id。若通过总编排器离线运行，其他塔和上下文增强也需要单独关闭。

| 配置 | 含义 |
|---|---|
| fact_mode | off 沿用旧流程，rules 使用离线规则，model 用已有模型提取，hybrid 优先规则，未匹配的片段调用模型 |
| fact_db | SQLite 文件路径，父目录需存在。建议使用绝对路径 |
| merge_scope_id | 项目或账户隔离键，不应由模型生成 |
| fact_as_of | 可指定构建快照的 ISO 日期，默认为运行当天 |
| fact_keep_summaries | True 时额外保留原摘要通道，需要提供 LLM 客户端 |
| dedup_strategy | 仅用于原摘要通道，原子事实独立执行严格等价合并 |

## 从输入到查询

1. L1 读取原始内容，按中文句号、分号、换行及感叹号分段。规则支持如“2026-12-01 订单服务生产环境缓存过期时间为30分钟”和“2026-12-01 prod orders ttl = 30 min”。每条原子事实携带证据 UID、Unicode 字符区间和原文摘要哈希。未解析的片段保留为 unresolved，模型返回字段必须在片段中出现。证据定位无法证明语义正确。
2. 合并前统一常见环境、TTL 别名及整秒时间单位。批内只合并生效日期、观测日期、主体、属性、环境、值、更新信息、提取方式与原因一致的断言。merge_audit.atomic 记录 UID 映射、同日冲突与未解析数。计划、提议和否决不会成为当前值。
3. L2 在一次 SQLite 事务内追加证据，只重算受影响主题。显式变更需能唯一找到此前的目标，且通过 plan_pair 的时间及方向校验。乱序到达的数据按生效日重算。同日分支共享前一天的候选集合。VersionManager 按左闭右开区间查询。重复写入相同证据不会增加版本。
4. query 使用规范化键，如 prod、test 和 ttl。as_of 限制当前视图的生效日，history 仍返回完整时间线，含未来版本。pending 包括计划及缺失生效日的断言。state 为 conflict 时应展示所有候选与证据。查询当前状态以 topic_memory.query 为准，语义图中可能同时存在多个时间的历史快照。

## 存储与适用范围

- build_l2=True 时即写入本地事实库，add_to_system 只控制语义图写入。SQLite 保存原文，需像原始对话一样管理访问权限及备份。数据库与语义图各自提交，图写入失败可用相同输入重试。不能单靠重载图恢复 SQLite。
- 规则适用于显式日期和单值配置。对于代词、跨句省略、相对日期、复杂条件、多值关系，建议同时保留摘要并复核。未解析记录只在 L1 保留。模型与混合模式可能将片段发送至已配置的模型。
- 每个主题查询需要读取该主题的历史记录，长期高频更新的主题仍有重算成本。测试使用受控输入和模拟模型，不代表真实项目问答准确率。

## Windows 回归测试

本机先导入 FAISS 可避免部分依赖的 DLL 初始化冲突。

```powershell
$env:PYTHONPATH = "Mandol/src"
.venv-mandol/Scripts/python.exe -c "import faiss, pytest; raise SystemExit(pytest.main(['Mandol/tests', 'mandol-coursework/test_merge_integration.py', 'mandol-coursework/test_fact_memory_integration.py', 'mandol-coursework/test_merge_strategy_dispatch.py', '-q']))"
```


## 用大模型归纳 L2 事实

将 fact_l2_insights 设为 True 后，L2 先提交事实库，再调用构建器已有的 llm_client。上层编排器使用 extraction_llm。默认关闭，可与任意已启用的事实提取模式搭配。即使 L1 使用 rules，启用此项也可能调用远程服务。无需把 fact_keep_summaries 打开。若两项同时打开，原摘要和事实归纳分别调用模型。

```python
from mandol.auto_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig, query_insights

builder = HierarchicalAutoBuilder(llm_client=client, config=HierarchicalBuilderConfig(
    fact_mode="rules", merge_scope_id="checkout", fact_db="checkout.db",
    fact_l2_insights=True, fact_l2_related=4, fact_l2_prompt_chars=12000,
    l2_temperature=0, l2_max_tokens=1000,
))
result = builder.run_full_pipeline(units, session_date="2026-12-23", add_to_system=False)
if not result["success"]:
    raise RuntimeError(result["errors"])
snapshot = result["l2_result"]
if snapshot:
    for output in query_insights(snapshot, subject="订单服务", kind="trend"):
        print(output["text"])
        for source in output["support"]:
            print(source["fact"]["l1"], source["fact"]["evidence"])
```

两个上层配置类沿用 hierarchical_ 前缀。fact_l2_related 默认 0，最多 32。大于 0 时从同一项目补入最近写入的相关主题，要求环境相同且已知，并共享主体或属性。相关主题也保存在这次 L2 快照中，标记 related。按项目隔离数据库记录和缓存。跨会话关联需复用相同数据库及项目名。

| 输出类型 | 需要引用的证据 |
|---|---|
| decision | 同一主题，至少一条有明确原因 |
| trend | 同一主题，至少一对经过版本校验的替代关系 |
| association | 同一已知环境的两个或更多主题 |
| conflict | 同一主题当前并存的至少两个不同值 |

模型仅看到选中事实的主体、环境、属性、值、原因、生效日期、状态与版本关系，不发送证据全文。计划、无生效日的断言、晚于快照日才生效的版本不进入提示。提示字符预算优先覆盖完整当前值集合，再从近到远补历史。预算不足时整组跳过冲突，避免单边展示。每批最多一次归纳请求，失败重试沿用 llm_max_retries。具有 model_name 的客户端可复用同一项目、模型名、提示和采样参数下的有效响应。若变更后端但复用了原模型名，请注意旧缓存仍可能命中。

快照 JSON 的 insights 保存独立推断。query_insights 接受 L2AggregationResult 或解析后的快照字典，按类型、主体筛选并回溯到 L1 和 L0。当前值和向量检索文本均不混入推断。insight_audit 记录模型名、覆盖数、遗漏数、拒绝数和状态。no_client、no_evidence、unavailable、invalid_response、rejected 均保留事实快照，partial 表示只保留通过检查的条目。引用检查不保证自然语言解释正确，也不能证明因果。

### 复现示例

在 E:\OOPhomework 下运行以下命令。默认使用固定响应验证引用筛选，不产生远程费用。使用已配置的 Mandol 模型时，在最后一条命令后追加 --model 和对应模型名。该模式可能调用远程接口。

```powershell
$env:PYTHONPATH = "Mandol/src"
$env:PYTHONUTF8 = "1"
.venv-mandol/Scripts/python.exe Mandol/examples/l2_insights_demo.py
```

## Qwen3-4B-Instruct-2507 本地推理

在本机 E:\OOPhomework 的 PowerShell 中执行以下演示。它使用临时数据库和真实 GGUF 权重，不需要 HTTP 服务和 API Key。

```powershell
$env:PYTHONPATH = "Mandol/src"
$env:PYTHONUTF8 = "1"
.venv-mandol/Scripts/python.exe Mandol/examples/local_qwen_demo.py
```

应用代码可以直接创建构建器，传入自己的项目名、事实库路径和 L0 输入。

```python
from mandol.auto_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig

builder = HierarchicalAutoBuilder(config=HierarchicalBuilderConfig(
    fact_mode="model", fact_l2_insights=True, l2_temperature=0,
    merge_scope_id="checkout", fact_db="checkout.db",
    fact_local_stages=("l1", "merge", "l2"),
    fact_local_executable=r"E:\LLMstudy\d4_llm_experiment\runtime\llama.cpp-b11073\llama-completion.exe",
    fact_local_weights=r"E:\LLMstudy\d4_llm_experiment\models\qwen3-4b-instruct-2507\Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
    fact_local_gpu_layers=99,
))
out = builder.run_full_pipeline(units, session_id="s1", session_date="2026-12-21",
                                add_to_system=False)
print(out["success"], builder.local_model.calls)
```

- fact_local_stages 默认为空，按需选择 l1、merge、l2。例如 ("l1", "l2") 将提取和归纳放在本机，原子合并沿用确定性规则。未选阶段仍遵守各自原始配置。已选阶段不会在失败时转发到云端。
- l1 配合 fact_mode="model" 逐段提取；hybrid 仅对规则未命中的片段调用。l2 需启用 fact_l2_insights，缓存命中、无有效证据时不重复推理。
- merge 仅复核匹配严格条件的原子事实候选。具体决定见 merge_audit.atomic.local_reviews。超过 merge_max_model_calls、解析失败或否决时保留独立 L1 记录。L2 仍按规范化事实键组织证据。若同时启用旧摘要，可用 dedup_strategy="local_llm" 调用相同本地程序复核摘要。摘要策略的调用次数另见其合并审计。
- 两个上层配置类使用 hierarchical_ 前缀。使用 MemoryOrchestrator 且只需要分层记忆时，关闭 enable_episodic 和 enable_entity_relation 并将三阶段全部选为本地，即可传入空 llm_clients 字典。
- 当前使用 llama.cpp b11073 的 llama-completion.exe 及 Q4_K_M 权重。参数 --binary、--weights 可覆盖示例路径，--gpu-layers 0 可使用 CPU。运行时和权重仍存放在原来的 LLMstudy 目录。推理输入临时写入本机，调用结束清理。同进程内串行执行，每次调用重新加载权重，存在启动开销。上下文 8192 tokens，单次进程超时 240 秒。
