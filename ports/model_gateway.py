"""Model gateway port: the Arena's one way to reach language models, through
OpenRouter (ADR 0004).

Operations:

- ``list_models()``: every model OpenRouter offers right now, with its input
  and output types, prices and release date. Filtering (text models only, no
  ``:free`` variants) is the Arena Model Pool's rule, not the gateway's.

A "complete" operation (one system message, one user message, the fixed
generation settings; output text and usage back) joins the protocol, the
fake and the OpenRouter implementation with Try prompt.

In production ``get_model_gateway`` returns ``OpenRouterModelGateway``,
configured from the environment. Without ``OPENROUTER_API_KEY`` it raises
``ModelGatewayNotConfigured``, which ``main.py`` answers with 503, so the
backend starts and everything else keeps working. Tests override the
dependency with ``InMemoryModelGateway``.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from typing import List, Protocol, Sequence, Tuple

FREE_VARIANT_SUFFIX = ":free"


@dataclass(frozen=True)
class GatewayModel:
    """A model as OpenRouter lists it.

    Attributes:
        id: OpenRouter's model id, e.g. ``anthropic/claude-sonnet-4.5``.
        name: OpenRouter's display name, e.g. ``Anthropic: Claude Sonnet 4.5``.
        input_modalities: What the model takes, e.g. ``("text", "image")``.
        output_modalities: What the model returns, e.g. ``("text",)``.
        prompt_price: USD per prompt token.
        completion_price: USD per completion token.
        released_at: When OpenRouter added the model (naive UTC).
    """

    id: str
    name: str
    input_modalities: Tuple[str, ...]
    output_modalities: Tuple[str, ...]
    prompt_price: Decimal
    completion_price: Decimal
    released_at: datetime

    @property
    def is_free_variant(self) -> bool:
        """Whether this is a rate-limited ``:free`` variant of a model."""
        return self.id.endswith(FREE_VARIANT_SUFFIX)

    @property
    def is_text_model(self) -> bool:
        """Whether the model takes text and returns text only."""
        return "text" in self.input_modalities and tuple(self.output_modalities) == ("text",)


class ModelGatewayError(Exception):
    """The gateway could not answer (OpenRouter outage, bad response, ...)."""


class ModelGatewayNotConfigured(RuntimeError):
    """``OPENROUTER_API_KEY`` is not set, so the Arena cannot reach models."""


class ModelGateway(Protocol):
    def list_models(self) -> List[GatewayModel]:
        """Every model OpenRouter lists now. Raises ``ModelGatewayError``."""


class InMemoryModelGateway:
    """Fake for tests. ``models`` is what ``list_models`` returns;
    ``fail_next(n)`` makes the next n calls raise ``ModelGatewayError``."""

    def __init__(self, models: Sequence[GatewayModel] = ()) -> None:
        self.models: List[GatewayModel] = list(models)
        self._failures_left = 0
        self._failure_message = ""

    def fail_next(self, n: int, message: str = "simulated OpenRouter failure") -> None:
        self._failures_left = n
        self._failure_message = message

    def _maybe_fail(self) -> None:
        if self._failures_left > 0:
            self._failures_left -= 1
            raise ModelGatewayError(self._failure_message)

    def list_models(self) -> List[GatewayModel]:
        self._maybe_fail()
        return list(self.models)


@lru_cache()
def _openrouter_model_gateway() -> ModelGateway:
    from ports.openrouter_model_gateway import OpenRouterModelGateway

    return OpenRouterModelGateway.from_env()


def get_model_gateway() -> ModelGateway:
    """FastAPI dependency for the model gateway port: OpenRouter. Raises
    ``ModelGatewayNotConfigured`` when ``OPENROUTER_API_KEY`` is not set."""
    return _openrouter_model_gateway()

