"""Argument parsing + verb dispatch. Default output is human-readable; `--json`
on read verbs emits the normalized shape for skills to parse."""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

from . import gates
from .config import Config
from .errors import ConfigError, TktError, UsageError
from .registry import get_adapter
from .schema import ActivityEvent, Check, Ticket


def _print_ticket_human(t: Ticket) -> None:
    print(f"{t.key}  [{t.type}/{t.type_class}]  {t.priority}")
    print(f"  status:   {t.status}  (role: {t.status_role})")
    if t.project or t.project_name:
        name = f" ({t.project_name})" if t.project and t.project_name else ""
        print(f"  project:  {t.project or t.project_name}{name}")
    print(f"  assignee: {t.assignee or '-'}")
    if t.reporter:
        print(f"  reporter: {t.reporter}")
    print(f"  summary:  {t.summary}")
    if t.labels:
        print(f"  labels:   {', '.join(t.labels)}")
    dates = [f"{n}={v}" for n, v in
             (("due", t.due), ("scheduled", t.scheduled), ("completed", t.completed),
              ("created", t.created), ("updated", t.updated)) if v]
    if dates:
        print(f"  dates:    {', '.join(dates)}")
    unresolved = t.unresolved_blockers()
    if unresolved:
        print(f"  BLOCKED BY: {', '.join(b['key'] for b in unresolved)}")
    if t.parent:
        print(f"  parent:   {t.parent}")
    if t.children:
        print(f"  children: {', '.join(t.children)}")
    if t.rollup is not None:
        print(f"  progress: {_rollup_line(t.rollup, t.children)}")
    if t.branches:
        print(f"  branches: {', '.join(t.branches)}")
    if t.prs:
        print(f"  prs:      {', '.join(t.prs)}")
    if t.transitions:
        print(f"  next:     {', '.join(t.transitions)}")
    if t.url:
        print(f"  url:      {t.url}")


def _rollup_line(r: dict, children: list[str] | None = None) -> str:
    if not r.get("total"):
        # The lookup found none, yet the ticket lists some: don't claim zero.
        return "progress unavailable" if children else "no children"
    line = f"{r['closed']}/{r['total']} children closed"
    if r.get("open"):
        line += f" (open: {', '.join(r['open'])})"
    if r.get("ready_to_close"):
        line += " - ready to close (a human closes containers)"
    return line


def _issue_types_check(config: Config) -> Check:
    """Config-only: says which types are containers and where a type sits
    in more than one list, since precedence then decides. Fails, rather
    than crashing doctor, when `container` is not an array."""
    try:
        containers = config.container
    except ConfigError as e:
        return Check("issue types", False, str(e))
    names = ", ".join(sorted(containers)) or "none"
    detail = f"container: {names}" + (" (default)" if config.container_defaulted else "")
    notes = []
    for t in sorted(containers):
        for label, group in (("full_sdlc", config.full_sdlc),
                             ("deliverable", config.deliverable)):
            if t in group:
                notes.append(f"{t} also in {label} - container wins")
    for t in sorted(config.full_sdlc & config.deliverable - containers):
        notes.append(f"{t} in full_sdlc and deliverable - full_sdlc wins")
    if notes:
        detail += "; " + "; ".join(notes)
    return Check("issue types", True, detail)


def _container_rollup(adapter, t: Ticket) -> dict | None:
    """Child progress for a container; None when it can't be computed. A
    failed child lookup warns and never fails the view."""
    if not t.children:
        return {"total": 0, "closed": 0, "open": [], "ready_to_close": False}
    try:
        states = adapter.child_states(t.key, t.children)
    except TktError as e:
        print(f"tkt: warn: rollup unavailable: {e}", file=sys.stderr)
        return None
    open_keys = [s["key"] for s in states if not s.get("closed")]
    closed = len(states) - len(open_keys)
    # The container is judged by the same rule as its children: a closed
    # role or the backend's own terminal state (`t.closed`).
    already_closed = bool(t.closed) or t.status_role in adapter.config.closed_roles()
    return {"total": len(states), "closed": closed, "open": open_keys,
            "ready_to_close": bool(states) and not open_keys and not already_closed}


