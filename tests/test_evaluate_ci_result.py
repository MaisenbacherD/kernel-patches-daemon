# pyre-unsafe

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from aioresponses import aioresponses

from kernel_patches_daemon import branch_worker
from kernel_patches_daemon.branch_worker import BranchWorker
from kernel_patches_daemon.config import EmailConfig, InvalidConfig
from kernel_patches_daemon.github_logs import (
    LinuxBlockGithubLogExtractor,
    LogFetchError,
)
from kernel_patches_daemon.report_review import (
    REVIEW_APPROVE_LABEL,
    REVIEW_PENDING_LABEL,
    REVIEW_REJECT_LABEL,
)
from kernel_patches_daemon.status import Status

from .test_github_logs import MockWorkflowJob

BOT = "kpd-bot[bot]"
REVIEWER = "Reviewer1"
FAIL_LABEL = "V1-ci-fail"
PASS_LABEL = "V1-ci-pass"


def now() -> datetime:
    return datetime.now(timezone.utc)


class FakeComment:
    def __init__(self, login: str, body: str, created_at: datetime) -> None:
        self.user = SimpleNamespace(login=login)
        self.body = body
        self.created_at = created_at

    def edit(self, body: str) -> None:
        self.body = body


class FakePR:
    """In-memory stand-in for the parts of a PullRequest kpd touches."""

    def __init__(self, head_sha: str = "sha1") -> None:
        self.head = SimpleNamespace(sha=head_sha)
        self.html_url = "https://github.com/org/repo/pull/1"
        self.number = 1
        self.label_names: List[str] = []
        self.comments: List[FakeComment] = []
        self.events: List[SimpleNamespace] = []

    def __str__(self) -> str:
        return "PR#1"

    @property
    def labels(self):
        return [SimpleNamespace(name=name) for name in self.label_names]

    def add_to_labels(self, label: str, actor: str = BOT, when=None) -> None:
        if label not in self.label_names:
            self.label_names.append(label)
        self.events.append(
            SimpleNamespace(
                event="labeled",
                label=SimpleNamespace(name=label),
                actor=SimpleNamespace(login=actor),
                created_at=when or now(),
            )
        )

    def remove_from_labels(self, label: str) -> None:
        self.label_names.remove(label)

    def get_issue_comments(self):
        return list(self.comments)

    def get_issue_events(self):
        return list(self.events)

    def create_issue_comment(self, body: str) -> None:
        self.comments.append(FakeComment(BOT, body, now()))

    def drafts(self) -> List[FakeComment]:
        return [c for c in self.comments if "kpd-report-draft" in c.body]


def make_worker(email: EmailConfig, extractor) -> BranchWorker:
    worker = BranchWorker.__new__(BranchWorker)
    worker.email = email
    worker.log_extractor = extractor
    worker.repo = None
    worker.repo_branch = "master"
    worker.user_login = BOT
    return worker


class EvaluateCase(unittest.IsolatedAsyncioTestCase):
    email_json: Dict = {}

    def setUp(self) -> None:
        self.extractor = MagicMock()
        self.extractor.extract_failed_logs = AsyncMock(return_value=["log"])
        self.extractor.generate_inline_email_text.return_value = "Failed: loop/006"
        self.email = EmailConfig.from_json(
            {"host": "smtp.example.com", "from": "ci", "to": ["list@example.com"]}
            | self.email_json
        )
        self.worker = make_worker(self.email, self.extractor)
        self.pr = FakePR()
        self.series = MagicMock(version=1, submitter_email="dev@example.com")
        self.send_email = AsyncMock(return_value=True)
        for name, mock in (
            ("send_email", self.send_email),
            ("get_ci_email_subject", AsyncMock(return_value="Re: [PATCH] x")),
            ("build_email_body_context", MagicMock()),
            ("furnish_ci_email_body", MagicMock(return_value="mail body")),
            ("bump_email_status_counters", MagicMock()),
        ):
            patcher = patch.object(branch_worker, name, mock)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def evaluate(self, status: Status = Status.FAILURE, jobs=None) -> None:
        jobs = jobs if jobs is not None else [SimpleNamespace(id=11)]
        await self.worker.evaluate_ci_result(status, self.series, self.pr, jobs)


