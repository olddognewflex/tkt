"""Normalized data shapes every adapter must return.

The whole point of tkt: a skill reads this shape and never knows whether the
backend was Jira, GitHub, Linear, qi, or a markdown file.
"""
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Optional


@dataclass
class Ticket:
    key: str
    type: str = ""
    summary: str = ""
    description: str = ""
    status: str = ""                 # provider lane name, verbatim
    status_role: str = ""            # canonical role resolved from config
    # True when the ticket is finished: its role is in the config's closed
    # roles, or the backend marks it terminal (a closed GitHub issue, Jira's
    # done status category). Filled at normalization at no extra cost; None
    # only on a Ticket built outside an adapter.
    closed: bool | None = None
    type_class: str = ""             # "full_sdlc" | "deliverable" | "container" | "unknown"
    project: str = ""                # project key (Jira "PROJ"); "" when none
    project_name: str = ""           # project display name; "" when none
    assignee: str = ""
    assignee_id: str = ""            # provider account id; "" when unknown
    reporter: str = ""               # display name, else email; "" when unknown
    reporter_id: str = ""            # provider account id; "" when unknown
    priority: str = ""
    # Agent execution state, for boards that surface "is an agent working this,
    # and what is it doing": "" (none) | idle | processing | waiting | done |
    # blocked. Set by `tkt edit --agent-status`; only the markdown backend
    # persists it today. "" when unset.
    agent_status: str = ""
    # When agent_status last changed, ISO-8601 UTC. Stamped by the adapter on
    # write, never set by hand, so a board can render "processing for 12m"
    # without a second clock source. None when agent_status is unset.
    agent_status_at: str | None = None
    # Optional dates, ISO YYYY-MM-DD; None when unset (rendered as null in JSON).
    due: str | None = None
    scheduled: str | None = None
    completed: str | None = None
    # When the ticket was created / last updated, ISO-8601 UTC as iso_utc()
    # writes it (`YYYY-MM-DDTHH:MM:SS.mmmZ`); None when the backend has none.
    created: str | None = None
    updated: str | None = None
    url: str = ""
    acceptance: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    components: list[str] = field(default_factory=list)
    # blocked_by entries: {"key": str, "resolved": bool}
    blocked_by: list[dict[str, Any]] = field(default_factory=list)
    blocks: list[str] = field(default_factory=list)
    # Keys of this ticket's direct children (sub-tasks, an Epic's issues,
    # sub-issues), de-duplicated, never this ticket's own key. Adapters that
    # need an extra backend call to find them (jira, github) fill it on
    # `view` only; `list` leaves it [].
    children: list[str] = field(default_factory=list)
    # Key of this ticket's direct parent (an Epic, or the Story a sub-task
    # sits under); "" when none, never this ticket's own key. github needs
    # an extra call for it, so fills it on `view` only.
    parent: str = ""
    # The git branches and pull requests that implement this ticket, in the
    # order recorded, de-duplicated. A branch is a bare name (in the
    # config's `vcs.repo`) or `owner/repo@branch`; a PR is its URL. Set by
    # `tkt edit --add-branch/--add-pr`; only the markdown backend stores
    # them today, every other adapter leaves them [].
    branches: list[str] = field(default_factory=list)
    prs: list[str] = field(default_factory=list)
    transitions: list[str] = field(default_factory=list)  # available next lanes
    # Child progress, filled by `tkt view` for containers only; None
    # otherwise: {"total", "closed", "open": [keys], "ready_to_close"}.
    rollup: dict[str, Any] | None = None

    def unresolved_blockers(self) -> list[dict[str, Any]]:
        return [b for b in self.blocked_by if not b.get("resolved")]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Worklog:
    key: str
    role: str = ""
    lane: str = ""
    seconds: int = 0
    human: str = ""                  # e.g. "1h 23m"
    worklog_id: str = ""             # provider id, or local id, or "" if none
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class WorklogEntry:
    """One recorded worklog row, as read back by `tkt worklog KEY --list`."""
    key: str
    id: str = ""
    role: str = ""
    lane: str = ""
    seconds: int = 0
    human: str = ""                  # e.g. "1h 23m"
    started: str = ""                # ISO-8601 UTC as the provider stored it
    note: str = ""
    billable: Optional[bool] = None  # None when the provider didn't record it

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ActivityEvent:
    """One thing that happened on a ticket: a comment or a field change."""
    evidence_id: str                 # stable, provider-scoped: "jira:comment:<id>"
    key: str
    kind: str                        # "comment" | "change"
    timestamp: str                   # canonical UTC, see iso_utc()
    actor: str = ""                  # display name; "" when the provider has none
    actor_id: str = ""               # provider account id
    field: str = ""                  # changes only: which field moved
    from_: str | None = None         # changes only; "from" in JSON
    to: str | None = None            # changes only
    body: str = ""                   # comments only, plain text
    url: str = ""                    # deep link to the event, else the ticket

    def to_dict(self) -> dict[str, Any]:
        # `from` is a keyword, so the attribute carries a trailing underscore
        # that the JSON shape does not.
        return {k.rstrip("_"): v for k, v in asdict(self).items()}


@dataclass
class ActivityReport:
    """`tkt activity`: events on a named query's tickets in [since, until)."""
    query: str
    since: str                       # canonical UTC, inclusive
    until: str                       # canonical UTC, exclusive
    tickets: list[str] = field(default_factory=list)  # every key scanned
    events: list[ActivityEvent] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"query": self.query, "since": self.since, "until": self.until,
                "tickets": list(self.tickets),
                "events": [e.to_dict() for e in self.events]}


def iso_utc(dt: datetime) -> str:
    """An aware datetime as `YYYY-MM-DDTHH:MM:SS.mmmZ`. Fixed width, so the
    strings sort in time order; milliseconds because that is Jira's grain."""
    return (dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"))


def human_duration(seconds: int) -> str:
    seconds = max(int(seconds), 0)
    h, rem = divmod(seconds, 3600)
    m = rem // 60
    return f"{h}h {m}m"
