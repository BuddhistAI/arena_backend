"""Provider-confirmed empty human outcomes: one retry with lighter reasoning,
then a result without a voter, never a vote on nothing.

All inference is fake. Genuine provider errors retain the existing failure path.
"""
from decimal import Decimal
import threading
import uuid

import pytest

from models.battle import Battle
from models.rating import Rating
from ports.model_gateway import (
    Completion,
    CompletionCall,
    InMemoryModelGateway,
    ModelGatewayNoVisibleAnswer,
    Usage,
)
from service.translation import ANSWER_PROMPT, DEFAULT_TRANSLATION_MODEL
from arena_setup import arena_challenge  # noqa: F401
from arena_setup import QUESTIONS, add_questions, start_preset_battle  # noqa: F401
from test_battle_start import pool, read_battle, start_battle  # noqa: F401
from test_battle_vote import vote

GPT, CLAUDE = 'openai/gpt-5', 'anthropic/claude-sonnet-4.5'
EMPTY_USAGE = dict(prompt_tokens=37, completion_tokens=8192, cost_usd=Decimal('0.0255272'))
RETRY_ANSWER = 'An answer, once it reasoned less.'


class CompletedEmptyGateway(InMemoryModelGateway):
    """Use the real typed completion contract without weakening the gateway.

    ``empty_models`` answer with no visible text; those in ``answer_on_retry``
    answer ``RETRY_ANSWER`` when asked with lighter reasoning."""
    def __init__(self, empty_models, *, answer_on_retry=(), fail_after_empty=None):
        super().__init__()
        self.empty_models = empty_models
        self.answer_on_retry = set(answer_on_retry)
        self.fail_after_empty = fail_after_empty
        self.empty_completed = threading.Event()
        self.completions = {
            model: Completion(text, Usage(**EMPTY_USAGE, served_model=model + '-served', provider='Test provider',
                                          finish_reason='length', reasoning_tokens=8192))
            for model, text in empty_models.items()
        }
        for model, completion in self.completions.items():
            self.script(model, output=completion.output, usage=completion.usage)
        if fail_after_empty:
            self.script(fail_after_empty, fail='provider transport interrupted')

    def complete(self, model_id, system, user, settings, cancel=None):
        if model_id == self.fail_after_empty:
            assert self.empty_completed.wait(2), 'empty completion never arrived'
        if model_id in self.answer_on_retry and settings.reasoning_effort == 'low':
            self.calls.append(CompletionCall(model_id=model_id, system=system, user=user, settings=settings))
            return Completion(RETRY_ANSWER, Usage(40, 300, Decimal('0.001'), model_id + '-served', 'Test provider',
                                                  finish_reason='stop', reasoning_tokens=100))
        completion = super().complete(model_id, system, user, settings, cancel)
        if model_id in self.empty_models:
            self.empty_completed.set()
            raise ModelGatewayNoVisibleAnswer(completion)
        return completion


def side_of(view, model):
    return next(side for side in ('a', 'b') if view[f'model_{side}']['id'] == model)


def answer_calls(gateway, model):
    return [call for call in gateway.calls if call.model_id == model and call.system != ANSWER_PROMPT]


@pytest.mark.parametrize('empty_models', [{GPT: ''}, {GPT: '', CLAUDE: '\n\t\u2003'}])
def test_no_visible_answer_after_a_retry_is_decided_without_a_voter(
    client, db, pool, arena_challenge, user_headers, admin_headers, battle_worker, empty_models,
):
    gateway = CompletedEmptyGateway(empty_models)
    battle_worker.gateway = gateway
    battle_id = start_battle(client, user_headers, arena_challenge['id']).json()['id']

    assert battle_worker.drain() == 1

    admin_view = read_battle(client, admin_headers, battle_id)
    assert admin_view['status'] == 'voted'
    assert admin_view['auto_result'] == 'no_visible_answer'
    assert admin_view['error_message'] is None
    assert gateway.cancelled == []
    result = 'both_worst' if len(empty_models) == 2 else side_of(admin_view, CLAUDE)
    assert admin_view['result'] == result
    for model in empty_models:
        side = side_of(admin_view, model)
        # Asked twice, the second time with lighter reasoning; both billed.
        calls = answer_calls(gateway, model)
        assert [call.settings.reasoning_effort for call in calls] == [None, 'low']
        assert admin_view['finish_reasons'][side] == ['length', 'length']
        usage = admin_view[f'usage_{side}']
        assert usage['completion_tokens'] == 2 * EMPTY_USAGE['completion_tokens']
        assert Decimal(usage['cost_usd']) == 2 * EMPTY_USAGE['cost_usd']
        assert usage['served_model'] == model + '-served'
        assert admin_view[f'output_{side}'] == empty_models[model]

    # The rankings count it: each model has one result.
    ratings = db.query(Rating).filter(Rating.arena_challenge_id == arena_challenge['id']).all()
    assert sorted(r.vote_count for r in ratings) == [1, 1]
    # Nobody voted: it is not the starter's Vote, nor one of their Battles today.
    user_view = read_battle(client, user_headers, battle_id)
    assert user_view['auto_result'] == 'no_visible_answer'
    assert vote(client, user_headers, battle_id, 'a').status_code == 409
    quota = client.get('/arena/battles/quota', headers=user_headers).json()
    assert quota['used'] == 0
    # The starter can start the next one at once.
    assert start_battle(client, user_headers, arena_challenge['id']).status_code in (200, 201, 202)


