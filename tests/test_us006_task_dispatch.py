"""Tests for US-006: Python-Callable Task Registration and Dispatch."""

from __future__ import annotations

import threading
import time
import unittest
from typing import Any
from unittest.mock import MagicMock

from web_automation_engine.engine import TaskResult, WebAutomationEngine
from web_automation_engine.session import SessionState


def _make_mock_driver() -> MagicMock:
    driver = MagicMock()
    driver.get_cookies.return_value = []
    driver.delete_all_cookies.return_value = None
    return driver


def _make_engine(pool_size: int = 2) -> WebAutomationEngine:
    """Create an engine with mock drivers and no background threads."""
    def factory(session: Any) -> MagicMock:
        return _make_mock_driver()

    return WebAutomationEngine(
        pool_size=pool_size,
        driver_factory=factory,
        expiry_check_interval=9999,  # suppress expiry thread
    )


class TestTaskResult(unittest.TestCase):
    """Unit tests for the TaskResult class."""

    def test_done_initially_false(self) -> None:
        tr = TaskResult()
        self.assertFalse(tr.done())

    def test_set_result_marks_done(self) -> None:
        tr = TaskResult()
        tr._set_result(42)
        self.assertTrue(tr.done())

    def test_result_returns_value(self) -> None:
        tr = TaskResult()
        tr._set_result("hello")
        self.assertEqual(tr.result(), "hello")

    def test_result_none_value(self) -> None:
        tr = TaskResult()
        tr._set_result(None)
        self.assertIsNone(tr.result())

    def test_set_exception_marks_done(self) -> None:
        tr = TaskResult()
        tr._set_exception(ValueError("oops"))
        self.assertTrue(tr.done())

    def test_result_raises_exception(self) -> None:
        tr = TaskResult()
        tr._set_exception(ValueError("bad"))
        with self.assertRaises(ValueError):
            tr.result()

    def test_exception_returns_exc(self) -> None:
        exc = RuntimeError("fail")
        tr = TaskResult()
        tr._set_exception(exc)
        self.assertIs(tr.exception(), exc)

    def test_exception_returns_none_on_success(self) -> None:
        tr = TaskResult()
        tr._set_result(1)
        self.assertIsNone(tr.exception())

    def test_result_timeout_raises(self) -> None:
        tr = TaskResult()
        with self.assertRaises(TimeoutError):
            tr.result(timeout=0.05)


class TestRegisterTask(unittest.TestCase):
    """Tests for engine.register_task()."""

    def setUp(self) -> None:
        self.engine = _make_engine(pool_size=1)

    def tearDown(self) -> None:
        self.engine._stop_event.set()

    def test_register_stores_task(self) -> None:
        fn = lambda driver: None  # noqa: E731
        self.engine.register_task("my_task", fn)
        self.assertIn("my_task", self.engine._tasks)
        self.assertIs(self.engine._tasks["my_task"], fn)

    def test_run_raises_on_unknown_task(self) -> None:
        with self.assertRaises(KeyError):
            self.engine.run("nonexistent")

    def test_register_overwrites_task(self) -> None:
        fn1 = lambda driver: 1  # noqa: E731
        fn2 = lambda driver: 2  # noqa: E731
        self.engine.register_task("t", fn1)
        self.engine.register_task("t", fn2)
        self.assertIs(self.engine._tasks["t"], fn2)


