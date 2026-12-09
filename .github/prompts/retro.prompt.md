---
mode: agent
description: 'Review a session, and its ticket when given a key, and propose ranked environment fixes so the same struggle cannot recur. Proposes only.'
tools: ['search/codebase', 'terminal', 'file']
---

# Retro

Find where the agent lost time or made a mistake, ask *what in this repo let that happen?*, and propose ranked changes to the agent's **environment** (pointer, check, reviewer rule, steering cleanup, tooling or access), never to the code itself. **Proposes only**: change nothing until the user picks, item by item, apply now / file a ticket / skip. All ticketing via `tkt`.

Input: ticket key (`$KEY`, optional; adds the ticket's record to the evidence). Session record: the current conversation, or a session log the user names (ask for its path; never guess).

Use after a session that was harder than it should have been, or when `automated-sdlc` offers it. A smooth session has little to teach: say so and stop. Not a code review (that is `self-review`), not a memory system.

## Steps

1. Walk the session in order: failed tool calls, searches that took several tries, guessed commands, user corrections, questions the agent could have looked up.
2. With `$KEY` only: `T=$(tkt view "$KEY" --json)`; `W=$(tkt worklog "$KEY" --list --json)` for time per lane (revise rounds: `printf '%s\n' "$W" | jq '[.[] | select(.role == "revise")] | length'`); PRs from `printf '%s\n' "$T" | jq -r '.prs[]?'`, which only some backends fill: when empty, `gh pr list --repo "$(tkt cfg vcs.repo)" --state all --search "$KEY" --json url --jq '.[].url'`, then PRs named in the session, then ask the user (with none, record the gap); for each PR read `gh pr view "$PR" --json reviews,comments,commits`, the comments on diff lines that view omits (`U=$(gh pr view "$PR" --json url --jq .url); P=${U#https://*/}; gh api --paginate "repos/${P%/pull/*}/pulls/${P##*/}/comments" --jq '.[] | {path, line, body, url: .html_url}'`), and `gh pr checks "$PR"`; a `tkt run` log: `D=$(tkt agents --all --json | jq -r --arg k "$KEY" '.agents[] | select(.key == $k) | .dir')`, then `tail -n 200 "$D/run.log"` if it exists. Some backends return no worklogs: lean on PR and CI evidence. A failed call is a gap to report, not a reason to stop.
3. Find the friction moments: the same file or fact searched for repeatedly (no pointer); a command guessed then corrected (not written down where the agent looks); a mistake a tool could catch (no check); the same review comment on several PRs (no reviewer rule, or a missing check); 2+ revise rounds (unclear acceptance or a missing check); a CI-fix loop (the check runs in CI but not locally); a steering line ignored or misapplied (stale, misplaced or contradictory); working blind (access or tooling gap); a user correction (missing context or rule). Each cites evidence: the turn, review comment URL, CI run or worklog entry. No evidence, no finding.
4. Classify each into one fix:
   - **Pointer**: one line in a file the agent already reads (the repo's `AGENTS.md` outside the pack's managed block, or a doc beside the code)
   - **Check**: the project's own lint/typecheck/test setup, a pre-commit hook, or a CI job
   - **Reviewer rule**: judgement no tool can decide, in `docs/CODING_STANDARDS.md`
   - **Steering cleanup**: move or delete a misplaced, stale or useless line
   - **Tooling or access**: e.g. write the dev server's output to a log file, add a script, grant read-only access

   Decide mechanical or judgement first: if a program could decide it, it is a check; only real judgement calls become prose. Missing guardrails are a finding too: no pre-commit hook, or CI not running the configured `tkt cfg build.build|test|typecheck|lint` (unset or `true` counts as not set).
5. Rank by cost (turns, lane time, revise rounds) × likelihood of recurring. Drop anything generic you can't tie to the record; about seven items at most.
6. Present `# Retro: <KEY or "session">`, each item as `N. [Fix] <proposal>` with `Evidence:` and `Change:` lines, then `Missing evidence:`. Ask per item: **apply now**, **file a ticket**, or **skip**. Wait for the answer.
7. Apply "now" items with the smallest edit that closes the gap. The first reviewer rule creates `docs/CODING_STANDARDS.md` with a one-line purpose ("Rules for reviewers; judgement calls only, mechanical rules belong in checks"); `self-review` reads it and sync-pack never touches it. Run a new check once on the current tree (`tkt cfg build.lint`, `build.typecheck`, `build.test`). Leave changes uncommitted and list them; committing goes through `open-pr` or the user.
8. File "ticket" items: `tkt create --type Task --summary "<proposal>" --priority Low --body "$BODY"`, body as a one-sentence thesis, `## Summary` (gap + evidence), `## Behavior` (what the fix must do), naming `$KEY` as the source when there is one.
9. With `$KEY` only: `tkt comment "$KEY" "Retro: <N> proposals; <A> applied, <F> filed (<keys>), <S> skipped."`

## Output

The ranked proposal list, then each item's outcome: files changed, tickets filed, items skipped.

## Rules

- Propose only; change nothing until the user picks.
- Every proposal cites a moment in the record. No generic advice.
- Fix the environment, not the code. Don't fix the bug you found.
- Mechanical problems become checks; judgement calls become reviewer rules in `docs/CODING_STANDARDS.md`.
- `AGENTS.md` and `CLAUDE.md` get pointers only, never rules.
- Never edit a pack-managed file (`docs/sdlc/`, `.sdlc/enforcement/`, the pack's skill copies, the `AGENTS.md` managed block; `.sdlc/pack-manifest.json` lists them). A fix that belongs in the pack is a ticket against the pack.
- Judges one session; doesn't audit rules earlier retros added.
- All ticketing via `tkt`.
