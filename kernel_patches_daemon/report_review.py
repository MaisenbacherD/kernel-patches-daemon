# pyre-unsafe

"""Human review of CI email reports before they are sent.

When review is enabled, kpd does not send a report straight away. It posts the
report as a draft comment on the PR and labels the PR with
REVIEW_PENDING_LABEL. A reviewer then adds REVIEW_APPROVE_LABEL to send it or
REVIEW_REJECT_LABEL to drop it, and kpd acts on the next pass.

All review state lives on GitHub, in the draft comment's hidden marker and in
the PR labels, so it survives a restart of kpd and a takeover by another
cluster.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Collection, List, Optional, Sequence, Tuple

from github.IssueComment import IssueComment
from github.PullRequest import PullRequest
from github.WorkflowJob import WorkflowJob

REVIEW_PENDING_LABEL = "ci-report-pending"
REVIEW_APPROVE_LABEL = "ci-report-approve"
REVIEW_REJECT_LABEL = "ci-report-reject"
REVIEW_LABELS = (REVIEW_PENDING_LABEL, REVIEW_APPROVE_LABEL, REVIEW_REJECT_LABEL)
REVIEW_LABEL_COLORS = {
    REVIEW_PENDING_LABEL: "fbca04",
    REVIEW_APPROVE_LABEL: "0e8a16",
    REVIEW_REJECT_LABEL: "b60205",
}

KIND_TEST_FAILURE = "test-failure"
KIND_MERGE_CONFLICT = "merge-conflict"

# GitHub rejects comments longer than 65536 characters.
MAX_DRAFT_MAIL_LENGTH = 60000

_MARKER_RE = re.compile(
    r"^<!-- kpd-report-draft kind=(\S+) state=(\S+) key=(\S+) -->$", re.MULTILINE
)


class DraftState(str, Enum):
    PENDING = "pending"
    SENT = "sent"
    REJECTED = "rejected"
    EXPIRED = "expired"
    SUPERSEDED = "superseded"


class Decision(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"


@dataclass
class Draft:
    comment: IssueComment
    kind: str
    state: DraftState
    key: str


def report_key(head_sha: str, jobs: Sequence[WorkflowJob]) -> str:
    """Identify the result a draft reports on.

    A rerun creates new jobs, so the job ids change with every attempt and a
    draft is never carried over to a newer run.
    """
    return head_sha + ":" + ",".join(sorted(str(job.id) for job in jobs))


def _marker(kind: str, state: DraftState, key: str) -> str:
    return f"<!-- kpd-report-draft kind={kind} state={state.value} key={key} -->"


def _status_line(kind: str, status: str) -> str:
    return f"**kpd {kind} report: {status}**"


def format_draft(
    kind: str,
    key: str,
    to: Sequence[str],
    cc: Sequence[str],
    subject: str,
    body: str,
    reviewers: Sequence[str],
    expires: datetime,
) -> str:
    if len(body) > MAX_DRAFT_MAIL_LENGTH:
        body = body[:MAX_DRAFT_MAIL_LENGTH] + "\n[... truncated in this comment ...]"
    mentions = ", ".join(f"@{login}" for login in reviewers)
    return "\n".join(
        [
            _marker(kind, DraftState.PENDING, key),
            _status_line(kind, "waiting for review"),
            "",
            f"To: {', '.join(to) or '-'}  ",
            f"Cc: {', '.join(cc) or '-'}  ",
            f"Subject: {subject}",
            "",
            "````text",
            body,
            "````",
            "",
            f"Reviewers ({mentions}): add the `{REVIEW_APPROVE_LABEL}` label to"
            f" send this report, or `{REVIEW_REJECT_LABEL}` to drop it. Unless"
            f" reviewed, it expires unsent at"
            f" {expires.strftime('%Y-%m-%d %H:%M UTC')}.",
        ]
    )


def parse_draft(comment: IssueComment) -> Optional[Draft]:
    match = _MARKER_RE.search(comment.body or "")
    if match is None:
        return None
    kind, state, key = match.groups()
    try:
        return Draft(comment, kind, DraftState(state), key)
    except ValueError:
        return None


def find_draft(pr: PullRequest, bot_login: str) -> Optional[Draft]:
    """Return the newest draft that kpd itself posted on the PR."""
    newest = None
    for comment in pr.get_issue_comments():
        if comment.user.login != bot_login:
            continue
        draft = parse_draft(comment)
        if draft is not None:
            newest = draft
    return newest


def set_draft_state(draft: Draft, state: DraftState, status: str) -> None:
    """Record a review outcome in the draft's marker and headline."""
    lines = draft.comment.body.split("\n")
    lines[0] = _marker(draft.kind, state, draft.key)
    lines[1] = _status_line(draft.kind, status)
    draft.comment.edit("\n".join(lines))
    draft.state = state


def as_utc(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def review_decision(
    pr: PullRequest, labels: Collection[str], reviewers: Sequence[str], since: datetime
) -> Tuple[Optional[Decision], Optional[str], List[Tuple[str, str]]]:
    """Read the reviewer decision from the PR labels.

    A decision label only counts when one of `reviewers` added it after the
    draft was posted. Returns (decision, reviewer login, ignored labels), where
    ignored labels are (label, login of whoever added it) pairs that the
    caller should remove. A reject outranks an approve.
    """
    present = [l for l in (REVIEW_REJECT_LABEL, REVIEW_APPROVE_LABEL) if l in labels]
    if not present:
        return None, None, []

    added_by = {}
    for event in pr.get_issue_events():
        if event.event == "labeled" and event.label and event.label.name in present:
            added_by[event.label.name] = (event.actor, as_utc(event.created_at))

    allowed = {login.lower() for login in reviewers}
    since = as_utc(since)
    decision, reviewer, ignored = None, None, []
    for label in present:
        actor, when = added_by.get(label, (None, None))
        login = actor.login if actor else "unknown"
        if actor is None or login.lower() not in allowed or when < since:
            ignored.append((label, login))
        elif decision is None:
            decision = (
                Decision.REJECT if label == REVIEW_REJECT_LABEL else Decision.APPROVE
            )
            reviewer = login
    return decision, reviewer, ignored
