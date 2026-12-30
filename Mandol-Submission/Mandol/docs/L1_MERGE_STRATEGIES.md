# L1 合并策略

通过 `HierarchicalBuilderConfig(dedup_strategy=...)` 选择策略；上层配置使用
`hierarchical_dedup_strategy` 以及同名的 `hierarchical_merge_*` 参数。
未指定策略时仍按照 `enable_deduplication` 兼容旧行为。

| 策略 | 行为 |
| --- | --- |
| `none` | 不合并 |
| `safe_v1` | 完全相同文本及可信身份、事件或证据校验 |
| `traditional` | 文本相似度、数字与否定标记、元数据范围和可信绑定共同判断 |
| `cloud_llm` | 传统候选筛选后由云端模型判断等价 |
| `local_llm` | 同一判断协议，连接本机 OpenAI 兼容服务 |
| `hybrid` | 规则先处理明确匹配和冲突，仅将需要复核的候选交给云端或本地模型 |
| `original` | 保留项目旧版模型去重行为 |
| `custom` | 直接注入策略对象，推荐实现 `merge_result(config, records, custom_prompt=None)`，兼容旧版 `merge` |

新策略要求调用方提供 `merge_scope_id` 和 `merge_source_bindings`：每条来源 L0 UID 映射到
`{"scope_id": "...", "subject_id": "...", "event_id": "..."}`；事件可选。
没有可信主体绑定、不同主体、不同范围日期、冲突数字或否定表达的候选会跳过。
没有共同事件绑定时，还需要同一会话且共享来源证据。合并保留较长原文、来源 UID 并记录 `merge_history_v1`；
不会让模型生成新的事实。对于语义微妙的改写，应优先选 `safe_v1` 或人工核查审计结果。

```python
config = HierarchicalBuilderConfig(
    dedup_strategy="traditional", merge_aggressiveness="balanced",
    merge_scope_id="user-1", merge_source_bindings=bindings)
# conservative / balanced / aggressive 默认阈值分别为 .93 / .82 / .68；
# merge_similarity_threshold 可以覆盖阈值。
```

```python
import os

config = HierarchicalBuilderConfig(
    dedup_strategy="cloud_llm", merge_api_key=os.environ["MANDOL_MERGE_API_KEY"],
    merge_base_url="https://your-provider.example/v1", merge_model="your-model",
    merge_scope_id="user-1", merge_source_bindings=bindings,
    merge_max_model_calls=50)
```

本地模式预留给小规模千问模型：先自行启动支持 OpenAI Chat Completions 的服务，
再将 `dedup_strategy="local_llm"`、`merge_base_url="http://127.0.0.1:8000/v1"`
及实际部署的 `merge_model` 填入配置。模型名称及服务尚未固定；当前不会下载或部署模型。
模型错误时对应候选保持原样，并在 `last_merge_audit.errors` 标记 `MODEL_ERROR`。

自定义策略示例：`dedup_strategy="custom", merge_custom_strategy=MyStrategy()`。
自定义实现应自行保证身份校验、不可变输入及审计；接口由调用方实现。

## 入口与扩展

业务代码调用 `builder.merge_l1(records, custom_prompt=None)`。显式策略优先于旧开关。
`deduplicate_l1` 只用于原版实验复现。旧版按模型分组保留第一条记录及其来源，
未提及的记录会保留。需要合并来源时使用带证据校验的策略。

```python
from mandol.auto_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig


class MyStrategy:
    name = "my_policy"
    version = "1"

    def merge(self, builder, records, custom_prompt=None):
        # 演示接入，先原样返回，实际使用时在此实现自己的处理规则。
        return records


config = HierarchicalBuilderConfig(
    dedup_strategy="custom",
    merge_custom_strategy=MyStrategy(),
)
builder = HierarchicalAutoBuilder(config=config)
```

高层构建和编排器分别使用 `HighLevelMemoryBuildConfig` 与 `OrchestratorConfig`。
两者都支持 `hierarchical_dedup_strategy="custom"` 和
`hierarchical_merge_custom_strategy=MyStrategy()`。内置实现按名称从注册表查找，
自定义对象随配置传入。自定义策略收到记录副本，应返回 UID 唯一的 L1 记录，
并自行保证来源完整性。若策略没有提供审计，框架会记录基本统计。

高层检查点排除合并密钥和运行中的策略实例。使用 `operation_id` 重试时，
自定义对象的类型、名称和版本参与配置比对。规则或参数变化时请更新策略版本，
并为新任务使用新的操作 ID。已有检查点若保存过密钥，应按原有密钥管理流程处理。

分级策略按文本长度优先选择代表记录，等长时按 UID 排序。每个新成员都需和组内所有
原始成员通过校验。预算耗尽时保留未确认的记录。候选对预算和模型调用预算按批次计数。
可以在来源绑定中额外提供 date、start_date、end_date、time_range、range、
location 等字段。校验使用显式给出的值，调用方应先统一日期和范围格式。

## 离线测试

