---
name: retro
description: 'Look back over a session, and its ticket when given a key, and propose ranked changes to the agent environment so the same struggle cannot happen again. Proposes only; each accepted item is applied or filed as a ticket. Provider-agnostic via tkt.'
model_tier: deep
---

# Retro

Reads what happened in a session, finds where the agent lost time or made a
mistake, and asks one question about each moment: *what in this repo let that
happen?* The answer is a change to the agent's **environment**: a pointer, a
check, a reviewer rule, a steering cleanup, or better access. It is never a
fix to the code itself.

It changes nothing on its own. It proposes a ranked list, and you decide, item
by item, whether to apply it now, file it as a ticket, or skip it.

## When to use

- After a session that was harder than it should have been: long searches,
  repeated failed attempts, a mistake that a tool could have caught, a fact
  the agent had to guess.
- When `automated-sdlc` offers it at the end of a run that showed trouble.
- A smooth session has little to teach. Say so and stop rather than inventing
  findings.

Not for judging the code: that is `self-review`. Not a memory system: the goal
is to make a mistake impossible to repeat, not to record that it happened.

## Inputs

- `$KEY` (optional): the ticket the session worked on. Adds the ticket's
  record to the evidence.
- Session record: the current conversation by default. If the user names an
  earlier session log (a long session is better reviewed from its log in a
  fresh context), read that file instead. Its location is harness-specific:
  ask for the path rather than guessing.

## Steps

### 1. Gather the session record

Walk the session in order and note each tool call that failed, each search
that took several tries, each command the agent had to guess, each user
correction, and each place it stopped to ask for something it could have
looked up.

### 2. Gather the ticket record (only with `$KEY`)

```shell
T=$(tkt view "$KEY" --json)
W=$(tkt worklog "$KEY" --list --json)        # time per lane, oldest first
printf '%s\n' "$W" | jq -r '.[] | "\(.role) \(.human) \(.note)"'

# How many times the ticket went back to revise
printf '%s\n' "$W" | jq '[.[] | select(.role == "revise")] | length'

# PRs recorded on the ticket. Only some backends record them: when the list
# is empty, search the repo for the key instead.
PRS=$(printf '%s\n' "$T" | jq -r '.prs[]?')
[ -z "$PRS" ] && PRS=$(gh pr list --repo "$(tkt cfg vcs.repo)" --state all \
  --search "$KEY" --json url --jq '.[].url')

for PR in $(printf '%s\n' "$PRS"); do
  U=$(gh pr view "$PR" --json url --jq .url)
  P=${U#https://*/}                                  # owner/repo/pull/N
  gh pr view "$U" --json reviews,comments,commits    # summaries + discussion
  # Comments on diff lines are not in the above; fetch every page of them
  gh api --paginate "repos/${P%/pull/*}/pulls/${P##*/}/comments" \
    --jq '.[] | {path, line, body, url: .html_url}'
  gh pr checks "$U"
done

# A `tkt run` loop leaves a per-ticket run log
D=$(tkt agents --all --json | jq -r --arg k "$KEY" '.agents[] | select(.key == $k) | .dir')
[ -n "$D" ] && [ -f "$D/run.log" ] && tail -n 200 "$D/run.log"
```

Only some backends can read worklogs back; on the others the list is empty,
so lean on the PR and CI evidence. If no PR turns up, look for one named
in the session, then ask the user; with none, record the gap. If a call fails, note the gap in the
report and carry on with what you have.
Missing evidence is not a reason to stop.

### 3. Find the friction moments

| Signal | Likely gap |
| --- | --- |
| the same file or fact searched for several times | no pointer to it |
| a wrong command or flag guessed, then corrected | the command isn't written down where the agent looks |
| a mistake caught by review or CI that a tool could catch | no automated check |
| the same kind of review comment on more than one PR | no reviewer rule, or a check is missing |
| two or more revise rounds | unclear acceptance, or a missing check |
| a CI-fix loop | the check runs in CI but not locally |
| a steering line ignored, or followed when it should not apply | the line is stale, misplaced or contradictory |
| the agent couldn't see logs, data or a service it needed | an access or tooling gap |
| the user corrected the agent's approach | missing context or a missing rule |

