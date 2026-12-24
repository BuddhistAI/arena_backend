"""Several questions about the same thing count as one.

Three multiple-choice questions made from one open question must not weigh
three times as much as one. The scorer still scores every question alone (its
name always means the same computation); this only changes how the arena takes
the average, and only for a test whose questions name a ``group``.
"""
from dataclasses import replace

from models.platform import DatasetVersion, Evaluation

SCORERS = {"mcq_accuracy"}
"""Those whose Headline Metric is the plain average of ``details["items"]``."""


def apply(db, challenge, result):
    """The result with the average over the groups, each group being the
    average of its questions. A question without a group is one of its own."""
    if challenge.scorer_name not in SCORERS:
        return result
    cases = (db.query(DatasetVersion.cases).join(Evaluation, Evaluation.id == DatasetVersion.evaluation_id)
             .filter(Evaluation.benchmark_id == challenge.id, DatasetVersion.version == Evaluation.benchmark_dataset_version).scalar()) or []
    names = {str(case["id"]): case["group"] for case in cases if case.get("group")}
    if not names:
        return result
    groups = {}
    for identifier, right in result.details["items"].items():
        groups.setdefault(("group", names[identifier]) if identifier in names else ("question", identifier), []).append(right)
    average = sum(sum(items) / len(items) for items in groups.values()) / len(groups)
    return replace(result, headline_metric=average, details={**result.details, "groups": len(groups)})
