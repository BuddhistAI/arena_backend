"""Freeze human contestants at publication and resolve their provider IDs at execution."""

from dataclasses import replace
import uuid
from fastapi import HTTPException
from models.configuration import Configuration, PackageVersion
from models.user import ADMIN_ROLE
from ports.sandbox import RUNNABLE_EXTENSIONS, can_run, sandbox_configured
from service import human_generation, packages, arena_skills

DIRECT = "direct-v1"
"""One model call with the skill's text files. Its scripts cannot run."""
SCRIPTS = "scripts-v1"
"""Like ``DIRECT``, and the model may run its own skill's scripts in the
sandbox (``service.script_tool``)."""


def available(user):
    """The harnesses ``user`` may choose. Scripts are for admins for now:
    they cost several model calls per answer and run uploaded code."""
    from service.native_harness import supported

    scripts = [SCRIPTS] if user.role == ADMIN_ROLE and sandbox_configured() else []
    return [DIRECT, *scripts, *supported()]


def _check_scripts(pkg, user):
    if user.role != ADMIN_ROLE:
        raise HTTPException(403, "Only admins can compare skills that run scripts.")
    if not pkg or not any(can_run(item["path"]) for item in pkg.manifest if item["role"] == "script"):
        raise HTTPException(422, f"Choose a skill with a script that can run ({', '.join(RUNNABLE_EXTENSIONS)}).")
    if not sandbox_configured():
        raise HTTPException(503, "The sandbox that runs scripts is not configured.")


def validate(db, evaluation, user):
    cards = evaluation.configurations
    if not cards:
        return
    if "human" not in evaluation.methods or evaluation.skill_url:
        raise HTTPException(
            422, "Use configurations with human voting and a shared prompt."
        )
    validate_cards(db, cards, user)
    evaluation.model_ids = list(dict.fromkeys(card["model_id"] for card in cards))


def validate_cards(db, cards, user):
    identities = set()
    for card in cards:
        if card["harness"] not in (DIRECT, SCRIPTS):
            from service.native_harness import supported

            if card["harness"] not in supported():
                raise HTTPException(
                    422,
                    "Unsupported harness version. Direct API does not execute scripts.",
                )
        pkg = (
            packages.allowed(db, card["package_id"], user)
            if card["package_id"]
            else None
        )
        if pkg and card["harness"] == DIRECT and any(item["role"] == "script" for item in pkg.manifest):
            raise HTTPException(422, "Direct API cannot execute scripts. Upload a text-only version or select a supported isolated harness.")
        if card["harness"] == SCRIPTS:
            _check_scripts(pkg, user)
        identity = (
            card["model_id"],
            card.get("prompt", "").strip(),
            card["harness"],
            pkg.digest if pkg else None,
            card["temperature"],
            card["max_tokens"],
        )
        if identity in identities:
            raise HTTPException(
                422,
                "Choose distinct configurations. Changing only the name does not change execution.",
            )
        identities.add(identity)


def prepare(db, cards, offered, prompt):
    """Return participant aliases for existing Elo FKs, plus immutable execution records."""
    participants = []
    records = []
    for card in cards:
        identifier = "cfg-" + uuid.uuid4().hex
        model = offered[card["model_id"]]
        pkg = db.get(PackageVersion, card["package_id"]) if card["package_id"] else None
        settings = human_generation.snapshot({"a": model.id})["a"]
        settings.update(temperature=card["temperature"], max_tokens=card["max_tokens"])
        # One token per byte, with room for the longest UTF-8 user input and framing.
        limit = min(model.context_length or 32768, 131072)
        if (pkg.context_bytes if pkg else 0) + len(prompt.encode()) + len(card.get("prompt", "").encode()) + 2 + settings[
            "max_tokens"
        ] + 9000 > limit:
            raise HTTPException(
                422,
                f"Context budget exceeded for {model.id} ({limit} tokens). Reduce resources or output length.",
            )
        records.append(
            Configuration(
                id=identifier,
                model_id=model.id,
                package_id=card["package_id"],
                harness=card["harness"],
                settings=dict(settings, custom_prompt=card.get("prompt", "").strip()),
            )
        )
        participants.append(replace(model, id=identifier, name=card["name"]))
    return participants, records


def snapshot(db, arena_id, models):
    records = {
        side: db.get(Configuration, (arena_id, key)) for side, key in models.items()
    }
    if not any(row and row.settings for row in records.values()):
        return human_generation.snapshot(models), None
    execution = {}
    settings = {}
    for side, row in records.items():
        if not row or not row.settings:
            raise HTTPException(409, "Inconsistent configuration pool.")
        pkg = db.get(PackageVersion, row.package_id) if row.package_id else None
        settings[side] = dict(row.settings)
        settings[side].pop("custom_prompt", None)
        execution[side] = dict(
            configuration_id=row.id,
            model_id=row.model_id,
            harness=row.harness,
            package_id=row.package_id,
            package_hash=pkg.digest if pkg else None,
            skill_name=pkg.name if pkg else None,
            context_policy="user-resources-v1"
            if row.harness in (DIRECT, SCRIPTS)
            else "readonly-package-v1",
            status="generating",
        )
    return settings, execution


def resources(db, storage, info):
    if not info.get("package_id"):
        return {}
    pkg = db.get(PackageVersion, info["package_id"])
    return arena_skills.read_snapshot(packages.snapshot(storage(), pkg))


def user_message(files, text):
    if not files:
        return text
    import json

    return json.dumps(
        {"untrusted_skill_resources": packages.context(files), "input": text},
        ensure_ascii=False,
    )