在项目环境中运行 `python -m pytest tests/test_l1_merge_extended.py tests/test_l1_merge_pipeline.py`。
云端和本地模型使用 OpenAI SDK 和模拟 HTTP 响应验证请求、预算与回退逻辑。

## 统一结果和动态注册

`builder.merge_l1_result(records)` 返回 `MergeResult(records, audit)`。
每次调用都拥有独立的审计结果。兼容入口 `builder.merge_l1(records)` 返回列表。
新策略实现 `merge_result(config, records, custom_prompt=None)`，只接收配置和输入副本。
构建器统一校验输出类型和 UID，填充策略名、状态和合并计数，维护累计统计。
旧接口 `merge(builder, records, custom_prompt=None)` 仍支持返回列表。

```python
from mandol.auto_builder import (
    HierarchicalAutoBuilder, HierarchicalBuilderConfig, MergeResult,
    register_merge_strategy, list_merge_strategies, unregister_merge_strategy,
)


class ReviewOnly:
    name = "review_only"
    version = "1"

    def merge_result(self, config, records, custom_prompt=None):
        return MergeResult(records, {"review_uids": [row.unit_uid for row in records]})


register_merge_strategy(ReviewOnly())
try:
    assert "review_only" in list_merge_strategies()
    builder = HierarchicalAutoBuilder(config=HierarchicalBuilderConfig(
        dedup_strategy="review_only",
    ))
    result = builder.merge_l1_result([])
    assert result.audit["review_uids"] == []
finally:
    unregister_merge_strategy("review_only")
```

注册表以进程为单位，内置名称受保护。每个工作进程启动时注册一次。
注册对象会在各次调用间共享，应将可变状态放在单次调用内部。更新实现时同步更新
version，用于高层检查点校验。任务专属对象仍可通过 custom 直接传入。

## 组合策略与候选检索

`hybrid` 先按可信主体、事件或同会话来源建立候选索引，再检查元数据、关键标记和
相似度。通过校验且原文完全相同的记录可直接合并。其余通过筛选的记录由模型复核。
模型拒绝、异常或超出预算时保留相应记录。每个新成员需要通过与组内所有原始成员的比较。
索引保留与全扫描相同的候选顺序。在同一主体、同一事件的大组中，最坏情况仍是两两比较。

```python
import os

config = HierarchicalBuilderConfig(
    dedup_strategy="hybrid",
    merge_review_backend="cloud_llm",
    merge_api_key=os.environ["MANDOL_MERGE_API_KEY"],
    merge_base_url=os.environ["MANDOL_MERGE_BASE_URL"],
    merge_model=os.environ["MANDOL_MERGE_MODEL"],
    merge_scope_id="user-1",
    merge_source_bindings=bindings,
    merge_max_model_calls=10,
)
```

本地服务使用 `merge_review_backend="local_llm"` 并指定实际地址与模型名。
高层配置使用 `hierarchical_merge_review_backend`。审计字段 comparisons 统计实际比较次数，
candidate_pairs 统计通过筛选的候选对数，rule_matches 统计组合策略的完全相同文本命中次数，
model_calls 统计模型调用尝试次数。调用次数用于估算开销，实际计费取决于服务。

## 质量评测

从项目目录运行 `python examples/evaluate_l1_merge.py`，需已安装 Mandol 或设置
`PYTHONPATH=src`。16 对手工标注样例包含 6 对正例、10 对负例。脚本输出混淆矩阵、
精确率、召回率、假阳性率、模型调用次数和误判编号。默认只跑离线规则。
这些样例参与过规则调整，适合做回归检查。正式评估需另用独立标注数据。

## Hybrid 的中文配置判定

通过项目、主体、事件、元数据和关键标记校验后，对含明确日期、环境、配置键和数值的单句比较完整字段。只规范化赋值措辞、空白和结尾句点，不换算单位。相同字段可直接合并，原文及来源按既有机制保留。normalized_matches 统计通过此规则的配对次数，不等于最终删除数。其他中文候选使用汉字集合 Dice 与字符序列相似度补充原打分，仍须通过模型复核。启用 Hybrid 仍需配置复核后端。

## Adaptive Hybrid 动态摘要窗口

设置 dedup_strategy="adaptive_hybrid"，沿用 Hybrid 的可信来源绑定、模型和预算配置。上层配置使用 hierarchical_ 前缀。建议每次传入同一会话新增的 L1 摘要，复用同一 HierarchicalAutoBuilder。每次返回整个活跃窗口，调用方应替换之前的窗口。一个批次只允许一个 session_id。不要将不同用户或不同对话复用为同一个 scope/session。结束对话后调用 builder.adaptive_window.reset(scope, session) 释放窗口。状态仅在该实例中保存，重建实例需自行载入历史；不会扫描或清理已写入的语义图。原子事实仍走独立的严格合并通道。

