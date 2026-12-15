# Human evaluations: model + skill + harness configurations

Status: proposal for review, not implementation.

## Goal
Evaluate complete AI setups for Buddhist tasks, especially translation, rather than treating models and skills as independent lists. Compare the same model with different translator skills, different models with the same skill, and a no-skill baseline.

## Creation experience
Replace independent model and skill selectors with repeatable Configuration cards. Each card has a display name, exact model identifier, harness, and optional versioned skill package. Allow repeated models with different packages; do not automatically create a Cartesian product. Allow reusing a package with another model explicitly. Require at least two distinct configurations. Preserve public evaluation visibility and public versus assigned voting permissions.

Example: Claude + no skill; Claude + Translator A; Claude + Translator B; Gemini + Translator A. Blind the configuration identities during voting, reveal after voting.

## Skill packages
Support ZIP uploads and GitHub imports pinned to a commit. Packages may include SKILL.md, harness instructions (e.g. CLAUDE.md), memory files, glossaries, examples, references and scripts. Store immutable package versions with content hash, author, provenance, manifest, visibility and storage reference. Separate reusable packages from evaluation-specific configurations. Allow authorized users to reuse/download explicitly shared packages; do not publish private files automatically. Warn about secrets, personal data and copyright before upload.

## Execution
Phase 1: direct API via existing OpenRouter gateway, with deterministic documented assembly of supported textual resources into context, token budget checks and clear errors for unsupported content. Do not claim this reproduces a local agent harness; scripts are not executed. Record model ID, parameters, harness/version, package hash, effective prompt/context policy, usage, cost, latency and execution status.
Phase 2: real harness adapters (Claude Code, Codex, custom), isolated ephemeral workers, restricted filesystem/network, resource/time limits, no host credentials, explicit tool permissions. Reject archive traversal, symlinks, decompression bombs and oversized files; scan for secrets and unsafe content. Treat package instructions as untrusted and isolate from platform control instructions.

## Backend
Add versioned skill package and evaluation configuration entities; link each configuration to its evaluation, model, harness and optional immutable package version. Extend existing arena model pool, battle generation, vote/rating and leaderboard services to use configuration identity. Freeze configuration versions once used in battles; edits create new identities. Preserve model-only historical evaluations by mapping existing model entries to baseline configurations without losing votes or ratings. Review existing skill associations before migration; preserve historical semantics rather than inventing provenance. Maintain compatibility for existing clients during rollout. Reuse existing S3, Auth0 and OpenRouter infrastructure.

## Frontend
Coordinate with BuddhistAI/arena_frontend: repeatable configuration cards, package upload/import and validation status, baseline option, supported harness selector, blind battle UI, post-vote reveal, configuration-level leaderboard and catalogue top-three previews. Display model, skill/version, harness, votes, Elo, cost and latency where available. Allow viewing and reusing shared packages.

## Acceptance criteria
- Same model with two different skills can compete and receive separate ratings.
- Same package can be explicitly paired with different models.
- Baseline without a skill works; existing model-only evaluations retain results.
- Uploaded package is versioned and reproducible; changing it does not change historical results.
- Public catalogue and leaderboards remain visible; assigned evaluator restrictions remain enforced.
- ZIP validation rejects unsafe archives; private package content is not leaked.
- Unsupported harnesses/scripts are clearly identified, not silently simulated.
- Add backend migration/service/API tests and frontend form, battle, leaderboard and accessibility tests; run existing regression suites before deployment.

## Review decisions
Confirm naming, package manifest and supported file types, context assembly rules, migration strategy, privacy defaults, and harness execution roadmap before implementation.
