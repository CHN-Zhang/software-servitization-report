# Mandol 第一天验收 · 2026-12-23

上游 6d7af4f。开发前 15 个工作区改动文件按文件名备份在 tmp/day1_prechange.zip，恢复时须对应原目录。未提交 Git。

## 接口与边界

- consolidation.relations 使用原 FactRecord 作为 MemoryRecord。plan_pair(a,b,sources,strategy=None) 返回 ConsolidationPlan。duplicate 汇总证据，complement 建立关联，update 记录替代方向，conflict 标记冲突，independent 分开保留，unknown 弃权。插件可以否决规则判断。合并结果是只读视图，底层事实仍保留。图构建与重载验证共用 storage_decision，沿用原图关系名。
- L1 插件仍支持 merge 和 merge_result。合并后必须保留原有代表 UID 和完整来源。多义映射应显式返回 audit["uid_map"]，跨主体、缺失来源和非法映射抛出 ValueError。此检查不能证明摘要内容语义正确。
- consolidation.versions 的 VersionManager.from_graph(graph, scope_id) 校验并读取快照，写入后需重新构建。无明确生效日的事实只进入历史查询。日期区间左闭右开，未裁决的冲突可同时返回。单元测试覆盖版本查询，原有集成测试覆盖图重载，尚未直接联测两者。

~~~python
from mandol.consolidation.versions import VersionManager, QueryContext, QueryMode
from dataclasses import replace
manager = VersionManager.from_graph(graph, "dev_team_alpha")
q = QueryContext("dev_team_alpha", "Atlas API", "config_value", "access_token_ttl")
current = manager.query(q)
past = manager.query(replace(q, mode=QueryMode.AS_OF, as_of="2026-11-15"))
history = manager.query(replace(q, mode=QueryMode.HISTORY))
~~~

## 从 OOPhomework 根目录复跑

Windows 下先加载 FAISS 以规避本机偶发的 DLL 初始化失败。未确认根因。

~~~powershell
$env:PYTHONPATH="$PWD\Mandol\src;$PWD\mandol-coursework;$PWD\Mandol"
.\.venv-mandol\Scripts\python.exe -c "import faiss,pytest,sys; sys.exit(pytest.main(sys.argv[1:]))" -q mandol-coursework Mandol/tests/test_l1_merge_extended.py Mandol/tests/test_l1_merge_pipeline.py Mandol/tests/test_consolidation_relations.py Mandol/tests/test_version_queries.py Mandol/tests/test_relation_metrics.py Mandol/tests/test_plugin_provenance.py --tb=short
Set-Location Mandol
..\.venv-mandol\Scripts\python.exe -m examples.relations_day1.evaluate
~~~

132 项通过，另有 43 个子测试通过。原 105 项及新增 27 项均包含在内。评测输出见 examples/relations_day1/results.json。四种服务场景共享模板，每类 8 组，48/48 分类符合预期。该开发集只检查结构化关系标签，不评估自然语言抽取、更新方向或泛化能力。

第二天优先联测图重载后的版本查询，接入统一检索入口与上下文预算，继续优化候选筛选。正式实验另建独立样本并复核标签。
