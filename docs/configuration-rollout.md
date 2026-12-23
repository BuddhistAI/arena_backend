# Human evaluation configurations

Review together with [arena_frontend #53](https://github.com/BuddhistAI/arena_frontend/pull/53) and [RFC #76](https://github.com/BuddhistAI/arena_backend/pull/76).

## API and identity

Signed-in authors can POST multipart data to `/platform/packages` with a display `name`, either ZIP `file` or public GitHub folder `github`, and optional `share_consent=true`. The GitHub reader uses anonymous access and pins the resolved SHA immediately. Every upload creates a new ID. GET `/platform/packages` lists owned and explicitly shared versions. GET `/platform/packages/{id}/download` checks the same access and verifies the SHA-256 of the normalized snapshot. Sharing applies to all signed-in users and persists for the lifetime of that immutable version. DELETE `/platform/packages/{id}` lets the owner permanently remove a version and its stored file. It returns 409 while an evaluation (drafts included), an Arena Challenge or an unfinished prediction job uses the version. Keep private S3 objects and DB backups together indefinitely while referenced. The lightweight transfer CLI cannot move versioned studies.

Administrators upload official skills with POST `/platform/admin/packages` and sort them into collections, such as "Segmentation". GET and POST `/platform/admin/skill-collections` list and create collections; PATCH and DELETE `/platform/admin/skill-collections/{id}` rename and delete one. `names` maps a UI language code to the name, and one language is enough. An official skill is in one collection or none: send `collection_id` with the upload, or PATCH `/platform/admin/packages/{id}` with `collection_id` (null takes it out). Deleting a collection keeps its skills. Collections only group skills in lists; no test reads them.

Use `configurations` on Studio evaluation create/patch or admin challenge create. Keep a common written prompt. Each of 2–20 cards has a name, exact model ID, optional package version ID, harness, temperature (0–2) and output token ceiling (256–16384). For example, replace the version IDs and model names below with values from the package and model lists.

```json
[
  {"name":"Baseline","model_id":"anthropic/claude-sonnet-4.5"},
  {"name":"A","model_id":"anthropic/claude-sonnet-4.5","package_id":"version-a"},
  {"name":"B","model_id":"anthropic/claude-sonnet-4.5","package_id":"version-b"},
  {"name":"Gemini A","model_id":"google/gemini-2.5-pro","package_id":"version-a","harness":"direct-v1","temperature":0,"max_tokens":4096}
]
```

The server rejects duplicate execution identities even across identical reuploads. AI judging uses the distinct model list and shared task prompt. Publishing locks the pool, parameters and labels. Create a new evaluation or fork a reviewed dataset revision to change the setup. The API still accepts legacy model lists and preserves arena-wide imported skill semantics.

A participant key in arena_model, pool, battle sides and Elo is a cfg-prefixed UUID for new configurations. The arena_configuration record resolves it to the exact provider model and optional immutable package. The migration preserves historical IDs within each arena, including removed opponents, and labels original shared skills separately. No ratings or battles are recomputed. Legacy results keep the old display names. Use configuration_id for row keys when present. After voting, model_a and model_b expose configuration metadata. Public rankings include mean cost, latency in milliseconds, and total prompt plus completion tokens averaged over measured voted responses. Names and version hashes are public on public boards. Package files, provenance and storage paths stay out of rankings. Model outputs can reproduce prompt material. Authors should only submit content safe to send to providers and potentially quote in public results.

## Package and execution policy

Use one SKILL.md at the root or in a single enclosing ZIP folder. ZIPs are limited to 10 MiB, 200 entries, 2 MiB expanded, and stored/deflated data with a 100x expansion allowance or 4 KiB per entry, whichever is larger. The importer permits 100 resources and 200,000 prompt characters. Path, link, duplicate, UTF-8 and common credential checks run before storage. Pattern matching is best effort. Review for private information and licensing before upload.

Direct v1 uses the configured model gateway. The common task is the system message. A baseline receives the original input. A package adds a JSON user envelope with untrusted resources and input. SKILL.md follows frontmatter removal, then lexically ordered .md, .txt, .csv, .json, .jsonl, .yaml and .yml files with path headings. This includes memory, glossaries, instructions, examples and references. Scripts (.py, .js, .ts, .sh) stay in the snapshot and never run in direct mode. Admission uses a conservative UTF-8 byte estimate plus 9,000 for input/framing and the requested output, bounded by the provider context (32,768 fallback, 131,072 ceiling). Providers can still reject individual requests. The battle records the effective settings, policy, participant IDs, package hashes, usage, latency and status.

## Skills with scripts

`scripts-v1` sends the same messages as direct v1 and gives the model one tool, `run_script`, for the .py, .sh and .js files of its own package. Each side of a battle has only its own package, so two versions, or a version and the raw model, can be compared. Scripts run in the [Arena script runner](https://github.com/BuddhistAI/arena-script-runner) (`CLOUDFLARE_RUNNER_URL`, `CLOUDFLARE_RUNNER_TOKEN`), never on this server: text on stdin, no arguments, internet or extra packages, 10 seconds per run, 5 runs per answer. GET `/platform/harnesses` lists it only for admins, and only where the runner is configured. Saving or publishing a configuration that uses it needs an admin, a script that can run and, when publishing, a model that supports tools.

An answer can take six model calls. Funded battles reserve twice the input limit and six times the output limit for that side, and the worker keeps all its calls within this (`script_tool.InputBudget`): it cuts long script output and makes the model answer while there is still room. Actual usage of all calls is settled. A script that fails is reported to the model. A runner that fails makes a failed battle, whose charge follows the usual rules for uncertain usage.

Battles record each run in `script_runs`. Only admins can read them, because they would tell voters which side has the skill. After the vote, `configuration.script_calls` says how many times that side called a script. Generated predictions (script scoring) stay text only.

## Native workers

Native modes default off. The platform lists available versions at GET `/platform/harnesses`. Never mount a Docker socket on the API host. Provision the optional broker on a dedicated Linux worker with cgroup CPU, memory and PID enforcement, Docker and the Python backend dependencies. Set a bounded request body at the TLS proxy, restrict ingress to the arena, limit concurrency and restrict outbound traffic to OpenRouter. Start `uvicorn deploy.harness.runner:app` behind that proxy.

Build each approved guest with python3 and a pinned Claude Code or Codex CLI, or a trusted executable at /opt/arena/adapter for custom runs. Include deploy/harness/guest.py at /opt/arena/guest.py. Preload digest-pinned images. Never bake credentials into images. The custom command receives the model as its only argument, a JSON task on stdin and writes plain answer text on stdout. It uses the local OpenAI-compatible chat completions URL. Native CLI images must support the invocation in guest.py, read-only tools and provider metering. The guest receives a read-only package mount, no general network, an ephemeral 64 MiB temp directory and only a job-local inference socket. The broker fixes the provider, endpoint, model and generation caps, permits at most six calls, and refuses incomplete metering. Guest limits are one CPU, 1 GiB, 64 processes and 90 seconds.

Set ARENA_RUNNER_IMAGES on the broker to a JSON map of claude-code, codex or custom to approved image references ending in @sha256 plus the digest. Set OPENROUTER_API_KEY on the broker. Configure matching ARENA_HARNESS_IMAGES on the arena as a map from kind to the sha256 digest including its prefix. Set a strong shared ARENA_HARNESS_TOKEN and the arena's ARENA_HARNESS_URL to the broker's HTTPS /jobs endpoint. Publish only image versions that pass live CLI, inference, billing and isolation checks. Retain old digests for historical executions. Unavailable versions fail closed.

## Deployment order

1. Review the contract with frontend maintainers. Back up PostgreSQL and package storage. Rehearse Alembic upgrade on a disposable copy and compare vote counts, Elo and existing skill references.
2. Drain old battle workers. Run alembic upgrade head and deploy the API and workers together. Verify S3 remains private. Smoke-test old clients and the four configurations above with public and assigned voters.
3. Release the frontend after the backend. Verify blind traffic, reveals, top-three previews, separate Elo and denied private downloads. Enable each optional native image only after staging validation.
4. To roll back, disable new creation and drain workers. Keep the new schema and compatible workers for existing configurations. Downgrade refuses to discard configured data. Restore a consistent backup if a full rollback is necessary.