Record each moment with its evidence: the tool call or turn, the review
comment URL, the CI run, or the worklog entry. A moment you can't point to
in the record isn't a finding.

### 4. Classify each moment into one fix

| Fix | Use when | Where it goes |
| --- | --- | --- |
| **Pointer** | finding a file, fact or command was slow | one line in a file the agent already reads: the repo's `AGENTS.md` outside the pack's managed block, or a doc beside the code |
| **Check** | a tool could have caught it | the project's own lint, typecheck or test setup, a pre-commit hook, or a CI job |
| **Reviewer rule** | it needs judgement, and no tool can decide it | `docs/CODING_STANDARDS.md` |
| **Steering cleanup** | a steering line is misplaced, stale or did nothing | move it to the right place, or delete it |
| **Tooling or access** | the agent worked blind or used a slow tool | e.g. write the dev server's output to a log file, add a script, grant read-only access |

Decide **mechanical or judgement** before writing any rule. If a program
could decide it, it becomes a check. Only real judgement calls become prose.

**Missing guardrails are a finding of their own.** If the repo has no
pre-commit hook, or CI doesn't run the configured commands, report it:

```shell
for k in build test typecheck lint; do
  printf '%s: %s\n' "$k" "$(tkt cfg "build.$k" 2>/dev/null || echo '(not set)')"
done
```

A value of `true` (a no-op) counts as not set.

**Where rules may not go:**

- **Not in `AGENTS.md` or `CLAUDE.md`.** They load into every session, so they
  hold pointers only. Rules belong with the reviewer.
- **Not in pack-managed files.** sync-pack overwrites `docs/sdlc/`,
  `.sdlc/enforcement/`, the pack's skill copies and the managed block in
  `AGENTS.md`; `.sdlc/pack-manifest.json` lists them. If the fix belongs in
  the pack itself, propose a ticket against the pack instead.

### 5. Rank

Order by cost × likelihood of recurring. Cost is the time or rework the
moment caused (turns spent, lane time, extra revise rounds). Recurrence is
how likely the next session hits it too. Drop anything generic that you
can't tie to the record. Keep the list short: about seven items at most.

### 6. Present the proposals and wait

```
# Retro: <KEY or "session">

1. [Check] <one-line proposal>
   Evidence: <what happened, with a reference>
   Change: <file and edit, or the check to add>
2. [Pointer] ...

Missing evidence: <calls that failed, if any>
```

For each item, ask: **apply now**, **file a ticket**, or **skip**. Change
nothing until the user answers.

### 7. Apply the "now" items

- Make the smallest edit that closes the gap.
- The first accepted reviewer rule creates `docs/CODING_STANDARDS.md` with a
  one-line purpose ("Rules for reviewers; judgement calls only, mechanical
  rules belong in checks"). `self-review` reads it when present. sync-pack
  never touches it.
- After adding a check, run it once to prove it passes on the current tree
  (`tkt cfg build.lint`, `build.typecheck`, `build.test`).
- Leave the changes uncommitted and list them. Committing goes through the
  normal flow (`open-pr`) or the user.

### 8. File the "ticket" items

```shell
tkt create --type Task --summary "<proposal>" --priority Low --body "$BODY"
```

Write `$BODY` in the house shape: a one-sentence thesis, `## Summary` (the
gap and the evidence), `## Behavior` (what the fix must do). Name `$KEY` as
the source when there is one.

### 9. Note it on the ticket (only with `$KEY`)

```shell
tkt comment "$KEY" "Retro: <N> proposals; <A> applied, <F> filed (<keys>), <S> skipped."
```

## Output

The ranked proposal list, then what happened to each item: the files
changed, the tickets filed and the items skipped.

## Rules

- Propose first; change nothing until the user picks.
- Every proposal cites a moment in the record. No generic advice.
- Fix the environment, not the code. Don't fix the bug you found.
- Mechanical problems become checks; judgement calls become reviewer rules.
- `AGENTS.md` and `CLAUDE.md` get pointers only, never rules.
- Never edit a pack-managed file.
- This judges one session. It doesn't audit rules that earlier retros added;
  pruning those is the user's call.
- All ticketing via `tkt`.
