# API release guide

This guide packages the current API with its existing PostgreSQL, Redis, object
store and authentication services. It records the verified Render deployment
and the settings needed for this release. Preparing this guide did not change
hosting settings, run migrations, deploy code, or start a paid evaluation.

The companion frontend repository has a separate container and release guide.
`compose.release.yaml` can run both images when the repositories are checked out
side by side, or it can run only the API behind an operator's existing HTTPS
ingress.

## Verified Render deployment

The project owner confirmed the **Indrajala** Render workspace. A read-only
inspection of the connected Render account on 14 December 2026 established the
following existing resources. These are observed settings, not newly applied
configuration.

| Item | Verified value |
| --- | --- |
| Workspace | `Indrajala` — `tea-cil996lph6eg6kfrnkvg` |
| Backend service | `srv-d21j707gi27c73e03p5g` — native Python web service, Starter, Singapore |
| Frontend service | `srv-d28sno6r433s73bu53mg` — Node web service, Singapore |
| Deployment branch | `main` for both services; automatic deployment enabled |
| Backend repository stored in Render | `https://github.com/OpenPecha/openpecha_evalai_backend` |
| Backend live commit at inspection | `a416182565e32d4e3f60bec3e6d61f2bf710fce7` |
| Current backend instances | **2 — this release requires 1** |
| Current backend port | `8000` |
| Current pre-deploy command | `alembic upgrade head` |
| Current start command | `python main.py` |
| Existing database | `arenadb` — `dpg-d21j5um3jp1c73fu0l2g-a`, PostgreSQL 16, in the same Render environment |

The observed native build command is:

```bash
rm -rf third_party/Botok && git clone https://github.com/OpenPecha/Botok.git third_party/Botok && pip install --upgrade pip && pip install -r requirements.txt
```

