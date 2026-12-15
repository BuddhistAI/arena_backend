"""Version-pinned adapters for a separately deployed, trusted isolation service.

The broker authenticates the arena outside the guest and meters inference. No
runner token, host credentials, arbitrary commands or URLs belong in a job.
"""

import base64
import json
import os
import re
from decimal import Decimal
from urllib.parse import urlsplit

import requests
from pydantic import BaseModel, Field
from ports.model_gateway import (
    Completion,
    ModelGatewayError,
    ModelGatewayCancelled,
    Usage,
)


def supported():
    url = os.getenv("ARENA_HARNESS_URL", "")
    if not url.startswith("https://") or not os.getenv("ARENA_HARNESS_TOKEN"):
        return {}
    try:
        parsed = urlsplit(url)
        images = json.loads(os.getenv("ARENA_HARNESS_IMAGES", "{}"))
        if (
            not parsed.hostname
            or parsed.username
            or parsed.fragment
            or parsed.query
            or not isinstance(images, dict)
        ):
            return {}
        return {
            f"{kind}@{digest}": kind
            for kind, digest in images.items()
            if kind in ("claude-code", "codex", "custom")
            and isinstance(digest, str)
            and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
        }
    except ValueError:
        return {}


class Result(BaseModel):
    harness: str
    model_id: str
    output: str = Field(max_length=200000)
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    cost_usd: Decimal = Field(ge=0, allow_inf_nan=False)
    provider: str
    served_model: str


def run(info, files, prompt, text, settings, cancel):
    harness = info["harness"]
    kind = supported().get(harness)
    if not kind:
        raise ModelGatewayError("Pinned native harness unavailable.")
    if cancel.is_set():
        raise ModelGatewayCancelled("Cancelled before isolation.")
    # Job policy is server-owned. A read-only workspace is the only tool.
    job = dict(
        harness=harness,
        model_id=info["model_id"],
        system=prompt,
        input=text,
        files={k: base64.b64encode(v).decode("ascii") for k, v in files.items()},
        parameters=vars(settings),
        isolation=dict(
            ephemeral=True,
            network="none",
            tools=["read"],
            filesystem="package-readonly",
            credentials=[],
            cpu=1,
            memory_mb=1024,
            pids=64,
            timeout_seconds=90,
        ),
    )
    try:
        with requests.post(
            os.environ["ARENA_HARNESS_URL"],
            json=job,
            stream=True,
            headers={"Authorization": "Bearer " + os.environ["ARENA_HARNESS_TOKEN"]},
            allow_redirects=False,
            timeout=(5, 100),
        ) as response:
            if response.status_code != 200:
                raise ValueError()
            data = bytearray()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                if len(data) > 1024 * 1024:
                    raise ValueError()
            result = Result.model_validate_json(data)
            if result.harness != harness or result.model_id != info["model_id"]:
                raise ValueError()
    except (ValueError, requests.RequestException, KeyError):
        raise ModelGatewayError(
            "Isolated harness failed or returned inconsistent usage."
        ) from None
    return Completion(
        result.output,
        Usage(**result.model_dump(exclude={"output", "harness", "model_id"})),
    )
