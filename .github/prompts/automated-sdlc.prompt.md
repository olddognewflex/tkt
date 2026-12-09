---
mode: agent
description: 'End-to-end SDLC pipeline from ticket selection to shipped via tkt.'
tools: ['terminal', 'file']
---

# Automated SDLC

End-to-end pipeline from "what should I work on?" to "shipped." Orchestrates sub-skills with explicit human gates and lane-time annotation.

## Pipeline

1. **select-ticket** — find next work; defers tickets carrying the after-hours label (optional `[schedule]` table, evaluated by `tkt schedule`) during business hours when other workable candidates exist
2. **triage-ticket** → `in_progress`
3. Route by `type_class`:
   - `full_sdlc` → continue
   - `deliverable` → **complete-deliverable**, then stop
   - `container` (Epic by default) → stop and report child progress; never worked or closed by the agent
4. **plan-ticket** — implementation plan
5. Implement + test (build/test via `tkt cfg build.*`)
6. **self-review** — adversarial review loop
7. **open-pr** → `review`
8. **ci-fix** — green CI loop
9. **respond-to-review** — approve loop
10. **deploy-preview** — confirm preview URL
11. Promote to `qa_ready` and stop for human QA
12. **deploy-ready** — merge, staging, prod gate; holds after-hours-labeled tickets before merge during business hours while other tickets proceed (`gate` only when nothing else can)
13. Only after trouble (two or more `revise` rounds, a **ci-fix** loop, or time in the `blocked` lane): offer the user **retro** with the ticket key. Never run it unasked; after a smooth run, say nothing about it

## Rules

- All ticketing via `tkt`.
- All repo/toolchain values via `tkt cfg`.
- Lane times annotated with `tkt worklog` (no-op when time tracking disabled).
- Before each phase, resolve it with `tkt cfg route <phase> --json` (phase = skill name). Exit 4: session default. Any other non-zero exit (2 = invalid routing table): stop and report it. Every phase runs in this session, with the resolved `model` when the harness can select one; a route naming a different harness is for `tkt run`, so say so and run the phase here on the session default. The one exception is the `self-review` review pass, which `self-review` itself routes out to a read-only `cmd`, reading the last `TKT-RESULT: ` stdout line; a failed routed run is reviewed in-session, never read as a PASS. Tier routes escalate on failure; a pinned `model` route never does.