def _print_ticket_list(tickets: list[Ticket], as_json: bool) -> None:
    if as_json:
        print(json.dumps([t.to_dict() for t in tickets], indent=2))
        return
    if not tickets:
        print("(no tickets)")
        return
    for t in tickets:
        blocked = " [BLOCKED]" if t.unresolved_blockers() else ""
        print(f"{t.key}  {t.priority:<8} {t.status:<16} {t.summary}{blocked}")


def _activity_line(e: ActivityEvent) -> str:
    if e.kind == "change":
        what = f"{e.field}: {e.from_ or '-'} -> {e.to or '-'}"
    else:
        first = (e.body.splitlines() or [""])[0]
        what = f"{e.kind}: {first[:80]}"
    return f"{e.timestamp}  {e.key}  {e.actor or '-'}  {what}"


class _VersionAction(argparse.Action):
    """argparse's built-in `version` action takes a string at parser build
    time. Ours is computed only when the flag is used, because computing it can
    run git and every invocation builds the parser."""

    def __init__(self, option_strings, dest=argparse.SUPPRESS,
                 default=argparse.SUPPRESS, help=None):
        super().__init__(option_strings, dest=dest, default=default,
                         nargs=0, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        from .version import version_string
        print(f"{parser.prog} {version_string()}")
        parser.exit()


def build_parser() -> argparse.ArgumentParser:
    # Shared flags usable on either side of the verb (tkt --json view X == tkt view X --json).
    # SUPPRESS defaults are load-bearing: --config/--json live on both the top-level
    # parser and every subparser (via parents). With an ordinary default, the
    # subparser copy re-applies its default and clobbers a value the top-level
    # parser already set, so `tkt --config X view K` silently loses --config.
    # SUPPRESS means an absent copy writes nothing; whichever side supplied the flag
    # wins. Real defaults are seeded once on the top-level parser below.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS,
                        help="path to .sdlc/config.toml (else auto-discover)")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="emit JSON where supported")

    from . import __version__
    p = argparse.ArgumentParser(
        prog="tkt", description="Provider-agnostic ticketing CLI", parents=[common],
        # The bare number only: help must stay free of git calls. `--version`
        # adds the checkout commit.
        epilog=f"version {__version__}",
    )
    p.add_argument("-V", "--version", action=_VersionAction,
                   help="print the tkt version (and checkout commit) and exit")
    # NB: do NOT seed these with parser.set_defaults() — that mutates the shared
    # action's .default (parents= copies actions by reference), undoing SUPPRESS
    # and reviving the clobber. Baseline defaults are applied post-parse in main().
    sub = p.add_subparsers(dest="verb", required=True)

    def add(name):
        return sub.add_parser(name, parents=[common])

    add("whoami")

    sp = add("list")
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("--tier", type=int)
    g.add_argument("--query")
    sp.add_argument("--all-projects", action="store_true",
                    help="drop project scoping for this call: every ticket on "
                         "a shared board (markdown, jira; no-op elsewhere)")

    sp = add("view")
    sp.add_argument("key")

    sp = add("children")
    sp.add_argument("key")

    sp = add("activity")
    sp.add_argument("--query", required=True, help="named query from [queries]")
    sp.add_argument("--since", required=True,
                    help="inclusive start, ISO-8601 date or datetime; no "
                         "offset means UTC")
    sp.add_argument("--until", default=None,
                    help="exclusive end, same format (default: now)")

    sp = add("transition")
    sp.add_argument("key")
    sp.add_argument("role")

    sp = add("comment")
    sp.add_argument("key")
    sp.add_argument("body")

    sp = add("blockers")
    sp.add_argument("key")

    sp = add("worklog")
    sp.add_argument("key")
    # Required to record; must be absent with --list (checked in main).
    sp.add_argument("--from-role", default=None, dest="from_role")
    sp.add_argument("--list", action="store_true", dest="list_entries",
                    help="print the ticket's recorded worklog entries "
                         "(oldest first) instead of logging time")
    # None, not "", so --list can tell `--note ""` from no --note.
    sp.add_argument("--note", default=None)
    # Tri-state: unset falls back to [timetracking].billable (default false).
    sp.add_argument("--billable", action=argparse.BooleanOptionalAction,
                    default=None)

    sp = add("lane-time")
    sp.add_argument("key", nargs="?")
    sp.add_argument("--role", default=None)
    sp.add_argument("--keys", default=None,
                    help="comma-separated key:role pairs for batch mode "
                         "(e.g. K1:todo,K2:in_progress); role defaults to --role")
    sp.add_argument("--read-only", action="store_true", dest="read_only",
                    help="compute and print the duration without recording a worklog")

    sp = add("create")
    sp.add_argument("--type", required=True, dest="issue_type")
    sp.add_argument("--summary", required=True)
    sp.add_argument("--priority", default="")
    sp.add_argument("--assignee", default="")
    sp.add_argument("--body", default="")
    sp.add_argument("--project", default="")

    sp = add("apply")
    sp.add_argument("key", nargs="?", default=None,
                    help="ticket to update; omit and pass --new to create")
    sp.add_argument("--new", action="store_true", help="create a new ticket")
    sp.add_argument("--file", default=None,
                    help="full ticket markdown to apply; '-' reads stdin")
    sp.add_argument("--template", action="store_true",
                    help="print the create-document template and exit")

    sp = add("link")
    sp.add_argument("key")
    sp.add_argument("--to", required=True, dest="to")
    sp.add_argument("--type", required=True, dest="link_type")

    sp = add("edit")
    sp.add_argument("key")
    # default=None means "field not supplied" → leave unchanged (an empty string
    # is still a valid value, e.g. --assignee "" to clear it).
    sp.add_argument("--summary", default=None)
    sp.add_argument("--body", default=None)
    sp.add_argument("--priority", default=None)
    sp.add_argument("--assignee", default=None)
    sp.add_argument("--add-label", action="append", default=[], dest="add_label")
    sp.add_argument("--remove-label", action="append", default=[], dest="remove_label")
    # Dates: omit = unchanged, pass "" to clear, else YYYY-MM-DD.
    sp.add_argument("--due", default=None)
    sp.add_argument("--scheduled", default=None)
    sp.add_argument("--completed", default=None)
    # Agent state: omit = unchanged, "" to clear, else one of AGENT_STATES.
    sp.add_argument("--agent-status", default=None, dest="agent_status")
    # The git branches / PRs implementing the ticket; each repeatable.
    sp.add_argument("--add-branch", action="append", default=[], dest="add_branch")
    sp.add_argument("--remove-branch", action="append", default=[], dest="remove_branch")
    sp.add_argument("--add-pr", action="append", default=[], dest="add_pr")
    sp.add_argument("--remove-pr", action="append", default=[], dest="remove_pr")

    sp = add("lane")
    sp.add_argument("role")

    sp = add("init")
    sp.add_argument("--provider", help="ticketing backend (jira|markdown|github|linear)")
    sp.add_argument("--dir", default=".", help="project dir to scaffold (default cwd)")
    sp.add_argument("--force", action="store_true", help="overwrite existing config")
    sp.add_argument("--link-skills", action="store_true",
                    help="symlink skills/ + agents/ into .claude/")
    sp.add_argument("--sample", action="store_true",
                    help="markdown: also write a starter ticket")
    sp.add_argument("--no-detect-build", action="store_false", dest="detect_build",
                    help="keep the example's [build] commands instead of seeding "
                         "them from the project's package manager")
    sp.add_argument("--no-detect-repo", action="store_false", dest="detect_repo",
                    help="keep the example's [vcs].repo instead of reading it "
                         "from the git origin remote")
    sp.add_argument("--project", default=None, metavar="KEY",
                    help="markdown/jira: [ticketing].project (markdown default: "
                         "derived from the dir name); linear: [linear].team_key; "
                         "openkanban: [openkanban].project; not for github")
    sp.add_argument("--board-dir", default=None, dest="board_dir", metavar="PATH",
                    help="markdown: board dir, written as given (state dir "
                         "becomes its sibling `state`)")
    sp.add_argument("--no-inherit", action="store_false", dest="inherit",
                    help="markdown: ignore a parent dir's shared-board config")

    sp = add("sync-pack")
    sp.add_argument("harnesses", nargs="*", metavar="HARNESS",
                    help="harness(es) to add to this project, e.g. `cursor`. "
                         "Additive and sticky: once added, later bare runs keep "
                         "them in sync. Omit to refresh what is already installed")
    sp.add_argument("--harness", action="append", default=[], dest="harness_flag",
                    metavar="NAME", help="same as a positional HARNESS; repeatable")
    sp.add_argument("--list-harnesses", action="store_true", dest="list_harnesses",
                    help="list harness names, their target dirs, and which ones "
                         "this project already installs; writes nothing")
    sp.add_argument("--all-harnesses", action="store_true", dest="all_harnesses",
                    help="install every known harness (.cursor, .gemini, "
                         ".windsurf, ...) path-verbatim")
    sp.add_argument("--dir", default=".",
                    help="consumer repo to install the pack into (default cwd)")
    sp.add_argument("--check", action="store_true",
                    help="report-only: list missing/locally-modified/out-of-date/"
                         "not-executable pack files and exit 1 if any; writes nothing")
    sp.add_argument("--prune", action="store_true",
                    help="delete files a previous sync wrote that the current "
                         "selection no longer ships, if unmodified; with --check, "
                         "list them and write nothing")

    sp = add("run")
    sp.add_argument("key", nargs="?", default=None,
                    help="ticket key to run/resume; omit to select a P0 candidate")
    sp.add_argument("--status", action="store_true",
                    help="print the current marker/phase without running")
    sp.add_argument("--stop", action="store_true",
                    help="drop a STOP file to halt the run at the next boundary")
    sp.add_argument("--max-iterations", type=int, default=None, dest="max_iterations",
                    help="override max iterations for this run")
    sp.add_argument("--dry-run", action="store_true", dest="dry_run",
                    help="print the prompt and command without invoking the harness")

    sp = add("agents")
    sp.add_argument("--stale-after", type=int, default=None, dest="stale_after",
                    help="seconds without a heartbeat before a run counts as "
                         "stalled (default 45, or 3x [run].heartbeat_interval "
                         "when that is larger)")
    sp.add_argument("--dir", action="append", default=[], dest="dirs",
                    help="project root to scan; repeatable. Default: the run "
                         "root of the loaded config")
    sp.add_argument("--enrich", action="store_true",
                    help="add board fields (summary, agent_status) — the only "
                         "option here that contacts the backend")
    sp.add_argument("--all", action="store_true", dest="include_all",
                    help="include idle dirs and the _select placeholder")

    sp = add("schedule")
    sp.add_argument("--at", default=None,
                    help="evaluate at this ISO-8601 time instead of now; a "
                         "time without an offset is read in [schedule].timezone")

    sp = add("cfg")
    sp.add_argument("key", help="dotted config path, e.g. build.test or vcs.repo; "
                                "`route` resolves a phase to harness + model")
    sp.add_argument("phase", nargs="?", default=None,
                    help="with `route`, the phase/skill name to resolve")
    sp.add_argument("--pkg", default="", help="substitute {pkg} in the value")
    sp.add_argument("--ticket", default="", help="substitute {key}/{key-lower}")
    sp.add_argument("--slug", default="", help="substitute {slug}")

    add("doctor")

    return p


