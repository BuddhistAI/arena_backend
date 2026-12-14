"""Provider-confirmed empty human outcomes remain blinded, billed and votable.

All inference is fake. Genuine provider errors retain the existing failure path.
"""
from decimal import Decimal
import threading

import pytest

from ports.model_gateway import (
    Completion,
    InMemoryModelGateway,
    ModelGatewayNoVisibleAnswer,
    Usage,
)
from service.translation import ANSWER_PROMPT, DEFAULT_TRANSLATION_MODEL
from test_arena_challenges import arena_challenge  # noqa: F401
from test_arena_questions import QUESTIONS, add_questions, start_preset_battle
from test_battle_start import pool, read_battle, start_battle  # noqa: F401
from test_battle_vote import vote

GPT, CLAUDE = 'openai/gpt-5', 'anthropic/claude-sonnet-4.5'


class CompletedEmptyGateway(InMemoryModelGateway):
    """Use the real typed completion contract without weakening the gateway."""
    def __init__(self, empty_models, *, fail_after_empty=None):
        super().__init__()
        self.empty_models = empty_models
        self.fail_after_empty = fail_after_empty
        self.empty_completed = threading.Event()
        self.completions = {
            model: Completion(text, Usage(37, 8192, Decimal('0.0255272'), model + '-served',
                                         'Test provider', finish_reason='length', reasoning_tokens=8192))
            for model, text in empty_models.items()
        }
        for model, completion in self.completions.items():
            self.script(model, output=completion.output, usage=completion.usage)
        if fail_after_empty:
            self.script(fail_after_empty, fail='provider transport interrupted')

    def complete(self, model_id, system, user, settings, cancel=None):
        if model_id == self.fail_after_empty:
            assert self.empty_completed.wait(2), 'empty completion never arrived'
        completion = super().complete(model_id, system, user, settings, cancel)
        if model_id in self.empty_models:
            self.empty_completed.set()
            raise ModelGatewayNoVisibleAnswer(completion)
        return completion


def assert_recorded_empty(admin_view, gateway):
    for side in ('a', 'b'):
        model = admin_view[f'model_{side}']['id']
        if model in gateway.completions:
            expected = gateway.completions[model]
            assert admin_view[f'output_{side}'] == expected.output
            usage = admin_view[f'usage_{side}']
            assert usage['prompt_tokens'] == expected.usage.prompt_tokens
            assert usage['completion_tokens'] == expected.usage.completion_tokens
            assert Decimal(usage['cost_usd']) == expected.usage.cost_usd
            assert usage['served_model'] == expected.usage.served_model
            assert usage['provider'] == expected.usage.provider


@pytest.mark.parametrize('empty_models', [{GPT: ''}, {GPT: '', CLAUDE: '\n\t\u2003'}])
def test_confirmed_empty_outcomes_are_ready_billed_blinded_and_votable(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker, empty_models,
):
    gateway = CompletedEmptyGateway(empty_models)
    battle_worker.gateway = gateway
    battle_id = start_battle(client, user_headers, arena_challenge['id']).json()['id']

    assert battle_worker.drain() == 1

    admin_view = read_battle(client, admin_headers, battle_id)
    assert admin_view['status'] == 'ready'
    assert admin_view['error_message'] is None
    assert gateway.cancelled == []
    assert_recorded_empty(admin_view, gateway)
    user_view = read_battle(client, user_headers, battle_id)
    assert user_view['model_a'] is None and user_view['model_b'] is None
    assert 'usage_a' not in user_view and 'usage_b' not in user_view
    assert len([side for side in ('a', 'b') if not user_view[f'output_{side}'].strip()]) == len(empty_models)
    result = 'both_worst' if len(empty_models) == 2 else next(
        side for side in ('a', 'b') if admin_view[f'model_{side}']['id'] == CLAUDE)
    response = vote(client, user_headers, battle_id, result)
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'voted'
    assert response.json()['result'] == result
    assert_recorded_empty(read_battle(client, admin_headers, battle_id), gateway)


@pytest.mark.parametrize('empty_models', [{GPT: ''}, {GPT: '', CLAUDE: '\n\t\u2003'}])
def test_empty_outcomes_are_not_sent_to_the_translator(
    client, arena_challenge, user_headers, admin_headers, battle_worker, empty_models,
):
    add_questions(client, admin_headers, arena_challenge['id'], QUESTIONS[:1])
    gateway = CompletedEmptyGateway(empty_models)
    battle_worker.gateway = gateway
    battle_worker.translation_model = DEFAULT_TRANSLATION_MODEL
    battle_id = start_preset_battle(client, user_headers, arena_challenge['id']).json()['id']

    battle_worker.drain()

    admin_view = read_battle(client, admin_headers, battle_id)
    assert admin_view['status'] == 'ready'
    assert admin_view['output_translation'] == 'done'
    assert admin_view['output_translation_error'] is None
    assert_recorded_empty(admin_view, gateway)
    translations = [call for call in gateway.calls if call.system == ANSWER_PROMPT]
    assert len(translations) == 2 - len(empty_models)
    assert all(call.user.strip() for call in translations)
    for side in ('a', 'b'):
        model = admin_view[f'model_{side}']['id']
        if model in empty_models:
            assert admin_view[f'output_{side}_translated'] == empty_models[model]
        else:
            assert admin_view[f'output_{side}_translated'] == (
                f'{DEFAULT_TRANSLATION_MODEL} translation of: ' + admin_view[f'output_{side}'])
    response = vote(client, user_headers, battle_id, 'both_worst')
    assert response.status_code == 200, response.text


def test_confirmed_empty_charge_survives_a_genuine_failure_on_the_other_side(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker,
):
    gateway = CompletedEmptyGateway({GPT: ''}, fail_after_empty=CLAUDE)
    battle_worker.gateway = gateway
    battle_id = start_battle(client, user_headers, arena_challenge['id']).json()['id']

    battle_worker.drain()

    admin_view = read_battle(client, admin_headers, battle_id)
    assert admin_view['status'] == 'failed'
    assert 'provider transport interrupted' in admin_view['error_message']
    assert_recorded_empty(admin_view, gateway)
    failing_side = next(side for side in ('a', 'b') if admin_view[f'model_{side}']['id'] == CLAUDE)
    assert admin_view[f'output_{failing_side}'] is None
    assert admin_view[f'usage_{failing_side}'] is None
    response = vote(client, user_headers, battle_id, 'both_worst')
    assert response.status_code == 409, response.text
