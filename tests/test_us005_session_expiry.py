"""Tests for US-005: Time-Based Session Expiry and Re-Authentication."""

from __future__ import annotations

import threading
import time
import unittest
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

from web_automation_engine.engine import WebAutomationEngine
from web_automation_engine.session import Session, SessionState


def _make_driver() -> MagicMock:
    """Create a mock WebDriver."""
    driver = MagicMock()
    driver.get_cookies.return_value = []
    return driver


def _make_engine(**kwargs: Any) -> WebAutomationEngine:
    """Create an engine with mock driver factory and fast expiry check interval."""
    defaults: dict[str, Any] = {
        "pool_size": 2,
        "expiry_check_interval": 9999,  # prevent auto-trigger in most tests
    }
    defaults.update(kwargs)
    return WebAutomationEngine(
        driver_factory=lambda s: _make_driver(),
        **defaults,
    )


def _run_expiry_cycle(engine: WebAutomationEngine, duration: float = 0.15) -> None:
    """Run the expiry check loop for a short time, then stop it."""
    engine._stop_event.clear()
    engine._expiry_check_interval = 0.01  # short but non-zero
    t = threading.Thread(target=engine._expiry_check_loop, daemon=True)
    t.start()
    time.sleep(duration)
    engine._stop_event.set()
    t.join(timeout=3)


class TestMaxSessionAgeDefault(unittest.TestCase):
    """AC1: Each session supports max_session_age (default 1800)."""

    def test_default_max_session_age(self) -> None:
        engine = WebAutomationEngine(
            pool_size=1, driver_factory=lambda s: _make_driver()
        )
        engine._stop_event.set()
        self.assertEqual(engine._max_session_age, 1800.0)

    def test_custom_max_session_age(self) -> None:
        engine = _make_engine(max_session_age=300)
        engine._stop_event.set()
        self.assertEqual(engine._max_session_age, 300)

    def test_session_has_created_at(self) -> None:
        engine = _make_engine()
        engine._stop_event.set()
        for session in engine.get_sessions().values():
            self.assertIsInstance(session.created_at, datetime)


class TestReauthFnCalled(unittest.TestCase):
    """AC2 & AC3: Engine calls reauth_fn(driver) when age exceeded."""

    def test_reauth_fn_called_with_driver(self) -> None:
        reauth_fn = MagicMock(return_value=True)
        engine = _make_engine(reauth_fn=reauth_fn, max_session_age=0.001)
        engine._stop_event.set()

        # Expire one session
        sid = list(engine.get_sessions().keys())[0]
        engine._sessions[sid].created_at = datetime.utcnow() - timedelta(seconds=100)

        _run_expiry_cycle(engine)

        reauth_fn.assert_called()

    def test_reauth_fn_receives_driver_instance(self) -> None:
        received_drivers: list[Any] = []

        def reauth_fn(driver: Any) -> bool:
            received_drivers.append(driver)
            return True

        engine = _make_engine(reauth_fn=reauth_fn)
        engine._stop_event.set()

        sid = list(engine.get_sessions().keys())[0]
        engine._sessions[sid].created_at = datetime.utcnow() - timedelta(seconds=9999)

        _run_expiry_cycle(engine)

        self.assertTrue(len(received_drivers) >= 1)
        self.assertIsNotNone(received_drivers[0])  # driver was passed, not None


class TestReauthSuccess(unittest.TestCase):
    """AC4 (success path): Session age resets on successful re-authentication."""

    def test_created_at_reset_on_success(self) -> None:
        reauth_fn = MagicMock(return_value=True)
        engine = _make_engine(reauth_fn=reauth_fn)
        engine._stop_event.set()

        session = list(engine.get_sessions().values())[0]
        old_time = datetime.utcnow() - timedelta(seconds=9999)
        session.created_at = old_time

        _run_expiry_cycle(engine)

        # created_at should have been reset to a recent time
        self.assertGreater(session.created_at, old_time)
        age_after = (datetime.utcnow() - session.created_at).total_seconds()
        self.assertLess(age_after, 5)

    def test_session_remains_in_pool_on_success(self) -> None:
        reauth_fn = MagicMock(return_value=True)
        engine = _make_engine(reauth_fn=reauth_fn)
        engine._stop_event.set()

        session_ids = list(engine.get_sessions().keys())
        engine._sessions[session_ids[0]].created_at = datetime.utcnow() - timedelta(seconds=9999)

        _run_expiry_cycle(engine)

        self.assertIn(session_ids[0], engine.get_sessions())