def _validate_date(flag: str, value: str | None) -> str | None:
    """None = leave unchanged, "" = clear, else require ISO YYYY-MM-DD."""
    if value is None or value == "":
        return value
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise UsageError(f"{flag}: invalid date '{value}', expected YYYY-MM-DD")
    return value


def _validate_instant(flag: str, value: str) -> datetime:
    """ISO-8601 date or datetime -> aware UTC datetime. A value without an
    offset (a bare date is its midnight) is read as UTC, not local time, so
    the same command means the same window on every machine."""
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        raise UsageError(f"{flag}: invalid timestamp '{value}', expected an "
                         f"ISO-8601 date or datetime (e.g. 2026-09-27 or "
                         f"2026-09-27T06:00:00Z)")
    except OverflowError:       # e.g. 0001-01-01T00:00+01:00 is before year 1 UTC
        raise UsageError(f"{flag}: '{value}' is out of range in UTC")


def _event_order(e: ActivityEvent) -> tuple:
    """Sort key: time, then evidence_id with its numeric parts compared as
    numbers, so change item :2 precedes :10."""
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p)
                  for p in e.evidence_id.split(":"))
    return (e.timestamp, parts)


# Recognized agent execution states. Validated up front so a typo can't write a
# value the board's badge mapping won't recognize. "" clears the field.
AGENT_STATES = ("idle", "processing", "waiting", "done", "blocked")


