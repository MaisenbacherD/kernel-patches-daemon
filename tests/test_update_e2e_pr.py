# pyre-unsafe

import unittest
from unittest.mock import MagicMock

from kernel_patches_daemon.branch_worker import BranchWorker

TITLE = "[test] for-next_test"
HEAD = "for-next_test"
BASE = "for-next_base"


class TestUpdateE2ePr(unittest.TestCase):
    def setUp(self) -> None:
        self.worker = BranchWorker.__new__(BranchWorker)
        self.worker.repo = MagicMock()
        self.worker.repo_branch = "for-next"
        self.worker.upstream_sha = "abc"
        self.worker.prs = {}
        self.worker.all_prs = {}

    def open_pr(self) -> MagicMock:
        pr = MagicMock(state="open", title=TITLE)
        pr.head.ref, pr.base.ref = HEAD, BASE
        return pr

    def test_own_pr_is_reused(self) -> None:
        pr = self.open_pr()
        self.worker.prs[TITLE] = pr
        self.assertIs(self.worker._update_e2e_pr(TITLE, BASE, HEAD, True), pr)
        self.worker.repo.create_pull.assert_not_called()
        pr.create_issue_comment.assert_called_once()

    def test_pr_from_other_user_is_reused(self) -> None:
        pr = self.open_pr()
        self.worker.all_prs = {HEAD: {BASE: [pr]}}
        self.assertIs(self.worker._update_e2e_pr(TITLE, BASE, HEAD, False), pr)
        self.worker.repo.create_pull.assert_not_called()

    def test_pr_created_when_none_is_open(self) -> None:
        self.worker.all_prs = {HEAD: {"other_base": [self.open_pr()]}}
        new_pr = self.open_pr()
        self.worker.repo.create_pull.return_value = new_pr
        self.assertIs(self.worker._update_e2e_pr(TITLE, BASE, HEAD, False), new_pr)
        self.worker.repo.create_pull.assert_called_once()
