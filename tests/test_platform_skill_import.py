"""Publishing a Studio evaluation whose instructions are a skill on GitHub:
the skill is read at the commit its link points to, and its files are kept
as a private snapshot. GitHub is the in-memory ``skill_source``."""

from arena_setup import listed  # noqa: F401
from test_arena_skill_import import EXPECTED_PROMPT, LINK, SHA, github  # noqa: F401  (github is a fixture)
from test_platform import draft, provider, publish  # noqa: F401  (provider is a fixture)


def from_skill(client, headers, url=LINK):
    return draft(client, headers, prompt=None, skill_url=url)


def test_publishing_imports_the_linked_skill_at_its_commit(
    client, user_headers, provider, github, storage  # noqa: F811
):
    published = publish(client, user_headers, from_skill(client, user_headers))

    arena = listed(client)[published["arena_id"]]
    assert arena["prompt"] == EXPECTED_PROMPT
    assert arena["skill"]["commit_sha"] == SHA and arena["skill"]["file_name"] is None
    assert arena["scripts_enabled"] is False
    assert list(storage.objects) == [f"evalai/private/arena/skills/{published['arena_id']}.zip"]


def test_a_link_that_cannot_be_imported_is_refused(client, user_headers, provider, github, storage):  # noqa: F811
    def publish_status(url):
        evaluation = from_skill(client, user_headers, url)
        return client.post(f"/platform/evaluations/{evaluation['id']}/publish", headers=user_headers).status_code

    assert publish_status("https://github.com/BuddhistAI/skills/tree/main/skills") == 400
    assert publish_status("https://github.com/BuddhistAI/nowhere") == 404
    assert storage.objects == {}
