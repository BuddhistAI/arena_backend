"""Model suggestions for step 3 of the Studio form: which models to compare,
and, for AI grading, which models should judge them.

The suggestions are deterministic: they come from the live model list and
from results the asking user may already see, never from an LLM's opinion.
The model assistant (``service.model_assistant``) only talks; every model
it shows comes from here.

Evidence is each model's place in the rankings of published evaluations
whose results the user may see, converted to a percentile within each
ranking and weighted by how similar that evaluation is to the draft
(``TIERS``) and by how many votes or comparisons stand behind the row.
Drafts and results shared only with a team the user is not in are never
used, so a suggestion cannot leak them.

Contestants: the best-supported models, at most ``MAX_PER_FAMILY`` from one
model family (the id's part before ``/``), plus a specialist for the
draft's languages where a configured provider declares one, the cheapest
model as a baseline, and one recent model with little evidence (a
newcomer, so new models get a chance to build results).

Judges (AI grading only): ``JUDGE_COUNT`` models from families that no
contestant belongs to and that differ from each other, so no judge grades
its own family and votes rarely tie.
"""

import datetime
import math
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ports.model_gateway import GatewayModel, ModelGateway
from service import arena_model_pool, platform_access as access, platform_catalogue as catalogue

GOALS = ("best", "field", "cheap")
TIERS = ("source", "tradition", "languages", "input_language")
"""How close an evaluation is to the draft, closest first: the same task and
languages and the same subject (with its tradition or textbook tradition);
the same task and languages and tradition or subject; the same task and
languages; the same input language, any task."""
TIER_WEIGHTS = (1.0, 0.7, 0.5, 0.25)
SOURCE_KEYS = ("tradition", "subject", "textbook_tradition", "class_level")
FULL_WEIGHT_SAMPLES = 30
"""Votes or comparisons behind a ranking row for it to count fully."""
PRIOR_WEIGHT = 0.5
"""How much a neutral 50th percentile weighs against thin evidence."""
MAX_PER_FAMILY = 2
NEWCOMER_DAYS = 60
JUDGE_COUNT = 3
DEFAULT_COUNT = 6
QUESTIONS_FOR_BUDGET = 50
PROMPT_TOKENS, COMPLETION_TOKENS = 500, 1000
"""A rough answer's size, to compare a model's cost with a budget."""


@dataclass(frozen=True)
class Draft:
    """What the form knows when step 3 asks for suggestions."""

    task: str
    input_language: str
    output_language: str
    methods: Tuple[str, ...]
    needs_tools: bool = False
    source_keys: Optional[Mapping[str, str]] = None


@dataclass
class Evidence:
    """One model's results across the evaluations that count."""

    weighted: float = 0.0
    weight: float = 0.0
    evaluations: int = 0
    samples: int = 0
    best_tier: int = len(TIERS)
    best_rank: Optional[int] = None
    best_rank_evaluations: int = 0

    @property
    def score(self) -> float:
        return (self.weighted + 0.5 * PRIOR_WEIGHT) / (self.weight + PRIOR_WEIGHT)

    @property
    def percentile(self) -> Optional[int]:
        return round(100 * self.weighted / self.weight) if self.weight else None


@dataclass
class Suggestions:
    contestants: List[dict] = field(default_factory=list)
    judges: List[dict] = field(default_factory=list)
    evidence_tier: str = "none"

    def as_dict(self) -> dict:
        return dict(contestants=self.contestants, judges=self.judges, evidence_tier=self.evidence_tier)


def family(model_id: str) -> str:
    """The model family: ``anthropic`` for ``anthropic/claude-opus-5.5``."""
    return model_id.lstrip("~").split("/", 1)[0].lower()


def plain_key(value) -> Optional[str]:
    """``value`` folded for matching: lower case, punctuation (the Tibetan
    tsheg too) as single spaces."""
    if not isinstance(value, str):
        return None
    spaced = "".join(" " if unicodedata.category(char)[0] in "PZSC" else char for char in value.casefold())
    folded = " ".join(spaced.split())
    return folded or None


