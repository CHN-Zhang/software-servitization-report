# mandol/auto_builder/hierarchical_builder.py
"""Utilities for hierarchical builder."""
import json
import logging
from ..utils.logging_config import create_module_logger
import re
from typing import Dict, List, Optional, Any, Union, TYPE_CHECKING, Tuple
from datetime import datetime
from dataclasses import dataclass, field
from dataclasses import fields
import copy
from threading import Lock
from concurrent.futures import ThreadPoolExecutor, as_completed

from .session_tracker import SessionTracker, SessionInfo
from .hierarchical_prompts import (
    HierarchicalPromptManager, 
    ExtractionStyle, 
    L1SummaryType
)
from .l0_views import build_l0_inference_context
from .graph_write_queue import GraphWriteQueue, GraphWriteRequest, dispatch_graph_write_requests
from ..core.memory_space_registry import TowerSpace
from .l1_merge_contracts import resolve_strategy

if TYPE_CHECKING:
    from ..core.semantic_map import SemanticMap
    from ..core.semantic_graph import SemanticGraph
    from ..core.memory_unit import MemoryUnit
    from ..llm.llm_client import LLMClient

logger = create_module_logger("auto_builder.hierarchical_builder")





@dataclass
class HierarchicalBuilderConfig:
    
    extraction_style: str = "default"  # default, locomo, longmemeval
    
    enable_contextual_retrieval: bool = False
    contextual_parallel_workers: int = 60
    
    l1_summary_types: List[str] = field(default_factory=lambda: ["episodic", "knowledge"])
    l1_max_tokens: int = 500
    l1_temperature: float = 0.3
    
    l2_max_tokens: int = 1000
    l2_temperature: float = 0.3
    
    enable_chunking: bool = False
    chunk_size: int = 512
    chunk_overlap: int = 50
    
    enable_deduplication: bool = False
    dedup_similarity_threshold: float = 0.85
    
    l0_space_name: str = TowerSpace.HIERARCHICAL_L0.value
    l1_space_name: str = TowerSpace.HIERARCHICAL_L1.value
    l2_space_name: str = TowerSpace.HIERARCHICAL_L2.value
    
    parallel_workers: int = 30
    
    llm_max_retries: int = 3
    llm_retry_delay: float = 1.0

    dedup_strategy: Optional[str] = None
    merge_scope_id: Optional[str] = None
    merge_source_bindings: Dict[str, Dict[str, str]] = field(default_factory=dict)
    merge_max_candidate_groups: int = 1000
    merge_space_chars: int = 32000
    merge_cache_db: Optional[str] = None
    merge_cache_policy: str = "lru"
    merge_rebuild_ratio: float = 1.0
    merge_rebuild_space_chars: Optional[int] = None
    merge_cache_summary_chars: int = 160
    merge_pressure_ratio: float = 0.8
    merge_release_ratio: float = 0.65
    merge_aggressiveness: str = "balanced"
    merge_similarity_threshold: Optional[float] = None
    merge_api_key: Optional[str] = field(default=None, repr=False)
    merge_base_url: Optional[str] = None
    merge_model: Optional[str] = None
    merge_max_model_calls: int = 50
    merge_custom_strategy: Optional[Any] = field(default=None, repr=False)

    merge_review_backend: str = "cloud_llm"
    fact_mode: str = "off"
    fact_db: Optional[str] = None
    fact_as_of: Optional[str] = None
    fact_keep_summaries: bool = False
    fact_l2_insights: bool = False
    fact_l2_prompt_chars: int = 12000
    fact_l2_related: int = 0
    fact_local_stages: tuple[str, ...] = ()
    fact_local_executable: Optional[str] = None
    fact_local_weights: Optional[str] = None
    fact_local_gpu_layers: int = 99

    @property
    def effective_merge_space_chars(self) -> int:
        """Character budget shared by pressure checks, admission and rebuilding."""
        if self.merge_cache_policy == "rebuild" and self.merge_rebuild_space_chars is not None:
            return self.merge_rebuild_space_chars
        return self.merge_space_chars

    @classmethod
    def from_pipeline(cls, config, **options):
        """Translate the shared public options for every pipeline style."""
        merge_options = {
            item.name: getattr(config, "hierarchical_" + item.name)
            for item in fields(cls)
            if item.name.startswith(("merge_", "fact_")) or item.name == "dedup_strategy"
        }
        return cls(enable_deduplication=config.enable_hierarchical_deduplication,
                   **merge_options, **options)

    def __post_init__(self):
        resolve_strategy(self.dedup_strategy, self.enable_deduplication)
        stages = self.fact_local_stages
        if not isinstance(stages, (tuple, list)) or set(stages) - {"l1", "merge", "l2"}:
            raise ValueError("fact_local_stages accepts l1, merge, l2")
        if stages and not (self.fact_local_executable and self.fact_local_weights):
            raise ValueError("local stages require llama-completion and a GGUF path")
        if "merge" in stages and (self.dedup_strategy == "cloud_llm" or
                                   self.dedup_strategy in ("hybrid", "adaptive_hybrid") and self.merge_review_backend == "cloud_llm"):
            raise ValueError("local merge cannot be combined with cloud review")
        if type(self.fact_local_gpu_layers) is not int or self.fact_local_gpu_layers < 0:
            raise ValueError("invalid GPU layer count")
        if self.fact_mode not in ("off", "rules", "model", "hybrid"):
            raise ValueError("unknown fact_mode")
        if type(self.fact_l2_insights) is not bool:
            raise ValueError("fact_l2_insights must be boolean")
        if self.fact_l2_insights and self.fact_mode == "off":
            raise ValueError("L2 insights require an active fact_mode")
        if type(self.fact_l2_prompt_chars) is not int or self.fact_l2_prompt_chars < 1024:
            raise ValueError("fact_l2_prompt_chars must be at least 1024")
        if type(self.fact_l2_related) is not int or not 0 <= self.fact_l2_related <= 32:
            raise ValueError("fact_l2_related must be between 0 and 32")
        if self.fact_mode != "off":
            if not self.merge_scope_id or self.merge_scope_id.strip().lower() in ("", "unknown"):
                raise ValueError("a project merge_scope_id is required")
            if not self.fact_db or self.fact_db == ":memory:":
                raise ValueError("fact_db must be a persistent SQLite path")
        from .l1_merge_extended import LEVELS
        if self.merge_aggressiveness not in LEVELS:
            raise ValueError("unknown merge_aggressiveness")
        if self.merge_similarity_threshold is not None and (
            type(self.merge_similarity_threshold) not in (int, float)
            or not 0 <= self.merge_similarity_threshold <= 1
        ):
            raise ValueError("merge_similarity_threshold must be in [0, 1]")
        backend = self.dedup_strategy
        if self.merge_cache_db is not None:
            if backend != "adaptive_hybrid" or not self.merge_scope_id or not self.merge_scope_id.strip() or self.merge_scope_id.strip().lower()=="unknown":
                raise ValueError("Cache requires adaptive_hybrid and a trusted scope")
            if not str(self.merge_cache_db).strip() or str(self.merge_cache_db) == ":memory:":
                raise ValueError("Persistent cache file required")
            if self.merge_cache_policy not in ("lru", "lfu", "rebuild"):
                raise ValueError("Unknown cache policy")
            if type(self.merge_cache_summary_chars) is not int or self.merge_cache_summary_chars < 8:
                raise ValueError("Cache excerpt must allow at least 8 characters")
        if backend == "adaptive_hybrid":
            if self.merge_rebuild_space_chars is not None and (
                type(self.merge_rebuild_space_chars) is not int or self.merge_rebuild_space_chars <= 0
            ):
                raise ValueError("merge_rebuild_space_chars must be a positive integer")
            if type(self.merge_space_chars) is not int or self.merge_space_chars <= 0:
                raise ValueError("merge_space_chars must be a positive integer")
            if (not all(type(x) in (float, int) for x in (self.merge_release_ratio, self.merge_pressure_ratio))
                    or not 0 < self.merge_release_ratio < self.merge_pressure_ratio <= 1):
                raise ValueError("Require 0 < release_ratio < pressure_ratio <= 1")
            if self.merge_cache_policy == "rebuild" and (
                type(self.merge_rebuild_ratio) not in (float, int)
                or not self.merge_pressure_ratio <= self.merge_rebuild_ratio <= 1
            ):
                raise ValueError("Require pressure_ratio <= rebuild_ratio <= 1")
        if backend in ("hybrid", "adaptive_hybrid"):
            backend = self.merge_review_backend
            if backend not in ("cloud_llm", "local_llm"):
                raise ValueError("Unknown merge_review_backend")
        if backend in ("cloud_llm", "local_llm") and "merge" not in stages and (not self.merge_base_url or not self.merge_model):
            raise ValueError("model merge requires merge_base_url and merge_model")
        if backend == "cloud_llm" and not self.merge_api_key:
            raise ValueError("cloud_llm requires merge_api_key")
        if self.dedup_strategy == "custom" and not any(
            callable(getattr(self.merge_custom_strategy, method, None))
            for method in ("merge", "merge_result")
        ):
            raise ValueError("custom strategy must implement merge or merge_result")
        if type(self.merge_max_model_calls) is not int or self.merge_max_model_calls < 0:
            raise ValueError("merge_max_model_calls must be nonnegative")
        if type(self.merge_max_candidate_groups) is not int or self.merge_max_candidate_groups < 0:
            raise ValueError("merge_max_candidate_groups must be a nonnegative integer")


