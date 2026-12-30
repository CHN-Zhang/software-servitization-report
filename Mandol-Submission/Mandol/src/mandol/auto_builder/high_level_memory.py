"""Unified high-level memory build API."""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path
import json
import copy
from typing import Any, Dict, List, Optional, Sequence, TYPE_CHECKING

from ..core.memory_unit import MemoryUnit
from ..core.memory_space_registry import MemorySpaceRegistry, TowerSpace
if TYPE_CHECKING:
    from ..core.semantic_graph import SemanticGraph
    from ..llm.llm_client import LLMClient
from .entity_relation_builder import EntityRelationAutoBuilder, EntityRelationBuilderConfig
from .episodic_builder import EpisodicAutoBuilder, EpisodicBuilderConfig
from .episodic_prompts import EpisodicFactType
from .graph_write_queue import GraphWriteQueue
from .hierarchical_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig
from .l1_merge_contracts import digest, canonical_json
from .fact_memory_v1 import FactMemoryBuilder, FactRule


@dataclass
class HighLevelMemoryBuildConfig:
    extraction_style: str = "default"
    sample_id: str = "sample"
    participants: List[str] = field(default_factory=list)
    reference_date: Optional[str] = None
    build_hierarchical: bool = True
    build_episodic: bool = True
    build_entity_relation: bool = True
    enable_contextual_retrieval: bool = False
    enable_hierarchical_deduplication: bool = False
    enable_episodic_deduplication: bool = False
    episodic_dedup_method: str = "none"
    enable_entity_deduplication: bool = True
    enable_relation_extraction: bool = True
    dedup_embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    output_dir: Optional[str] = None
    save_after_build: bool = True
    freeze_retrievers: bool = False
    producer_workers: int = 60
    dedup_workers: int = 30
    graph_write_batch_size: int = 32
    graph_write_embedding_batch_size: int = 32
    graph_write_queue_maxsize: int = 2048
    graph_write_flush_interval: float = 0.25

    hierarchical_dedup_strategy: Optional[str] = None
    hierarchical_merge_scope_id: Optional[str] = None
    hierarchical_merge_source_bindings: Dict[str, Dict[str, str]] = field(default_factory=dict)
    hierarchical_merge_max_candidate_groups: int = 1000
    hierarchical_merge_space_chars: int = 32000
    hierarchical_merge_cache_db: Optional[str] = None
    hierarchical_merge_cache_policy: str = "lru"
    hierarchical_merge_rebuild_ratio: float = 1.0
    hierarchical_merge_rebuild_space_chars: Optional[int] = None
    hierarchical_merge_cache_summary_chars: int = 160
    hierarchical_merge_pressure_ratio: float = 0.8
    hierarchical_merge_release_ratio: float = 0.65
    hierarchical_merge_aggressiveness: str = "balanced"
    hierarchical_merge_similarity_threshold: Optional[float] = None
    hierarchical_merge_api_key: Optional[str] = field(default=None, repr=False)
    hierarchical_merge_base_url: Optional[str] = None
    hierarchical_merge_model: Optional[str] = None
    hierarchical_merge_max_model_calls: int = 50
    hierarchical_merge_custom_strategy: Optional[Any] = field(default=None, repr=False)
    operation_id: Optional[str] = None
    build_sparse_vectors_on_save: bool = True
    build_fact_memory: bool = False
    fact_scope_id: Optional[str] = None
    fact_source_bindings: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    fact_rules: List[Dict[str, Any]] = field(default_factory=list)
    fact_answer_marker: str = "评审："

    hierarchical_merge_review_backend: str = "cloud_llm"
    hierarchical_fact_mode: str = "off"
    hierarchical_fact_db: Optional[str] = None
    hierarchical_fact_as_of: Optional[str] = None
    hierarchical_fact_keep_summaries: bool = False
    hierarchical_fact_l2_insights: bool = False
    hierarchical_fact_l2_prompt_chars: int = 12000
    hierarchical_fact_l2_related: int = 0
    hierarchical_fact_local_stages: tuple[str, ...] = ()
    hierarchical_fact_local_executable: Optional[str] = None
    hierarchical_fact_local_weights: Optional[str] = None
    hierarchical_fact_local_gpu_layers: int = 99

    def __post_init__(self):
        HierarchicalBuilderConfig.from_pipeline(self)
        if self.operation_id is not None and (not isinstance(self.operation_id, str) or not self.operation_id.strip()):
            raise ValueError("operation_id must be nonempty when provided")
        if self.build_fact_memory and (not self.fact_scope_id or not self.fact_rules):
            raise ValueError("fact_scope_id and fact_rules are required when fact memory is enabled")

    def checkpoint_config(self) -> Dict[str, Any]:
        """Exclude credentials and live strategy instances from persisted state."""
        transient = {"hierarchical_merge_api_key", "hierarchical_merge_custom_strategy"}
        snapshot = {
            item.name: None if item.name in transient else copy.deepcopy(getattr(self, item.name))
            for item in fields(self)
        }
        strategy = self.hierarchical_merge_custom_strategy
        from .l1_merge_contracts import STRATEGIES as builtin_names
        from .l1_merge_strategies import get_merge_strategy
        mode = self.hierarchical_dedup_strategy
        if mode and mode not in builtin_names:
            strategy = get_merge_strategy(mode)
        if mode == "custom" or (mode and mode not in builtin_names):
            snapshot["hierarchical_merge_custom_strategy"] = {
                "type": f"{type(strategy).__module__}.{type(strategy).__qualname__}",
                "name": getattr(strategy, "name", None),
                "version": getattr(strategy, "version", None),
            }
        return snapshot