def keys_from(details: Optional[Mapping]) -> Optional[Dict[str, str]]:
    """The matching keys of source details as written, without translation."""
    if not details:
        return None
    keys = {name: plain_key(details.get(name)) for name in SOURCE_KEYS}
    keys = {name: value for name, value in keys.items() if value}
    return keys or None


def _tier(draft: Draft, evaluation, keys: Optional[Mapping[str, str]]) -> Optional[int]:
    if evaluation.input_language != draft.input_language:
        return None
    if evaluation.task != draft.task or evaluation.output_language != draft.output_language:
        return 3
    mine, theirs = draft.source_keys or {}, keys or {}

    def same(name):
        return bool(mine.get(name)) and mine.get(name) == theirs.get(name)

    if same("subject") and (same("tradition") or same("textbook_tradition")):
        return 0
    if same("tradition") or same("subject") or same("textbook_tradition"):
        return 1
    return 2


def _stored_keys(evaluation) -> Optional[Mapping[str, str]]:
    return getattr(evaluation, "source_keys", None) or keys_from(getattr(evaluation, "source_details", None))


def gather(db: Session, user, draft: Draft) -> Tuple[Dict[str, Evidence], str]:
    """Every model's evidence for ``draft``, and the closest tier that had any."""
    found: Dict[str, Evidence] = {}
    closest = len(TIERS)
    for evaluation in catalogue.all_visible(db, user):
        if evaluation.status not in ("published", "archived"):
            continue
        tier = _tier(draft, evaluation, _stored_keys(evaluation))
        if tier is None or not access.results_visible(db, evaluation, user):
            continue
        for method in ("human", "ai"):
            if method not in (evaluation.methods or []):
                continue
            try:
                rows = catalogue.ranking(db, evaluation, user, method)["rows"]
            except HTTPException:
                continue
            rows = [row for row in rows if row.get("model_id") and (row.get("sample_count") or 0) > 0]
            if len(rows) < 2:
                continue
            closest = min(closest, tier)
            for position, row in enumerate(rows):
                percentile = 1 - position / (len(rows) - 1)
                weight = TIER_WEIGHTS[tier] * min(1.0, row["sample_count"] / FULL_WEIGHT_SAMPLES)
                item = found.setdefault(row["model_id"], Evidence())
                item.weighted += weight * percentile
                item.weight += weight
                item.evaluations += 1
                item.samples += row["sample_count"]
                rank = position + 1
                if tier < item.best_tier or (tier == item.best_tier and (item.best_rank is None or rank < item.best_rank)):
                    item.best_tier, item.best_rank, item.best_rank_evaluations = tier, rank, 1
                elif tier == item.best_tier and rank == item.best_rank:
                    item.best_rank_evaluations += 1
    return found, TIERS[closest] if closest < len(TIERS) else "none"


def _priced(model: GatewayModel) -> bool:
    """Worth suggesting: a fixed, known price (routers report a negative
    placeholder; a free answer marks a utility, not a chat model), not one of OpenRouter's own routers, and not a ``:batch``
    copy of a model that is listed anyway."""
    return (model.prompt_price is not None and model.completion_price is not None
            and model.prompt_price >= 0 and model.completion_price > 0
            and family(model.id) != "openrouter" and not model.id.endswith(":batch"))


def _answer_cost(model: GatewayModel) -> Decimal:
    return model.prompt_price * PROMPT_TOKENS + model.completion_price * COMPLETION_TOKENS


def _price_per_million(value) -> Optional[str]:
    return None if value is None else format((value * 1_000_000).normalize(), "f")


def _family_label(model: GatewayModel) -> str:
    if model.provider and model.provider != "OpenRouter":
        return model.provider
    return model.name.split(":", 1)[0].strip() if ":" in model.name else family(model.id).capitalize()