Find these resources in the [Render Dashboard](https://dashboard.render.com/)
using their IDs. Render still stores the older OpenPecha repository URLs;
verify that the integration follows the intended repository transfer to
`BuddhistAI/arena_backend` and can read the selected release commit. Do not
replace a working repository connection solely because its stored name is old.

The inspected database already contains the application's legacy schema and
does not yet contain the new platform tables. It is **not an empty installation**.
Its exact Alembic revision, backup and pending migration plan must be recorded
before applying the release. No database connection string or credential is
stored in this guide.

At inspection, [api.buddhistai.org/docs](https://api.buddhistai.org/docs) showed
the existing arena API, version `1.0.0`, without `/platform` routes. A version
label alone is insufficient to establish a deployed commit; use the Render
deploy record. The new backend must be ready before releasing the matching
frontend.

Both services automatically deploy from `main`, so pushing or merging to that
branch is a production release action. Coordinate the settings, backup and
backend-first release order before merging. See
[Render automatic deploys](https://render.com/docs/deploys#automatic-deploys)
and the project [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md).

The portable Docker/Compose path below remains available. It does not imply
a move from Render, a new AWS deployment, or a change to the existing database.

## Runtime requirements

| Component | Required setup |
| --- | --- |
| Python | The image and API CI use Python 3.12. The image includes Git to install the pinned `buddhist-eval` package from its repository. |
| PostgreSQL | The existing initialized application database, with the release migration applied. Use a dedicated disposable database for tests. |
| Redis | The existing cache service URL. A production Redis service must not be published as an unauthenticated public port. |
| Auth0 | Existing domain and API audience. Keep the frontend audience and allowed callback/origin settings aligned. |
| Object store | Existing `S3_BUCKET_NAME`, region and the host's authorized AWS credential mechanism. Private reference files and skill snapshots must remain private. |
| Model provider | Existing OpenRouter configuration for real human battles and AI voting; set explicit platform/run spending caps. |
| Repository publishing | Existing GitHub App configuration only if legacy challenge-repository publishing is used. Its absence does not authorize a different credential source. |

The base image runs as the `arena` user. Local environment files, service key
files, databases, backups and uploaded case files are excluded from the Docker
build context. The Dockerfile uses the same `setuptools<81` source-package build
constraint as API CI; runtime dependencies come from `requirements.txt`.

### Candidate generation settings

`PLATFORM_AI_ANSWER_MAX_TOKENS` sets the candidate answer limit for newly
prepared runs. Its default is `2048`; accepted values are integers from `256`
through `16384`. Judge calls keep their separate 2,048-token limit. Increasing
the candidate limit does not raise any monetary cap; request a new run estimate
for the chosen settings before queueing work.

`PLATFORM_AI_ANSWER_REASONING_OVERRIDES` defaults to `{}`. It is a JSON object
keyed by exact candidate model ID. Each entry may contain only
`reasoning_effort` (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, or
`null`) and/or boolean `reasoning_enabled`. An effort of `null` omits that
parameter. Overrides apply only to candidates, and invalid fields or values
fail validation before inference.

The resolved settings are saved with the run and included in answer-reuse
compatibility. Later environment changes do not alter a queued run or make
answers produced with different settings interchangeable. See
`docs/platform.md` for the saved settings, character limits and provider price
controls; `deploy/backend.env.example` contains the default configuration.

### Human generation settings

Human battles have independent opt-in settings: `ARENA_HUMAN_MAX_TOKENS` (empty
keeps the legacy 4,096-token cap; otherwise 256–16,384) and
`ARENA_HUMAN_REASONING_OVERRIDES` (the same exact model-ID map and allowed fields
described above). Models without overrides retain their previous reasoning
behavior. New battles save effective settings before queueing; later environment
changes cannot alter them. Translation helpers and AI runs are unaffected.

Apply migration `b8d2f4a6c0e1` before serving human battles on this release. It adds
one nullable audit column and leaves historical rows unchanged. Administrator
oversight includes this audit; blind voter responses do not reveal it. Prompt
study export remains compatible with the older private study database because
its human-battle existence check selects only IDs. Do not alter a running study
database merely to deploy these human settings.

### Completion transport deadline

`ARENA_COMPLETION_TIMEOUT_SECONDS` controls how long the production routing
gateway waits for one model completion. It defaults to `120` and accepts integer
values from `30` through `300`. Set `300` for slower models that legitimately
need more than two minutes. The same deadline is passed to OpenRouter and any
configured providers, while cancellation still closes an in-flight request
promptly. This setting does not change generation fairness or token/price caps.
The upper bound stays below the existing stale-run recovery thresholds. Restart
the service to replace its cached gateway after an environment change.

### Worker processes and replicas

Run one Uvicorn worker per process. The PostgreSQL-backed AI queue uses database
claim/admission locks and heartbeat recovery to support multiple API replicas.
Legacy battle/submission jobs still use request-local, in-process queues:
pending legacy work can be lost on restart, and per-process metrics are not a
global aggregate. One replica simplifies operation while those limitations
remain; do not use the older README's four-worker examples for this release.

The verified Render service was observed with **two instances**. That count is
not inherently unsupported by the new AI queue. Record the chosen replica
count, coordinate legacy work during replacement, and confirm the same
privacy-aware release is running on every replica before importing private
study material. No scaling change is claimed by this guide.

The image starts with both worker switches disabled. This allows a configuration
and migration review before background work can execute. Enable
`ENABLE_BACKGROUND_WORKERS=true` for battle, benchmark and repository workers;
also set `ENABLE_AI_VOTING_WORKER=true` for AI voting. These flags are read when
the process starts, so apply a new container after changing them.

## Release through the existing native Render service

Keep the existing service, database, Redis, object store and domains. Use
Python 3.12, matching CI. The native build needs the checked-in source-package
build constraint as well as the current dependencies. The existing native
build command can stay unchanged:

```bash
rm -rf third_party/Botok && git clone https://github.com/OpenPecha/Botok.git third_party/Botok && pip install --upgrade pip && pip install -r requirements.txt
```

Set the build environment variable
`PIP_BUILD_CONSTRAINT=deploy/build-constraints.txt`. It supplies `setuptools<81`
to isolated source-package builds; the actual isolated `pyewts` wheel build was
verified with this setting. CI and the Docker build use the same constraint.
Runtime dependencies remain in `requirements.txt`; no vendoring or dependency
rewrite is needed. The guide does not claim this environment change has already
been applied to Render.

Keep `alembic upgrade head` as the pre-deploy command after verifying the
existing database's revision and backup. Render runs a pre-deploy command
before starting the new service version; it must complete successfully.
See [Render deploy steps](https://render.com/docs/deploys#deploy-steps).

Keep the existing start command:

```bash
python main.py
```

The revised entry point honors Render's `PORT`, binds `0.0.0.0`, disables
development reload, and uses one Uvicorn worker. Render requires a public
listener and recommends its `PORT` environment variable; see
[port binding](https://render.com/docs/web-services#port-binding).

Set `AUTO_CREATE_SCHEMA=false` explicitly on the native service; Docker image
defaults do not apply to a native Python service. Also set both
`ENABLE_BACKGROUND_WORKERS` and `ENABLE_AI_VOTING_WORKER` explicitly. Keep them
`false` for the first migration/configuration check and enable the required
workers only after the process configuration and database are ready.
Preserve existing secret values in Render's environment settings.

Pause new legacy evaluation work and account for active jobs before replacing
the running service. Render's rolling deployment can briefly run old and new
processes together even when the steady-state count is one. Pending legacy
request-local jobs must be drained or explicitly accounted for; a web health
check does not establish that background work has drained. See
[Render's deployment sequence](https://render.com/docs/deploys#zero-downtime-deploys).

### Two-phase private study import

Do not introduce private study records while older replicas can still serve
legacy access routes. First deploy and verify the privacy-aware release on
**every replica**, with `PLATFORM_STUDY_IMPORT_KEY`,
`PLATFORM_STUDY_IMPORT_SHA256`, and `PLATFORM_STUDY_IMPORT_OWNER_ID` all unset
or empty. Check the deployment commit and private access boundaries before
proceeding.

Only in a second deployment enable the optional operator import. Supply all
three settings together: an existing object key under
`evalai/private/platform-study-imports/`, the SHA-256 of the exact raw bundle
bytes, and the exact existing owner account ID. Use the already configured
private object store; do not publish the bundle or put credentials in an object
URL. The startup importer is capped at 128 MiB, checks the raw and embedded
bundle checksums, serializes PostgreSQL imports with an advisory transaction
lock, and validates the complete typed bundle before committing. Repeating an
identical completed import reuses existing rows. It does not run inference or
overwrite conflicting evidence; validation failure prevents startup without
committing a partial import.

Verify the imported evaluation IDs and owner/team boundaries using normal
access controls. Remove the three optional import settings after a verified
import if repeat startup retrieval is no longer needed. See
`docs/platform.md` and `scripts/transfer_platform_study.py` for the supported
bundle export/import scope. This sequence transfers existing evidence; it does
not authorize any new paid run.

After deployment, record the Render deploy ID and commit, verify the migration
revision and all four public `/platform` endpoints listed below, and perform
the contribution/access checks before enabling paid AI runs. The observed
service settings above remain unchanged until an operator performs these steps.

## Prepare the environment

Copy `deploy/backend.env.example` to an operator-managed path outside the
repository. Fill in the existing runtime settings without copying them into a
Dockerfile, image layer, frontend build or source commit. AWS instance/task
roles may provide object-store access where the existing host supports them.

Point Compose at that file:

```bash
export ARENA_BACKEND_ENV_FILE=/absolute/operator/path/arena-backend.env
```

For services on another container or host, use a hostname reachable from the API
container. `localhost` inside the API container means the API container itself;
it will not reach a PostgreSQL or Redis server running on the host by that name.
This Compose file deliberately does not create a replacement production
database or cache, and never copies local development data into production.

## Build and inspect the release

From the backend repository:

```bash
docker compose -f compose.release.yaml build api
```

The default image tag is `buddhistai-backend:release`. Set `ARENA_BACKEND_IMAGE`
to an operator-chosen versioned tag for an actual release. Record the resulting
image digest and the frontend/backend Git commit IDs. Pin the base-image digest
under the host's image policy after a successful build.

Do not start the API on an unverified database. First use the maintenance
container to read its Alembic revision:

```bash
docker compose -f compose.release.yaml --profile maintenance run --rm migrate alembic current
docker compose -f compose.release.yaml --profile maintenance run --rm migrate alembic heads
```

## Migrate an existing database before starting the API

Back up and verify the existing database using the deployment's approved backup
process. Determine which migrations are pending before applying them. In
particular, an older database that has not passed `f4c8e2a6d0b3` is subject to the
template-Arena table removal described in the main README's **Launching the
Zero-shot Arena** section. This guide does not run or bypass that backup step.

`AUTO_CREATE_SCHEMA=false` remains enforced by Compose. `create_all()` is not a
replacement for a migration, and stamping an arbitrary revision does not apply
schema changes. The historical migration chain assumes an initialized legacy
schema. Use the explicit first-install procedure below only for a separately
provisioned, verified empty database; `alembic upgrade head` is the existing
database migration path.

After the operator verifies the backup and pending migration plan:

```bash
docker compose -f compose.release.yaml --profile maintenance run --rm migrate
```

That explicit maintenance command runs `alembic upgrade head`. Starting the API
alone does not run it automatically. Re-check the revision before starting the
service. Do not use `alembic downgrade base` as a production troubleshooting
step; restoring a verified backup and a compatible prior image is a separate
operator decision.

## First installation on a genuinely empty database

This section does **not** apply to the existing Render `arenadb` database.
For a new installation, point `DATABASE_URL` at the intended empty database,
keep all workers disabled, then run the explicit bootstrap once:

```bash
python scripts/bootstrap_database.py --empty-database
```

The same operation through the maintenance container is:

```bash
docker compose -f compose.release.yaml --profile maintenance run --rm migrate python scripts/bootstrap_database.py --empty-database
```

The script refuses a database containing any existing table. For an empty
database it creates the current model schema and records Alembic `head` in the
same transaction. It creates no users, evaluation fixtures or inference runs.
If it refuses the database, investigate the existing schema and use its normal
migration path; do not delete tables or stamp a revision to bypass the check.
Future releases of that installation use `alembic upgrade head` normally.

## Start and verify the API

With workers still disabled for the initial review:

```bash
docker compose -f compose.release.yaml up -d api
docker compose -f compose.release.yaml ps
```

The API port is bound to `127.0.0.1:8000` by default. The host's HTTPS ingress
must route its intended API domain to that port. `ARENA_API_PORT` changes the
loopback host port; the container continues to listen on 8000.

The image health check only proves the process serves OpenAPI. Confirm database
readiness with the public platform endpoints, which must return JSON:

```bash
curl --fail --silent --show-error http://127.0.0.1:8000/platform/options
curl --fail --silent --show-error http://127.0.0.1:8000/platform/evaluations
curl --fail --silent --show-error http://127.0.0.1:8000/platform/resources
curl --fail --silent --show-error http://127.0.0.1:8000/platform/support
```

These requests do not create evaluations or run inference. Keep any real
evaluation data returned by a deployment's checks within its normal access
and logging rules.

After verifying the settings, enable the required worker switches in the
operator-managed environment file and recreate the single API container:

```bash
docker compose -f compose.release.yaml up -d --force-recreate api
```

Use the public UI with a normal contributor account to check draft creation,
case review, private team access and a small explicitly budgeted AI run. A
`run-estimate` request makes no model call; a queued run with workers enabled
does. Run details should show cost, judge decisions and whether answers were
reused. Human votes, AI votes and script scores must remain separate.

## Optional companion frontend

Set the frontend's public `VITE_` build values as described in
`../arena_frontend/deploy/README.md`. They must point to the matching API through
its public URL; the frontend Nginx image does not proxy `/api`.

```bash
docker compose -f compose.release.yaml --profile frontend build frontend
docker compose -f compose.release.yaml --profile frontend up -d frontend
```

The default frontend context is `../arena_frontend` and loopback port is 8080.
Use `ARENA_FRONTEND_CONTEXT`, `ARENA_FRONTEND_IMAGE` or `ARENA_WEB_PORT` when the
operator's layout differs. Configure frontend HTTPS, Auth0 callback/web origins,
and API `ALLOWED_ORIGINS` before switching public traffic. Deploy the backend
with platform routes before this frontend.

When the existing `ALLOWED_ORIGINS` value must remain intact, set
`ADDITIONAL_ALLOWED_ORIGINS` to comma-separated exact origins, for example
`https://buddhistai.org,https://www.buddhistai.org,https://evalai-frontend.onrender.com`.
The API appends these values, removes duplicates and preserves existing entries.
Use origins only, without trailing slashes, paths, credentials or wildcards.
Restart or deploy the API after changing them. Verify both a GET request with
the frontend's `Origin` header and an OPTIONS preflight requesting
`authorization,content-type`; each allowed response must echo that exact origin
in `Access-Control-Allow-Origin`. A successful direct API request without an
origin header does not verify browser access.

## Validation limits and rollback

The source workspace did not have a Docker runtime, so it could not build or
start these containers. Run the image build, liveness/readiness checks and
browser suite on an authorized runner before treating the bundle as verified.
The existing CI workflow tests API behavior against disposable PostgreSQL/Redis;
it does not apply migrations or fixtures to production.

Retain the previous image and database backup. Stop scheduling new inference
work before a service replacement and account for work still running. A
provider call interrupted during deployment may still be billed; the API marks
incomplete cost reporting rather than claiming a zero charge. Do not rerun a
failed paid job automatically. Database and application rollback must be planned
together, especially if a schema downgrade would remove recorded results.
