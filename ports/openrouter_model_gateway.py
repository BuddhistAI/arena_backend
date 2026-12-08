"""Model gateway backed by OpenRouter's HTTP API.

Configuration (see ``env.example``):

- ``OPENROUTER_API_KEY``: required. Never logged, stored or sent anywhere but
  OpenRouter.
- ``OPENROUTER_BASE_URL``: defaults to ``https://openrouter.ai/api/v1``.
- ``OPENROUTER_APP_TITLE``, ``OPENROUTER_APP_URL``: optional; sent as the
  ``X-Title`` and ``HTTP-Referer`` headers that name the app on OpenRouter.

Not exercised by the test suite, which uses ``InMemoryModelGateway``.
"""

import os
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, Optional

import requests

from ports.model_gateway import GatewayModel, ModelGatewayError, ModelGatewayNotConfigured

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_APP_TITLE = "BuddhistAI Arena"
LIST_MODELS_TIMEOUT_SECONDS = 30


class OpenRouterModelGateway:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        app_title: str = DEFAULT_APP_TITLE,
        app_url: Optional[str] = None,
        session: Optional[requests.Session] = None,
    ) -> None:
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.app_title = app_title
        self.app_url = app_url
        self.session = session or requests.Session()

    def __repr__(self) -> str:
        # Keeps the key out of logs and tracebacks that print the gateway.
        return f"OpenRouterModelGateway(base_url={self.base_url!r})"

    @classmethod
    def from_env(cls) -> "OpenRouterModelGateway":
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            raise ModelGatewayNotConfigured("OPENROUTER_API_KEY is not set")
        return cls(
            api_key=api_key,
            base_url=os.getenv("OPENROUTER_BASE_URL") or DEFAULT_BASE_URL,
            app_title=os.getenv("OPENROUTER_APP_TITLE") or DEFAULT_APP_TITLE,
            app_url=os.getenv("OPENROUTER_APP_URL") or None,
        )

    def _headers(self) -> Dict[str, str]:
        headers = {"Authorization": f"Bearer {self._api_key}", "X-Title": self.app_title}
        if self.app_url:
            headers["HTTP-Referer"] = self.app_url
        return headers

    def _get(self, path: str, timeout: float) -> Any:
        try:
            response = self.session.get(f"{self.base_url}{path}", headers=self._headers(), timeout=timeout)
        except requests.RequestException as exc:
            raise ModelGatewayError(f"OpenRouter could not be reached ({type(exc).__name__})") from None
        if response.status_code != 200:
            raise ModelGatewayError(f"OpenRouter answered {response.status_code} to GET {path}")
        try:
            return response.json()
        except ValueError:
            raise ModelGatewayError(f"OpenRouter answered GET {path} with invalid JSON") from None

    def list_models(self) -> List[GatewayModel]:
        body = self._get("/models", LIST_MODELS_TIMEOUT_SECONDS)
        entries = body.get("data") if isinstance(body, dict) else None
        if not isinstance(entries, list):
            raise ModelGatewayError("OpenRouter's model list has no data array")
        return [model for model in map(_gateway_model, entries) if model is not None]


def _price(pricing: Mapping[str, Any], key: str) -> Decimal:
    try:
        return Decimal(str(pricing.get(key, "0")))
    except InvalidOperation:
        return Decimal(0)


def _gateway_model(entry: Any) -> Optional[GatewayModel]:
    """One entry of OpenRouter's ``GET /models``, or None if it is malformed."""
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
        return None
    architecture = entry.get("architecture") or {}
    pricing = entry.get("pricing") or {}
    try:
        released_at = datetime.fromtimestamp(int(entry.get("created") or 0), timezone.utc)
    except (TypeError, ValueError, OverflowError):
        released_at = datetime.fromtimestamp(0, timezone.utc)
    return GatewayModel(
        id=entry["id"],
        name=str(entry.get("name") or entry["id"]),
        input_modalities=tuple(architecture.get("input_modalities") or ()),
        output_modalities=tuple(architecture.get("output_modalities") or ()),
        prompt_price=_price(pricing, "prompt"),
        completion_price=_price(pricing, "completion"),
        released_at=released_at.replace(tzinfo=None),
    )
