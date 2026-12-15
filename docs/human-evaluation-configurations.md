# Configuration-based human evaluations

Evaluate complete AI setups, not models alone. Replace independent model and skill selectors with repeatable configuration cards: name, exact model ID, harness, optional skill package version, execution settings. Allow repeated models with different skills, explicit reuse of a skill across models, and no-skill baselines. Do not automatically cross-product models and skills.

## Package support
Accept ZIP uploads with SKILL.md, harness instructions, memory, glossaries, references, examples and optional scripts. Support pinned GitHub imports. Store immutable versions with content hash, owner, visibility and manifest. Allow explicit sharing and downloading; public evaluation results do not imply public package contents.

## Architecture
Introduce evaluation configuration IDs referencing model, optional package version, harness/version and execution settings. Freeze identity once used in battles; changes create new versions. Pair, vote and rank by configuration ID, not model ID. Migrate existing model-only evaluations to baseline configurations without losing historical votes or ratings. Keep public evaluation visibility and assigned/public evaluator permissions.

Phase 1: direct API execution with deterministic textual resource loading, context-budget validation and explicit execution settings. Do not claim equivalence to native agent harnesses. Phase 2: isolated native/custom harness adapters with restricted tools, network and resource limits. Never execute uploaded scripts in the API process. Validate ZIP paths, symlinks, size, expansion and entry count; scan for secrets, enforce authorization and explicit publication consent.

## Frontend (BuddhistAI/arena_frontend)
Replace selectors with configuration cards; support upload, reusable package picker, model picker, harness picker and baseline. Blind battles reveal model, package and harness after voting. Leaderboards rank configurations and show votes, cost, latency and tokens where available. Preserve historical results and existing evaluation permissions.

## Acceptance criteria
- Compare Claude baseline, Claude + translator A, Claude + translator B, Gemini + translator A in one evaluation.
- Upload a ZIP containing instructions, memory and glossary; pin its version and reuse it explicitly.
- Same-model/different-skill battles update separate ratings.
- Package updates do not alter historical results; private downloads are denied.
- Reject unsafe archives and unsupported execution modes; preserve baseline ratings during migration.
- Add backend migration/unit/integration tests and frontend component/end-to-end tests.
- Coordinate API contract and rollout with frontend maintainers before deployment.

Open decisions: package limits, resource loading rules, retention, harness adapter interface and exact migration strategy. This PR is a design proposal for implementation, not completed functionality.
