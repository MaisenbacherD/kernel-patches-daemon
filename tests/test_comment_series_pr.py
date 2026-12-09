# pyre-unsafe

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from kernel_patches_daemon.branch_worker import BranchWorker, MERGE_CONFLICT_LABEL
from kernel_patches_daemon.report_review import (
    REVIEW_APPROVE_LABEL,
    REVIEW_PENDING_LABEL,
)


class TestCommentSeriesPrLabels(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.worker = BranchWorker.__new__(BranchWorker)
        self.worker.repo_branch = "for-next"
        self.pr = MagicMock(state="open")
        self.worker._guess_pr = AsyncMock(return_value=self.pr)
        self.series = MagicMock(subject="ublk: x", version=2)
        self.series.visible_tags = AsyncMock(return_value={"V2", "new"})

    def give_labels(self, *names: str) -> None:
        labels = [SimpleNamespace(name=name) for name in names]
        self.pr.labels = labels
        self.pr.get_labels.return_value = labels

    async def test_review_and_status_labels_survive_relabelling(self) -> None:
        self.give_labels(
            "V2",
            "new",
            "for-next",
            MERGE_CONFLICT_LABEL,
            "unrelated",
            REVIEW_PENDING_LABEL,
            REVIEW_APPROVE_LABEL,
            "V2-ci-fail",
        )
        await self.worker._comment_series_pr(
            self.series, "series/1=>for-next", has_merge_conflict=True
        )
        [labels] = [set(call.args) for call in self.pr.set_labels.call_args_list]
        self.assertEqual(
            labels,
            {
                "V2",
                "new",
                "for-next",
                MERGE_CONFLICT_LABEL,
                REVIEW_PENDING_LABEL,
                REVIEW_APPROVE_LABEL,
                "V2-ci-fail",
            },
        )
