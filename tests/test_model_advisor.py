"""Model suggestions for step 3 of the Studio form: ``POST /platform/model-suggestions``.

The suggestions come from the live model list and from results the asking
user may see. No LLM decides; these tests use the fake gateway's list."""
import datetime
from collections import Counter
from decimal import Decimal

import pytest

from arena_setup import openrouter_model
from challenge_setup import category, jsonl  # noqa: F401
from ports.model_gateway import GatewayModel
from test_platform import MODELS, JUDGE, cases, draft, drain_ai, publish, queue_run

NOW = datetime.datetime(2026, 11, 26, 12, 0)
OLD = datetime.datetime(2025, 6, 1)


def model(model_id, prompt="0.000003", completion="0.000015", released=OLD, **extra):
    listed = openrouter_model(model_id, name=f"{model_id.split('/')[0].title()}: {model_id.split('/')[1]}",
                              released=released, prompt_price=prompt, completion_price=completion)
    return GatewayModel(**{**listed.__dict__, "supports_tools": True, **extra})


LISTED = [
    model("openai/gpt-5"), model("openai/gpt-5-mini", "0.0000005", "0.000002"), model("openai/gpt-4o"),
    model("anthropic/claude-sonnet-4.5"), model("anthropic/claude-haiku-4"),
    model("google/gemini-3-pro"), model("google/gemini-3-flash", "0.0000003", "0.0000025"),
    model("qwen/qwen-4-max"), model("meta-llama/llama-4-scout", "0.00000008", "0.0000003"),
    model("mistralai/mistral-large-3", released=NOW - datetime.timedelta(days=12)),
    model("deepseek/deepseek-v4", supports_tools=False), model("x-ai/grok-5"), model("amazon/ergo-1"),
    model(JUDGE),
    model("openrouter/pareto-code", "-0.000001", "-0.000001"), model("nvidia/switchyard", "-0.000001", "-0.000001"),
    model("openrouter/auto", "0", "0"), model("google/gemini-3-flash:batch", "0.00000001", "0.00000001"),
    model("monlam/melong-2.8", "0.0000008", "0.00000216", provider="Monlam", specialist_languages=("bo",)),
]


@pytest.fixture
def listed(model_gateway):
    model_gateway.models = list(LISTED)
    model_gateway.script(JUDGE, output='{"verdict":"a","reason":"The first response is better grounded."}')
    return model_gateway


def ask(client, headers, methods=("human",), status=200, **changes):
    context = dict(task="question_answer", input_language="en", output_language="en", methods=list(methods))
    context.update(changes.pop("context", {}))
    response = client.post("/platform/model-suggestions", headers=headers, json={"context": context, **changes})
    assert response.status_code == status, response.text
    return response.json()


def ids(items):
    return [item["model_id"] for item in items]


def family(model_id):
    return model_id.split("/")[0]


def test_suggestions_need_a_signed_in_user(client, listed):
    response = client.post("/platform/model-suggestions", json={"context": dict(
        task="question_answer", input_language="en", output_language="en", methods=["human"])})
    assert response.status_code == 403


def test_without_evidence_the_field_is_broad_with_a_baseline_and_a_newcomer(client, user_headers, listed):
    result = ask(client, user_headers)
    contestants = result["contestants"]
    assert result["evidence_tier"] == "none" and result["judges"] == []
    assert len(contestants) == 6 and len(set(ids(contestants))) == 6
    assert max(Counter(family(i) for i in ids(contestants)).values()) <= 2
    baseline = [item for item in contestants if item["tag"] == "baseline"]
    assert ids(baseline) == ["meta-llama/llama-4-scout"]  # The cheapest listed model.
    assert baseline[0]["reason"] == {"code": "cheapest", "params": {}}
    newcomer = next(item for item in contestants if item["reason"]["code"] == "newcomer")
    assert newcomer["model_id"] == "mistralai/mistral-large-3"
    assert newcomer["reason"]["params"] == {"released_at": "2026-11-14"}
    # No evidence: no item claims a rank, and the specialist is only for Tibetan.
    assert {item["reason"]["code"] for item in contestants} <= {"no_evidence", "cheapest", "newcomer"}
    assert "monlam/melong-2.8" not in ids(contestants)
    assert all(item["prompt_price_per_million"] and item["completion_price_per_million"] for item in contestants)