@dataclass
class L1ExtractionResult:
    session_id: str
    summary_type: str
    content: str
    unit_uid: str
    source_unit_uids: List[str]
    metadata: Dict[str, Any] = field(default_factory=dict)
    is_structured: bool = False


@dataclass
class L2AggregationResult:
    sample_id: str
    content: str
    unit_uid: str
    source_l1_uids: List[str]
    metadata: Dict[str, Any] = field(default_factory=dict)
    is_structured: bool = False





class HierarchicalAutoBuilder:
    
    def __init__(self,
                 semantic_system: Optional[Union["SemanticMap", "SemanticGraph"]] = None,
                 llm_client: Optional["LLMClient"] = None,
                 config: Optional[HierarchicalBuilderConfig] = None):
        self.semantic_system = semantic_system
        self.llm_client = llm_client
        self.config = config or HierarchicalBuilderConfig()
        
        self.local_model = None
        if self.config.fact_local_stages:
            from .local_qwen import LocalQwen
            self.local_model = LocalQwen(self.config)
        self.topic_memory = None
        if self.config.fact_mode != "off":
            from .topic_memory import TopicMemory
            self.topic_memory = TopicMemory(self.config.fact_db, self.config.merge_scope_id)
        self.session_tracker = SessionTracker()
        
        self.prompt_manager = HierarchicalPromptManager
        
        self._text_splitter = None
        self.last_merge_audit = {}
        self._merge_accounted_plans = set()
        self._merge_stats_lock = Lock()
        from .adaptive_hybrid import ConversationWindow
        self.adaptive_window = ConversationWindow()
        from .summary_cache import SummaryCache
        self.summary_cache = SummaryCache(self.config) if self.config.merge_cache_db else None
        
        self._build_stats = {
            "l0_units_processed": 0,
            "l0_units_enhanced": 0,
            "l1_summaries_generated": 0,
            "l2_insights_generated": 0,
            "sessions_processed": 0,
            "chunks_created": 0,
            "dedup_merged": 0
        }
        
        logger.info("HierarchicalAutoBuilder initialized")
        logger.info(f"   - extraction_style: {self.config.extraction_style}")
        logger.info(f"   - Contextual Retrieval: {'enabled' if self.config.enable_contextual_retrieval else 'disabled'}")
        logger.info(f"   - chunking: {'enabled' if self.config.enable_chunking else 'disabled'}")
    
    
    
    
    def _get_text_splitter(self):
        """Get text splitter."""
        if self._text_splitter is None and self.config.enable_chunking:
            try:
                from langchain_text_splitters import RecursiveCharacterTextSplitter
            except ImportError:
                logger.warning("LangChain is not installed; chunking is unavailable")
                return None
            
            self._text_splitter = RecursiveCharacterTextSplitter(
                chunk_size=self.config.chunk_size,
                chunk_overlap=self.config.chunk_overlap,
                separators=["\n\n", "\n", "。", "！", "？", ".", "!", "?", " ", ""],
                length_function=len
            )
            logger.debug(f"LangChain splitter initialized: chunk_size={self.config.chunk_size}")
        
        return self._text_splitter
    
    def stage_client(self, stage):
        return self.local_model if stage in self.config.fact_local_stages else self.llm_client

    def _ensure_llm_client(self, stage="l1"):
        """Ensure LLM client."""
        if self.stage_client(stage) is None:
            raise RuntimeError("LLM client is not initialized; pass llm_client to the constructor")
    
    def _safe_parse_json(self, text: str) -> Optional[Dict[str, Any]]:
        """Run safe parse JSON."""
        if not text:
            return None
        
        text = text.strip()
        
        if text.startswith('```json'):
            text = text[7:]
        elif text.startswith('```'):
            text = text[3:]
        if text.endswith('```'):
            text = text[:-3]
        text = text.strip()
        
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
        
        try:
            start = text.find('{')
            end = text.rfind('}') + 1
            if start >= 0 and end > start:
                return json.loads(text[start:end])
        except json.JSONDecodeError:
            pass
        
        return None
    
    def _call_llm_with_retry(self, 
                             prompt: str, 
                             temperature: float = 0.3,
                             max_tokens: int = 500,
                             context_id: str = "") -> Optional[str]:
        """Run call LLM with retry."""
        import time
        
        stage = "l2" if context_id.startswith("l2_") else "merge" if context_id.startswith("dedup_") else "l1"
        self._ensure_llm_client(stage)
        client = self.stage_client(stage)
        for attempt in range(self.config.llm_max_retries):
            try:
                response = client.generate_answer(
                    **({"stage": stage} if client is self.local_model else {}),
                    prompt=prompt,
                    temperature=temperature,
                    max_tokens=max_tokens
                )
                return response
            except Exception as e:
                logger.warning(f"LLM call failed ({context_id}), attempt {attempt + 1}: {e}")
                if attempt < self.config.llm_max_retries - 1:
                    time.sleep(self.config.llm_retry_delay)
        
        logger.error(f"LLM call failed ({context_id}): all retries exhausted")
        return None
    
    
    
    
    def enhance_l0_with_context(self,
                                l0_units: List["MemoryUnit"],
                                session_date: Optional[str] = None,
                                participants: Optional[List[str]] = None,
                                custom_prompt: Optional[str] = None) -> List[Dict[str, Any]]:
        """Run enhance L0 with context."""
        if not self.config.enable_contextual_retrieval:
            logger.debug("Contextual Retrieval is disabled; skipping enhancement")
            return []
        
        self._ensure_llm_client()
        
        logger.info(f"Starting Contextual Retrieval enhancement: {len(l0_units)} units")
        
        full_transcript = self._build_full_transcript(l0_units)
        
        session_date = session_date or datetime.now().strftime("%Y-%m-%d")
        participants = participants or ["Speaker_A", "Speaker_B"]
        
        enhanced_units = []
        
        def enhance_single_unit(unit: "MemoryUnit") -> Optional[Dict[str, Any]]:
            """Run enhance single unit."""
            original_content = unit.raw_data.get("text_content", "")
            speaker = unit.raw_data.get("speaker", unit.metadata.get("speaker", "Unknown"))
            
            if not original_content or len(original_content.strip()) < 10:
                return None
            
            prompt = self.prompt_manager.get_contextual_retrieval_prompt(
                session_date=session_date,
                participants=participants,
                full_session_transcript=full_transcript,
                speaker=speaker,
                message_text=original_content,
                custom_prompt=custom_prompt
            )
            
            enhanced_content = self._call_llm_with_retry(
                prompt=prompt,
                temperature=0.1,
                max_tokens=300,
                context_id=f"enhance_{unit.uid}"
            )
            
            if enhanced_content:
                return {
                    "uid": unit.uid,
                    "original_content": original_content,
                    "enhanced_content": enhanced_content.strip(),
                    "speaker": speaker
                }
            return None
        
        with ThreadPoolExecutor(max_workers=self.config.contextual_parallel_workers) as executor:
            futures = {executor.submit(enhance_single_unit, unit): unit for unit in l0_units}
            
            for future in as_completed(futures):
                result = future.result()
                if result:
                    enhanced_units.append(result)
                    self._build_stats["l0_units_enhanced"] += 1
        
        logger.info(f"Contextual Retrieval enhancement completed: {len(enhanced_units)} units")
        return enhanced_units
    
    def _build_full_transcript(self, l0_units: List["MemoryUnit"]) -> str:
        """Build full transcript."""
        lines = []
        for i, unit in enumerate(l0_units, 1):
            speaker = unit.raw_data.get("speaker", unit.metadata.get("speaker", "Unknown"))
            content = unit.raw_data.get("text_content", "")
            if content:
                lines.append(f"[{i}] {speaker}: {content}")
        return "\n".join(lines)
    
    
    
    
    def extract_l1_from_l0_units(self,
                                  l0_units: List["MemoryUnit"],
                                  session_id: str = "session_default",
                                  session_date: Optional[str] = None,
                                  participants: Optional[List[str]] = None,
                                  summary_types: Optional[List[str]] = None,
                                  custom_prompts: Optional[Dict[str, str]] = None) -> List[L1ExtractionResult]:
        """Args: session_id: Session ID Returns:."""
        atoms = []
        if self.topic_memory is not None:
            from .atomic_memory import extract
            atoms = extract(self, l0_units, session_id, session_date)
            self._build_stats["l1_summaries_generated"] += len(atoms)
            if not self.config.fact_keep_summaries:
                return atoms
        return atoms + self._extract_summaries(l0_units, session_id, session_date, participants,
                                               summary_types, custom_prompts)

    def _extract_summaries(self, l0_units, session_id, session_date, participants,
                           summary_types, custom_prompts):
        self._ensure_llm_client()
        
        logger.info(f"Starting L1 extraction: session={session_id}, units={len(l0_units)}")
        
        if summary_types is None:
            if self.config.extraction_style == ExtractionStyle.LOCOMO.value:
                summary_types = L1SummaryType.locomo_types()
            elif self.config.extraction_style == ExtractionStyle.LONGMEMEVAL.value:
                summary_types = L1SummaryType.longmemeval_types()
            else:
                summary_types = self.config.l1_summary_types
        
        l0_content = self._merge_l0_content(l0_units)
        
        if self.config.enable_chunking and len(l0_content) > self.config.chunk_size * 2:
            return self._extract_l1_with_chunking(
                l0_content=l0_content,
                l0_units=l0_units,
                session_id=session_id,
                session_date=session_date,
                participants=participants,
                summary_types=summary_types,
                custom_prompts=custom_prompts
            )
        
        results = []
        session_date = session_date or datetime.now().strftime("%Y-%m-%d")
        participants = participants or ["Speaker_A", "Speaker_B"]
        
        for summary_type in summary_types:
            try:
                prompt = self.prompt_manager.get_l1_prompt(
                    summary_type=summary_type,
                    content=l0_content,
                    extraction_style=self.config.extraction_style,
                    session_id=session_id,
                    session_date=session_date,
                    participants=participants,
                    custom_prompt=custom_prompts.get(f"l1_{summary_type}") if custom_prompts else None
                )
                
                response = self._call_llm_with_retry(
                    prompt=prompt,
                    temperature=self.config.l1_temperature,
                    max_tokens=self.config.l1_max_tokens,
                    context_id=f"l1_{session_id}_{summary_type}"
                )
                
                if not response:
                    continue
                
                is_structured = (summary_type == L1SummaryType.STRUCTURED.value or 
                                self.config.extraction_style == ExtractionStyle.LONGMEMEVAL.value)
                
                uid = self._l1_uid(session_id, summary_type, l0_units, response)
                result = L1ExtractionResult(
                    session_id=session_id,
                    summary_type=summary_type,
                    content=response.strip(),
                    unit_uid=uid,
                    source_unit_uids=[u.uid for u in l0_units],
                    metadata={
                        "extraction_style": self.config.extraction_style,
                        "session_date": session_date,
                        "participants": participants,
                        "created_at": datetime.now().isoformat()
                    },
                    is_structured=is_structured
                )
                
                results.append(result)
                self._build_stats["l1_summaries_generated"] += 1
                
                logger.debug(f"    L1 {summary_type}: {uid}")
                
            except Exception as e:
                    logger.error(f"    L1 {summary_type} extraction failed: {e}")
        
        self._build_stats["l0_units_processed"] += len(l0_units)
        logger.info(f"L1 extraction completed: {len(results)} summaries")
        return results
    
    def _extract_l1_with_chunking(self,
                                   l0_content: str,
                                   l0_units: List["MemoryUnit"],
                                   session_id: str,
                                   session_date: Optional[str],
                                   participants: Optional[List[str]],
                                   summary_types: List[str],
                                   custom_prompts: Optional[Dict[str, str]]) -> List[L1ExtractionResult]:
        """Extract L1 with chunking."""
        text_splitter = self._get_text_splitter()
        if text_splitter is None:
            logger.warning("Chunker is unavailable; falling back to regular extraction")
            chunks = [l0_content[:self.config.chunk_size * 3]]
        else:
            chunks = text_splitter.split_text(l0_content)
        
        logger.info(f"Long text chunked into {len(chunks)} chunks")
        self._build_stats["chunks_created"] += len(chunks)
        
        results = []
        session_date = session_date or datetime.now().strftime("%Y-%m-%d")
        participants = participants or ["Speaker_A", "Speaker_B"]
        
        for chunk_idx, chunk_content in enumerate(chunks):
            context_id = f"chunk_{chunk_idx + 1}"
            
            for summary_type in summary_types:
                try:
                    prompt = self.prompt_manager.get_l1_prompt(
                        summary_type=summary_type,
                        content=chunk_content,
                        extraction_style=self.config.extraction_style,
                        session_id=session_id,
                        session_date=session_date,
                        participants=participants,
                        context_id=context_id,
                        session_info=f"Chunk {chunk_idx + 1}/{len(chunks)}",
                        custom_prompt=custom_prompts.get(f"l1_{summary_type}") if custom_prompts else None
                    )
                    
                    response = self._call_llm_with_retry(
                        prompt=prompt,
                        temperature=self.config.l1_temperature,
                        max_tokens=self.config.l1_max_tokens,
                        context_id=f"l1_{session_id}_{summary_type}_{context_id}"
                    )
                    
                    if not response:
                        continue
                    
                    uid = self._l1_uid(session_id, summary_type, l0_units, response, context_id)
                    result = L1ExtractionResult(
                        session_id=session_id,
                        summary_type=summary_type,
                        content=response.strip(),
                        unit_uid=uid,
                        source_unit_uids=[u.uid for u in l0_units],
                        metadata={
                            "extraction_style": self.config.extraction_style,
                            "session_date": session_date,
                            "participants": participants,
                            "chunk_index": chunk_idx,
                            "total_chunks": len(chunks),
                            "created_at": datetime.now().isoformat()
                        },
                        is_structured=(summary_type == L1SummaryType.STRUCTURED.value)
                    )
                    
                    results.append(result)
                    self._build_stats["l1_summaries_generated"] += 1
                    
                except Exception as e:
                    logger.error(f"    L1 {summary_type} chunk {chunk_idx} failed: {e}")
        
        self._build_stats["l0_units_processed"] += len(l0_units)
        return results
    
    
    # Dataset-specific handling used by the reproduction workflow.
    
    
    def aggregate_l2_from_l1(self,
                             l1_results: List[L1ExtractionResult],
                             sample_id: str = "sample_default",
                             participants: Optional[List[str]] = None,
                             custom_prompt: Optional[str] = None) -> Optional[L2AggregationResult]:
        """Args: sample_id: Sample ID Returns:."""
        if not l1_results:
            logger.warning("No L1 results; skipping L2 aggregation")
            return None
        
        if self.topic_memory is not None:
            atoms = [r for r in l1_results if r.summary_type == "atomic_v2"]
            if atoms:
                from .topic_memory import aggregate
                summaries = [r for r in l1_results if r.summary_type != "atomic_v2"]
                narrative = (self._aggregate_summaries(summaries, sample_id, participants, custom_prompt)
                             if summaries else None)
                result = aggregate(self, atoms, sample_id, narrative)
                if not narrative:
                    self._build_stats["l2_insights_generated"] += 1
                return result
        return self._aggregate_summaries(l1_results, sample_id, participants, custom_prompt)

    def _aggregate_summaries(self, l1_results, sample_id, participants, custom_prompt):
        self._ensure_llm_client("l2")
        
        logger.info(f"Starting L2 aggregation: sample={sample_id}, L1_count={len(l1_results)}")
        
        participants = participants or ["Speaker_A", "Speaker_B"]
        
        if self.config.extraction_style == ExtractionStyle.LOCOMO.value:
            return self._aggregate_l2_locomo_style(l1_results, sample_id, participants, custom_prompt)
        elif self.config.extraction_style == ExtractionStyle.LONGMEMEVAL.value:
            return self._aggregate_l2_longmemeval_style(l1_results, sample_id, custom_prompt)
        else:
            return self._aggregate_l2_default_style(l1_results, sample_id, custom_prompt)
    
    def _aggregate_l2_default_style(self,
                                     l1_results: List[L1ExtractionResult],
                                     sample_id: str,
                                     custom_prompt: Optional[str]) -> Optional[L2AggregationResult]:
        """Run aggregate L2 default style."""
        summaries_text = "\n\n".join([
            f"[{r.summary_type} - {r.session_id}]: {r.content}"
            for r in l1_results
        ])
        
        prompt = self.prompt_manager.get_l2_prompt(
            extraction_style="default",
            summaries=summaries_text,
            custom_prompt=custom_prompt
        )
        
        response = self._call_llm_with_retry(
            prompt=prompt,
            temperature=self.config.l2_temperature,
            max_tokens=self.config.l2_max_tokens,
            context_id=f"l2_{sample_id}"
        )
        
        if not response:
            return None
        
        uid = f"{sample_id}_L2_insight_{int(datetime.now().timestamp())}"
        result = L2AggregationResult(
            sample_id=sample_id,
            content=response.strip(),
            unit_uid=uid,
            source_l1_uids=[r.unit_uid for r in l1_results],
            metadata={
                "extraction_style": "default",
                "created_at": datetime.now().isoformat()
            },
            is_structured=False
        )
        
        self._build_stats["l2_insights_generated"] += 1
        logger.info(f"L2 aggregation completed: {uid}")
        return result
    
    def _aggregate_l2_locomo_style(self,
                                    l1_results: List[L1ExtractionResult],
                                    sample_id: str,
                                    participants: List[str],
                                    custom_prompt: Optional[str]) -> Optional[L2AggregationResult]:
        """Run aggregate L2 locomo style."""
        session_data_lines = []
        dates = []
        
        for r in l1_results:
            parsed = self._safe_parse_json(r.content)
            if parsed:
                session_date = parsed.get("session_date", "unknown")
                if session_date and session_date != "unknown":
                    dates.append(session_date)
                
                session_data_lines.append(f"\n--- {r.session_id} ({session_date}) ---")
                session_data_lines.append(f"Topic: {parsed.get('session_topic', 'General')}")
                
                events = parsed.get("structured_events", [])
                if events:
                    session_data_lines.append("Events:")
                    for e in events[:10]:
                        session_data_lines.append(
                            f"  - {e.get('event_name', 'Unknown')} "
                            f"[{e.get('event_type', 'Unknown')}] "
                            f"on {e.get('date', 'unknown')}"
                        )
                
                state_updates = parsed.get("state_updates", [])
                if state_updates:
                    session_data_lines.append("State Changes:")
                    for s in state_updates[:5]:
                        session_data_lines.append(
                            f"  - {s.get('entity', 'Unknown')}'s {s.get('attribute', 'status')}: "
                            f"{s.get('old_value', '?')} -> {s.get('new_value', '?')}"
                        )

                countables = parsed.get("countable_items", [])
                if countables:
                    session_data_lines.append("Countable Items:")
                    for c in countables[:8]:
                        session_data_lines.append(
                            f"  - {c.get('by_whom', 'Someone')} {c.get('action', 'did')} "
                            f"{c.get('item_name', 'something')} ({c.get('category', 'Other')})"
                        )

                key_facts = parsed.get("key_facts", [])
                if key_facts:
                    session_data_lines.append("Key Facts:")
                    for fact in key_facts[:5]:
                        session_data_lines.append(
                            f"  - [{fact.get('fact_type', 'Fact')}] {fact.get('subject', 'Unknown')}: "
                            f"{fact.get('fact', '')}"
                        )
            else:
                session_data_lines.append(f"\n--- {r.session_id} ---")
                session_data_lines.append(r.content[:500])
        
        first_date = min(dates) if dates else "unknown"
        last_date = max(dates) if dates else "unknown"
        time_range = f"{first_date} to {last_date}"
        
        prompt = self.prompt_manager.get_l2_prompt(
            extraction_style="locomo",
            sample_id=sample_id,
            total_sessions=len(l1_results),
            participants=participants,
            time_range=time_range,
            session_data="\n".join(session_data_lines),
            first_session_date=first_date,
            last_session_date=last_date,
            aggregation_time=datetime.now().isoformat(),
            custom_prompt=custom_prompt
        )
        
        response = self._call_llm_with_retry(
            prompt=prompt,
            temperature=self.config.l2_temperature,
            max_tokens=self.config.l2_max_tokens * 2,
            context_id=f"l2_locomo_{sample_id}"
        )
        
        if not response:
            return None

        if not self._safe_parse_json(response):
            raise ValueError(
                f"LoCoMo L2 aggregation returned invalid JSON for {sample_id}; "
                f"response_length={len(response)}"
            )
        
        uid = f"{sample_id}_L2_aggregation_{int(datetime.now().timestamp())}"
        result = L2AggregationResult(
            sample_id=sample_id,
            content=response.strip(),
            unit_uid=uid,
            source_l1_uids=[r.unit_uid for r in l1_results],
            metadata={
                "extraction_style": "locomo",
                "time_range": time_range,
                "total_sessions": len(l1_results),
                "created_at": datetime.now().isoformat()
            },
            is_structured=True
        )
        
        self._build_stats["l2_insights_generated"] += 1
        logger.info(f"L2 LoCoMo aggregation completed: {uid}")
        return result
    
    def _aggregate_l2_longmemeval_style(self,
                                         l1_results: List[L1ExtractionResult],
                                         sample_id: str,
                                         custom_prompt: Optional[str]) -> Optional[L2AggregationResult]:
        """Run aggregate L2 longmemeval style."""
        chunk_summaries = []
        for r in l1_results:
            parsed = self._safe_parse_json(r.content)
            if parsed:
                summary = parsed.get("summary", r.content[:200])
                chunk_summaries.append(f"Chunk {r.metadata.get('chunk_index', '?')}: {summary}")
            else:
                chunk_summaries.append(f"Chunk: {r.content[:200]}")
        
        prompt = self.prompt_manager.get_l2_prompt(
            extraction_style="longmemeval",
            total_chunks=len(l1_results),
            chunk_summaries="\n".join(chunk_summaries),
            custom_prompt=custom_prompt
        )
        
        response = self._call_llm_with_retry(
            prompt=prompt,
            temperature=self.config.l2_temperature,
            max_tokens=self.config.l2_max_tokens,
            context_id=f"l2_longmemeval_{sample_id}"
        )
        
        if not response:
            return None
        
        uid = f"{sample_id}_L2_synthesis_{int(datetime.now().timestamp())}"
        result = L2AggregationResult(
            sample_id=sample_id,
            content=response.strip(),
            unit_uid=uid,
            source_l1_uids=[r.unit_uid for r in l1_results],
            metadata={
                "extraction_style": "longmemeval",
                "total_chunks": len(l1_results),
                "created_at": datetime.now().isoformat()
            },
            is_structured=True
        )
        
        self._build_stats["l2_insights_generated"] += 1
        logger.info(f"L2 LongMemEval aggregation completed: {uid}")
        return result
    
    
    
    
    def deduplicate_l1(self,
                       l1_results: List[L1ExtractionResult],
                       custom_prompt: Optional[str] = None) -> List[L1ExtractionResult]:
        """Deduplicate L1."""
        if not self.config.enable_deduplication or len(l1_results) <= 1:
            return l1_results
        
        self._ensure_llm_client("merge")
        
        logger.info(f"Starting L1 deduplication: {len(l1_results)} items")
        
        by_type: Dict[str, List[L1ExtractionResult]] = {}
        for r in l1_results:
            if r.summary_type not in by_type:
                by_type[r.summary_type] = []
            by_type[r.summary_type].append(r)
        
        deduplicated = []
        
        for summary_type, results in by_type.items():
            if len(results) <= 1:
                deduplicated.extend(results)
                continue
            
            summaries_json = json.dumps([
                {"id": r.unit_uid, "content": r.content[:500]}
                for r in results
            ], ensure_ascii=False, indent=2)
            
            prompt = self.prompt_manager.get_deduplication_prompt(
                summaries=summaries_json,
                custom_prompt=custom_prompt
            )
            
            response = self._call_llm_with_retry(
                prompt=prompt,
                temperature=0.1,
                max_tokens=1000,
                context_id=f"dedup_{summary_type}"
            )
            
            if not response:
                deduplicated.extend(results)
                continue
            
            parsed = self._safe_parse_json(response)
            if not parsed:
                deduplicated.extend(results)
                continue
            
            # Keep omitted records. Only a valid, disjoint group authorizes
            # dropping its non-representative IDs in the replay strategy.
            known = {r.unit_uid for r in results}
            groups = parsed.get("merged_items", []) if isinstance(parsed, dict) else None
            unique = parsed.get("unique_items", []) if isinstance(parsed, dict) else None
            if not isinstance(groups, list) or not isinstance(unique, list) or any(
                not isinstance(uid, str) or uid not in known for uid in unique
            ):
                deduplicated.extend(results)
                continue
            claimed = set(unique)
            removed = {}
            for group in groups:
                members = group.get("merged_from") if isinstance(group, dict) else None
                if (not isinstance(members, list) or not members
                        or any(not isinstance(uid, str) or uid not in known for uid in members)
                        or len(set(members)) != len(members) or claimed.intersection(members)):
                    removed.clear()
                    break
                claimed.update(members)
                removed.update(dict.fromkeys(members[1:], members[0]))
            if hasattr(self, "_legacy_uid_map"):
                self._legacy_uid_map.update(removed)
            self._build_stats["dedup_merged"] += len(removed)
            deduplicated.extend(r for r in results if r.unit_uid not in removed)

        logger.info(f"L1 deduplication completed: {len(l1_results)} -> {len(deduplicated)}")
        return deduplicated

    def _l1_uid(self, session_id, summary_type, l0_units, response, context_id=None):
        if resolve_strategy(self.config.dedup_strategy, self.config.enable_deduplication) not in ("original", "none"):
            from .l1_merge_contracts import digest
            key = digest({"session": session_id, "type": summary_type,
                          "style": self.config.extraction_style, "sources": sorted(u.uid for u in l0_units),
                          "content": response.strip(), "chunk": context_id})
            return f"{session_id}_L1_{summary_type}_{key[:32]}"
        suffix = f"{context_id}_" if context_id else ""
        return f"{session_id}_L1_{summary_type}_{suffix}{int(datetime.now().timestamp())}"

    def access_memory(self, session_id, uid, *, summary_only=False):
        """Fetch by representative or original UID. Only full reads affect replacement."""
        if not self.summary_cache:
            raise ValueError("Set merge_cache_db to enable the persistent cache")
        with self.adaptive_window.lock:
            return self.summary_cache.lookup((self.config.merge_scope_id, session_id), uid, summary_only)

    def archive_l2(self, session_id, query="", budget=512):
        """Bounded recent L2 excerpts with links to original L1 records."""
        if not self.summary_cache:
            raise ValueError("Set merge_cache_db to enable the persistent cache")
        return self.summary_cache.summaries((self.config.merge_scope_id, session_id), query, budget)

    def merge_l1(self, l1_results, custom_prompt=None):
        """Preserve the public list-returning API."""
        return self.merge_l1_result(l1_results, custom_prompt).records

    def merge_l1_result(self, l1_results, custom_prompt=None):
        """Dispatch once and commit validated results and statistics centrally."""
        from .l1_merge_contracts import MergeResult
        from .l1_merge_strategies import execute_strategy, get_merge_strategy

        name = resolve_strategy(self.config.dedup_strategy, self.config.enable_deduplication)
        originals = list(l1_results)
        self.last_merge_audit = {}
        atoms = [r for r in originals if r.summary_type == "atomic_v2"]
        if atoms and self.topic_memory is not None:
            from .atomic_memory import merge_atoms
            reviewer = self.local_model if "merge" in self.config.fact_local_stages else None
            facts, details = merge_atoms(atoms, self.config.merge_scope_id, reviewer,
                                         self.config.merge_max_model_calls)
            summaries = [r for r in originals if r.summary_type != "atomic_v2"]
            other = self.merge_l1_result(summaries, custom_prompt) if summaries else MergeResult([])
            # Narrative policies never receive raw fact records. Account for their merges separately.
            mapping = details["uid_map"] + list(other.audit.get("uid_map", []))
            result = MergeResult(facts + other.records, {"atomic": details, "uid_map": mapping,
                                 "summary_audit": other.audit, "errors": other.audit.get("errors", [])})
            name = "atomic_v2+" + name if summaries else "atomic_v2"
        elif len({r.unit_uid for r in originals}) != len(originals):
            result = MergeResult(copy.deepcopy(originals), {
                "status": "batch_fallback", "errors": ["DUPLICATE_INPUT_UID"], "uid_map": [],
            })
        else:
            strategy = self.config.merge_custom_strategy if name == "custom" else get_merge_strategy(name)
            result = execute_strategy(strategy, self, originals, custom_prompt)
            if not all(isinstance(record, L1ExtractionResult) for record in result.records):
                raise ValueError("Strategy must return L1ExtractionResult records")
            if len({r.unit_uid for r in result.records}) != len(result.records):
                raise ValueError("Duplicate output UID from strategy")
            from .l1_merge_contracts import STRATEGIES as builtin_names
            if name == "custom" or name not in builtin_names:
                from ..consolidation.provenance import validate_plugin_output
                mapping = validate_plugin_output(self.config, originals, result)
                result = MergeResult(result.records, {**result.audit, "uid_map": mapping})

        count = max(0, len(originals) - len(result.records))
        audit = dict(result.audit)
        if name == "adaptive_hybrid":
            count = audit.get("merged_count", count)
        elif name == "atomic_v2+adaptive_hybrid":
            count = len(atoms) - len(facts) + other.audit.get("merged_count", 0)
        audit.update(strategy=name, merged_count=count)
        audit.setdefault("status", "applied" if result.records != originals else "unchanged")
        audit.setdefault("errors", [])
        if count:
            plan = (audit.get("receipt") or {}).get("plan_id")
            key = (name, plan or (tuple(r.unit_uid for r in originals),
                                  tuple(r.unit_uid for r in result.records)))
            with self._merge_stats_lock:
                if key not in self._merge_accounted_plans:
                    self._build_stats["dedup_merged"] += count - audit.get("summary_audit", {}).get("merged_count", 0)
                    self._merge_accounted_plans.add(key)
        self.last_merge_audit = copy.deepcopy(audit)
        return MergeResult(result.records, audit)

    def add_to_semantic_system(self,
                               l1_results: Optional[List[L1ExtractionResult]] = None,
                               l2_result: Optional[L2AggregationResult] = None,
                               rebuild_index: bool = True,
                               graph_writer: Optional[GraphWriteQueue] = None,
                               wait_for_completion: bool = True) -> Dict[str, int]:
        """Add to semantic system."""
        if self.semantic_system is None:
            raise RuntimeError("Semantic system is not initialized")

        if resolve_strategy(self.config.dedup_strategy, self.config.enable_deduplication) not in ("original", "none"):
            # Validate the entire batch before queuing any write. Metadata IDs
            # alone are not evidence that the referenced source actually exists.
            existing = getattr(self.semantic_system, "get_unit", None)
            sources = {uid for r in (l1_results or []) for uid in r.source_unit_uids}
            missing = [uid for uid in sources if existing is None or existing(uid) is None]
            if missing:
                raise ValueError(f"Missing L0 source references: {sorted(missing)}")
            available_l1 = {r.unit_uid for r in (l1_results or [])}
            if l2_result:
                for uid in l2_result.source_l1_uids:
                    old = existing(uid) if existing and uid not in available_l1 else None
                    if uid not in available_l1 and (old is None or old.metadata.get("layer") != "L1"):
                        raise ValueError(f"Missing effective L1 reference: {uid}")
        
        from ..core.memory_unit import MemoryUnit
        
        stats = {"l1_added": 0, "l2_added": 0}
        write_requests: List[GraphWriteRequest] = []
        
        if l1_results:
            for r in l1_results:
                try:
                    unit = MemoryUnit(
                        uid=r.unit_uid,
                        raw_data={
                            "text_content": r.content,
                            "summary_type": r.summary_type,
                            "session_id": r.session_id,
                            "is_structured": r.is_structured
                        },
                        metadata={
                            "layer": "L1",
                            **r.metadata,
                            "source_unit_uids": r.source_unit_uids
                        }
                    )
                    
                    if r.is_structured:
                        parsed = self._safe_parse_json(r.content)
                        if parsed:
                            retrieval_text = self._build_retrieval_text_from_structured(parsed, r.summary_type)
                        else:
                            retrieval_text = r.content
                    else:
                        retrieval_text = r.content
                    
                    space_name = self.config.l1_space_name
                    
                    write_requests.append(GraphWriteRequest(
                        unit=unit,
                        explicit_content_for_embedding=retrieval_text,
                        content_type_for_embedding="text",
                        space_names=[space_name],
                        index_update_mode="none",
                        generate_sparse_embedding=False,
                        source="hierarchical_l1",
                        metadata={"unit_uid": r.unit_uid, "summary_type": r.summary_type},
                    ))
                    
                    stats["l1_added"] += 1
                    
                except Exception as e:
                    logger.error(f"Failed to add L1 unit {r.unit_uid}: {e}")
        
        if l2_result:
            try:
                unit = MemoryUnit(
                    uid=l2_result.unit_uid,
                    raw_data={
                        "text_content": l2_result.content,
                        "sample_id": l2_result.sample_id,
                        "is_structured": l2_result.is_structured
                    },
                    metadata={
                        "layer": "L2",
                        **l2_result.metadata,
                        "source_l1_uids": l2_result.source_l1_uids
                    }
                )
                
                if l2_result.is_structured:
                    parsed = self._safe_parse_json(l2_result.content)
                    if parsed:
                        retrieval_text = self._build_retrieval_text_from_l2(parsed)
                    else:
                        retrieval_text = l2_result.content
                else:
                    retrieval_text = l2_result.content
                
                write_requests.append(GraphWriteRequest(
                    unit=unit,
                    explicit_content_for_embedding=retrieval_text,
                    content_type_for_embedding="text",
                    space_names=[self.config.l2_space_name],
                    index_update_mode="none",
                    generate_sparse_embedding=False,
                    source="hierarchical_l2",
                    metadata={"unit_uid": l2_result.unit_uid, "sample_id": l2_result.sample_id},
                ))
                
                stats["l2_added"] += 1
                
            except Exception as e:
                logger.error(f"Failed to add L2 unit {l2_result.unit_uid}: {e}")
        
        if write_requests:
            dispatch_graph_write_requests(
                semantic_system=self.semantic_system,
                requests=write_requests,
                graph_writer=graph_writer,
                wait_for_completion=wait_for_completion or rebuild_index,
            )

        
        if rebuild_index:
            if hasattr(self.semantic_system, 'build_faiss_index'):
                self.semantic_system.build_faiss_index()
            elif hasattr(self.semantic_system, 'build_semantic_map_index'):
                self.semantic_system.build_semantic_map_index()
        
        logger.info(f"Added to semantic system: L1={stats['l1_added']}, L2={stats['l2_added']}")
        return stats
    
    def _build_retrieval_text_from_structured(self, parsed: Dict, summary_type: str) -> str:
        """Build retrieval text from structured."""
        if summary_type == "atomic_v2":
            return " ".join(str(parsed[k]) for k in ("subject", "attribute", "environment",
                            "status", "value", "day", "reason", "quote") if parsed.get(k))
        parts = []
        
        if summary_type == L1SummaryType.STRUCTURED.value:
            parts.append(parsed.get("session_topic", ""))
            
            for event in parsed.get("structured_events", [])[:5]:
                parts.append(event.get("event_name", ""))
            
            for fact in parsed.get("key_facts", [])[:5]:
                parts.append(fact.get("fact", ""))
        else:
            parts.append(parsed.get("summary", ""))
            
            for fact in parsed.get("key_facts", [])[:5]:
                parts.append(fact.get("fact", ""))
            
            for topic in parsed.get("main_topics", [])[:5]:
                parts.append(topic)
        
        return " ".join(
            text for text in (self._stringify_retrieval_part(part) for part in parts) if text
        )
    
    def _build_retrieval_text_from_l2(self, parsed: Dict) -> str:
        """Build retrieval text from L2."""
        parts = []
        
        if parsed.get("schema") == "topics_v2":
            from .topic_memory import retrieval_text
            return retrieval_text(parsed)
        if "global_statistics" in parsed:
            parts.append(f"Total events: {parsed.get('global_statistics', {}).get('total_unique_events', 0)}")
            
            for snapshot in parsed.get("character_status_snapshot", [])[:3]:
                person = snapshot.get("person", "")
                status = snapshot.get("status_at_end", {})
                parts.append(f"{person}: {status.get('job', '')} at {status.get('location', '')}")
            
            for insight in parsed.get("cross_session_insights", [])[:3]:
                parts.append(insight)
        
        elif "narrative_summary" in parsed:
            parts.append(parsed.get("narrative_summary", ""))
            
            for fact in parsed.get("critical_facts", [])[:5]:
                parts.append(fact.get("fact", ""))
        
        return " ".join(
            text for text in (self._stringify_retrieval_part(part) for part in parts) if text
        )

    @staticmethod
    def _stringify_retrieval_part(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, (dict, list, tuple)):
            try:
                return json.dumps(value, ensure_ascii=False)
            except TypeError:
                return str(value)
        return str(value)
    
    
    
    
    def run_full_pipeline(self,
                          l0_units: List["MemoryUnit"],
                          session_id: str = "session_default",
                          sample_id: Optional[str] = None,
                          session_date: Optional[str] = None,
                          participants: Optional[List[str]] = None,
                          build_l1: bool = True,
                          build_l2: bool = True,
                          add_to_system: bool = True,
                          custom_prompts: Optional[Dict[str, str]] = None,
                          graph_writer: Optional[GraphWriteQueue] = None) -> Dict[str, Any]:
        """Args: session_id: Session ID Returns:."""
        start_time = datetime.now()
        sample_id = sample_id or session_id
        
        logger.info(f"\n{'='*60}")
        logger.info("Hierarchical memory build pipeline")
        logger.info(f"   - extraction_style: {self.config.extraction_style}")
        logger.info(f"   - Session: {session_id}")
        logger.info(f"   - L0 units: {len(l0_units)}")
        logger.info(f"{'='*60}")
        
        result = {
            "session_id": session_id,
            "sample_id": sample_id,
            "success": False,
            "l0_enhanced": [],
            "l1_results": [],
            "l2_result": None,
            "stats": {},
            "errors": [],
            "build_time": 0
        }
        
        try:
            if self.config.enable_contextual_retrieval:
                result["l0_enhanced"] = self.enhance_l0_with_context(
                    l0_units=l0_units,
                    session_date=session_date,
                    participants=participants,
                    custom_prompt=custom_prompts.get("contextual_retrieval") if custom_prompts else None
                )
            
            if build_l1:
                l1_results = self.extract_l1_from_l0_units(
                    l0_units=l0_units,
                    session_id=session_id,
                    session_date=session_date,
                    participants=participants,
                    custom_prompts=custom_prompts
                )
                
                merged = self.merge_l1_result(l1_results,
                    custom_prompt=custom_prompts.get("deduplication") if custom_prompts else None)
                l1_results = merged.records
                result["merge_audit"] = merged.audit
                
                result["l1_results"] = l1_results
            
            if build_l2 and result["l1_results"]:
                result["l2_result"] = self.aggregate_l2_from_l1(
                    l1_results=result["l1_results"],
                    sample_id=sample_id,
                    participants=participants,
                    custom_prompt=custom_prompts.get("l2") if custom_prompts else None
                )
            
            if build_l2 and self.summary_cache:
                result["archive_l2"] = self.archive_l2(session_id)
            if add_to_system and self.semantic_system is not None:
                add_stats = self.add_to_semantic_system(
                    l1_results=result["l1_results"],
                    l2_result=result["l2_result"],
                    graph_writer=graph_writer,
                    wait_for_completion=graph_writer is None,
                )
                result["stats"]["added"] = add_stats
            
            result["success"] = True
            self._build_stats["sessions_processed"] += 1
            
        except Exception as e:
            logger.error(f"Pipeline failed: {e}")
            import traceback
            logger.debug(traceback.format_exc())
            result["errors"].append(str(e))
        
        result["build_time"] = (datetime.now() - start_time).total_seconds()
        result["stats"]["build"] = self._build_stats.copy()
        
        logger.info(f"\n{'='*60}")
        logger.info("Pipeline completed")
        logger.info(f"   - L1 summaries: {len(result['l1_results'])}")
        logger.info(f"   - L2 insight: {'yes' if result['l2_result'] else 'no'}")
        logger.info(f"   - elapsed: {result['build_time']:.2f}s")
        logger.info(f"{'='*60}\n")
        
        return result
    
    
    
    
    
    def add_unit_with_session(self,
                             unit: "MemoryUnit",
                             session_id: str = "session_default",
                             session_type: str = "default",
                             session_metadata: Optional[Dict] = None,
                             **add_unit_kwargs) -> bool:
        """Args: session_id: Session ID Returns:."""
        if self.semantic_system is None:
            logger.error("Semantic system is not initialized")
            return False
        
        try:
            if unit.metadata is None:
                unit.metadata = {}
            
            unit.metadata.update({
                "session_id": session_id,
                "session_type": session_type,
                "session_metadata": session_metadata or {},
                "added_at": datetime.now().isoformat()
            })
            
            l0_space_name = self.config.l0_space_name
            space_names = add_unit_kwargs.get("space_names", [])
            if l0_space_name not in space_names:
                space_names.append(l0_space_name)
            add_unit_kwargs["space_names"] = space_names
            
            dispatch_graph_write_requests(
                semantic_system=self.semantic_system,
                requests=[GraphWriteRequest(
                    unit=unit,
                    explicit_content_for_embedding=add_unit_kwargs.get("explicit_content_for_embedding"),
                    content_type_for_embedding=add_unit_kwargs.get("content_type_for_embedding"),
                    space_names=space_names,
                    index_update_mode=add_unit_kwargs.get("index_update_mode", "incremental"),
                    generate_sparse_embedding=add_unit_kwargs.get("generate_sparse_embedding", True),
                    sparse_model_name=add_unit_kwargs.get("sparse_model_name", "naver/splade-v3"),
                    source="hierarchical_session_l0",
                    metadata={"session_id": session_id},
                )],
            )
            
            self.session_tracker.track_unit(session_id, unit.uid)
            
            if not self.session_tracker.get_session(session_id):
                self.session_tracker.create_session(
                    session_id=session_id,
                    session_type=session_type,
                    metadata=session_metadata
                )
            
            self._build_stats["l0_units_processed"] += 1
            
            logger.debug(f"Unit {unit.uid} added to session {session_id}")
            return True
            
        except Exception as e:
            logger.error(f"Failed to add unit to session: {e}")
            return False
    
    def finalize_and_build_session(self,
                                   session_id: str,
                                   build_l1: bool = True,
                                   build_l2: bool = False,
                                   l1_summary_types: Optional[List[str]] = None,
                                   custom_prompts: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """Args: session_id: Session ID Returns:."""
        if self.semantic_system is None:
            return {"session_id": session_id, "success": False, "errors": ["Semantic system is not initialized"]}
        
        session = self.session_tracker.get_session(session_id)
        if not session:
            return {"session_id": session_id, "success": False, "errors": [f"Session {session_id} does not exist"]}
        
        l0_unit_uids = self.session_tracker.get_session_units(session_id)
        if not l0_unit_uids:
            return {"session_id": session_id, "success": False, "errors": [f"Session {session_id} has no units"]}
        
        l0_units = [self.semantic_system.get_unit(uid) for uid in l0_unit_uids]
        l0_units = [u for u in l0_units if u is not None]
        
        if l1_summary_types:
            old_types = self.config.l1_summary_types
            self.config.l1_summary_types = l1_summary_types
        
        result = self.run_full_pipeline(
            l0_units=l0_units,
            session_id=session_id,
            build_l1=build_l1,
            build_l2=build_l2,
            add_to_system=True,
            custom_prompts=custom_prompts
        )
        
        if l1_summary_types:
            self.config.l1_summary_types = old_types
        
        self.session_tracker.finalize_session(session_id)
        
        
        return {
            "session_id": session_id,
            "success": result["success"],
            "l0_units": [u.uid for u in l0_units],
            "l1_summaries": {r.summary_type: r.unit_uid for r in result["l1_results"]},
            "l1_unit_uids": [r.unit_uid for r in result["l1_results"]],
            "l2_insights": [result["l2_result"].unit_uid] if result["l2_result"] else [],
            "errors": result["errors"],
            "build_time": result["build_time"]
        }
    
    def _merge_l0_content(self, l0_units: List["MemoryUnit"]) -> str:
        """Run merge L0 content."""
        return build_l0_inference_context(l0_units)
    
    def get_session_stats(self, session_id: Optional[str] = None) -> Dict:
        """Return session stats."""
        if session_id:
            session = self.session_tracker.get_session(session_id)
            if not session:
                return {"error": f"Session {session_id} does not exist"}
            
            return {
                "session_id": session.session_id,
                "session_type": session.session_type,
                "unit_count": session.get_unit_count(),
                "is_finalized": session.is_finalized,
                "created_at": session.created_at.isoformat(),
                "finalized_at": session.finalized_at.isoformat() if session.finalized_at else None
            }
        else:
            return self.session_tracker.get_stats()
    
    def get_build_stats(self) -> Dict:
        """Return build stats."""
        return self._build_stats.copy()



HierarchicalPromptTemplateManager = HierarchicalPromptManager