def _item(model: GatewayModel, tag: str, code: str, **params) -> dict:
    return dict(model_id=model.id, name=model.name.split(": ", 1)[-1], provider=_family_label(model), tag=tag,
                reason=dict(code=code, params=params),
                prompt_price_per_million=_price_per_million(model.prompt_price),
                completion_price_per_million=_price_per_million(model.completion_price))


def _evidence_reason(evidence: Evidence) -> Tuple[str, dict]:
    if evidence.best_tier <= 2:
        return "similar_rank", dict(rank=evidence.best_rank, evaluations=evidence.best_rank_evaluations,
                                    samples=evidence.samples, tier=TIERS[evidence.best_tier])
    return "language_rank", dict(rank=evidence.best_rank, evaluations=evidence.best_rank_evaluations,
                                 samples=evidence.samples)


def candidates(gateway: ModelGateway, draft: Draft) -> List[GatewayModel]:
    """The models that may compete: listed text models, priced, with tools
    when the skill runs scripts."""
    models = arena_model_pool.offered_models(gateway)
    return [model for model in models if _priced(model) and (model.supports_tools or not draft.needs_tools)]


def suggest(db: Session, user, gateway: ModelGateway, draft: Draft, *, now: datetime.datetime,
            goal: str = "best", budget_usd: Optional[Decimal] = None, include_ids: Sequence[str] = (),
            exclude_ids: Sequence[str] = (), count: int = DEFAULT_COUNT, usage: Optional[Mapping[str, int]] = None) -> Suggestions:
    """Contestants, and judges for AI grading, for ``draft``.

    Args:
        goal: ``best`` ranks by evidence; ``field`` takes one model per family
            for a broad comparison; ``cheap`` weighs price as well.
        budget_usd: Leave out models whose answers to ``QUESTIONS_FOR_BUDGET``
            questions would cost more than an equal share of it.
        usage: How many public evaluations use each model, to order models
            when there is no evidence.
    """
    goal = goal if goal in GOALS else "best"
    count = max(2, min(20, count))
    excluded = set(exclude_ids)
    pool = [model for model in candidates(gateway, draft) if model.id not in excluded]
    if budget_usd is not None and budget_usd > 0:
        share = Decimal(budget_usd) / count
        pool = [model for model in pool if _answer_cost(model) * QUESTIONS_FOR_BUDGET <= share or model.id in include_ids]
    by_id = {model.id: model for model in pool}
    evidence, tier = gather(db, user, draft)
    usage = usage or {}
    costs = sorted(_answer_cost(model) for model in pool)

    def cheapness(model):
        if len(costs) < 2:
            return 1.0
        below = sum(1 for cost in costs if cost < _answer_cost(model))
        return 1 - below / (len(costs) - 1)

    def merit(model):
        known = evidence.get(model.id)
        score = known.score if known else 0.5
        if goal == "cheap":
            score = 0.6 * score + 0.4 * cheapness(model)
        return (score, known.samples if known else 0, usage.get(model.id, 0), model.released_at)

    per_family = 1 if goal == "field" else MAX_PER_FAMILY
    chosen: List[dict] = []
    families: Dict[str, int] = {}

    def take(model: GatewayModel, tag: str, code: str, **params) -> bool:
        if model.id in {item["model_id"] for item in chosen}:
            return False
        if families.get(family(model.id), 0) >= per_family and tag not in ("specialist",):
            return False
        families[family(model.id)] = families.get(family(model.id), 0) + 1
        chosen.append(_item(model, tag, code, **params))
        return True

    for model_id in include_ids:
        if model_id in by_id:
            model = by_id[model_id]
            known = evidence.get(model_id)
            code, params = _evidence_reason(known) if known else ("no_evidence", dict(used_in=usage.get(model_id, 0)))
            take(model, "top_rated" if known else "candidate", code, **params)

    languages = {draft.input_language, draft.output_language}
    specialists = sorted((m for m in pool if languages & set(m.specialist_languages)), key=merit, reverse=True)
    newcomers = sorted((m for m in pool if (now - m.released_at).days <= NEWCOMER_DAYS
                        and (evidence.get(m.id).samples if m.id in evidence else 0) < FULL_WEIGHT_SAMPLES),
                       key=lambda m: (m.id not in evidence, m.released_at), reverse=True)
    reserved = (1 if specialists else 0) + (1 if pool else 0) + (1 if newcomers else 0)
    ranked = sorted(pool, key=merit, reverse=True)
    proven = [model for model in ranked if model.id in evidence]
    top_slots = max(2, count - reserved) - len(chosen)
    for model in proven:
        if top_slots <= 0:
            break
        code, params = _evidence_reason(evidence[model.id])
        if take(model, "top_rated", code, **params):
            top_slots -= 1
    for model in specialists[:1]:
        language = next(code for code in model.specialist_languages if code in languages)
        take(model, "specialist", "specialist", language=language)
    if pool and len(chosen) < count:
        for model in sorted(pool, key=lambda m: (_answer_cost(m), m.id)):
            if take(model, "baseline", "cheapest"):
                break
    if len(chosen) < count:
        for model in newcomers:
            if take(model, "newcomer", "newcomer", released_at=model.released_at.date().isoformat()):
                break
    for model in ranked:
        if len(chosen) >= count:
            break
        known = evidence.get(model.id)
        code, params = _evidence_reason(known) if known else ("no_evidence", dict(used_in=usage.get(model.id, 0)))
        take(model, "top_rated" if known else "candidate", code, **params)

    result = Suggestions(contestants=chosen[:count], evidence_tier=tier)
    if "ai" in draft.methods:
        result.judges = judges(gateway, draft, evidence, [item["model_id"] for item in result.contestants], excluded, usage)
    return result


