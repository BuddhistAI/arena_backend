"""Setup for tests that need Arena Challenges, with their questions,
evaluators and access. The admin API that once did this is gone (Studio
manages evaluations now), so these helpers call the services directly.

Each helper that changes something returns an ``Answer`` shaped like the
HTTP response it replaces, so a test reads ``.status_code`` and ``.json()``
as before.

OpenRouter is the in-memory ``model_gateway``.
"""

import dataclasses
import datetime
import uuid
from decimal import Decimal

import pytest

from ports.model_gateway import GatewayModel

PROMPT = "Translate the Tibetan text into English. Answer with the translation only."
STARTING_POOL = {
    "openai/gpt-5": "OpenAI: GPT-5",
    "anthropic/claude-sonnet-4.5": "Anthropic: Claude Sonnet 4.5",
}
"""The Arena Models (id: OpenRouter name) a new Arena Challenge starts with,
unless a test says otherwise."""

GPT = "openai/gpt-5"
CLAUDE = "anthropic/claude-sonnet-4.5"
GEMINI = "google/gemini-3-pro"

QUESTIONS = ["སྟོང་པ་ཉིད་ཀྱི་དོན་ཅི།", "རྟེན་འབྱུང་གི་དོན་ཅི།", "བདེན་པ་གཉིས་ཀྱི་རྣམ་གཞག་བྲིས།"]

SKILL_MD = """---
name: tibetan-translator
description: Translates Tibetan Buddhist texts into English.
license: MIT
---

# Tibetan translator

Translate the text into English. Use the glossary.
"""
SKILL = {
    "SKILL.md": SKILL_MD,
    "reference/glossary.md": "byang chub sems dpa: bodhisattva\n",
    "scripts/segment.py": "print('segments')\n",
    "logo.png": b"\x89PNG",
    ".env": "SECRET=1",
    "LICENSE": "MIT License...",
}
"""A skill folder ({path: content}): its prompt, a reference, a script and
files importing skips."""
IMPORTED = ("SKILL.md", "reference/glossary.md", "scripts/segment.py")
EXPECTED_PROMPT = (
    "# Tibetan translator\n\nTranslate the text into English. Use the glossary."
    "\n\n---\n\n# reference/glossary.md\n\nbyang chub sems dpa: bodhisattva"
)


@dataclasses.dataclass
class Answer:
    """What a removed admin endpoint would have answered."""

    status_code: int
    body: object

    def json(self):
        return self.body

    @property
    def text(self):
        return repr(self.body)


def openrouter_model(
    model_id,
    name=None,
    released=datetime.datetime(2026, 6, 1),
    input_modalities=("text",),
    output_modalities=("text",),
    prompt_price="0.000003",
    completion_price="0.000015",
):
    """A model as OpenRouter lists it. Prices are USD per token."""
    return GatewayModel(
        id=model_id,
        name=name or model_id,
        input_modalities=tuple(input_modalities),
        output_modalities=tuple(output_modalities),
        prompt_price=Decimal(prompt_price),
        completion_price=Decimal(completion_price),
        released_at=released,
    )


def openrouter_lists(model_gateway, models):
    """Make OpenRouter also list ``models`` ({id: name}) as text models."""
    listed_ids = {model.id for model in model_gateway.models}
    model_gateway.models = model_gateway.models + [
        openrouter_model(model_id, name) for model_id, name in models.items() if model_id not in listed_ids
    ]


@pytest.fixture
def openrouter(model_gateway):
    """OpenRouter, listing the starting pool's models."""
    openrouter_lists(model_gateway, STARTING_POOL)
    return model_gateway


@pytest.fixture
def no_inference_provider_configured(app, client, monkeypatch):
    """The real gateway, with no inference provider's key in the
    environment: neither ``OPENROUTER_API_KEY`` nor any configured
    provider."""
    from ports import model_gateway

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("ARENA_MODEL_PROVIDERS", raising=False)
    model_gateway._model_gateway_from_env.cache_clear()
    app.dependency_overrides.pop(model_gateway.get_model_gateway)
    yield
    model_gateway._model_gateway_from_env.cache_clear()


