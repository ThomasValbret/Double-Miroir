# Sandbox images / recipes

Declarative recipes consumed by `sandboxd.RecipeCatalog`.

## Isolation limits (CI / local)

When a microVM / Firecracker binary is **not** available, Double-Miroir uses a
**reinforced subprocess** backend:

| Control | Status |
| --- | --- |
| Ephemeral workspace (tmpdir, wiped after run) | Real |
| CPU / address-space / wall-clock limits | Real (`resource` + subprocess timeout) |
| Network off by default | Policy + env sanitization (not a kernel netns) |
| No Docker socket mounted into the guest | Real |
| Repo Git hooks auto-executed | **Never** |
| microVM / hypervisor isolation | **Unavailable** unless `firecracker` / `DM_MICROVM_BIN` is present |

Do **not** treat the reinforced-subprocess backend as a hard multi-tenant
security boundary. Prefer microVMs before exposing hostile code execution.