def test_a_retry_that_answers_makes_an_ordinary_votable_battle(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker,
):
    gateway = CompletedEmptyGateway({GPT: ''}, answer_on_retry=[GPT])
    battle_worker.gateway = gateway
    battle_id = start_battle(client, user_headers, arena_challenge['id']).json()['id']

    battle_worker.drain()

    admin_view = read_battle(client, admin_headers, battle_id)
    assert admin_view['status'] == 'ready'
    assert admin_view['auto_result'] is None
    side = side_of(admin_view, GPT)
    assert admin_view[f'output_{side}'] == RETRY_ANSWER
    assert admin_view['finish_reasons'][side] == ['length', 'stop']
    usage = admin_view[f'usage_{side}']
    assert usage['completion_tokens'] == EMPTY_USAGE['completion_tokens'] + 300
    assert Decimal(usage['cost_usd']) == EMPTY_USAGE['cost_usd'] + Decimal('0.001')
    response = vote(client, user_headers, battle_id, side)
    assert response.status_code == 200, response.text
    assert response.json()['auto_result'] is None


def test_reasoning_that_is_already_off_is_not_retried(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker, monkeypatch,
):
    monkeypatch.setenv('ARENA_HUMAN_REASONING_OVERRIDES', '{"%s": {"reasoning_effort": "none"}}' % GPT)
    gateway = CompletedEmptyGateway({GPT: ''})
    battle_worker.gateway = gateway
    battle_id = start_battle(client, user_headers, arena_challenge['id']).json()['id']

    battle_worker.drain()

    assert len(answer_calls(gateway, GPT)) == 1
    admin_view = read_battle(client, admin_headers, battle_id)
    assert admin_view['status'] == 'voted'
    assert admin_view['finish_reasons'][side_of(admin_view, GPT)] == ['length']


@pytest.mark.parametrize('empty_models', [{GPT: ''}, {GPT: '', CLAUDE: '\n\t\u2003'}])
def test_a_battle_decided_without_a_voter_is_not_translated(
    client, arena_challenge, user_headers, admin_headers, battle_worker, empty_models,
):
    add_questions(client, admin_headers, arena_challenge['id'], QUESTIONS[:1])
    gateway = CompletedEmptyGateway(empty_models)
    battle_worker.gateway = gateway
    battle_worker.translation_model = DEFAULT_TRANSLATION_MODEL
    battle_id = start_preset_battle(client, user_headers, arena_challenge['id']).json()['id']

    battle_worker.drain()

    admin_view = read_battle(client, admin_headers, battle_id)
    assert admin_view['status'] == 'voted'
    assert admin_view['output_translation'] is None
    assert [call for call in gateway.calls if call.system == ANSWER_PROMPT] == []
    # The question is not done for the starter: they get it again.
    response = start_preset_battle(client, user_headers, arena_challenge['id'])
    assert response.status_code in (200, 201, 202), response.text
    assert read_battle(client, user_headers, response.json()['id'])['question_id'] == admin_view['question_id']


def test_confirmed_empty_charge_survives_a_genuine_failure_on_the_other_side(
    client, db, pool, arena_challenge, user_headers, admin_headers, battle_worker,
):
    gateway = CompletedEmptyGateway({GPT: ''}, fail_after_empty=CLAUDE)
    battle_worker.gateway = gateway
    battle_id = start_battle(client, user_headers, arena_challenge['id']).json()['id']

    battle_worker.drain()

    admin_view = read_battle(client, admin_headers, battle_id)
    assert admin_view['status'] == 'failed'
    assert admin_view['auto_result'] is None
    assert 'provider transport interrupted' in admin_view['error_message']
    empty_side = side_of(admin_view, GPT)
    assert admin_view[f'output_{empty_side}'] == ''
    assert admin_view[f'usage_{empty_side}']['completion_tokens'] >= EMPTY_USAGE['completion_tokens']
    failing_side = side_of(admin_view, CLAUDE)
    assert admin_view[f'output_{failing_side}'] is None
    assert admin_view[f'usage_{failing_side}'] is None
    assert db.get(Battle, uuid.UUID(battle_id)).result is None
    response = vote(client, user_headers, battle_id, 'both_worst')
    assert response.status_code == 409, response.text