def test_a_tibetan_draft_gets_the_configured_specialist(client, user_headers, listed):
    result = ask(client, user_headers, context=dict(input_language="bo", output_language="bo"))
    specialist = next(item for item in result["contestants"] if item["tag"] == "specialist")
    assert specialist["model_id"] == "monlam/melong-2.8" and specialist["provider"] == "Monlam"
    assert specialist["reason"] == {"code": "specialist", "params": {"language": "bo"}}


def test_scripts_need_models_that_call_tools(client, user_headers, listed):
    for _ in range(3):
        result = ask(client, user_headers, context=dict(needs_tools=True), count=12)
        assert "deepseek/deepseek-v4" not in ids(result["contestants"])
    assert "deepseek/deepseek-v4" in ids(ask(client, user_headers, count=14)["contestants"])


def test_judges_only_for_ai_grading_from_families_no_contestant_shares(client, user_headers, listed):
    assert ask(client, user_headers, methods=["human"])["judges"] == []
    assert ask(client, user_headers, methods=["script"])["judges"] == []
    result = ask(client, user_headers, methods=["ai"])
    judges = ids(result["judges"])
    assert len(judges) == 3 and len({family(i) for i in judges}) == 3
    assert not {family(i) for i in judges} & {family(i) for i in ids(result["contestants"])}
    assert all(item["tag"] == "judge" and item["reason"]["code"] == "independent_judge" for item in result["judges"])
    # Judges are OpenRouter models: a configured specialist never judges.
    assert "monlam/melong-2.8" not in judges


def test_goal_budget_include_and_exclude(client, user_headers, listed):
    field = ask(client, user_headers, goal="field")["contestants"]
    assert max(Counter(family(i) for i in ids(field)).values()) == 1
    kept = ask(client, user_headers, include_ids=["x-ai/grok-5"], exclude_ids=["meta-llama/llama-4-scout"])["contestants"]
    assert ids(kept)[0] == "x-ai/grok-5" and "meta-llama/llama-4-scout" not in ids(kept)
    # $0.20 across 6 models is ~3 cents each for 50 answers: only the cheapest fit.
    cheap = ask(client, user_headers, budget_usd="0.2")["contestants"]
    assert cheap and set(ids(cheap)) <= {"meta-llama/llama-4-scout", "google/gemini-3-flash", "openai/gpt-5-mini"}
    assert ask(client, user_headers, count=3)["contestants"].__len__() == 3


def completed_ai(client, headers, clock, provider, **changes):
    evaluation = publish(client, headers, draft(client, headers, methods=["ai"], **changes))
    cases(client, headers, evaluation)
    queue_run(client, headers, evaluation)
    clock.advance(datetime.timedelta(hours=1))
    drain_ai(provider, clock)
    board = client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard", headers=headers, params={"method": "ai"}).json()
    assert [row["model_id"] for row in board["rows"]] and len(board["rows"]) == 2
    return evaluation, board


def test_results_of_similar_evaluations_rank_models_with_real_numbers(client, user_headers, make_user, headers_for, listed, clock):
    _, board = completed_ai(client, user_headers, clock, listed)
    winner = board["rows"][0]
    other = headers_for(make_user())
    result = ask(client, other, context=dict(input_language="en", output_language="en"))
    assert result["evidence_tier"] == "languages"
    top = result["contestants"][0]
    assert top["model_id"] == winner["model_id"] and top["tag"] == "top_rated"
    assert top["reason"] == {"code": "similar_rank", "params": {
        "rank": 1, "evaluations": 1, "samples": winner["sample_count"], "tier": "languages"}}
    # Another input language shares no evidence.
    assert ask(client, other, context=dict(input_language="bo", output_language="bo"))["evidence_tier"] == "none"
    # The same input language, another task: a weaker tier.
    assert ask(client, other, context=dict(task="translation", output_language="bo"))["evidence_tier"] == "input_language"