def arena_challenge_fields(**overrides):
    fields = {
        "name": "Tibetan to English",
        "source_language": "bo",
        "target_language": "en",
        "prompt": PROMPT,
        "model_ids": list(STARTING_POOL),
    }
    fields.update(overrides)
    return fields


def _signed_in(db, headers):
    from models.user import User

    return db.get(User, headers["Authorization"].removeprefix("Bearer "))


def _overridden(client, dependency):
    return client.app.dependency_overrides[dependency]()


def _now(client):
    from ports.clock import get_clock

    return _overridden(client, get_clock)()


def _session():
    import database

    return database.SessionLocal()


def listed_for(client, headers):
    """The Arena Challenges listed to whoever ``headers`` sign in, by id."""
    response = client.get("/arena/challenges", headers=headers)
    assert response.status_code == 200, response.text
    return {arena_challenge["id"]: arena_challenge for arena_challenge in response.json()}


def listed(client):
    return listed_for(client, {})


def create_arena_challenge(client, headers, **overrides):
    """A new Live Arena Challenge, created by the user ``headers`` sign in,
    as the Arena Challenge list shows it to them."""
    from ports.model_gateway import get_model_gateway
    from schemas.arena_challenges import ArenaChallengeCreate
    from service import arena_challenges

    with _session() as db:
        created = arena_challenges.create(
            db,
            _overridden(client, get_model_gateway),
            ArenaChallengeCreate(**arena_challenge_fields(**overrides)),
            _signed_in(db, headers),
            _now(client),
        )
        arena_challenge_id = str(created.id)
    return Answer(201, listed_for(client, headers)[arena_challenge_id])


@pytest.fixture
def arena_challenge(client, admin_headers, model_gateway):
    """A Live Arena Challenge with ``STARTING_POOL`` as its Arena Model Pool.
    OpenRouter lists those models."""
    openrouter_lists(model_gateway, STARTING_POOL)
    return create_arena_challenge(client, admin_headers).json()


def set_access(client, headers, arena_challenge_id, access):
    """Open the Arena Challenge to anyone signed in ("open") or restrict it
    to its Arena Evaluators ("evaluators")."""
    from models.arena_challenge import ArenaChallenge, ArenaChallengeAccess

    with _session() as db:
        db.get(ArenaChallenge, uuid.UUID(str(arena_challenge_id))).access = ArenaChallengeAccess(access)
        db.commit()
    return Answer(200, listed_for(client, headers)[str(arena_challenge_id)])


def add_evaluator(client, headers, arena_challenge_id, user):
    """Make the user with this username or email an Arena Evaluator."""
    from models.arena_challenge import ArenaChallenge
    from service import arena_evaluators

    with _session() as db:
        evaluator = arena_evaluators.add(
            db,
            db.get(ArenaChallenge, uuid.UUID(str(arena_challenge_id))),
            user,
            _signed_in(db, headers),
            _now(client),
        )
        return Answer(201, {"user_id": evaluator.user.id, "username": evaluator.user.username})


def add_questions(client, headers, arena_challenge_id, texts):
    """Append ``texts`` as the Arena Challenge's preset questions, then
    translate them into English, as Studio does."""
    from models.arena_challenge import ArenaChallenge
    from ports.model_gateway import get_model_gateway
    from service import arena_questions, translation

    with _session() as db:
        try:
            added = arena_questions.add(
                db,
                db.get(ArenaChallenge, uuid.UUID(str(arena_challenge_id))),
                texts,
                _signed_in(db, headers),
                _now(client),
            )
        except arena_questions.InvalidQuestions as exc:
            return Answer(400, {"detail": str(exc)})
        except arena_questions.QuestionsOfClosedArenaChallenge:
            return Answer(409, {"detail": "This Arena Challenge is Closed."})
        body = [{"id": str(question.id), "number": question.number, "text": question.text} for question in added]
        ids = [question.id for question in added]
    import database

    translation.translate_questions(
        database.SessionLocal, _overridden(client, get_model_gateway), translation.translation_model(), ids
    )
    return Answer(201, body)