- merge_space_chars 默认 32000，按 L1 正文 Unicode 字符总数计量，不含元数据、L0、事实库、模型提示词与输出。属于触发压缩的软上限。
- merge_pressure_ratio 默认 0.80。达到阈值时用 min(原阈值, 0.68) 重新检查整个活跃窗口内具有共同可信事件或来源的候选。后续保留此阈值，仅比较涉及新增记录的组。merge_release_ratio 默认 0.65，合并后低于该比例则下一轮恢复常规模式。
- 若预算耗尽或复核失败，scan_complete 为 false，下一次非空输入重试全量检查。full_scan 表示请求完整扫描，不代表所有候选均已通过判断。overflow_chars 为仍需释放的字符数，系统不会强删独有记录。新增的 uid_map 包含历史 UID 到当前代表的映射。
- 仅原始输入 UID 可作为稳定的重放标识；同 UID 不得替换正文。审计读取 result.audit，启用双通道时读取 merge_audit.summary_audit。全量复查只针对仍保留的代表记录，不重新展开已经合并的旧文本。

## 可选的 L1 缓存与 L2 归档

在 adaptive_hybrid 的现有配置上加入 merge_cache_db="project-cache.sqlite3"、merge_cache_policy="lru" 或 "lfu"、merge_cache_summary_chars=160。上层配置增加 hierarchical_ 前缀。文件包含明文 L1 正文和来源，请使用私有目录并保留备份。不同项目、对话必须指定不同的 merge_scope_id 和 session_id 组合。开启后 SQLite 是窗口状态的权威来源，内存 reset 不会删除数据库，切换会话请使用新 ID。

超限时先做 Hybrid 压缩，再按策略移出旧记录。优先移出单条超限记录，新写入或刚回填的记录优先留在窗口。LRU 按最近一次完整访问排序，LFU 按完整访问次数排序，同频时选择最久未访问的记录。只看摘要不计为完整访问。正文、来源和窗口变更一起提交。审计的 merged_count 不含淘汰数，evicted 给出移出编号，archived_chars 给出移出字符数。空间上限仅限每个会话的活跃摘要正文，不含原子事实、归档、UID 映射和元数据。

```python
# 在已有 builder 上读取近期归档，query 是摘要内的字面匹配，空串匹配全部。
page = builder.archive_l2("s1", query="超时", budget=512)
if page:
    uid = page.source_l1_uids[0]
    brief = builder.access_memory("s1", uid, summary_only=True)
    full = builder.access_memory("s1", uid)
    print(full["layer"], full["promoted"], full["record"].content)
```

run_full_pipeline 开启 build_l2 后单独返回 archive_l2，格式为 L2AggregationResult 或 None。每行是 [UID, 摘要]，按最近归档优先，超过预算的整条跳过。摘要优先抽取决策、变更或含数值的完整句子，无可用句时保留首尾。查询未命中返回 None。读取完整 L1 时，L2 命中会回填并按需淘汰，单条超限则直接返回且不回填。此接口不替代语义图检索，归档不自动注入模型提示词。示例见 examples/summary_cache_demo.py。

## 整体重构策略 rebuild

在 adaptive_hybrid、可信来源绑定和模型配置基础上，设置 merge_cache_db 为独立的 SQLite 文件，merge_cache_policy="rebuild"。该策略与 lru、lfu 三选一，沿用数据库、来源映射和归档访问接口。上层配置加 hierarchical_ 前缀。不同策略的对照使用独立数据库。

1. merge_pressure_ratio（默认 0.80）控制原有语义复查。merge_rebuild_ratio（默认 1.0，必须在压力阈值至 1 之间）控制空间重建。先合并，若活跃正文仍达到重建阈值则重建。回填也能触发重建，单纯命中不会重复重建。
2. 仅扫描当前项目、当前会话的全部活跃代表与冷库代表。先按需保护本次回填的记录，再按 (1 + log2(1 + 完整读取次数)) / (1 + 逻辑年龄 / 32) 降序选择，同分按最近时间戳和 UID。年龄使用数据库逻辑时钟，不以秒计。访问摘要不计热度。
3. 目标为 floor(merge_space_chars × merge_release_ratio)，默认 65%。首条记录若单独超过目标但不超过硬上限，允许单独保留。其他记录按剩余字符容量装入。超大记录只能归档。事务同步迁入和迁出，保留证据。重建改变驻留位置，不授权额外语义合并。
4. rebuilt、rebuild_candidates、restored、evicted 分别记录是否重建、扫描数量、主动恢复的旧记录和归档编号。restored 不含直接指定回填的记录。批次完整复查 full_scan 是另一项指标。

这是借鉴替罪羊树按阈值集中重建的策略。没有构造搜索树或承诺其摊还复杂度。每次扫描冷库正文并按全部代表排序，N 条记录排序成本 O(N log N)，大型归档可能产生延迟尖峰。普通更新仍需要写 SQLite 窗口快照。

### Rebuild 独立容量

可在 HierarchicalBuilderConfig 中指定 merge_rebuild_space_chars=12000（正整数，按 L1 正文字符计）。上层使用 hierarchical_merge_rebuild_space_chars。仅当 merge_cache_policy="rebuild" 时覆盖 merge_space_chars；默认 None 时沿用公共容量。写入压力、全量重构、重构目标和读取回填都使用同一有效容量，审计字段 space_chars 可查看实际值。修改配置后新建构建器，使用新库比较不同容量以免历史访问状态互相影响。
