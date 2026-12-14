"""Opt-in operator import of a fixed private study bundle before workers start.

There is no HTTP endpoint, URL fetch, credential override or executable payload.
Every byte comes from the application's configured private object store and is
verified against an operator-provided digest before the typed study importer.
"""
import hashlib
import hmac
import json
import logging
import os
import re

PREFIX = "evalai/private/platform-study-imports/"
MAX_BYTES = 128 * 1024 * 1024
LOCK_ID = 27818287
SETTING_KEYS = ("PLATFORM_STUDY_IMPORT_KEY", "PLATFORM_STUDY_IMPORT_SHA256", "PLATFORM_STUDY_IMPORT_OWNER_ID")
logger = logging.getLogger(__name__)


def run_configured_study_import(*, environ=None, session_factory=None, storage_factory=None):
    values = os.environ if environ is None else environ
    key, digest, owner = [values.get(setting, "").strip() for setting in SETTING_KEYS]
    if not any((key, digest, owner)):
        return None
    if not all((key, digest, owner)):
        raise RuntimeError("Study import requires the private object key, SHA-256 and existing owner settings together.")
    if not key.startswith(PREFIX) or key == PREFIX or len(key) > 1024 or ".." in key.split("/") or "\\" in key:
        raise RuntimeError("The study import key must be inside the dedicated private study-import prefix.")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", digest) or len(owner) > 320:
        raise RuntimeError("The study import checksum or owner setting is malformed.")
    if session_factory is None:
        from database import SessionLocal
        session_factory = SessionLocal
    if storage_factory is None:
        from ports.object_storage import get_object_storage
        storage_factory = get_object_storage
    try:
        raw = storage_factory().get_limited(key, max_bytes=MAX_BYTES)
        if len(raw) > MAX_BYTES or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), digest.lower()):
            raise ValueError("The private study object does not match the configured checksum or size limit.")
        bundle = json.loads(raw)
        from sqlalchemy import text
        from scripts.transfer_platform_study import import_study
        with session_factory() as db:
            if db.bind.dialect.name == "postgresql":
                # Replicas may start together. Serialize the atomic, idempotent
                # import; the importer commits only after every row validates.
                db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": LOCK_ID})
            result = import_study(db, owner, bundle)
        logger.info("Configured study import completed: digest=%s created=%s reused=%s", digest[:12], result["rows_created"], result["rows_reused"])
        return result
    except Exception:
        # Transport and database exception text can contain private object
        # names, URLs or data. Keep startup errors actionable and nonsensitive.
        logger.error("Configured study import failed validation or persistence; no partial import was committed.")
        raise RuntimeError("Configured study import failed. Verify the private bundle, both checksums, migrated schema and existing owner/team accounts. No partial import was committed.") from None
