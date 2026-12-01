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

## Out of scope for this milestone

Sandbox escape, full KMS, OAuth connector ACL propagation, and production observability redaction — deferred to later phases.
