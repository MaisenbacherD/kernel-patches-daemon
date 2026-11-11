# pyre-unsafe

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from aioresponses import aioresponses

from kernel_patches_daemon import branch_worker
from kernel_patches_daemon.branch_worker import BranchWorker
from kernel_patches_daemon.config import EmailConfig
from kernel_patches_daemon.github_logs import (
    LinuxBlockGithubLogExtractor,
    LogFetchError,
)
from kernel_patches_daemon.status import Status

from .test_github_logs import MockWorkflowJob

FAIL_LABEL = "V1-ci-fail"


class TestEvaluateCiResult(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.extractor = MagicMock()
        self.extractor.extract_failed_logs = AsyncMock(return_value=["log"])
        self.extractor.generate_inline_email_text.return_value = "Failed: loop/006"
        self.worker = SimpleNamespace(
            email=EmailConfig.from_json({"host": "smtp.example.com", "from": "ci"}),
            log_extractor=self.extractor,
            repo=None,
        )
        self.pr = MagicMock(labels=[])
        self.series = MagicMock(version=1)
        self.send_email = AsyncMock(return_value=True)
        for name, mock in (
            ("send_email", self.send_email),
            ("get_ci_email_subject", AsyncMock(return_value="subject")),
            ("build_email_body_context", MagicMock()),
            ("furnish_ci_email_body", MagicMock(return_value="body")),
            ("bump_email_status_counters", MagicMock()),
        ):
            patcher = patch.object(branch_worker, name, mock)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def evaluate(self) -> None:
        await BranchWorker.evaluate_ci_result(
            self.worker, Status.FAILURE, self.series, self.pr, []
        )

    async def test_label_added_after_email_sent(self) -> None:
        await self.evaluate()
        self.send_email.assert_awaited_once()
        self.pr.add_to_labels.assert_called_once_with(FAIL_LABEL)

    async def test_no_label_when_email_fails(self) -> None:
        self.send_email.return_value = False
        await self.evaluate()
        self.send_email.assert_awaited_once()
        self.pr.add_to_labels.assert_not_called()

    async def test_no_label_when_logs_unavailable(self) -> None:
        for error in (
            LogFetchError("HTTP 404"),
            aiohttp.ClientConnectionError("reset"),
            TimeoutError(),
        ):
            with self.subTest(error=error):
                self.pr.reset_mock()
                self.extractor.extract_failed_logs.side_effect = error
                await self.evaluate()
                self.send_email.assert_not_awaited()
                self.pr.add_to_labels.assert_not_called()

    async def test_label_added_when_nothing_to_report(self) -> None:
        self.extractor.generate_inline_email_text.return_value = None
        await self.evaluate()
        self.send_email.assert_not_awaited()
        self.pr.add_to_labels.assert_called_once_with(FAIL_LABEL)

    async def test_success_not_reported_by_default(self) -> None:
        await BranchWorker.evaluate_ci_result(
            self.worker, Status.SUCCESS, self.series, self.pr, []
        )
        self.send_email.assert_not_awaited()
        self.pr.add_to_labels.assert_called_once_with("V1-ci-pass")

    async def test_already_labelled_result_is_skipped(self) -> None:
        self.pr.labels = [SimpleNamespace(name=FAIL_LABEL)]
        await self.evaluate()
        self.extractor.extract_failed_logs.assert_not_awaited()
        self.pr.add_to_labels.assert_not_called()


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
