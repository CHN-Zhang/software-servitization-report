"""Pack verified fact versions into a bounded, independently citable context."""
from collections.abc import Callable
from dataclasses import dataclass
import json
import re

from ..auto_builder.fact_relation_v1 import FactRecord
from .versions import QueryContext, QueryMode, VersionManager, _version


@dataclass(frozen=True)
class BudgetedResult:
    text: str
    facts: tuple[FactRecord, ...]
    source_uids: tuple[str, ...]
    tokens_used: int
    omitted_count: int  # number of eligible fact records excluded by the budget
    counter: str


def _sources(facts):
    return tuple(dict.fromkeys(ref.source_uid for f in facts for ref in f.evidence_refs))


def _line(group):
    first = group[0]
    row = {name: getattr(first, name) for name in (
        "subject_id", "predicate", "attribute_key", "value", "polarity", "modality",
        "valid_from", "valid_to", "condition", "exception", "event_id",
    ) if getattr(first, name) is not None}
    row["sources"] = _sources(group)
    return json.dumps(row, ensure_ascii=False, separators=(",", ":"))


def _terms(text):
    return set(re.findall(r"[a-z0-9]+|[^\W_a-z0-9]", text.casefold()))


def _utf8_size(text):
    return len(text.encode("utf-8"))


class MemoryRetriever:
    """Rank matching versions by lexical overlap and pack complete JSON lines.

    The budget covers the returned text only. UTF-8 byte count is a conservative
    proxy for byte-based tokenizers. Supply a model-specific token count function
    for exact accounting, e.g. lambda text: len(encoding.encode(text)).
    """

    def __init__(self, manager: VersionManager, token_counter: Callable[[str], int] | None = None):
        self.manager = manager
        self._count = _utf8_size if token_counter is None else token_counter
        self.counter = "utf8_bytes" if token_counter is None else "custom"

    def retrieve(self, context: QueryContext, *, query: str = "", token_budget: int = 1024,
                 today: str | None = None) -> BudgetedResult:
        if type(token_budget) is not int or token_budget < 0:
            raise ValueError("token_budget must be a nonnegative integer")
        eligible = self.manager.query(context, today=today).facts
        groups = {}
        for fact in eligible:
            groups.setdefault(_version(fact), []).append(fact)

        terms = _terms(query)
        history = context.mode == QueryMode.HISTORY

        def rank(item):
            index, group = item
            fact = group[0]
            fields = (fact.value, fact.valid_from, fact.event_id, fact.condition,
                      fact.exception, *(ref.quote for f in group for ref in f.evidence_refs))
            overlap = len(terms & _terms(" ".join(filter(None, fields))))
            return (-overlap, index if history else -index)

        chosen = []
        text, used = "", 0
        for index, group in sorted(enumerate(groups.values()), key=rank):
            if used == token_budget:
                break
            line = _line(group)
            if self.counter == "utf8_bytes" and _utf8_size(line) + used + bool(chosen) > token_budget:
                continue
            trial = chosen + [(index, group, line)]
            if history:
                trial.sort(key=lambda item: item[0])
            # Token boundaries can shift when adding separators or reordering history.
            candidate = "\n".join(row for _, _, row in trial)
            cost = self._count(candidate)
            if type(cost) is not int or cost <= 0:
                raise ValueError("token_counter must return a positive integer for nonempty text")
            if cost <= token_budget:
                chosen, text, used = trial, candidate, cost
        facts = tuple(f for _, group, _ in chosen for f in group)
        return BudgetedResult(text, facts, _sources(facts), used, len(eligible) - len(facts), self.counter)
