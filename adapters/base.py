"""The verb contract. Every provider adapter subclasses this and implements
each verb. Skills depend ONLY on these signatures and the schema shapes they
return — never on a concrete provider.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from core.config import Config
import sys

from core.errors import NotFoundError, ProviderError
from core.schema import ActivityReport, Check, Ticket, Worklog, WorklogEntry


class Adapter(ABC):
    def __init__(self, config: Config):
        self.config = config

    @abstractmethod
    def whoami(self) -> str:
        """Return the current user's canonical id for this provider."""

    @abstractmethod
    def list(self, tier: int | None = None, query: str | None = None,
             all_projects: bool = False) -> list[Ticket]:
        """Return tickets matching a named query (config [queries].tierN / name).

        **Should be scoped.** Results should be limited to this
        project/repo/team — whatever the backend's unit of ownership is. One
        board is routinely shared by several repos, each with its own config,
        and callers treat the first result as workable: `select-ticket`
        auto-selects it. An unscoped `list` therefore makes one repo act on
        another's ticket.

        Not yet universal, so callers must not rely on it for every backend:
        `github` in `board = "projectv2"` mode lists every issue on an
        owner-level Project, which can span repos (TKT-62). Scoped today:
        jira (`_full_jql`), markdown (key prefix), openkanban (per-project
        store), linear (`team_key`), github `labels` mode (`--repo`).

        `all_projects=True` drops that scoping for one call -- the shared-board
        view (`tkt list --all-projects`). Honoured by markdown (no key-prefix
        filter) and jira (JQL left global); every other backend accepts it and
        ignores it, since its unit of ownership is the store/team/repo itself.
        It is a view for humans: nothing that acts on the first result may
        pass it.
        """

    @abstractmethod
    def view(self, key: str, *, hierarchy: bool = True) -> Ticket:
        """Return one normalized ticket.

        **Not scoped**, deliberately — unlike `list`. A `blocked_by` entry or
        a link may name a ticket outside this project, and it has to resolve
        or blocker checks break. The write verbs address by key and are
        likewise unscoped.

        `hierarchy=False` is for callers that read neither `Ticket.children`
        nor `Ticket.parent`: an adapter that needs an extra backend call to
        find either (jira children, github both) skips it and leaves that
        field empty. Whatever arrives with the ticket itself is still filled.
        github also skips its native dependency edges there, so its
        `blocked_by`/`blocks` hold body-text links only: read blockers
        through `blockers()`, never from such a view.
        """

    @abstractmethod
    def transition(self, key: str, role: str) -> None:
        """Move a ticket to the lane mapped from `role`."""

    @abstractmethod
    def comment(self, key: str, body: str) -> None:
        """Post a comment to the activity stream."""

    @abstractmethod
    def blockers(self, key: str) -> list[dict]:
        """Return UNRESOLVED blockers only: [{"key", "resolved": false}, ...]."""

    @abstractmethod
    def worklog(
        self,
        key: str,
        from_role: str,
        note: str = "",
        billable: bool = False,
    ) -> Worklog:
        """Record time spent in the lane mapped from `from_role`, measured from
        the most recent entry into that lane until now. No-op (returns a Worklog
        with worklog_id="") when timetracking provider is 'none'."""

    def worklogs(self, key: str) -> list[WorklogEntry]:
        """Recorded worklog entries for `key`, oldest first. Read-only.

        Default: no entries, for providers with no time tracking or whose
        read path isn't implemented yet. Never raises for "nothing logged"."""
        return []

    @abstractmethod
    def lane_time(self, key: str, role: str, read_only: bool = False) -> Worklog:
        """Time in the lane mapped from `role`, measured from the most recent
        entry into that lane until its next exit (or until now if still there).

        By default this RECORDS a retroactive worklog (e.g. deploy-ready over QA
        lanes). With read_only=True it computes and returns the same duration but
        records nothing (worklog_id=""), for display surfaces such as a board UI;
        in that mode the timetracking provider is ignored so the duration is
        available even when no time is being tracked."""

    def lane_time_batch(
        self,
        keys_roles: list[tuple[str, str]],
        read_only: bool = False,
    ) -> list[Worklog]:
        """Batch form of `lane_time`. Default implementation loops over single
        calls; adapters for local/remote backends should override for efficiency.

        Per-key failures (e.g. no history in the requested lane) degrade to a
        Worklog with seconds=0 and human="" rather than aborting the whole batch.
        Other failures propagate."""
        out = []
        for key, role in keys_roles:
            try:
                out.append(self.lane_time(key, role, read_only=read_only))
            except ProviderError as e:
                msg = str(e).lower()
                if "no entry" in msg or "no transition" in msg:
                    out.append(Worklog(key=key, role=role,
                                     lane=self.config.role_to_lane(role)))
                else:
                    raise
        return out

    def _closed(self, role: str, native: bool = False) -> bool:
        """Closed-ness at normalization: a closed role, or the backend's
        own terminal state (`native`). Parents and children use this one rule."""
        return bool(native) or role in self.config.closed_roles()

    def child_states(self, key: str,
                     children: list[str] | None = None) -> list[dict]:
        """`[{"key", "status", "status_role", "closed"}]` for each direct
        child of `key`. `children` saves a view when the caller already has
        the keys. A child counts as closed when its role is in
        `config.closed_roles()` or its own `closed` says so (a native
        terminal state the adapter saw). A child that cannot be found warns
        and counts as open, so a broken link never makes a parent look
        finished. Duplicates and the parent's own key are dropped."""
        if children is None:
            children = self.view(key).children
        closed_roles = self.config.closed_roles()
        out = []
        for c in [c for c in dict.fromkeys(children) if c != key]:
            try:
                t = self.view(c, hierarchy=False)
            except NotFoundError:
                print(f"tkt: warn: child {c} of {key} not found", file=sys.stderr)
                out.append({"key": c, "status": "", "status_role": "", "closed": False})
                continue
            out.append({"key": c, "status": t.status, "status_role": t.status_role,
                        "closed": bool(t.closed) or t.status_role in closed_roles})
        return out

    @abstractmethod
    def doctor(self) -> list[Check]:
        """Validate auth + reachability + board model. Read-only."""

    # ---- config-backed, optionally backend-mapped --------------------------

    def priorities(self) -> list[str]:
        """The ordered priority list (highest-first) this backend understands.

        Defaults to the project's configured list (Config.priorities()); a
        backend with its own priority scheme (e.g. Jira) overrides this to
        reconcile the configured names with what the backend actually accepts."""
        return self.config.priorities()

    # ---- format gate -------------------------------------------------------

    # True when `artifact_body` can return a body. The format gate
    # (core/gates.py) skips its `view` call on adapters that leave it False.
    has_artifact_body = False

    def artifact_body(self, ticket: Ticket) -> str | None:
        """The ticket's markdown body as the format gate should judge it, or
        None when this backend can't supply one faithfully. The default is
        None: an unknown adapter is unjudgeable, so the gate lets it through."""
        return None

    # ---- optional verbs ----------------------------------------------------
    # Not every backend supports these; default to a clear error so adapters
    # can opt in without breaking instantiation (unlike the @abstractmethods).

    def create(
        self,
        issue_type: str,
        summary: str,
        priority: str = "",
        assignee: str = "",
        body: str = "",
        project: str = "",
    ) -> Ticket:
        """Create a new ticket; return it normalized (with its new key)."""
        raise ProviderError(f"create not supported by provider '{self.config.provider}'")

    def apply(self, doc: str, key: str | None = None) -> Ticket:
        """Create (key=None) or update a ticket from a full canonical ticket
        document (frontmatter + body; see core.ticketdoc). Owns the frontmatter
        (except `status`, which only `transition` changes) and the body, while
        preserving backend-managed sections (Comments) verbatim. Returns the
        ticket normalized. Validation failures raise before any write."""
        raise ProviderError(f"apply not supported by provider '{self.config.provider}'")

    def apply_template(self) -> str:
        """The canonical create-document template the editor opens for
        `apply --new`."""
        raise ProviderError(f"apply not supported by provider '{self.config.provider}'")

    def link(self, key: str, to: str, link_type: str) -> None:
        """Link `key` to `to` with a provider link type (e.g. 'is blocked by',
        'blocks', 'relates to', 'Fixes', 'duplicates')."""
        raise ProviderError(f"link not supported by provider '{self.config.provider}'")

    def activity(self, query: str, since: datetime, until: datetime) -> ActivityReport:
        """Comments and field changes on the tickets a named query matches,
        in the half-open window [since, until) of aware datetimes. Read-only.

        Each event's `timestamp` is canonical UTC (`schema.iso_utc`) and its
        `evidence_id` is stable across calls, so a skill can cite it. An
        event whose provider timestamp can't be parsed raises rather than
        being dropped: a silent gap reads as "nothing happened"."""
        raise ProviderError(f"activity not supported by provider '{self.config.provider}'")

    def edit(
        self,
        key: str,
        summary: str | None = None,
        body: str | None = None,
        priority: str | None = None,
        assignee: str | None = None,
        add_labels: list[str] | None = None,
        remove_labels: list[str] | None = None,
        due: str | None = None,
        scheduled: str | None = None,
        completed: str | None = None,
        agent_status: str | None = None,
        add_branches: list[str] | None = None,
        remove_branches: list[str] | None = None,
        add_prs: list[str] | None = None,
        remove_prs: list[str] | None = None,
    ) -> Ticket:
        """Edit a ticket's content/fields in place; return it normalized.

        Only the arguments that are not None are changed (an empty string is a
        valid value, e.g. clearing the assignee or a date). The `*_branches`
        / `*_prs` lists add to or remove from `Ticket.branches` / `.prs`;
        adding a present entry or removing an absent one is a no-op. Status is
        intentionally NOT editable here — lane moves go through `transition` so
        history/worklog stay correct."""
        raise ProviderError(f"edit not supported by provider '{self.config.provider}'")