def questions_of(client, headers, arena_challenge_id):
    """The Arena Challenge's questions, in number order, with their English."""
    from models.arena_question import ArenaQuestion

    with _session() as db:
        questions = (
            db.query(ArenaQuestion)
            .filter(ArenaQuestion.arena_challenge_id == uuid.UUID(str(arena_challenge_id)))
            .order_by(ArenaQuestion.number)
            .all()
        )
        return [
            {
                "id": str(question.id),
                "number": question.number,
                "text": question.text,
                "text_en": question.text_en,
                "translated_by": question.translated_by,
                "translation_error": question.translation_error,
            }
            for question in questions
        ]


def pool_of(client, headers, arena_challenge_id):
    """The Arena Challenge's Arena Model Pool, {model id: entry}."""
    from service import arena_model_pool

    with _session() as db:
        return {
            member.id: {**dataclasses.asdict(member), "added_at": member.added_at.isoformat()}
            for member in arena_model_pool.pool(db, uuid.UUID(str(arena_challenge_id)))
        }


def start_preset_battle(client, headers, arena_challenge_id):
    return client.post("/arena/battles", json={"arena_challenge_id": arena_challenge_id}, headers=headers)


def close_arena_challenge(client, headers, arena_challenge_id):
    """Close the Arena Challenge for good, as Studio does."""
    from models.arena_challenge import ArenaChallenge
    from service import arena_challenges

    with _session() as db:
        arena_challenges.close(db, db.get(ArenaChallenge, uuid.UUID(str(arena_challenge_id))), _now(client))
    return Answer(200, listed_for(client, headers)[str(arena_challenge_id)])


def add_to_pool(client, model_gateway, admin_headers, arena_challenge_id, models):
    """Put ``models`` ({id: OpenRouter name}) in the Arena Challenge's Arena
    Model Pool."""
    from service import arena_model_pool

    openrouter_lists(model_gateway, models)
    listed_models = {model.id: model for model in model_gateway.models}
    with _session() as db:
        arena_model_pool.put_in_pool(
            db,
            uuid.UUID(str(arena_challenge_id)),
            [listed_models[model_id] for model_id in models],
            _signed_in(db, admin_headers),
            _now(client),
        )
        db.commit()


def remove_from_pool(client, admin_headers, arena_challenge_id, model_id):
    """Take a model out of the Arena Challenge's pool; it keeps its Rating."""
    from models.arena_model_pool import ArenaModelPoolEntry

    with _session() as db:
        db.delete(db.get(ArenaModelPoolEntry, (uuid.UUID(str(arena_challenge_id)), model_id)))
        db.commit()


def battles_in(arena_challenge_id):
    """How many Battles were ever stored in the Arena Challenge."""
    from models.battle import Battle

    with _session() as db:
        return db.query(Battle).filter(Battle.arena_challenge_id == uuid.UUID(str(arena_challenge_id))).count()


def zipped(files, folder=""):
    """A zip of ``files`` ({path: text or bytes}), all inside ``folder``."""
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(folder + path, content)
    return buffer.getvalue()


def create_from(client, headers, data=None, name="translator.zip", **overrides):
    """A new Live Arena Challenge whose Arena Prompt the skill zip ``data``
    makes, as the Arena Challenge list shows it."""
    from ports.model_gateway import get_model_gateway
    from ports.object_storage import get_object_storage
    from schemas.arena_challenges import ArenaChallengeFromSkill
    from service import arena_challenges, arena_skills

    fields = arena_challenge_fields(**overrides)
    del fields["prompt"]
    with _session() as db:
        created = arena_challenges.create(
            db,
            _overridden(client, get_model_gateway),
            ArenaChallengeFromSkill(**fields),
            _signed_in(db, headers),
            _now(client),
            skill=arena_skills.load_from_zip(zipped(SKILL) if data is None else data, name),
            storage=_overridden(client, get_object_storage),
        )
        arena_challenge_id = str(created.id)
    return Answer(201, listed_for(client, headers)[arena_challenge_id])
