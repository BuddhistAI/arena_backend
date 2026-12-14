"""Real API and preflight behavior with an additive, exact origin allow-list."""
import pytest
from fastapi.middleware.cors import CORSMiddleware
from conftest import _test_client

from main import cors_configuration


ORIGINS = ["https://buddhistai.org", "https://www.buddhistai.org", "https://evalai-frontend.onrender.com"]
ENVIRONMENT = {
    "ALLOWED_ORIGINS": "https://existing.example, http://localhost:5173,https://existing.example",
    "ADDITIONAL_ALLOWED_ORIGINS": ", ".join([*ORIGINS, "https://existing.example", ""]),
}


def test_additional_origins_preserve_existing_values_and_deduplicate():
    assert cors_configuration(ENVIRONMENT)["allow_origins"] == ["https://existing.example", "http://localhost:5173", *ORIGINS]
    assert cors_configuration({"ALLOWED_ORIGINS": "https://existing.example"})["allow_origins"] == ["https://existing.example"]
    assert "http://localhost:5173" in cors_configuration({})["allow_origins"]


@pytest.mark.parametrize("origin", ["https://existing.example", *ORIGINS])
def test_browser_api_request_and_authorized_preflight_receive_exact_origin(app, client, origin):
    # Use the same production configuration and actual /platform/options route.
    browser = _test_client(CORSMiddleware(app, **cors_configuration(ENVIRONMENT)))
    result = browser.get("/platform/options", headers={"Origin": origin})
    assert result.status_code == 200 and "ai_limits" in result.json()
    assert result.headers["access-control-allow-origin"] == origin
    assert result.headers["access-control-allow-credentials"] == "true"
    assert "origin" in result.headers["vary"].lower()
    preflight = browser.options("/platform/evaluations", headers={
        "Origin": origin, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type",
    })
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == origin
    assert preflight.headers["access-control-allow-headers"] == "authorization,content-type"
    assert preflight.headers["access-control-allow-credentials"] == "true"


def test_unlisted_origin_is_not_added_by_suffix_or_wildcard_matching(app, client):
    browser = _test_client(CORSMiddleware(app, **cors_configuration(ENVIRONMENT)))
    origin = "https://buddhistai.org.untrusted.example"
    result = browser.get("/platform/options", headers={"Origin": origin})
    assert result.status_code == 200 and "access-control-allow-origin" not in result.headers
    preflight = browser.options("/platform/evaluations", headers={
        "Origin": origin, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization",
    })
    assert preflight.status_code == 400 and "access-control-allow-origin" not in preflight.headers


@pytest.mark.parametrize("origin", ["*", "https://*.example.org", "null", "file://example.org", "https://example.org/path", "https://example.org/", "https://user:password@example.org", "https://example.org:invalid"])
def test_new_allowlist_entries_cannot_broaden_access_or_include_non_origins(origin):
    with pytest.raises(ValueError, match="exact HTTP"):
        cors_configuration({"ADDITIONAL_ALLOWED_ORIGINS": origin})
