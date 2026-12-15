import pytest

from test_platform import draft, publish, contribute, accept, queue_run, drain_ai, provider
from service import platform_evidence


@pytest.fixture(autouse=True)
def reset_limit():
    platform_evidence._requests.clear()
    yield
    platform_evidence._requests.clear()


def test_public_samples_fixed_and_full_evidence_requires_login(client, user_headers, provider, clock):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"], reference_mode="reference"))
    contribution = contribute(client, user_headers, evaluation, *[
        {"id": f"q{i}", "input": f"Question number {i}", "reference": f"Reference number {i}"}
        for i in range(1, 6)])
    accept(client, user_headers, contribution)
    run = queue_run(client, user_headers, evaluation, max_pairs=5, generate_all_answers=True)
    drain_ai(provider, clock)
    base = f"/platform/evaluations/{evaluation['id']}/evidence?method=ai"
    response = client.get(base)
    assert response.status_code == 200, response.text
    assert "noindex" in response.headers["X-Robots-Tag"]
    assert "no-store" in response.headers["Cache-Control"]
    sample = response.json()
    assert sample["case_count"] == 5 and not sample["full_access"]
    assert len(sample["items"]) == sample["total"] == 3
    hidden = "q5"
    assert hidden not in [item["id"] for item in sample["items"]]
    assert client.get(base + "&case_id=" + hidden).status_code == 404
    assert client.get(base + "&q=number%205").json()["items"] == []
    assert client.get(base + "&offset=3").json()["items"] == []
    first = client.get(base + "&case_id=q1").json()
    assert first["reference"] == "Reference number 1" and first["answers"]
    full = client.get(base, headers=user_headers).json()
    assert full["full_access"] and len(full["items"]) == 5
    hidden_detail = client.get(base + "&case_id=" + hidden, headers=user_headers).json()
    assert hidden_detail["reference"] == "Reference number 5"
    assert hidden_detail["answers"]
    assert client.get(f"/platform/evaluations/{evaluation['id']}/dataset").status_code == 401
    public_run = client.get(f"/platform/runs/{run['id']}").json()
    assert public_run["details_withheld"] and public_run["comparisons"] == []
    assert client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard?method=ai").status_code == 200


def test_rate_limit_uses_account_bucket(monkeypatch):
    monkeypatch.setattr(platform_evidence, "_LIMIT", 2)
    platform_evidence.limit_reads("test-a")
    platform_evidence.limit_reads("test-a")
    with pytest.raises(Exception) as exc:
        platform_evidence.limit_reads("test-a")
    assert exc.value.status_code == 429
    platform_evidence.limit_reads("test-b")


def test_structured_examples_are_searchable_only_within_the_allowed_sample(monkeypatch):
    from types import SimpleNamespace
    study = SimpleNamespace(methods=["script"], benchmark_dataset_version=1)
    cases = [{"id": str(i), "input": {"domain": f"བོད {i}", "audio_len": i}} for i in range(4)]
    monkeypatch.setattr(platform_evidence.evaluations, "dataset", lambda *_: SimpleNamespace(cases=cases))
    result = platform_evidence.read(None, study, "script", q="བོད 2", sample_access=True)
    assert [item["id"] for item in result["items"]] == ["2"]
    assert platform_evidence.read(None, study, "script", q="བོད 3", sample_access=True)["total"] == 0