def _validate_agent_status(value: str | None) -> str | None:
    """None = leave unchanged, "" = clear, else one of AGENT_STATES."""
    if value is None or value == "":
        return value
    if value not in AGENT_STATES:
        raise UsageError(
            f"--agent-status: invalid state '{value}', "
            f"expected one of {', '.join(AGENT_STATES)} (or \"\" to clear)")
    return value


# Characters a branch entry may not hold: whitespace would not survive a
# frontmatter scalar, and `,` `[` `]` would split or end the flow list the
# markdown board stores it in. `@{` is not a valid git ref anyway, and
# keeping it out leaves `owner/repo@branch` unambiguous.
_BRANCH_BAD = (",", "[", "]", "@{")
# The frontmatter reader strips quotes from each end of a list element, so a
# value starting or ending with one would be stored changed and could then
# never be removed by the name it was added under.
_QUOTES = ("'", '"')


def _validate_branches(flag: str, values: list[str]) -> list[str]:
    """`--add-branch` / `--remove-branch` values: a bare branch name or
    `owner/repo@branch`, each non-empty."""
    for v in values:
        if (not v or any(c.isspace() for c in v)
                or any(b in v for b in _BRANCH_BAD)
                or v[0] in _QUOTES or v[-1] in _QUOTES):
            raise UsageError(
                f"{flag}: invalid branch {v!r}: expected a branch name or "
                "owner/repo@branch, with no whitespace, ',', '[', ']' or '@{', "
                "not starting or ending with a quote")
        if v.rpartition("@")[2] == "HEAD":
            raise UsageError(
                f"{flag}: invalid branch {v!r}: HEAD is not a branch "
                "(detached checkout?)")
        if "@" in v:
            repo, _, branch = v.partition("@")
            if repo.count("/") != 1 or not all(repo.split("/")) or not branch:
                raise UsageError(
                    f"{flag}: invalid branch {v!r}: a repo-qualified branch "
                    "is owner/repo@branch")
    return values


