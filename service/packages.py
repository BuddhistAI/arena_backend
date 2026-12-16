"""Immutable, normalized snapshots. Only listed text resources enter direct calls."""

import hashlib
import io
import json
import logging
import re
import uuid
import zipfile
from fastapi import HTTPException
from sqlalchemy import String, cast
from sqlalchemy.exc import IntegrityError
from models.configuration import Configuration, PackageVersion
from models.funding import PredictionJob
from models.platform import Evaluation
from ports.object_storage import private_key
from service import arena_skills as skills

logger = logging.getLogger(__name__)

SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:AKIA|ASIA)[A-Z0-9]{16}|(?:gh[pousr]_|github_pat_|sk-)[\w-]{16,}|(?:api[_-]?key|secret|password|token)\s*[:=]\s*['\"]?[^\s'\"]{6,}",
    re.I,
)


def allowed(db, identifier, user):
    pkg = db.get(PackageVersion, identifier)
    if not pkg or not (pkg.shared or pkg.owner_id == user.id):
        raise HTTPException(404, "Package version not found.")
    return pkg


def describe(pkg, user):
    return {
        **{
            key: getattr(pkg, key)
            for key in (
                "id",
                "name",
                "shared",
                "created_at",
                "digest",
                "manifest",
                "provenance",
            )
        },
        "owned": pkg.owner_id == user.id,
    }


def load_zip(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if (
                len(entries) > 200
                or sum(e.file_size for e in entries) > skills.MAX_SKILL_BYTES
                or any(
                    e.compress_type not in (0, 8)
                    or e.file_size > max(4096, 100 * e.compress_size)
                    or e.orig_filename != e.filename
                    or "\\" in e.filename
                    or e.flag_bits & 1
                    for e in entries
                )
            ):
                raise skills.InvalidSkill(
                    "Unsafe ZIP encoding, expansion or size. Use store or deflate, under 2 MiB and 200 entries."
                )
        return skills.load_from_zip(data, "package.zip", alternate_instructions=True)
    except (zipfile.BadZipFile, UnicodeError, RuntimeError, RecursionError) as exc:
        raise skills.InvalidSkill("Invalid ZIP or metadata.") from exc


def context(files):
    body = skills.split_frontmatter(files["SKILL.md"].decode())[1]
    return skills.compose_prompt(
        body,
        {
            path: files[path].decode()
            for path in sorted(files)
            if path != "SKILL.md" and path.lower().endswith(skills.REFERENCE_EXTENSIONS)
        },
    )


def create(db, storage, skill, name, shared, user, now):
    if not 1 <= len(name.strip()) <= 100:
        raise HTTPException(422, "Provide a package name of 1–100 characters.")
    if any(f.role == "skipped" for f in skill.files):
        raise HTTPException(
            422,
            "Remove hidden files, links and unsupported resources. Use UTF-8 text, Markdown, JSON(L), YAML, CSV or scripts (.py, .sh, .js, .ts).",
        )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for path, data in sorted(skill.contents.items()):
            if any(
                part in ("", ".", "..") or part.startswith(".")
                for part in path.split("/")
            ) or re.search(r"[\\:\x00-\x1f]", path):
                raise HTTPException(422, "Unsafe file path.")
            try:
                text = data.decode()
            except UnicodeError:
                raise HTTPException(422, "All resources must be UTF-8.") from None
            if re.search(r"(?i)\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b", text + " " + path):
                raise HTTPException(422, "Possible personal email address. Remove private information before uploading.")
            if "\0" in text or SECRET.search(text) or SECRET.search(path):
                raise HTTPException(
                    422,
                    "Possible secret or binary file detected. Remove it before uploading.",
                )
            archive.writestr(zipfile.ZipInfo(path), data)
    data = buf.getvalue()
    identifier = uuid.uuid4().hex
    key = private_key("arena", "packages", identifier + ".zip")
    pkg = PackageVersion(
        id=identifier,
        owner_id=user.id,
        name=name.strip(),
        shared=shared,
        created_at=now,
        storage_key=key,
        digest=hashlib.sha256(data).hexdigest(),
        manifest=[vars(f) for f in skill.files],
        provenance=skill.origin.record(),
        context_bytes=len(
            json.dumps(context(skill.contents), ensure_ascii=False).encode()
        ),
    )
    storage.put(key, data, content_type="application/zip")
    try:
        db.add(pkg)
        db.commit()
    except Exception:
        db.rollback()
        storage.delete(key)
        raise
    return describe(pkg, user)


def in_use(db, pkg, user):
    """Why a version must stay, or None. Results and running work read it by ID."""
    # Their own evaluations first, since those are the ones they can change.
    evaluation = db.query(Evaluation).filter(
        cast(Evaluation.configurations, String).contains(pkg.id)
    ).order_by((Evaluation.owner_id == user.id).desc(), Evaluation.created_at).first()
    if evaluation:
        if evaluation.owner_id != user.id:
            return "Another user’s evaluation uses this skill, so it can’t be deleted."
        if evaluation.status == "draft":
            return (
                f"Your draft “{evaluation.name}” uses this skill. "
                "Choose another skill there and save the draft, then delete this one."
            )
        return f"“{evaluation.name}” uses this skill for its results, so it can’t be deleted."
    # Arena Challenges can also be created without an evaluation.
    if db.query(Configuration).filter_by(package_id=pkg.id).first():
        return "An Arena Challenge uses this skill, so it can’t be deleted."
    if db.query(PredictionJob).filter(
        PredictionJob.state.in_(["queued", "running"]),
        cast(PredictionJob.settings, String).contains(pkg.id),
    ).first():
        return "Predictions are being generated with this skill. Delete it when they finish."
    return None


def delete(db, storage, identifier, user):
    pkg = allowed(db, identifier, user)
    if pkg.owner_id != user.id:
        raise HTTPException(403, "Only the person who saved this skill can delete it.")
    if reason := in_use(db, pkg, user):
        raise HTTPException(409, reason)
    key = pkg.storage_key
    try:
        db.delete(pkg)
        db.commit()
    except IntegrityError:
        # Published with this skill since the check above.
        db.rollback()
        raise HTTPException(409, "This skill is now in use, so it can’t be deleted.") from None
    try:
        storage.delete(key)
    except Exception:
        # The version is gone for everyone; only its unreachable file is left.
        logger.exception("Deleting the stored file %s of a removed skill failed", key)


def snapshot(storage, pkg):
    data = storage.get_limited(pkg.storage_key, max_bytes=3 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != pkg.digest:
        raise HTTPException(503, "Package integrity check failed.")
    return data