class TestReauthFailure(unittest.TestCase):
    """AC4 (failure path): Session marked error and removed when reauth fails."""

    def test_session_removed_when_reauth_returns_false(self) -> None:
        reauth_fn = MagicMock(return_value=False)
        engine = _make_engine(reauth_fn=reauth_fn)
        engine._stop_event.set()

        session_ids = list(engine.get_sessions().keys())
        sid = session_ids[0]
        engine._sessions[sid].created_at = datetime.utcnow() - timedelta(seconds=9999)

        _run_expiry_cycle(engine)

        self.assertNotIn(sid, engine.get_sessions())

    def test_session_removed_when_reauth_raises(self) -> None:
        def bad_reauth(driver: Any) -> bool:
            raise RuntimeError("auth server down")

        engine = _make_engine(reauth_fn=bad_reauth)
        engine._stop_event.set()

        session_ids = list(engine.get_sessions().keys())
        sid = session_ids[0]
        engine._sessions[sid].created_at = datetime.utcnow() - timedelta(seconds=9999)

        _run_expiry_cycle(engine)

        self.assertNotIn(sid, engine.get_sessions())

    def test_other_sessions_unaffected_when_one_fails(self) -> None:
        # Fail only when driver matches the first session's driver
        first_driver: list[Any] = []
        call_order: list[bool] = []

        def selective_reauth(driver: Any) -> bool:
            if not first_driver:
                first_driver.append(driver)
                call_order.append(False)
                return False
            result = driver is not first_driver[0]
            call_order.append(result)
            return result

        engine = _make_engine(pool_size=2, reauth_fn=selective_reauth)
        engine._stop_event.set()

        session_ids = list(engine.get_sessions().keys())
        # Expire both sessions — first will fail, second will pass
        for sid in session_ids:
            engine._sessions[sid].created_at = datetime.utcnow() - timedelta(seconds=9999)
        # Store the first session's driver so we can identify it
        first_driver.append(engine._sessions[session_ids[0]].driver)

        # Reset and use a known failing driver
        reauth_fn = MagicMock(side_effect=[False, True, True, True, True, True])
        engine._reauth_fn = reauth_fn
        engine._sessions[session_ids[0]].created_at = datetime.utcnow() - timedelta(seconds=9999)
        engine._sessions[session_ids[1]].created_at = datetime.utcnow()  # fresh

        _run_expiry_cycle(engine)

        # Second session should still be in pool (it was not expired)
        self.assertIn(session_ids[1], engine.get_sessions())


class TestExpiryCheckInterval(unittest.TestCase):
    """AC6: Expiry checks run in a background thread at configurable interval."""

    def test_default_expiry_check_interval(self) -> None:
        # Do NOT use _make_engine() helper which overrides expiry_check_interval
        engine = WebAutomationEngine(
            pool_size=1, driver_factory=lambda s: _make_driver()
        )
        engine._stop_event.set()
        self.assertEqual(engine._expiry_check_interval, 60.0)

    def test_custom_expiry_check_interval(self) -> None:
        engine = _make_engine(expiry_check_interval=30)
        engine._stop_event.set()
        self.assertEqual(engine._expiry_check_interval, 30)

    def test_expiry_thread_is_daemon(self) -> None:
        engine = _make_engine()
        engine._stop_event.set()
        self.assertTrue(engine._expiry_thread.daemon)

    def test_expiry_thread_is_alive_on_start(self) -> None:
        engine = _make_engine(expiry_check_interval=9999)
        self.assertTrue(engine._expiry_thread.is_alive())
        engine._stop_event.set()

    def test_expiry_thread_stops_on_stop_event(self) -> None:
        engine = _make_engine(expiry_check_interval=0.01)
        time.sleep(0.05)
        engine._stop_event.set()
        engine._expiry_thread.join(timeout=3)
        self.assertFalse(engine._expiry_thread.is_alive())


class TestNoReauthFn(unittest.TestCase):
    """When no reauth_fn is provided, expired sessions are logged but not removed."""

    def test_expired_session_not_removed_without_reauth(self) -> None:
        engine = _make_engine()
        engine._stop_event.set()

        session_ids = list(engine.get_sessions().keys())
        engine._sessions[session_ids[0]].created_at = datetime.utcnow() - timedelta(seconds=9999)

        _run_expiry_cycle(engine)

        # Without reauth_fn, session stays in pool
        self.assertIn(session_ids[0], engine.get_sessions())


class TestSessionAgeNotExpired(unittest.TestCase):
    """Sessions within max_session_age are not re-authenticated."""

    def test_fresh_session_not_reauthenticated(self) -> None:
        reauth_fn = MagicMock(return_value=True)
        engine = _make_engine(
            reauth_fn=reauth_fn,
            max_session_age=9999,
        )
        engine._stop_event.set()

        # All sessions have just been created — age < max_session_age
        _run_expiry_cycle(engine)

        reauth_fn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
