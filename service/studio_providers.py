"""Pin per-provider secrets and contracts without putting them in public run settings."""
import hashlib
import json
import os
from dataclasses import replace
from urllib.parse import urlsplit

import requests
from fastapi import HTTPException

from models.funding import Credential
from ports.model_gateway import OPENROUTER, ModelGatewayError
from ports.provider_config import parse_provider_config
from ports.streamed_chat_model_gateway import StreamedChatModelGateway


def providers():
    return parse_provider_config(os.getenv("ARENA_MODEL_PROVIDERS") or "[]")


def contract(provider):
    # Include endpoint, header, and model mappings. A configuration change
    # requires explicit reauthorization before using an existing personal key.
    return hashlib.sha256(repr(provider).encode()).hexdigest()


def validate(provider):
    url = urlsplit(provider.base_url)
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.query or url.fragment or not provider.chat_path.startswith("/")
            or provider.name == OPENROUTER):
        raise HTTPException(422, "A trusted HTTPS provider configuration is required.")


def lookup(name):
    matches = [p for p in providers() if p.name == name]
    if len(matches) != 1:
        raise HTTPException(422, "Unknown or ambiguous provider.")
    validate(matches[0])
    return matches[0]


def provider_for(model_id):
    return next((p for p in providers() if any(m.id == model_id for m in p.models)), None)


def key_scope(owner, provider=None):
    from service.funding import scope_for
    if not provider:
        return scope_for(owner)
    return "adapter:" + contract(provider) + ":" + scope_for(owner)


def pin(db, owner, ids):
    from service.funding import credential
    versions = {}
    first = None
    for model in ids:
        provider = provider_for(model)
        if provider:
            validate(provider)
        scope = key_scope(owner, provider)
        key = credential(db, scope)
        first = first or key
        versions[model] = [scope, key.version]
    return first.scope, json.dumps(versions, sort_keys=True)


class DirectSession(requests.Session):
    def request(self, method, url, **kwargs):
        kwargs["allow_redirects"] = False
        return super().request(method, url, **kwargs)


class MeteredAdapter(StreamedChatModelGateway):
    """Only server-configured fixed tariffs. Refuse changes and incomplete usage."""
    def complete(self, model_id, system, user, settings, cancel=None):
        model = self._models[model_id]
        if (settings.max_prompt_price is None or settings.max_completion_price is None
                or model.prompt_price > settings.max_prompt_price
                or model.completion_price > settings.max_completion_price):
            raise ModelGatewayError("Configured tariff exceeds the reserved ceiling.")
        result = super().complete(model_id, system, user, replace(
            settings, max_prompt_price=None, max_completion_price=None), cancel)
        if result.usage.prompt_tokens <= 0 or result.usage.completion_tokens <= 0:
            raise ModelGatewayError("Provider did not confirm token usage.")
        return result


class PinnedGateway:
    def __init__(self, clients):
        self.clients = clients

    def complete(self, model_id, *args, **kwargs):
        if model_id not in self.clients:
            raise ModelGatewayError("Model was not reserved.")
        return self.clients[model_id].complete(model_id, *args, **kwargs)

    def complete_turn(self, model_id, *args, **kwargs):
        if model_id not in self.clients:
            raise ModelGatewayError("Model was not reserved.")
        return self.clients[model_id].complete_turn(model_id, *args, **kwargs)


def resolve(db, scope, version, owner):
    from service import funding
    if not version.startswith("{"):
        return funding.gateway(funding.credential(db, scope, version))
    clients = {}
    for model, (saved, revision) in json.loads(version).items():
        provider = provider_for(model)
        if saved != key_scope(owner, provider):
            raise HTTPException(409, "Provider mapping changed. Start a new run.")
        key = funding.credential(db, saved, revision)
        if provider:
            validate(provider)
            clients[model] = MeteredAdapter(provider, api_key=funding.decrypt(key), session=DirectSession())
        else:
            clients[model] = funding.gateway(key)
    return PinnedGateway(clients)


def with_personal_providers(db, user, default):
    from service.funding import decrypt
    from ports.routing_model_gateway import RoutingModelGateway
    if not isinstance(default, RoutingModelGateway):
        return default
    adapters = list(default.providers)
    for i, provider in enumerate(default.config):
        key = db.get(Credential, key_scope(user.id, provider))
        if key and key.ciphertext:
            validate(provider)
            adapters[i] = MeteredAdapter(provider, api_key=decrypt(key), session=DirectSession())
    return RoutingModelGateway(default.openrouter, adapters, default.config)