@dataclass
class HighLevelMemoryBuildResult:
    sample_id: str
    l0_units: int = 0
    l1_units: int = 0
    l2_units: int = 0
    episodic_facts: int = 0
    episodic_units: int = 0
    raw_entities: int = 0
    entities: int = 0
    relations: int = 0
    saved_path: Optional[str] = None
    stage_status: Dict[str, str] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    hierarchical_merge: Dict[str, Any] = field(default_factory=dict)
    reused_operation: bool = False
    fact_units: int = 0
    fact_relations: int = 0
    fact_summaries: int = 0
    fact_audit: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class HighLevelMemoryBuilder:
    """Small public facade for building all high-level memory towers from L0 units."""

    def __init__(
        self,
        semantic_graph: SemanticGraph,
        llm_client: LLMClient,
        dedup_llm_client: Optional[LLMClient] = None,
        config: Optional[HighLevelMemoryBuildConfig] = None,
    ):
        self.semantic_graph = semantic_graph
        self.llm_client = llm_client
        self.dedup_llm_client = dedup_llm_client or llm_client
        self.config = config or HighLevelMemoryBuildConfig()

    def make_retriever(self, *, token_counter=None):
        """Return a verified scope-bound snapshot. Recreate after writes."""
        from ..consolidation.retrieval import MemoryRetriever
        from ..consolidation.versions import VersionManager

        if not self.config.fact_scope_id:
            raise ValueError("fact_scope_id is required for temporal retrieval")
        snapshot = VersionManager.from_graph(self.semantic_graph, self.config.fact_scope_id)
        return MemoryRetriever(snapshot, token_counter=token_counter)

    def build_from_l0_units(self, l0_units: Sequence[MemoryUnit]) -> HighLevelMemoryBuildResult:
        old_state = self.semantic_graph.get_high_level_memory_build_state()
        self._completed_operations = dict(old_state.get("completed_operations", {}))
        signature = None
        if self.config.operation_id:
            signature = digest({"config": self.config.checkpoint_config(),
                "llm": getattr(self.llm_client, "model_name", type(self.llm_client).__qualname__),
                "dedup_llm": getattr(self.dedup_llm_client, "model_name", type(self.dedup_llm_client).__qualname__),
                "inputs": sorted((u.uid, u.raw_data, u.metadata) for u in l0_units)})
            previous = self._completed_operations.get(self.config.operation_id)
            if previous:
                if previous["signature"] != signature:
                    raise ValueError("operation_id reused with changed inputs/configuration; use a new ID")
                for uid, expected in previous["unit_fingerprints"].items():
                    unit = self.semantic_graph.semantic_map.memory_units.get(uid)
                    if unit is None or not self.semantic_graph.has_node(uid) or digest([unit.uid, unit.raw_data, unit.metadata]) != expected:
                        raise ValueError("Completed operation evidence changed; use a new operation ID")
                restored_result = copy.deepcopy(previous["result"])
                prior_merge = restored_result.get("hierarchical_merge", {})
                restored_result["hierarchical_merge"] = {
                    **prior_merge, "status": "already_applied", "merged_count": 0,
                    "original_merged_count": prior_merge.get("merged_count", 0)}
                return HighLevelMemoryBuildResult(**(restored_result | {"reused_operation": True}))
        result = HighLevelMemoryBuildResult(sample_id=self.config.sample_id, l0_units=len(l0_units))
        grouped_units = self._group_by_session(l0_units)
        self._ensure_spaces()
        self._set_build_state(result, status="running", current_stage="start")

        try:
            with GraphWriteQueue(
                semantic_system=self.semantic_graph,
                batch_size=self.config.graph_write_batch_size,
                embedding_batch_size=self.config.graph_write_embedding_batch_size,
                max_queue_size=self.config.graph_write_queue_maxsize,
                flush_interval=self.config.graph_write_flush_interval,
                name=f"HighLevelGraphWriter-{self.config.sample_id}",
            ) as graph_writer:
                if self.config.build_hierarchical:
                    self._set_build_state(result, current_stage="hierarchical")
                    hierarchical = self._build_hierarchical(grouped_units, graph_writer)
                    result.l1_units = len(hierarchical.get("l1_results", []))
                    result.l2_units = 1 if hierarchical.get("l2_result") else 0
                    result.hierarchical_merge = hierarchical.get("merge_audit", {})
                    graph_writer.drain()
                    result.stage_status["hierarchical"] = "completed"

                if self.config.build_fact_memory:
                    self._set_build_state(result, current_stage="fact_memory")
                    fact_result = FactMemoryBuilder(
                        self.semantic_graph, scope_id=self.config.fact_scope_id,
                        source_bindings=self.config.fact_source_bindings,
                        rules=[FactRule(**rule) for rule in self.config.fact_rules],
                        answer_marker=self.config.fact_answer_marker,
                    ).build_from_l0_units(l0_units, graph_writer=graph_writer)
                    result.fact_units = fact_result["facts"]
                    result.fact_relations = fact_result["relations"]
                    result.fact_summaries = fact_result["summaries"]
                    result.fact_audit = fact_result
                    result.stage_status["fact_memory"] = "completed"

                if self.config.build_episodic:
                    self._set_build_state(result, current_stage="episodic")
                    episodic = self._build_episodic(grouped_units, graph_writer)
                    result.episodic_facts = len(episodic.get("facts", []))
                    result.episodic_units = len(episodic.get("added_uids", []))
                    graph_writer.drain()
                    result.stage_status["episodic"] = "completed"

                if self.config.build_entity_relation:
                    self._set_build_state(result, current_stage="entity_relation")
                    entity_relation = self._build_entity_relation(l0_units, grouped_units, graph_writer)
                    result.raw_entities = len(entity_relation.get("raw_entities", []))
                    result.entities = len(entity_relation.get("entities", []))
                    result.relations = len(entity_relation.get("relations", []))
                    graph_writer.drain()
                    result.stage_status["entity_relation"] = "completed"

                graph_writer.drain()

                if self.config.output_dir and self.config.save_after_build:
                    self._set_build_state(result, current_stage="save_graph")
                    self.semantic_graph.build_semantic_map_index()
                    result.saved_path = str(Path(self.config.output_dir).resolve())
                    result.stage_status["save_graph"] = "completed"

                if self.config.operation_id:
                    self._completed_operations[self.config.operation_id] = {"signature": signature,
                        "result": result.to_dict(), "unit_fingerprints": {
                            uid: digest([u.uid, u.raw_data, u.metadata])
                            for uid, u in self.semantic_graph.semantic_map.memory_units.items()}}
                # Persist the completed receipt together with the graph, so a
                # reload/retry does not redo extraction or cumulative counts.
                self._set_build_state(result, status="completed", current_stage="done")
                if self.config.output_dir and self.config.save_after_build:
                    self.semantic_graph.save_graph(self.config.output_dir, freeze_retrievers=self.config.freeze_retrievers,
                                                   build_sparse_vectors=self.config.build_sparse_vectors_on_save)

            self._set_build_state(result, status="completed", current_stage="done")
            return result
        except Exception as exc:
            if self.config.operation_id:
                self._completed_operations.pop(self.config.operation_id, None)
            result.errors.append(f"{type(exc).__name__}: {exc}")
            self._set_build_state(result, status="failed", current_stage="failed")
            raise

    def _build_hierarchical(
        self,
        grouped_units: Dict[str, List[MemoryUnit]],
        graph_writer: GraphWriteQueue,
    ) -> Dict[str, Any]:
        builder = HierarchicalAutoBuilder(
            semantic_system=self.semantic_graph,
            llm_client=self.llm_client,
            config=HierarchicalBuilderConfig.from_pipeline(
                self.config,
                extraction_style=self.config.extraction_style,
                enable_contextual_retrieval=self.config.enable_contextual_retrieval,
                contextual_parallel_workers=self.config.producer_workers,
                parallel_workers=self.config.dedup_workers,
            ),
        )
        l1_results = []
        session_items = list(grouped_units.items())

        def extract_session(session_id: str, units: List[MemoryUnit]) -> List[Any]:
            session_date = self._session_date(units)
            return builder.extract_l1_from_l0_units(
                l0_units=list(units),
                session_id=session_id,
                session_date=session_date,
                participants=self.config.participants,
            )

        if session_items:
            max_workers = min(max(1, self.config.producer_workers), len(session_items))
            if max_workers == 1:
                ordered_results = [extract_session(session_id, units) for session_id, units in session_items]
            else:
                ordered_results = [None] * len(session_items)
                with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="HighLevelL1") as executor:
                    future_to_index = {
                        executor.submit(extract_session, session_id, units): index
                        for index, (session_id, units) in enumerate(session_items)
                    }
                    for future in as_completed(future_to_index):
                        ordered_results[future_to_index[future]] = future.result()
            for session_results in ordered_results:
                l1_results.extend(session_results or [])

        merge_audit = {}
        if l1_results:
            builder.llm_client = self.dedup_llm_client
            merged = builder.merge_l1_result(l1_results)
            l1_results, merge_audit = merged.records, merged.audit
        builder.llm_client = self.llm_client
        l2_result = builder.aggregate_l2_from_l1(l1_results, self.config.sample_id, self.config.participants)
        builder.add_to_semantic_system(
            l1_results,
            l2_result,
            rebuild_index=False,
            graph_writer=graph_writer,
            wait_for_completion=False,
        )
        return {"l1_results": l1_results, "l2_result": l2_result,
                "merge_audit": json.loads(canonical_json(merge_audit))}

    def _build_episodic(
        self,
        grouped_units: Dict[str, List[MemoryUnit]],
        graph_writer: GraphWriteQueue,
    ) -> Dict[str, Any]:
        builder = EpisodicAutoBuilder(
            semantic_system=self.semantic_graph,
            llm_client=self.llm_client,
            config=EpisodicBuilderConfig(
                extraction_style=self.config.extraction_style,
                fact_types=EpisodicFactType.locomo_types() if self.config.extraction_style == "locomo" else None,
                enable_deduplication=self.config.enable_episodic_deduplication,
                dedup_method=self.config.episodic_dedup_method,
                embedding_model=self.config.dedup_embedding_model,
                dedup_parallel_workers=self.config.dedup_workers,
            ),
        )
        facts = []
        session_items = list(grouped_units.items())

        def extract_session(session_id: str, units: List[MemoryUnit]) -> List[Any]:
            return builder.extract_from_l0_units(
                l0_unit_uids=[unit.uid for unit in units],
                reference_date=self._session_date(units) or self.config.reference_date,
                source_id=f"{self.config.sample_id}_{session_id}",
                speakers=", ".join(self.config.participants),
            )

        if session_items:
            max_workers = min(max(1, self.config.producer_workers), len(session_items))
            if max_workers == 1:
                ordered_results = [extract_session(session_id, units) for session_id, units in session_items]
            else:
                ordered_results = [None] * len(session_items)
                with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="HighLevelEpisodic") as executor:
                    future_to_index = {
                        executor.submit(extract_session, session_id, units): index
                        for index, (session_id, units) in enumerate(session_items)
                    }
                    for future in as_completed(future_to_index):
                        ordered_results[future_to_index[future]] = future.result()
            for session_results in ordered_results:
                facts.extend(session_results or [])

        if self.config.enable_episodic_deduplication and facts:
            builder.llm_client = self.dedup_llm_client
            output_facts = builder.deduplicate_facts(facts)
        else:
            output_facts = facts
        added_uids = builder.add_to_semantic_system(
            output_facts,
            space_name=TowerSpace.EPISODIC_ROOT.value,
            graph_writer=graph_writer,
            wait_for_completion=False,
        )
        return {"facts": facts, "output_facts": output_facts, "added_uids": added_uids}

    def _build_entity_relation(
        self,
        l0_units: Sequence[MemoryUnit],
        grouped_units: Dict[str, List[MemoryUnit]],
        graph_writer: GraphWriteQueue,
    ) -> Dict[str, Any]:
        builder = EntityRelationAutoBuilder(
            semantic_system=self.semantic_graph,
            llm_client=self.llm_client,
            config=EntityRelationBuilderConfig(
                extraction_style=self.config.extraction_style,
                embedding_model=self.config.dedup_embedding_model,
                enable_relation_extraction=self.config.enable_relation_extraction,
                enable_llm_deduplication=self.config.enable_entity_deduplication,
                parallel_workers=self.config.dedup_workers,
            ),
        )
        raw_entities = []
        session_items = list(grouped_units.items()) or [(self.config.sample_id, list(l0_units))]

        def extract_session(units: List[MemoryUnit]) -> List[Dict[str, Any]]:
            return builder.extract_entities_from_l0_units(
                l0_units=list(units),
                reference_date=self.config.reference_date,
                source_id=self.config.sample_id,
                session_type="chat",
            )

        max_workers = min(max(1, self.config.producer_workers), len(session_items))
        if max_workers == 1:
            ordered_results = [extract_session(units) for _, units in session_items]
        else:
            ordered_results = [None] * len(session_items)
            with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="HighLevelEntities") as executor:
                future_to_index = {
                    executor.submit(extract_session, units): index
                    for index, (_, units) in enumerate(session_items)
                }
                for future in as_completed(future_to_index):
                    ordered_results[future_to_index[future]] = future.result()
        for session_results in ordered_results:
            raw_entities.extend(session_results or [])

        if self.config.enable_entity_deduplication and raw_entities:
            builder.llm_client = self.dedup_llm_client
            entities = builder.deduplicate_entities(raw_entities)
        else:
            entities = [builder._convert_raw_to_extracted_entity(entity, f"entity_{idx}") for idx, entity in enumerate(raw_entities)]
        relations = []
        if self.config.enable_relation_extraction and entities:
            builder.llm_client = self.llm_client
            relations = builder.extract_relations_from_entities(list(l0_units), entities, session_type="chat")
        builder.add_to_semantic_system(
            entities=entities,
            relations=relations,
            source_id=self.config.sample_id,
            space_name=TowerSpace.GRAPH_ENTITIES.value,
            graph_writer=graph_writer,
            wait_for_completion=False,
        )
        return {"raw_entities": raw_entities, "entities": entities, "relations": relations}

    def _set_build_state(self, result: HighLevelMemoryBuildResult, **updates: Any) -> None:
        state = {
            "builder": "HighLevelMemoryBuilder",
            "sample_id": self.config.sample_id,
            "config": self.config.checkpoint_config(),
            "result": result.to_dict(),
            "updated_at": datetime.now().isoformat(),
            "completed_operations": getattr(self, "_completed_operations", {}),
        }
        state.update(updates)
        self.semantic_graph.set_high_level_memory_build_state(state)

    @staticmethod
    def _group_by_session(l0_units: Sequence[MemoryUnit]) -> Dict[str, List[MemoryUnit]]:
        grouped: Dict[str, List[MemoryUnit]] = defaultdict(list)
        for unit in l0_units:
            session_id = (unit.metadata or {}).get("session_id") or (unit.raw_data or {}).get("session_id") or "session_1"
            grouped[str(session_id)].append(unit)
        return dict(grouped)

    @staticmethod
    def _session_date(units: Sequence[MemoryUnit]) -> Optional[str]:
        for unit in units:
            value = (unit.metadata or {}).get("session_date") or (unit.raw_data or {}).get("session_date")
            if value and value != "unknown":
                return str(value)
        return None

    def _ensure_spaces(self) -> None:
        MemorySpaceRegistry.initialize_spaces(self.semantic_graph)


def build_high_level_memory(
    semantic_graph: SemanticGraph,
    l0_units: Sequence[MemoryUnit],
    llm_client: LLMClient,
    dedup_llm_client: Optional[LLMClient] = None,
    config: Optional[HighLevelMemoryBuildConfig] = None,
) -> HighLevelMemoryBuildResult:
    builder = HighLevelMemoryBuilder(
        semantic_graph=semantic_graph,
        llm_client=llm_client,
        dedup_llm_client=dedup_llm_client,
        config=config,
    )
    return builder.build_from_l0_units(l0_units)
