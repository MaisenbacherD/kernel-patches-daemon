# pyre-unsafe

import asyncio
import logging
import unittest
from types import SimpleNamespace
from typing import List
from unittest.mock import AsyncMock, patch

from kernel_patches_daemon import daemon
from kernel_patches_daemon.config import DaemonConfig, InvalidConfig
from kernel_patches_daemon.daemon import KernelPatchesWorker


class TestDaemonConfig(unittest.TestCase):
    def test_defaults_keep_previous_behaviour(self) -> None:
        self.assertEqual(
            DaemonConfig.from_json({}),
            DaemonConfig(max_concurrent_restarts=1, loop_delay=60, restart_delay=60),
        )

    def test_restart_delay_defaults_to_loop_delay(self) -> None:
        self.assertEqual(DaemonConfig.from_json({"loop_delay": 30}).restart_delay, 30)

    def test_values(self) -> None:
        config = DaemonConfig.from_json(
            {"max_concurrent_restarts": 5, "loop_delay": 30, "restart_delay": 300}
        )
        self.assertEqual(
            config,
            DaemonConfig(max_concurrent_restarts=5, loop_delay=30, restart_delay=300),
        )

    def test_invalid_values(self) -> None:
        for key, value in (
            ("max_concurrent_restarts", -1),
            ("loop_delay", "60"),
            ("restart_delay", True),
        ):
            with self.subTest(key=key), self.assertRaises(InvalidConfig):
                DaemonConfig.from_json({key: value})


class TestWorkerRestarts(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        # tests/__init__.py disables logging; these tests check the log.
        logging.disable(logging.NOTSET)
        self.addCleanup(logging.disable, logging.CRITICAL)

    async def drive(self, outcomes: List, max_restarts: int):
        """Run the worker loop over `outcomes` of run_once (None or an
        exception). Return the worker, the sleeps it did, and the exception
        it gave up with, if any."""
        worker = KernelPatchesWorker.__new__(KernelPatchesWorker)
        worker.max_concurrent_restarts = max_restarts
        worker.loop_delay = 60
        worker.restart_delay = 300
        worker.run_once = AsyncMock(side_effect=outcomes)
        delays: List[int] = []

        async def fake_sleep(delay: int) -> None:
            delays.append(delay)
            if worker.run_once.await_count == len(outcomes):
                raise asyncio.CancelledError

        error = None
        # Replace only daemon.py's view of asyncio; patching asyncio.sleep
        # itself would also hit the test's own event loop.
        fake_asyncio = SimpleNamespace(sleep=fake_sleep)
        with patch.object(daemon, "asyncio", fake_asyncio):
            try:
                await worker.run()
            except asyncio.CancelledError:
                pass
            except RuntimeError as e:
                error = e
        return worker, delays, error

    async def test_restart_delay_after_failure_loop_delay_after_success(
        self,
    ) -> None:
        outcomes = [RuntimeError("504"), None, RuntimeError("503"), None]
        with self.assertLogs(daemon.logger, "ERROR"):
            _, delays, error = await self.drive(outcomes, max_restarts=1)
        self.assertEqual(delays, [300, 60, 300, 60])
        self.assertIsNone(error)

    async def test_gives_up_after_max_failures_in_a_row(self) -> None:
        outcomes = [RuntimeError("a"), RuntimeError("b"), RuntimeError("c"), None]
        with self.assertLogs(daemon.logger, "ERROR") as logs:
            worker, delays, error = await self.drive(outcomes, max_restarts=2)
        self.assertEqual(delays, [300, 300])
        self.assertEqual(worker.run_once.await_count, 3)
        self.assertEqual(str(error), "c")
        self.assertIn("crashed 3 times in a row, giving up", logs.output[-1])
