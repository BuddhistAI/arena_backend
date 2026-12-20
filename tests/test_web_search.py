"""Web search: a choice each user makes in Settings, on unless they turn it
off. A Battle copies its starter's choice when it starts, so both sides
search the web or neither does; OpenRouter's beta ``openrouter:web_search``
server tool runs the searches, and the pages each answer cites are kept for
admins. The Arena page shows nothing of it."""

import json
from dataclasses import replace

from ports.model_gateway import GENERATION_SETTINGS, Citation, Tool
from ports.openrouter_model_gateway import WEB_SEARCH_TOOL
from arena_setup import STARTING_POOL, arena_challenge  # noqa: F401
from test_battle_start import read_battle, start_battle
from test_openrouter_model_gateway import FakeOpenRouter, FakeResponse, SERVED, gateway

SEARCHING = replace(GENERATION_SETTINGS, web_search=True)
FIFA = "https://www.fifa.com/final-report"
TOOL = Tool(name="run_script", description="Run a script.", parameters={"type": "object", "properties": {}})


def me(client, headers):
    response = client.get("/users/me", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


# --- Settings -----------------------------------------------------------------


def test_web_search_is_on_until_the_user_turns_it_off_and_back_on(client, user_headers):
    assert me(client, user_headers)["web_search"] is True

    turned_off = client.patch("/users/me", json={"web_search": False}, headers=user_headers)
    assert turned_off.status_code == 200, turned_off.text
    assert turned_off.json()["web_search"] is False
    assert me(client, user_headers)["web_search"] is False

    client.patch("/users/me", json={"web_search": True}, headers=user_headers)
    assert me(client, user_headers)["web_search"] is True


def test_web_search_must_be_true_or_false(client, user_headers):
    for value in (None, "maybe"):
        response = client.patch("/users/me", json={"web_search": value}, headers=user_headers)
        assert response.status_code == 422, response.text
    assert me(client, user_headers)["web_search"] is True


# --- Battles ------------------------------------------------------------------


def test_both_sides_of_a_battle_search_the_web_by_default(
    client, arena_challenge, user_headers, model_gateway, battle_worker
):
    start_battle(client, user_headers, arena_challenge["id"])
    battle_worker.drain()

    assert [call.settings.web_search for call in model_gateway.calls] == [True, True]


def test_neither_side_searches_once_the_starter_turned_it_off(
    client, arena_challenge, user_headers, model_gateway, battle_worker
):
    client.patch("/users/me", json={"web_search": False}, headers=user_headers)

    start_battle(client, user_headers, arena_challenge["id"])
    battle_worker.drain()

    assert [call.settings.web_search for call in model_gateway.calls] == [False, False]


def test_a_battle_keeps_the_choice_it_started_with(
    client, arena_challenge, user_headers, model_gateway, battle_worker
):
    """Turning web search off after starting does not change the Battle
    already queued."""
    start_battle(client, user_headers, arena_challenge["id"])
    client.patch("/users/me", json={"web_search": False}, headers=user_headers)
    battle_worker.drain()

    assert [call.settings.web_search for call in model_gateway.calls] == [True, True]


def test_the_cited_pages_are_kept_for_admins_and_not_shown_to_the_starter(
    client, arena_challenge, user_headers, admin_headers, model_gateway, battle_worker
):
    model_a, model_b = STARTING_POOL
    model_gateway.script(model_a, output="Spain won 1-0.", citations=(Citation(url=FIFA, title="Final report"),))
    model_gateway.script(model_b, output="Spain beat Argentina.")
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    admin = read_battle(client, admin_headers, battle_id)
    side = "a" if admin["model_a"]["id"] == model_a else "b"
    assert admin["citations"] == {side: [{"url": FIFA, "title": "Final report"}]}
    assert "citations" not in read_battle(client, user_headers, battle_id)


# --- The OpenRouter request ---------------------------------------------------


def test_with_web_search_on_openrouter_is_sent_its_web_search_tool():
    openrouter = FakeOpenRouter()
    gateway(openrouter).complete("openai/gpt-5", "System", "Question", SEARCHING)

    [post] = openrouter.posts
    assert post["json"]["tools"] == [WEB_SEARCH_TOOL]
    assert WEB_SEARCH_TOOL["type"] == "openrouter:web_search"
    assert WEB_SEARCH_TOOL["parameters"]["engine"] == "exa"


def test_with_web_search_off_no_tool_is_sent():
    openrouter = FakeOpenRouter()
    gateway(openrouter).complete("openai/gpt-5", "System", "Question", GENERATION_SETTINGS)

    [post] = openrouter.posts
    assert "tools" not in post["json"]


def test_a_turn_with_tools_gets_web_search_next_to_its_own_tools():
    openrouter = FakeOpenRouter()
    gateway(openrouter).complete_turn("openai/gpt-5", [{"role": "user", "content": "Hi"}], SEARCHING, [TOOL])

    [post] = openrouter.posts
    tools = post["json"]["tools"]
    assert tools[0] == WEB_SEARCH_TOOL
    assert tools[1]["function"]["name"] == "run_script"


def test_the_pages_an_answer_cites_come_back_once_each_in_order():
    cite = lambda url, title: {"type": "url_citation", "url_citation": {"url": url, "title": title, "content": "…"}}
    served = json.loads(json.dumps(SERVED))
    served["choices"][0]["message"]["annotations"] = [
        cite(FIFA, "Final report"),
        cite("https://example.org/b", "B"),
        cite(FIFA, "Final report again"),
        {"type": "something_else"},
    ]
    openrouter = FakeOpenRouter(FakeResponse(200, served))

    completion = gateway(openrouter).complete("openai/gpt-5", "System", "Question", SEARCHING)

    assert completion.citations == (
        Citation(url=FIFA, title="Final report"),
        Citation(url="https://example.org/b", title="B"),
    )