class TestEvaluateCiResult(EvaluateCase):
    async def test_label_added_after_email_sent(self) -> None:
        await self.evaluate()
        self.send_email.assert_awaited_once()
        self.assertIn(FAIL_LABEL, self.pr.label_names)

    async def test_no_label_when_email_fails(self) -> None:
        self.send_email.return_value = False
        await self.evaluate()
        self.send_email.assert_awaited_once()
        self.assertNotIn(FAIL_LABEL, self.pr.label_names)

    async def test_no_label_when_logs_unavailable(self) -> None:
        for error in (
            LogFetchError("HTTP 404"),
            aiohttp.ClientConnectionError("reset"),
            TimeoutError(),
        ):
            with self.subTest(error=error):
                self.extractor.extract_failed_logs.side_effect = error
                await self.evaluate()
                self.send_email.assert_not_awaited()
                self.assertNotIn(FAIL_LABEL, self.pr.label_names)

    async def test_label_added_when_nothing_to_report(self) -> None:
        self.extractor.generate_inline_email_text.return_value = None
        await self.evaluate()
        self.send_email.assert_not_awaited()
        self.assertIn(FAIL_LABEL, self.pr.label_names)

    async def test_success_not_reported_by_default(self) -> None:
        await self.evaluate(Status.SUCCESS)
        self.send_email.assert_not_awaited()
        self.assertIn(PASS_LABEL, self.pr.label_names)

    async def test_already_labelled_result_is_skipped(self) -> None:
        self.pr.label_names.append(FAIL_LABEL)
        await self.evaluate()
        self.extractor.extract_failed_logs.assert_not_awaited()
        self.send_email.assert_not_awaited()

    async def test_merge_conflict_not_reported_by_default(self) -> None:
        await self.evaluate(Status.CONFLICT, jobs=[])
        self.send_email.assert_not_awaited()
        self.assertIn(FAIL_LABEL, self.pr.label_names)


class TestMergeConflictReport(EvaluateCase):
    email_json = {"report_merge_conflict": True}

    async def test_merge_conflict_reported_when_enabled(self) -> None:
        await self.evaluate(Status.CONFLICT, jobs=[])
        self.send_email.assert_awaited_once()
        self.extractor.extract_failed_logs.assert_not_awaited()
        self.assertIn(FAIL_LABEL, self.pr.label_names)


class TestReportReview(EvaluateCase):
    email_json = {
        "review_required": True,
        "reviewers": [REVIEWER],
        "report_merge_conflict": True,
        "review_notify": ["reviewer@example.com"],
    }

    async def post_draft(self) -> FakeComment:
        await self.evaluate()
        [draft] = self.pr.drafts()
        self.send_email.reset_mock()
        return draft

    async def test_failure_is_held_as_draft(self) -> None:
        draft = await self.post_draft()
        self.assertIn("state=pending", draft.body)
        self.assertIn("To: list@example.com", draft.body)
        self.assertIn("mail body", draft.body)
        self.assertIn(f"@{REVIEWER}", draft.body)
        self.assertEqual(self.pr.label_names, [REVIEW_PENDING_LABEL])

    async def test_new_draft_notifies_reviewers_only(self) -> None:
        await self.evaluate()
        [call] = self.send_email.await_args_list
        notify_config, _, subject, _ = call.args
        self.assertEqual(notify_config.smtp_to, ["reviewer@example.com"])
        self.assertEqual(notify_config.smtp_cc, [])
        self.assertTrue(subject.startswith("[kpd review]"))

    async def test_waiting_draft_sends_nothing(self) -> None:
        await self.post_draft()
        await self.evaluate()
        self.send_email.assert_not_awaited()
        self.assertEqual(len(self.pr.drafts()), 1)
        self.assertEqual(self.pr.label_names, [REVIEW_PENDING_LABEL])

    async def test_approve_sends_report(self) -> None:
        draft = await self.post_draft()
        self.pr.add_to_labels(REVIEW_APPROVE_LABEL, actor=REVIEWER.lower())
        await self.evaluate()
        [call] = self.send_email.await_args_list
        self.assertIs(call.args[0], self.email)
        self.assertIn("state=sent", draft.body)
        self.assertEqual(self.pr.label_names, [FAIL_LABEL])

    async def test_approve_retries_when_send_fails(self) -> None:
        draft = await self.post_draft()
        self.pr.add_to_labels(REVIEW_APPROVE_LABEL, actor=REVIEWER)
        self.send_email.return_value = False
        await self.evaluate()
        self.assertIn("state=pending", draft.body)
        self.assertNotIn(FAIL_LABEL, self.pr.label_names)
        self.send_email.return_value = True
        await self.evaluate()
        self.assertIn("state=sent", draft.body)
        self.assertEqual(self.pr.label_names, [FAIL_LABEL])

    async def test_reject_drops_report(self) -> None:
        draft = await self.post_draft()
        self.pr.add_to_labels(REVIEW_REJECT_LABEL, actor=REVIEWER)
        await self.evaluate()
        self.send_email.assert_not_awaited()
        self.assertIn("state=rejected", draft.body)
        self.assertEqual(self.pr.label_names, [FAIL_LABEL])

    async def test_reject_outranks_approve(self) -> None:
        draft = await self.post_draft()
        self.pr.add_to_labels(REVIEW_APPROVE_LABEL, actor=REVIEWER)
        self.pr.add_to_labels(REVIEW_REJECT_LABEL, actor=REVIEWER)
        await self.evaluate()
        self.send_email.assert_not_awaited()
        self.assertIn("state=rejected", draft.body)

    async def test_label_from_non_reviewer_is_ignored(self) -> None:
        draft = await self.post_draft()
        self.pr.add_to_labels(REVIEW_APPROVE_LABEL, actor="someone-else")
        await self.evaluate()
        self.send_email.assert_not_awaited()
        self.assertIn("state=pending", draft.body)
        self.assertEqual(self.pr.label_names, [REVIEW_PENDING_LABEL])
        self.assertIn("someone-else", self.pr.comments[-1].body)

    async def test_label_added_before_draft_is_ignored(self) -> None:
        draft = await self.post_draft()
        self.pr.add_to_labels(
            REVIEW_APPROVE_LABEL, actor=REVIEWER, when=now() - timedelta(days=1)
        )
        await self.evaluate()
        self.send_email.assert_not_awaited()
        self.assertIn("state=pending", draft.body)

    async def test_unreviewed_draft_expires_unsent(self) -> None:
        draft = await self.post_draft()
        draft.created_at = now() - timedelta(days=7, minutes=1)
        await self.evaluate()
        self.send_email.assert_not_awaited()
        self.assertIn("state=expired", draft.body)
        self.assertEqual(self.pr.label_names, [FAIL_LABEL])

    async def test_new_run_starts_new_draft(self) -> None:
        old = await self.post_draft()
        self.pr.add_to_labels(REVIEW_APPROVE_LABEL, actor=REVIEWER)
        await self.evaluate(jobs=[SimpleNamespace(id=12)])
        self.assertIn("state=superseded", old.body)
        new = self.pr.drafts()[-1]
        self.assertIsNot(new, old)
        self.assertIn("state=pending", new.body)
        self.assertIn("key=sha1:12", new.body)
        self.assertEqual(self.pr.label_names, [REVIEW_PENDING_LABEL])
        self.send_email.assert_awaited_once()  # reviewer notification only

    async def test_passing_result_supersedes_draft(self) -> None:
        draft = await self.post_draft()
        await self.evaluate(Status.SUCCESS)
        self.assertIn("state=superseded", draft.body)
        self.assertEqual(self.pr.label_names, [PASS_LABEL])

    async def test_closed_pr_supersedes_draft(self) -> None:
        draft = await self.post_draft()
        self.worker.supersede_report_draft(self.pr, "superseded, the PR was closed")
        self.assertIn("state=superseded", draft.body)
        self.assertIn("the PR was closed", draft.body)
        self.assertEqual(self.pr.label_names, [])

    async def test_sent_draft_is_not_sent_again(self) -> None:
        draft = await self.post_draft()
        draft.body = draft.body.replace("state=pending", "state=sent")
        await self.evaluate()
        self.send_email.assert_not_awaited()
        self.assertEqual(self.pr.label_names, [FAIL_LABEL])

    async def test_draft_from_other_user_is_ignored(self) -> None:
        draft = await self.post_draft()
        draft.user.login = "someone-else"
        await self.evaluate()
        self.assertEqual(len(self.pr.drafts()), 2)

    async def test_no_draft_while_logs_unavailable(self) -> None:
        self.extractor.extract_failed_logs.side_effect = LogFetchError("HTTP 404")
        await self.evaluate()
        self.assertEqual(self.pr.drafts(), [])
        self.assertEqual(self.pr.label_names, [])

    async def test_merge_conflict_is_reviewed(self) -> None:
        await self.evaluate(Status.CONFLICT, jobs=[])
        [draft] = self.pr.drafts()
        self.assertIn("kind=merge-conflict", draft.body)

    async def test_success_is_not_reviewed(self) -> None:
        self.email.report_success = True
        await self.evaluate(Status.SUCCESS)
        self.assertEqual(self.pr.drafts(), [])
        self.assertIn(PASS_LABEL, self.pr.label_names)


