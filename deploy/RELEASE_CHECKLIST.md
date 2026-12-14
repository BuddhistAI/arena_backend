# API release checklist

Target: the existing Indrajala Render service `srv-d21j707gi27c73e03p5g`,
Singapore, linked to `main` with automatic deployment enabled. The verified
live baseline is `a416182565e32d4e3f60bec3e6d61f2bf710fce7`. Its existing
database is `arenadb`, resource `dpg-d21j5um3jp1c73fu0l2g-a`, PostgreSQL 16.

This is an operator checklist. Unchecked items are not claims that an action
has run. Record test evidence and release results here or in the release record;
never include credentials. See [README.md](README.md) for the commands.

## Before merging to main

- [ ] Verify Render's stored `OpenPecha/openpecha_evalai_backend` integration resolves to the intended `BuddhistAI/arena_backend` repository and chosen commit.
- [ ] Record the current deploy, exact release commit, database Alembic revision and pending migration plan.
- [ ] Verify a recoverable backup of the existing database. Do not bootstrap `arenadb` as an empty installation.
- [ ] Pass API, PostgreSQL migration, access/privacy, budget, answer-reuse and concurrency regressions on a disposable test database.
- [ ] Resolve the existing anonymous test-upload endpoint exposure before the public release.
- [ ] Record Render's replica count and the legacy queue/restart plan. One replica is simpler; the PostgreSQL-backed AI queue supports multiple replicas.
- [ ] Use Python 3.12; retain the existing native build command and set `PIP_BUILD_CONSTRAINT=deploy/build-constraints.txt` for isolated package builds.
- [ ] Keep `alembic upgrade head` as the pre-deploy command and `python main.py` as the start command; the revised entry point reads `PORT`, disables reload and uses one worker.
- [ ] Set `AUTO_CREATE_SCHEMA=false` and both worker flags explicitly; preserve existing database, Redis, Auth0, storage and provider secrets.
- [ ] Verify run, contributor, daily and monthly inference caps; a funding pledge must not increase an available balance.
- [ ] Pause new evaluation work and account for active jobs before replacement; Render may briefly overlap the old and new process.
- [ ] Coordinate the backend-first merge/deploy order because both services auto-deploy from `main`.
- [ ] Keep all three `PLATFORM_STUDY_IMPORT_*` settings empty for the first release; do not introduce private study data until every replica has the privacy-aware code.

## After the backend deployment

- [ ] Record the actual Render deploy ID, commit, migration revision, time, and outcome.
- [ ] Confirm `/platform/options`, `/platform/evaluations`, `/platform/resources`, and `/platform/support` return successful JSON.
- [ ] Verify owner/member/anonymous boundaries, private reference downloads and private script artifacts with suitable test accounts.
- [ ] Enable required workers only after process configuration and database checks are satisfied.
- [ ] If importing a private study, use a second deployment with the exact private object key, raw-byte SHA-256 and existing owner ID. Verify all replicas were upgraded before enabling import.
- [ ] Verify imported evidence, owner/team access and idempotency; record the bundle digest without exposing private content. Clear import settings when no longer needed.
- [ ] Verify AI estimate makes no inference call; any real run uses an explicit approved budget and records audit/cost evidence.
- [ ] Release the matching frontend and verify its authentication/CORS and contribution flows.
- [ ] Keep the previous deploy/artifact and verified backup. Do not automatically retry an interrupted paid run.

## Release record

| Field | Value |
| --- | --- |
| Backend release commit | Pending |
| Matching frontend commit | Pending |
| CI/test evidence | Pending |
| Prior / resulting Alembic revision | Pending |
| Backup / recovery evidence | Pending |
| Render deploy ID | Pending |
| Verified API instance count | Pending |
| Release time and outcome | Pending |
| Rollback deploy/artifact | Pending |