def test_team_only_results_never_reach_someone_outside_the_team(client, user_headers, make_user, headers_for, listed, clock):
    completed_ai(client, user_headers, clock, listed, result_visibility="team")
    outsider = ask(client, headers_for(make_user()))
    assert outsider["evidence_tier"] == "none"
    assert all(item["reason"]["code"] != "similar_rank" for item in outsider["contestants"])
    assert ask(client, user_headers)["evidence_tier"] == "languages"


def test_matching_source_details_are_the_closest_tier(client, user_headers, make_user, headers_for, listed, clock, db):
    from models.platform import Evaluation
    evaluation, _ = completed_ai(client, user_headers, clock, listed, source_details=dict(
        tradition="Geluk", subject="Madhyamaka", monastery="Sera Je"))
    import uuid
    assert db.get(Evaluation, uuid.UUID(evaluation["id"])).source_keys == {"tradition": "geluk", "subject": "madhyamaka"}
    other = headers_for(make_user())
    same = ask(client, other, context=dict(source_details=dict(tradition="GELUK", subject="madhyamaka ")))
    assert same["evidence_tier"] == "source"
    assert same["contestants"][0]["reason"]["params"]["tier"] == "source"
    partly = ask(client, other, context=dict(source_details=dict(tradition="Nyingma", subject="Madhyamaka")))
    assert partly["evidence_tier"] == "tradition"


def test_tibetan_source_details_are_normalised_by_the_assistant_model(client, user_headers, listed, db, monkeypatch):
    from models.platform import Evaluation
    from service import source_keys
    import uuid
    source_keys._CACHE.clear()
    monkeypatch.setenv("ARENA_ASSISTANT_MODEL", "google/gemini-3-flash")
    listed.script("google/gemini-3-flash", output='Sure: {"tradition": "Geluk", "subject": "Madhyamaka", "extra": "x"}')
    evaluation = draft(client, user_headers, source_details=dict(tradition="དགེ་ལུགས་", subject="དབུ་མ་"))
    row = db.get(Evaluation, uuid.UUID(evaluation["id"]))
    db.refresh(row)
    assert row.source_keys == {"tradition": "geluk", "subject": "madhyamaka"}
    # A failing model leaves the folded text, which still matches identical wording.
    source_keys._CACHE.clear()
    listed.script("google/gemini-3-flash", fail="down")
    client.patch(f"/platform/evaluations/{evaluation['id']}", headers=user_headers,
                 json={"source_details": dict(tradition="ཉིང་མ་")})
    db.refresh(row)
    assert row.source_keys == {"tradition": "ཉིང མ"}


def test_provider_config_reads_specialist_languages():
    from ports.provider_config import ProviderConfigError, parse_provider_config
    entry = ('[{"name": "Monlam", "base_url": "https://x.test", "chat_path": "/c", "key_variable": "K", "key_header": "H",'
             ' "model_field": "model_name", "models": [{"id": "monlam/melong-2.8", "model_name": "m", "display_name": "M",'
             ' "prompt_price_per_million": "1", "completion_price_per_million": "2", "released_at": "2026-12-01"%s}]}]')
    assert parse_provider_config(entry % "")[0].gateway_models()[0].specialist_languages == ()
    assert parse_provider_config(entry % ', "specialist_languages": ["bo"]')[0].gateway_models()[0].specialist_languages == ("bo",)
    with pytest.raises(ProviderConfigError, match="specialist_languages"):
        parse_provider_config(entry % ', "specialist_languages": "bo"')


def test_routers_unknown_prices_and_batch_copies_are_never_suggested(client, user_headers, listed):
    for methods in (["human"], ["ai"]):
        result = ask(client, user_headers, methods=methods, count=20)
        chosen = ids(result["contestants"]) + ids(result["judges"])
        assert not {"openrouter/pareto-code", "nvidia/switchyard", "openrouter/auto", "google/gemini-3-flash:batch"} & set(chosen)
        assert all(float(item["prompt_price_per_million"]) >= 0 for item in result["contestants"] + result["judges"])
