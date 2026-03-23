"""Tests for US-009: Graceful Shutdown."""

import os
import tempfile
import threading
import time
import unittest
from typing import Any
from unittest.mock import MagicMock

from web_automation_engine.engine import WebAutomationEngine
from web_automation_engine.session import Session, SessionState


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------

def make_mock_driver() -> MagicMock:
    """Return a mock WebDriver that tracks quit() calls."""
    driver = MagicMock()
    driver.quit = MagicMock()
    return driver


def make_engine(pool_size: int = 2, **kwargs: Any) -> WebAutomationEngine:
    """Return an engine with mock drivers (no real browser required)."""
    drivers: list[MagicMock] = []

    def factory(session: Session) -> MagicMock:
        d = make_mock_driver()
        drivers.append(d)
        return d

    engine = WebAutomationEngine(
        pool_size=pool_size,
        driver_factory=factory,
        **kwargs,
    )
    engine._test_drivers = drivers  # type: ignore[attr-defined]
    return engine


# ---------------------------------------------------------------------------
# 1. shutdown() stops accepting new tasks
# ---------------------------------------------------------------------------

class TestShutdownStopsNewTasks(unittest.TestCase):
    def test_run_raises_after_shutdown(self) -> None:
        engine = make_engine(pool_size=1)
        engine.register_task("noop", lambda d: None)
        engine.shutdown(wait=False)
        with self.assertRaises(RuntimeError):
            engine.run("noop")

    def test_run_does_not_raise_before_shutdown(self) -> None:
        engine = make_engine(pool_size=1)
        engine.register_task("noop", lambda d: None)
        result = engine.run("noop")
        result.result(timeout=1.0)
        engine.shutdown(wait=True)

    def test_shutdown_sets_internal_flag(self) -> None:
        engine = make_engine(pool_size=1)
        self.assertFalse(engine._shutdown)
        engine.shutdown(wait=False)
        self.assertTrue(engine._shutdown)

    def test_second_shutdown_does_not_raise(self) -> None:
        engine = make_engine(pool_size=1)
        engine.shutdown(wait=False)
        engine.shutdown(wait=False)  # should be a no-op


# ---------------------------------------------------------------------------
# 2. wait=True waits for active tasks to complete
# ---------------------------------------------------------------------------

class TestShutdownWaitTrue(unittest.TestCase):
    def test_wait_true_waits_for_active_task(self) -> None:
        engine = make_engine(pool_size=1)
        task_started = threading.Event()
        task_proceed = threading.Event()
        completed_before_shutdown: list[bool] = []

        def slow_task(driver: Any) -> str:
            task_started.set()
            task_proceed.wait(timeout=5.0)
            return "done"

        engine.register_task("slow", slow_task)
        result = engine.run("slow")
        task_started.wait(timeout=2.0)

        # Allow task to complete, then call shutdown(wait=True) in thread
        shutdown_done = threading.Event()

        def _shutdown() -> None:
            task_proceed.set()  # let task finish
            engine.shutdown(wait=True)
            shutdown_done.set()

        t = threading.Thread(target=_shutdown, daemon=True)
        t.start()
        shutdown_done.wait(timeout=5.0)

        self.assertTrue(result.done())
        self.assertEqual(result.result(), "done")

    def test_wait_true_all_sessions_removed_after_shutdown(self) -> None:
        engine = make_engine(pool_size=2)
        engine.shutdown(wait=True)
        # All sessions should be gone
        self.assertEqual(len(engine.get_sessions()), 0)

    def test_wait_true_completes_within_10s_no_active_tasks(self) -> None:
        engine = make_engine(pool_size=5)
        start = time.monotonic()
        engine.shutdown(wait=True)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 10.0)

    def test_wait_true_completes_within_10s_with_slow_tasks(self) -> None:
        engine = make_engine(pool_size=2)
        proceed = threading.Event()

        def slow(driver: Any) -> None:
            proceed.wait(timeout=11.0)

        engine.register_task("slow", slow)
        engine.run("slow")

        start = time.monotonic()
        # Let the slow task run for 0.2s then release and call shutdown
        time.sleep(0.05)
        proceed.set()
        engine.shutdown(wait=True)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 10.0)


# ---------------------------------------------------------------------------
# 3. wait=False closes sessions immediately
# ---------------------------------------------------------------------------