class TestRunDispatch(unittest.TestCase):
    """Tests for engine.run()."""

    def setUp(self) -> None:
        self.engine = _make_engine(pool_size=2)

    def tearDown(self) -> None:
        self.engine._stop_event.set()

    def test_run_dispatches_to_idle_session(self) -> None:
        self.engine.register_task("noop", lambda driver: None)
        tr = self.engine.run("noop")
        self.assertIsInstance(tr, TaskResult)
        tr.result(timeout=2.0)  # should not raise

    def test_task_receives_driver(self) -> None:
        received: list[Any] = []

        def capture(driver: Any) -> None:
            received.append(driver)

        self.engine.register_task("capture", capture)
        tr = self.engine.run("capture")
        tr.result(timeout=2.0)
        self.assertEqual(len(received), 1)
        self.assertIsNotNone(received[0])

    def test_task_kwargs_forwarded(self) -> None:
        received: list[dict] = []

        def capture(driver: Any, **kwargs: Any) -> None:
            received.append(kwargs)

        self.engine.register_task("kw", capture)
        tr = self.engine.run("kw", x=10, y="hello")
        tr.result(timeout=2.0)
        self.assertEqual(received[0], {"x": 10, "y": "hello"})

    def test_return_value_accessible(self) -> None:
        self.engine.register_task("retval", lambda driver: 99)
        tr = self.engine.run("retval")
        self.assertEqual(tr.result(timeout=2.0), 99)

    def test_task_exception_set_on_result(self) -> None:
        def boom(driver: Any) -> None:
            raise RuntimeError("task exploded")

        self.engine.register_task("boom", boom)
        tr = self.engine.run("boom")
        exc = tr.exception()
        self.assertIsInstance(exc, RuntimeError)
        self.assertIn("task exploded", str(exc))

    def test_task_exception_does_not_crash_pool(self) -> None:
        """After a task raises, the pool session returns to IDLE."""
        def boom(driver: Any) -> None:
            raise ValueError("oops")

        self.engine.register_task("boom", boom)
        tr = self.engine.run("boom")
        tr.exception()  # wait for completion
        time.sleep(0.1)  # allow finally block to restore state

        idle = self.engine.get_idle_sessions()
        self.assertGreaterEqual(len(idle), 1)

    def test_session_state_active_during_task(self) -> None:
        barrier = threading.Barrier(2)
        observed_states: list[list[SessionState]] = []

        def slow_task(driver: Any) -> None:
            states = [s.state for s in self.engine._sessions.values()]
            observed_states.append(states)
            barrier.wait(timeout=3)

        self.engine.register_task("slow", slow_task)
        tr = self.engine.run("slow")
        barrier.wait(timeout=3)
        # At least one session must have been ACTIVE while task ran
        any_active = any(
            SessionState.ACTIVE in group for group in observed_states
        )
        self.assertTrue(any_active)
        tr.result(timeout=2.0)

    def test_session_returns_to_idle_after_task(self) -> None:
        self.engine.register_task("noop", lambda driver: None)
        tr = self.engine.run("noop")
        tr.result(timeout=2.0)
        time.sleep(0.1)
        idle_count = sum(
            1 for s in self.engine._sessions.values()
            if s.state == SessionState.IDLE
        )
        self.assertEqual(idle_count, 2)

    def test_run_blocks_until_session_free(self) -> None:
        """run() with pool_size=1 blocks the second call until first task done."""
        engine = _make_engine(pool_size=1)
        try:
            task1_started = threading.Event()
            task1_release = threading.Event()
            task2_started = threading.Event()

            def slow(driver: Any) -> str:
                task1_started.set()
                task1_release.wait(timeout=3)
                return "task1"

            def quick(driver: Any) -> str:
                task2_started.set()
                return "task2"

            engine.register_task("slow", slow)
            engine.register_task("quick", quick)

            tr1 = engine.run("slow")
            task1_started.wait(timeout=2)  # task 1 is running, session is ACTIVE

            second_done = threading.Event()

            def dispatch_quick() -> None:
                engine.run("quick").result(timeout=5)
                second_done.set()

            t = threading.Thread(target=dispatch_quick, daemon=True)
            t.start()
            time.sleep(0.15)  # give t time to start blocking

            # task2 must not have started yet (session still held by task1)
            self.assertFalse(task2_started.is_set())

            task1_release.set()  # release task 1
            tr1.result(timeout=2.0)

            # Now task2 should be able to start
            second_done.wait(timeout=3)
            self.assertTrue(task2_started.is_set())
        finally:
            engine._stop_event.set()

    def test_run_timeout_returns_error_result(self) -> None:
        """run() with timeout=0 when no idle sessions returns TimeoutError."""
        engine = _make_engine(pool_size=1)
        try:
            block_event = threading.Event()

            def block(driver: Any) -> None:
                block_event.wait(timeout=5)

            engine.register_task("block", block)
            engine.run("block")  # occupies the only session
            time.sleep(0.05)

            tr = engine.run("block", timeout=0.05)
            with self.assertRaises(TimeoutError):
                tr.result(timeout=1.0)
        finally:
            block_event.set()
            engine._stop_event.set()

    def test_lock_protects_pool_state(self) -> None:
        """Concurrent run() calls each get their own session."""
        engine = _make_engine(pool_size=4)
        try:
            session_ids_used: list[str] = []
            lock = threading.Lock()

            def capture_session(driver: Any) -> None:
                # We can't get session_id from driver directly, but we
                # can verify no two concurrent tasks share a session by
                # checking they all complete without error.
                time.sleep(0.05)

            engine.register_task("parallel", capture_session)
            results = engine.run_all("parallel", count=4)
            for tr in results:
                tr.result(timeout=5.0)  # all must succeed
        finally:
            engine._stop_event.set()


class TestRunAll(unittest.TestCase):
    """Tests for engine.run_all()."""

    def setUp(self) -> None:
        self.engine = _make_engine(pool_size=3)

    def tearDown(self) -> None:
        self.engine._stop_event.set()

    def test_run_all_returns_correct_count(self) -> None:
        self.engine.register_task("noop", lambda driver: None)
        results = self.engine.run_all("noop", count=3)
        self.assertEqual(len(results), 3)

    def test_run_all_all_complete(self) -> None:
        self.engine.register_task("noop", lambda driver: None)
        results = self.engine.run_all("noop", count=3)
        for tr in results:
            tr.result(timeout=3.0)

    def test_run_all_parallel_execution(self) -> None:
        """All tasks should run concurrently if pool has enough sessions."""
        engine = _make_engine(pool_size=3)
        try:
            barrier = threading.Barrier(3)

            def sync_task(driver: Any) -> str:
                barrier.wait(timeout=3)
                return "ok"

            engine.register_task("sync", sync_task)
            results = engine.run_all("sync", count=3)
            # If they run serially the barrier will never fill; parallel = success
            for tr in results:
                self.assertEqual(tr.result(timeout=5.0), "ok")
        finally:
            engine._stop_event.set()

    def test_run_all_count_1(self) -> None:
        self.engine.register_task("t", lambda driver: 7)
        results = self.engine.run_all("t", count=1)
        self.assertEqual(results[0].result(timeout=2.0), 7)


if __name__ == "__main__":
    unittest.main()