class TestReviewConfig(unittest.TestCase):
    base = {"host": "smtp.example.com", "from": "ci"}

    def test_defaults(self) -> None:
        email = EmailConfig.from_json(self.base)
        self.assertFalse(email.review_required)
        self.assertFalse(email.report_merge_conflict)
        self.assertEqual(email.review_timeout_days, 7)
        self.assertEqual(email.review_kinds, ["test-failure", "merge-conflict"])

    def test_review_requires_reviewers(self) -> None:
        with self.assertRaises(InvalidConfig):
            EmailConfig.from_json(self.base | {"review_required": True})

    def test_unknown_review_kind(self) -> None:
        with self.assertRaises(InvalidConfig):
            EmailConfig.from_json(
                self.base | {"reviewers": ["a"], "review_kinds": ["build"]}
            )


class TestLinuxBlockGithubLogs(unittest.IsolatedAsyncioTestCase):
    def job(self) -> MockWorkflowJob:
        return MockWorkflowJob(
            "build-and-test-kernel", "failure", "job1.com", "https://job1.com"
        )

    async def extract(self):
        extractor = LinuxBlockGithubLogExtractor("unused")
        extractor._session = aiohttp.ClientSession()
        try:
            return await extractor.extract_failed_logs([self.job()])
        finally:
            await extractor._session.close()

    @aioresponses()
    async def test_failed_download_raises(self, mocked: aioresponses) -> None:
        mocked.get("job1.com", status=404)
        with self.assertRaises(LogFetchError):
            await self.extract()

    @aioresponses()
    async def test_successful_download_returns_log(self, mocked: aioresponses) -> None:
        mocked.get("job1.com", status=200, body="KPD: blktests completed")
        logs = await self.extract()
        self.assertEqual([log.log for log in logs], ["KPD: blktests completed"])