class TestShutdownWaitFalse(unittest.TestCase):
    def test_wait_false_does_not_block_on_active_task(self) -> None:
        engine = make_engine(pool_size=1)
        task_started = threading.Event()

        def forever(driver: Any) -> None:
            task_started.set()
            time.sleep(10.0)  # would block forever with wait=True

        engine.register_task("forever", forever)
        engine.run("forever")
        task_started.wait(timeout=2.0)

        start = time.monotonic()
        engine.shutdown(wait=False)
        elapsed = time.monotonic() - start
        # Should return immediately (well under 2s)
        self.assertLess(elapsed, 2.0)

    def test_wait_false_removes_all_sessions(self) -> None:
        engine = make_engine(pool_size=3)
        engine.shutdown(wait=False)
        self.assertEqual(len(engine.get_sessions()), 0)

    def test_wait_false_completes_within_10s(self) -> None:
        engine = make_engine(pool_size=10)
        start = time.monotonic()
        engine.shutdown(wait=False)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 10.0)


# ---------------------------------------------------------------------------
# 4. All browser processes are terminated
# ---------------------------------------------------------------------------

class TestShutdownTerminatesBrowsers(unittest.TestCase):
    def test_all_drivers_quit_on_shutdown(self) -> None:
        engine = make_engine(pool_size=3)
        drivers = engine._test_drivers  # type: ignore[attr-defined]
        self.assertEqual(len(drivers), 3)
        engine.shutdown(wait=True)
        for d in drivers:
            d.quit.assert_called_once()

    def test_driver_quit_called_wait_false(self) -> None:
        engine = make_engine(pool_size=2)
        drivers = engine._test_drivers  # type: ignore[attr-defined]
        engine.shutdown(wait=False)
        for d in drivers:
            d.quit.assert_called_once()

    def test_shutdown_tolerates_driver_quit_error(self) -> None:
        def factory(session: Session) -> MagicMock:
            d = MagicMock()
            d.quit.side_effect = Exception("driver already dead")
            return d

        engine = WebAutomationEngine(pool_size=2, driver_factory=factory)
        # Should not raise even when driver.quit() fails
        engine.shutdown(wait=True)
        self.assertEqual(len(engine.get_sessions()), 0)


# ---------------------------------------------------------------------------
# 5. All temp profile directories are deleted
# ---------------------------------------------------------------------------

class TestShutdownDeletesProfileDirs(unittest.TestCase):
    def test_profile_dirs_deleted_on_shutdown(self) -> None:
        engine = make_engine(pool_size=3)
        with engine._lock:
            profile_dirs = [s.profile_dir for s in engine._sessions.values()]

        # All profile dirs should exist before shutdown
        for d in profile_dirs:
            self.assertTrue(os.path.isdir(d), f"Expected dir to exist: {d}")

        engine.shutdown(wait=True)

        # All profile dirs should be removed after shutdown
        for d in profile_dirs:
            self.assertFalse(os.path.exists(d), f"Expected dir to be removed: {d}")

    def test_profile_dirs_deleted_wait_false(self) -> None:
        engine = make_engine(pool_size=2)
        with engine._lock:
            profile_dirs = [s.profile_dir for s in engine._sessions.values()]

        engine.shutdown(wait=False)

        for d in profile_dirs:
            self.assertFalse(os.path.exists(d), f"Expected dir to be removed: {d}")


# ---------------------------------------------------------------------------
# 6. Background threads are stopped
# ---------------------------------------------------------------------------

class TestShutdownStopsBackgroundThreads(unittest.TestCase):
    def test_stop_event_is_set_after_shutdown(self) -> None:
        engine = make_engine(pool_size=1)
        self.assertFalse(engine._stop_event.is_set())
        engine.shutdown(wait=False)
        self.assertTrue(engine._stop_event.is_set())

    def test_shutdown_with_rotation_interval(self) -> None:
        engine = make_engine(pool_size=1, rotation_interval=60.0)
        start = time.monotonic()
        engine.shutdown(wait=False)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 2.0)
        self.assertTrue(engine._stop_event.is_set())

    def test_shutdown_logs_start_and_complete_events(self) -> None:
        import logging

        messages: list[str] = []

        class Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                messages.append(self.format(record))

        handler = Capture()
        logger = logging.getLogger("test_shutdown_log")
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)

        engine = make_engine(pool_size=1, logger=logger)
        engine.shutdown(wait=True)

        events = " ".join(messages)
        self.assertIn("engine_shutdown_start", events)
        self.assertIn("engine_shutdown_complete", events)


if __name__ == "__main__":
    unittest.main()