def _validate_prs(flag: str, values: list[str]) -> list[str]:
    """`--add-pr` / `--remove-pr` values: an http(s) URL that fits in the
    markdown board's flow list (no whitespace, ',', '[' or ']')."""
    for v in values:
        if (not v.startswith(("https://", "http://"))
                or len(v.split("://", 1)[1]) == 0
                or any(c.isspace() for c in v)
                or any(b in v for b in (",", "[", "]"))
                or v[-1] in _QUOTES):
            raise UsageError(
                f"{flag}: invalid PR {v!r}: expected an http(s) URL with no "
                "whitespace, ',', '[' or ']', not ending with a quote")
    return values


def _subst(value: str, pkg: str, ticket: str, slug: str) -> str:
    return (value
            .replace("{pkg}", pkg)
            .replace("{key-lower}", ticket.lower())
            .replace("{key}", ticket)
            .replace("{slug}", slug))


def _parse_lane_time_keys(keys_arg: str, default_role: str | None) -> list[tuple[str, str]]:
    pairs = []
    for token in keys_arg.split(","):
        token = token.strip()
        if not token:
            continue
        if ":" in token:
            key, role = token.split(":", 1)
            pairs.append((key.strip(), role.strip()))
        elif default_role:
            pairs.append((token, default_role))
        else:
            raise UsageError(f"batch entry '{token}' has no role; use KEY:ROLE or pass --role")
    if not pairs:
        raise UsageError("--keys produced no key:role pairs")
    return pairs


