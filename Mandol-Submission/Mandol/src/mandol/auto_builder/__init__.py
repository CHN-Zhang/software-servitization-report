# mandol/auto_builder/__init__.py
"""Package exports for auto builder."""

from .l1_merge_contracts import MergeResult
from .l1_merge_strategies import (
    L1MergeStrategy, ResultStrategy, register_merge_strategy,
    unregister_merge_strategy, list_merge_strategies,
)
from .session_tracker import SessionTracker, SessionInfo
from .auto_session_assigner import (
    AutoSessionAssigner,
    AutoSessionConfig,
    ActiveSessionState,
    SessionAssignment,
)
from .hierarchical_builder import (
    HierarchicalAutoBuilder,
    HierarchicalBuilderConfig,
    L1ExtractionResult,
    L2AggregationResult
)
from .hierarchical_prompts import (
    HierarchicalPromptManager,
    HierarchicalPromptTemplateManager,  
    ExtractionStyle,
    L1SummaryType
)
from .entity_relation_builder import (
    EntityRelationAutoBuilder, 
    EntityRelationBuilderConfig,
    ExtractedEntity, 
    ExtractedRelation,
    EntityMention,
    MergedEntity
)
from .entity_relation_prompts import EntityRelationPromptManager, EntityType
from .episodic_builder import EpisodicAutoBuilder, EpisodicBuilderConfig, EpisodicFact, TimeInfo
from .episodic_prompts import EpisodicPromptTemplateManager, EpisodicFactType
from .graph_write_queue import GraphWriteQueue, GraphWriteRequest, dispatch_graph_write_requests
from .strategy_config import PipelineStrategy, STYLE_STRATEGIES
from .orchestrator import MemoryOrchestrator, OrchestratorConfig, PipelineResult
from .high_level_memory import (
    HighLevelMemoryBuilder,
    HighLevelMemoryBuildConfig,
    HighLevelMemoryBuildResult,
    build_high_level_memory,
)

__version__ = "1.4.0"

from .l2_insights import query_insights

__all__ = [
    "query_insights",
    "L1MergeStrategy", "ResultStrategy", "MergeResult",
    "register_merge_strategy", "unregister_merge_strategy", "list_merge_strategies",
    "SessionTracker",
    "SessionInfo",
    "AutoSessionAssigner",
    "AutoSessionConfig",
    "ActiveSessionState",
    "SessionAssignment",
    
    "HierarchicalAutoBuilder",
    "HierarchicalBuilderConfig",
    "HierarchicalPromptManager",
    "HierarchicalPromptTemplateManager",  
    "ExtractionStyle",
    "L1SummaryType",
    "L1ExtractionResult",
    "L2AggregationResult",
    
    "EntityRelationAutoBuilder",
    "EntityRelationBuilderConfig",
    "EntityRelationPromptManager",
    "EntityType",
    "ExtractedEntity",
    "ExtractedRelation",
    "EntityMention",
    "MergedEntity",
    
    "EpisodicAutoBuilder",
    "EpisodicBuilderConfig",
    "EpisodicPromptTemplateManager",
    "EpisodicFactType",
    "EpisodicFact",
    "TimeInfo",

    "GraphWriteQueue",
    "GraphWriteRequest",
    "dispatch_graph_write_requests",

    "PipelineStrategy",
    "STYLE_STRATEGIES",
    
    "MemoryOrchestrator",
    "OrchestratorConfig",
    "PipelineResult",
    "HighLevelMemoryBuilder",
    "HighLevelMemoryBuildConfig",
    "HighLevelMemoryBuildResult",
    "build_high_level_memory",
]
