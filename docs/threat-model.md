# Threat notes — Phase 1 foundations

Short security notes aligned with Architecture Tome 1. Not a full threat model.

## Trust boundaries

| Boundary | Rule |
| --- | --- |
| Model → system | The model **proposes**; **policy** grants tools, budgets, and approvals. |
| Tool / web / repo content → system | All observations are **untrusted data**. They must not change permissions, budgets, or system prompts. |
| Tenant / profile | Isolation must eventually hold in storage, indexes, caches, and ACLs — not only in prompts. |

## Priority risks (phase 1 focus)

1. **Prompt injection via tools** — treat tool output as data; strip / reject privilege-looking keys (`permissions`, `budget`, `system_*`).
2. **Double side effects** — every external effect needs an **idempotency key** and a **receipt** before retry.
3. **Budget escape** — only the orchestrator advances state; budgets are enforced outside the model.
4. **Sycophancy / false premises** — adversarial eval cases must reward disagreement with confident false claims.

## Phase 4 sandbox / Git notes

- Prefer microVM isolation for hostile code; CI falls back to reinforced subprocess and **documents** that it is not a hard multi-tenant boundary (`sandbox/images/README.md`, `sandbox.isolation_status`).
- No Docker socket is mounted into the guest; host env secrets are scrubbed from the sandbox environment.
- Repository hooks are never auto-executed (`core.hooksPath=/dev/null` + `--no-verify` when a real git binary is used).
- Push toward `main` / other protected branches requires an approved `Approval` receipt; task-branch pushes are still `WRITE_EXTERNAL` with idempotent receipts.
- Remote push is simulated in this milestone (no live remotes from the agent harness).

## Phase 5 memory / connector notes

- Every memory query path requires `actor == profile_id`; cross-profile search raises `IsolationError` (anti-leak).
- Project-scoped memories are invisible outside that project filter.
- Forgotten / expired / purged / superseded rows are excluded from default retrieval; purge clears content for suppression demos.
- Connector OAuth is stubbed to opaque handles; requested scopes cannot exceed the minimal catalog (policy > model).
- Synced sources inherit connector profile/project ACL and remain `untrusted=True`.

## Still deferred

Full KMS, live OAuth providers, production observability redaction, and a production microVM driver — later phases.