def main(argv: list[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # --config/--json use SUPPRESS defaults so a flag given before the verb isn't
    # clobbered by the subparser's copy. Apply their baseline defaults here, only
    # when neither side supplied the flag.
    if not hasattr(args, "config"):
        args.config = None
    if not hasattr(args, "json"):
        args.json = False

    try:
        # `init` runs before any config exists — handle it before Config.load().
        if args.verb == "init":
            from .scaffold import init as scaffold_init
            return scaffold_init(args.provider, args.dir, args.force,
                                 args.link_skills, args.sample, interactive=True,
                                 detect_build=args.detect_build,
                                 project=args.project, board_dir=args.board_dir,
                                 inherit=args.inherit,
                                 detect_repo=args.detect_repo)

        # `sync-pack` installs pack files into a consumer tree; it needs no
        # config and may run before `tkt init`.
        if args.verb == "sync-pack":
            from .pack import list_harnesses, sync_pack
            if args.list_harnesses:
                return list_harnesses(args.dir)
            names = [n.strip()
                     for raw in (args.harnesses + args.harness_flag)
                     for n in raw.split(",") if n.strip()]
            return sync_pack(args.dir, args.all_harnesses, args.check, names,
                             prune=args.prune)

        # `agents --dir` is the escape hatch for a caller (a TUI) started in a
        # directory with no config of its own: the named roots carry theirs.
        # `--enrich` does need a config (it builds an adapter). Only "nothing
        # found by walking up from cwd" is tolerated: an explicit --config or
        # $TKT_CONFIG that fails, or a found config that is invalid, still errors.
        if (args.verb == "agents" and args.dirs and not args.enrich
                and not args.config and not os.environ.get("TKT_CONFIG")):
            try:
                found = Config._find(None)
            except ConfigError:
                config = None
            else:
                config = Config.load(str(found))
        else:
            config = Config.load(args.config)

        # `lane` and `cfg` are pure config resolution — no adapter/backend needed.
        if args.verb == "lane":
            print(config.role_to_lane(args.role))
            return 0

        # `schedule` is config plus the clock: no adapter, no backend.
        if args.verb == "schedule":
            from .schedule import cmd_schedule
            return cmd_schedule(config, args.at, args.json)

        if args.verb == "cfg":
            # `route` is pure config too: [routes]/[harnesses]/[models]/[run].
            if args.key == "route":
                if not args.phase:
                    raise UsageError("cfg route requires a PHASE, e.g. tkt cfg route self-review")
                from .routing import cmd_route
                return cmd_route(config, args.phase, args.json)
            if args.phase is not None:
                raise UsageError(f"cfg {args.key}: unexpected argument '{args.phase}' "
                                 f"(only `cfg route` takes a PHASE)")
            # `priorities` is backend-aware (jira maps to its own scheme), so it
            # resolves through the adapter rather than a raw config lookup.
            if args.key == "priorities":
                vals = get_adapter(config).priorities()
                print(json.dumps(vals) if args.json else "\n".join(vals))
                return 0
            val = config.get(args.key)
            if isinstance(val, str):
                print(_subst(val, args.pkg, args.ticket, args.slug))
            else:
                print(json.dumps(val) if args.json else val)
            return 0

        # `agents` is a filesystem read of run state — no adapter unless the
        # caller asked to enrich rows from the board.
        if args.verb == "agents":
            from .agents import cmd_agents
            stale = args.stale_after      # None = per-root default, see cmd_agents
            if stale is not None and stale < 0:
                raise UsageError("--stale-after must be >= 0")
            return cmd_agents(config, args.dirs, stale, args.include_all,
                              args.enrich, args.json)

        # `run --status` / `run --stop` read and write local run state only.
        # Dispatched above adapter construction so a project whose backend is
        # misconfigured or unreachable can still be asked, and stopped.
        if args.verb == "run" and (args.stop or args.status):
            from .run import cmd_status, cmd_stop
            if not args.key:
                flag = "--stop" if args.stop else "--status"
                raise UsageError(f"run {flag} requires a ticket KEY")
            if args.stop:
                return cmd_stop(config, args.key)
            return cmd_status(config, args.key)

        # Validated before the adapter is built, so a typo fails fast.
        if args.verb == "worklog":
            if args.list_entries:
                mixed = [f for f, v in (("--from-role", args.from_role),
                                        ("--note", args.note),
                                        ("--billable/--no-billable", args.billable))
                         if v is not None]
                if mixed:
                    raise UsageError(f"worklog --list reads entries; it takes no "
                                     f"{', '.join(mixed)}")
            elif not args.from_role:
                raise UsageError("worklog requires --from-role ROLE (or --list)")

        if args.verb == "activity":
            config.query(name=args.query)     # unknown name: exit 4, no backend
            config.query_scope(name=args.query)   # bad [query_scopes]: exit 2
            since = _validate_instant("--since", args.since)
            until = (_validate_instant("--until", args.until)
                     if args.until is not None else datetime.now(timezone.utc))
            if since >= until:
                raise UsageError(f"--since must be before --until "
                                 f"({since.isoformat()} >= {until.isoformat()})")

        adapter = get_adapter(config)

        if args.verb == "whoami":
            print(adapter.whoami())

        elif args.verb == "list":
            # Pass the flag only when set, so an adapter still on the
            # pre-`all_projects` signature keeps working without it.
            kw = {"all_projects": True} if args.all_projects else {}
            tickets = adapter.list(tier=args.tier, query=args.query, **kw)
            _print_ticket_list(tickets, args.json)

        elif args.verb == "view":
            t = adapter.view(args.key)
            if t.type_class == "container":
                t.rollup = _container_rollup(adapter, t)
            if args.json:
                print(json.dumps(t.to_dict(), indent=2))
            else:
                _print_ticket_human(t)

        elif args.verb == "activity":
            report = adapter.activity(args.query, since, until)
            # Canonical timestamps are fixed width, so string order is time order.
            report.events.sort(key=_event_order)
            if args.json:
                print(json.dumps(report.to_dict(), indent=2))
            elif not report.events:
                print("(no activity)")
            else:
                for e in report.events:
                    print(_activity_line(e))

        elif args.verb == "transition":
            # Format gate: warnings go to stderr; strict raises GateError
            # before the backend is touched.
            gates.gate_transition(config, adapter, args.key, args.role)
            adapter.transition(args.key, args.role)
            lane = config.role_to_lane(args.role)
            print(f"{args.key} -> {lane}")

        elif args.verb == "comment":
            gates.gate_comment(config, args.key, args.body)
            adapter.comment(args.key, args.body)
            print(f"commented on {args.key}")

        elif args.verb == "children":
            states = adapter.child_states(args.key)
            if args.json:
                print(json.dumps(states, indent=2))
            elif not states:
                print("(no children)")
            else:
                for c in states:
                    state = "closed" if c.get("closed") else "open"
                    print(f"{c['key']}  {c.get('status') or '-'}  ({state})")

        elif args.verb == "blockers":
            blk = adapter.blockers(args.key)
            if args.json:
                print(json.dumps(blk, indent=2))
            elif not blk:
                print("(no unresolved blockers)")
            else:
                for b in blk:
                    print(f"{b['key']}  (unresolved)")

        elif args.verb == "worklog" and args.list_entries:
            entries = adapter.worklogs(args.key)
            if args.json:
                print(json.dumps([e.to_dict() for e in entries], indent=2))
            elif not entries:
                print("(no worklogs)")
            else:
                for e in entries:
                    line = f"{e.key}  {e.lane or e.role}: {e.human}  {e.started}"
                    print(f"{line}  {e.note}" if e.note else line)

        elif args.verb == "worklog":
            billable = args.billable
            if billable is None:
                billable = bool(adapter.config.timetracking.get("billable", False))
            wl = adapter.worklog(
                args.key, args.from_role, note=args.note or "", billable=billable
            )
            if args.json:
                print(json.dumps(wl.to_dict(), indent=2))
            else:
                where = wl.worklog_id or "(no time tracking)"
                print(f"{wl.key}  {wl.role}: {wl.human}  worklog={where}")

        elif args.verb == "lane-time":
            if args.keys:
                pairs = _parse_lane_time_keys(args.keys, args.role)
            elif args.key:
                if not args.role:
                    raise UsageError("--role is required when a single KEY is given")
                pairs = [(args.key, args.role)]
            else:
                raise UsageError("provide either KEY or --keys")
            results = adapter.lane_time_batch(pairs, read_only=args.read_only)
            if args.json:
                if args.keys:
                    print(json.dumps([wl.to_dict() for wl in results], indent=2))
                else:
                    print(json.dumps(results[0].to_dict(), indent=2))
            else:
                for wl in results:
                    if args.read_only:
                        print(f"{wl.key}  {wl.role}: {wl.human}")
                    else:
                        where = wl.worklog_id or "(no time tracking)"
                        print(f"{wl.key}  {wl.role}: {wl.human}  worklog={where}")

        elif args.verb == "create":
            t = adapter.create(
                args.issue_type, args.summary, priority=args.priority,
                assignee=args.assignee, body=args.body, project=args.project,
            )
            if args.json:
                print(json.dumps(t.to_dict(), indent=2))
            else:
                print(t.key)

        elif args.verb == "apply":
            if args.template:
                print(adapter.apply_template())
            else:
                if args.new and args.key:
                    raise UsageError("apply: pass a KEY to update OR --new to create, not both")
                if not args.new and not args.key:
                    raise UsageError("apply: need a KEY (update) or --new (create), or --template")
                if not args.file:
                    raise UsageError("apply: --file PATH required ('-' for stdin)")
                if args.file == "-":
                    doc = sys.stdin.read()
                else:
                    try:
                        doc = open(args.file, encoding="utf-8").read()
                    except OSError as e:
                        raise UsageError(f"apply: cannot read {args.file}: {e}") from e
                t = adapter.apply(doc, key=None if args.new else args.key)
                if args.json:
                    print(json.dumps(t.to_dict(), indent=2))
                else:
                    print(t.key)

        elif args.verb == "link":
            adapter.link(args.key, args.to, args.link_type)
            print(f"{args.key} {args.link_type} {args.to}")

        elif args.verb == "edit":
            # Passed only when given, so an adapter whose `edit` predates
            # the VCS lists keeps working for every other flag. Only adds
            # are validated: a removal must still match an odd entry a
            # hand edit left behind.
            vcs = {k: v for k, v in (
                ("add_branches", _validate_branches("--add-branch", args.add_branch)),
                ("remove_branches", args.remove_branch),
                ("add_prs", _validate_prs("--add-pr", args.add_pr)),
                ("remove_prs", args.remove_pr),
            ) if v}
            t = adapter.edit(
                args.key, summary=args.summary, body=args.body,
                priority=args.priority, assignee=args.assignee,
                add_labels=args.add_label, remove_labels=args.remove_label,
                due=_validate_date("--due", args.due),
                scheduled=_validate_date("--scheduled", args.scheduled),
                completed=_validate_date("--completed", args.completed),
                agent_status=_validate_agent_status(args.agent_status),
                **vcs,
            )
            if args.json:
                print(json.dumps(t.to_dict(), indent=2))
            else:
                _print_ticket_human(t)

        elif args.verb == "run":
            from .run import cmd_run     # --status/--stop were handled above
            return cmd_run(config, args.key, args.max_iterations, args.dry_run)

        elif args.verb == "doctor":
            checks = adapter.doctor()
            # Config-level, so every backend reports a bad table, not just
            # the adapters that apply it.
            if "query_scopes" in config._d:
                try:
                    n = len(config.query_scopes())
                    checks = checks + [Check("query scopes", True, f"{n} set")]
                except ConfigError as e:
                    checks = checks + [Check("query scopes", False, str(e))]
            checks = checks + [_issue_types_check(config)]
            checks = checks + [gates.doctor_check(config)]
            from .pack import doctor_check
            pack_c = doctor_check(config)
            if pack_c is not None:
                checks = checks + [pack_c]
            from .routing import doctor_check as routing_check
            route_c = routing_check(config)
            if route_c is not None:
                checks = checks + [route_c]
            from .scaffold import doctor_check as placeholder_check
            ph = placeholder_check(config)
            if ph is not None:
                checks = checks + [ph]
            ok_all = all(c.ok for c in checks)
            if args.json:
                print(json.dumps([c.to_dict() for c in checks], indent=2))
            else:
                for c in checks:
                    mark = "ok " if c.ok else "FAIL"
                    print(f"[{mark}] {c.name}" + (f" — {c.detail}" if c.detail else ""))
            return 0 if ok_all else 1

        else:
            raise UsageError(f"unknown verb: {args.verb}")

        return 0

    except TktError as e:
        print(f"tkt: {e}", file=sys.stderr)
        return e.exit_code
    except KeyboardInterrupt:
        return 130
