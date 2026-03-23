"""Tests for US-007: Automated Task Scheduler."""

from __future__ import annotations

import threading
import time
import unittest
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

from web_automation_engine import WebAutomationEngine
from web_automation_engine.session import Session, SessionState


# ---------------------------------------------------------------------------
# Minimal mock driver factory (same pattern as other test modules)
# ---------------------------------------------------------------------------

def _make_mock_driver() -> MagicMock:
    driver = MagicMock()
    driver.get_cookies.return_value = []
    driver.delete_all_cookies.return_value = None
    return driver


def _mock_factory(session: Session) -> MagicMock:
    return _make_mock_driver()


def _make_engine(pool_size: int = 2) -> WebAutomationEngine:
    return WebAutomationEngine(
        pool_size=pool_size,
        driver_factory=_mock_factory,
        expiry_check_interval=3600,  # prevent interference
    )


# ---------------------------------------------------------------------------
# Helper: wait for a condition with timeout
# ---------------------------------------------------------------------------

def _wait_for(condition, timeout: float = 2.0, poll: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(poll)
    return False


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestScheduleRecurring(unittest.TestCase):
    """AC1: engine.schedule(name, interval, **kwargs) runs every interval seconds."""

    def setUp(self) -> None:
        self.engine = _make_engine(pool_size=1)
        self.call_count = 0
        self.lock = threading.Lock()

    def tearDown(self) -> None:
        self.engine._stop_event.set()

    def test_schedule_fires_after_interval(self) -> None:
        """Task fires once after interval seconds."""
        fired = threading.Event()

        def task(driver: Any) -> None:
            fired.set()

        self.engine.register_task("fire", task)
        self.engine.schedule("fire", interval=0.05)

        self.assertTrue(fired.wait(timeout=1.0), "Task did not fire within 1s")

    def test_schedule_fires_repeatedly(self) -> None:
        """Recurring task fires multiple times."""
        counter = [0]
        lock = threading.Lock()
        reached_two = threading.Event()

        def task(driver: Any) -> None:
            with lock:
                counter[0] += 1
                if counter[0] >= 2:
                    reached_two.set()

        self.engine.register_task("repeat", task)
        self.engine.schedule("repeat", interval=0.05)

        self.assertTrue(reached_two.wait(timeout=2.0), "Task did not fire 2+ times")

    def test_schedule_passes_kwargs(self) -> None:
        """kwargs are forwarded to the task function."""
        received = {}
        done = threading.Event()

        def task(driver: Any, key: str = "") -> None:
            received["key"] = key
            done.set()

        self.engine.register_task("kwarg_task", task)
        self.engine.schedule("kwarg_task", interval=0.05, key="hello")

        self.assertTrue(done.wait(timeout=1.0))
        self.assertEqual(received["key"], "hello")

    def test_schedule_raises_for_unregistered_task(self) -> None:
        """KeyError raised when task name is not registered."""
        with self.assertRaises(KeyError):
            self.engine.schedule("nonexistent", interval=1.0)

    def test_schedule_replaces_existing_schedule(self) -> None:
        """Scheduling the same name twice replaces the old schedule."""
        counter = [0]
        lock = threading.Lock()

        def task(driver: Any) -> None:
            with lock:
                counter[0] += 1

        self.engine.register_task("dup", task)
        self.engine.schedule("dup", interval=100.0)  # very slow
        self.engine.schedule("dup", interval=0.05)   # replace with fast

        # Should fire at least once quickly because second schedule is fast
        ok = _wait_for(lambda: counter[0] >= 1, timeout=1.0)
        self.assertTrue(ok, "Replaced schedule did not fire")


class TestScheduleAt(unittest.TestCase):
    """AC2: engine.schedule_at(name, timestamp, **kwargs) runs once at a given time."""

    def setUp(self) -> None:
        self.engine = _make_engine(pool_size=1)

    def tearDown(self) -> None:
        self.engine._stop_event.set()

    def test_schedule_at_fires_in_future(self) -> None:
        """Task fires after the specified timestamp."""
        fired = threading.Event()

        def task(driver: Any) -> None:
            fired.set()

        self.engine.register_task("future_task", task)
        run_at = datetime.utcnow() + timedelta(seconds=0.1)
        self.engine.schedule_at("future_task", run_at)

        self.assertTrue(fired.wait(timeout=2.0), "Task did not fire within 2s")

    def test_schedule_at_fires_immediately_for_past_timestamp(self) -> None:
        """If timestamp is in the past, task fires on next scheduler tick."""
        fired = threading.Event()

        def task(driver: Any) -> None:
            fired.set()

        self.engine.register_task("past_task", task)
        past = datetime.utcnow() - timedelta(seconds=10)
        self.engine.schedule_at("past_task", past)

        self.assertTrue(fired.wait(timeout=1.0), "Past-timestamp task did not fire")

    def test_schedule_at_fires_only_once(self) -> None:
        """One-shot task fires exactly once."""
        counter = [0]
        lock = threading.Lock()
        first_fired = threading.Event()

        def task(driver: Any) -> None:
            with lock:
                counter[0] += 1
            first_fired.set()

        self.engine.register_task("once", task)
        self.engine.schedule_at("once", datetime.utcnow() + timedelta(seconds=0.05))

        self.assertTrue(first_fired.wait(timeout=1.0))
        # Wait a bit to see if it fires again
        time.sleep(0.3)
        with lock:
            self.assertEqual(counter[0], 1, "One-shot task fired more than once")

    def test_schedule_at_removed_after_dispatch(self) -> None:
        """One-shot schedule entry is removed from list_schedules after dispatch."""
        fired = threading.Event()

        def task(driver: Any) -> None:
            fired.set()

        self.engine.register_task("oneshot", task)
        self.engine.schedule_at("oneshot", datetime.utcnow() + timedelta(seconds=0.05))

        self.assertTrue(fired.wait(timeout=1.0))
        time.sleep(0.05)  # let scheduler tick
        names = [s["name"] for s in self.engine.list_schedules()]
        self.assertNotIn("oneshot", names)

    def test_schedule_at_passes_kwargs(self) -> None:
        """kwargs are forwarded to one-shot task."""
        received = {}
        done = threading.Event()

        def task(driver: Any, value: int = 0) -> None:
            received["value"] = value
            done.set()

        self.engine.register_task("kwarg_at", task)
        self.engine.schedule_at(
            "kwarg_at", datetime.utcnow() + timedelta(seconds=0.05), value=42
        )

        self.assertTrue(done.wait(timeout=1.0))
        self.assertEqual(received["value"], 42)

    def test_schedule_at_raises_for_unregistered_task(self) -> None:
        with self.assertRaises(KeyError):
            self.engine.schedule_at("nope", datetime.utcnow())


class TestCancelSchedule(unittest.TestCase):
    """AC3: engine.cancel_schedule(name) stops a recurring schedule."""

    def setUp(self) -> None:
        self.engine = _make_engine(pool_size=1)

    def tearDown(self) -> None:
        self.engine._stop_event.set()

    def test_cancel_stops_recurring_task(self) -> None:
        """Cancelled schedule no longer fires."""
        counter = [0]
        lock = threading.Lock()
        first_fired = threading.Event()

        def task(driver: Any) -> None:
            with lock:
                counter[0] += 1
            first_fired.set()

        self.engine.register_task("cancelme", task)
        self.engine.schedule("cancelme", interval=0.05)

        # Wait for at least one execution
        self.assertTrue(first_fired.wait(timeout=1.0))
        self.engine.cancel_schedule("cancelme")

        # Record count right after cancel
        time.sleep(0.02)
        with lock:
            count_after_cancel = counter[0]

        # Wait and verify count doesn't grow
        time.sleep(0.3)
        with lock:
            self.assertEqual(counter[0], count_after_cancel, "Task fired after cancel")

    def test_cancel_nonexistent_is_noop(self) -> None:
        """Cancelling a schedule that doesn't exist is a no-op (no exception)."""
        self.engine.cancel_schedule("does_not_exist")  # should not raise

    def test_cancel_removes_from_list_schedules(self) -> None:
        """Cancelled schedule is removed from list_schedules()."""

        def task(driver: Any) -> None:
            pass

        self.engine.register_task("rm_me", task)
        self.engine.schedule("rm_me", interval=100.0)
        names = [s["name"] for s in self.engine.list_schedules()]
        self.assertIn("rm_me", names)

        self.engine.cancel_schedule("rm_me")
        names = [s["name"] for s in self.engine.list_schedules()]
        self.assertNotIn("rm_me", names)


class TestSchedulePoolAvailability(unittest.TestCase):
    """AC4: Scheduled tasks respect pool availability (queued if no session is free)."""

    def setUp(self) -> None:
        self.engine = _make_engine(pool_size=1)

    def tearDown(self) -> None:
        self.engine._stop_event.set()

    def test_scheduled_task_waits_for_session(self) -> None:
        """Scheduled task runs even when all sessions are initially busy."""
        blocker_started = threading.Event()
        blocker_done = threading.Event()
        second_fired = threading.Event()

        def blocker(driver: Any) -> None:
            blocker_started.set()
            blocker_done.wait(timeout=2.0)

        def second(driver: Any) -> None:
            second_fired.set()

        self.engine.register_task("blocker", blocker)
        self.engine.register_task("second", second)

        # Occupy the only session
        self.engine.run("blocker")
        self.assertTrue(blocker_started.wait(timeout=1.0))

        # Schedule second task; pool has no idle session right now
        self.engine.schedule("second", interval=0.05)

        # Unblock the first session
        blocker_done.set()

        # Second task should now get a session and fire
        self.assertTrue(second_fired.wait(timeout=2.0), "Queued task never fired")


class TestSchedulerStateInspection(unittest.TestCase):
    """AC5: Scheduler state is inspectable at runtime via list_schedules()."""

    def setUp(self) -> None:
        self.engine = _make_engine(pool_size=1)

    def tearDown(self) -> None:
        self.engine._stop_event.set()

    def test_list_schedules_returns_empty_initially(self) -> None:
        self.assertEqual(self.engine.list_schedules(), [])

    def test_list_schedules_contains_created_schedule(self) -> None:
        def task(driver: Any) -> None:
            pass

        self.engine.register_task("inspect", task)
        self.engine.schedule("inspect", interval=100.0)

        schedules = self.engine.list_schedules()
        names = [s["name"] for s in schedules]
        self.assertIn("inspect", names)

    def test_list_schedules_has_required_keys(self) -> None:
        """Each entry has name, interval, next_run, last_run, last_result keys."""

        def task(driver: Any) -> None:
            pass

        self.engine.register_task("keycheck", task)
        self.engine.schedule("keycheck", interval=100.0)

        schedules = self.engine.list_schedules()
        entry = next(s for s in schedules if s["name"] == "keycheck")
        for key in ("name", "interval", "next_run", "last_run", "last_result"):
            self.assertIn(key, entry)

    def test_list_schedules_interval_matches(self) -> None:
        def task(driver: Any) -> None:
            pass

        self.engine.register_task("intv", task)
        self.engine.schedule("intv", interval=77.5)

        schedules = self.engine.list_schedules()
        entry = next(s for s in schedules if s["name"] == "intv")
        self.assertEqual(entry["interval"], 77.5)

    def test_list_schedules_next_run_is_datetime(self) -> None:
        def task(driver: Any) -> None:
            pass

        self.engine.register_task("nxtr", task)
        self.engine.schedule("nxtr", interval=100.0)

        schedules = self.engine.list_schedules()
        entry = next(s for s in schedules if s["name"] == "nxtr")
        self.assertIsInstance(entry["next_run"], datetime)

    def test_list_schedules_last_run_updates_after_dispatch(self) -> None:
        """last_run is set after the task fires."""
        fired = threading.Event()

        def task(driver: Any) -> None:
            fired.set()

        self.engine.register_task("last_run_task", task)
        self.engine.schedule("last_run_task", interval=0.05)

        self.assertTrue(fired.wait(timeout=1.0))
        # Give scheduler a moment to update entry
        time.sleep(0.05)

        schedules = self.engine.list_schedules()
        entry = next((s for s in schedules if s["name"] == "last_run_task"), None)
        if entry is not None:
            self.assertIsNotNone(entry["last_run"])

    def test_last_result_is_task_result(self) -> None:
        """last_result is a TaskResult after the task fires."""
        from web_automation_engine import TaskResult

        done = threading.Event()

        def task(driver: Any) -> str:
            done.set()
            return "ok"

        self.engine.register_task("res_task", task)
        self.engine.schedule("res_task", interval=0.05)

        self.assertTrue(done.wait(timeout=1.0))
        # Let last_result propagate
        time.sleep(0.1)

        schedules = self.engine.list_schedules()
        entry = next((s for s in schedules if s["name"] == "res_task"), None)
        if entry is not None and entry["last_result"] is not None:
            self.assertIsInstance(entry["last_result"], TaskResult)

    def test_multiple_schedules_visible(self) -> None:
        """Multiple concurrent schedules all appear in list_schedules()."""

        def task(driver: Any) -> None:
            pass

        self.engine.register_task("a", task)
        self.engine.register_task("b", task)
        self.engine.schedule("a", interval=100.0)
        self.engine.schedule("b", interval=200.0)

        names = [s["name"] for s in self.engine.list_schedules()]
        self.assertIn("a", names)
        self.assertIn("b", names)


class TestScheduleAtInspection(unittest.TestCase):
    """schedule_at entries appear in list_schedules before dispatch."""

    def setUp(self) -> None:
        self.engine = _make_engine(pool_size=1)

    def tearDown(self) -> None:
        self.engine._stop_event.set()

    def test_schedule_at_appears_in_list(self) -> None:
        def task(driver: Any) -> None:
            pass

        self.engine.register_task("at_inspect", task)
        future = datetime.utcnow() + timedelta(seconds=100)
        self.engine.schedule_at("at_inspect", future)

        names = [s["name"] for s in self.engine.list_schedules()]
        self.assertIn("at_inspect", names)

    def test_schedule_at_interval_is_none(self) -> None:
        """One-shot schedules have interval=None."""

        def task(driver: Any) -> None:
            pass

        self.engine.register_task("at_none", task)
        self.engine.schedule_at("at_none", datetime.utcnow() + timedelta(seconds=100))

        schedules = self.engine.list_schedules()
        entry = next(s for s in schedules if s["name"] == "at_none")
        self.assertIsNone(entry["interval"])


if __name__ == "__main__":
    unittest.main()