def judges(gateway: ModelGateway, draft: Draft, evidence: Mapping[str, Evidence], contestant_ids: Iterable[str],
           excluded: Iterable[str] = (), usage: Optional[Mapping[str, int]] = None) -> List[dict]:
    """``JUDGE_COUNT`` judges, each from a family no contestant belongs to and
    from a different family than the others: strongest evidence in the
    draft's languages first, then the longest context, then the lowest price."""
    taken = {family(model_id) for model_id in contestant_ids}
    excluded = set(excluded) | set(contestant_ids)
    usage = usage or {}
    pool = [model for model in arena_model_pool.offered_models(gateway)
            if _priced(model) and model.id not in excluded and family(model.id) not in taken
            and model.provider == "OpenRouter"]

    def strength(model):
        known = evidence.get(model.id)
        return (known.score if known else 0.5, known.samples if known else 0, usage.get(model.id, 0),
                model.context_length or 0, -_answer_cost(model))

    picked: List[dict] = []
    for model in sorted(pool, key=strength, reverse=True):
        if len(picked) >= JUDGE_COUNT:
            break
        if family(model.id) in taken:
            continue
        taken.add(family(model.id))
        known = evidence.get(model.id)
        params = dict(evaluations=known.evaluations, samples=known.samples, percentile=known.percentile) if known else dict(evaluations=0, samples=0, percentile=None)
        picked.append(_item(model, "judge", "independent_judge", **params))
    return picked


def public_usage(db: Session) -> Dict[str, int]:
    """How many public, published evaluations use each model."""
    from models.platform import Evaluation
    counts: Dict[str, int] = {}
    rows = db.query(Evaluation.model_ids).filter_by(status="published", participant_access="public", result_visibility="public")
    for (ids,) in rows.yield_per(200):
        for model_id in set(ids or []):
            counts[model_id] = counts.get(model_id, 0) + 1
    return counts
