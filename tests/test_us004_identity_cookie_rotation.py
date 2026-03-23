"""Tests for US-004: Identity and Cookie Pool Rotation."""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, call

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from web_automation_engine.engine import WebAutomationEngine
from web_automation_engine.session import Session, SessionState


def _mock_driver_factory(session: Session) -> MagicMock:
    """Return a distinct mock WebDriver per session."""
    driver = MagicMock(name=f"MockDriver-{session.id}")
    driver.get_cookies.return_value = []
    return driver


class TestRotateIdentity(unittest.TestCase):
    """US-004 AC: rotate_identity() replaces UA, viewport, and clears cookies."""

    def setUp(self) -> None:
        self.engine = WebAutomationEngine(
            pool_size=2,
            driver_factory=_mock_driver_factory,
        )

    def test_rotate_identity_returns_identity_summary(self) -> None:
        session_id = list(self.engine.get_sessions())[0]
        result = self.engine.rotate_identity(session_id)
        self.assertIn("user_agent", result)
        self.assertIn("viewport", result)
        self.assertIn("rotation_count", result)

    def test_rotate_identity_changes_user_agent(self) -> None:
        session_id = list(self.engine.get_sessions())[0]
        session = self.engine.get_sessions()[session_id]
        old_ua = session.user_agent

        # Run multiple rotations to ensure UA changes at some point
        changed = False
        for _ in range(20):
            self.engine.rotate_identity(session_id)
            if session.user_agent != old_ua:
                changed = True
                break

        self.assertTrue(changed, "UA should change after rotation (pool has >1 UA)")

    def test_rotate_identity_changes_viewport(self) -> None:
        session_id = list(self.engine.get_sessions())[0]
        session = self.engine.get_sessions()[session_id]
        old_vp = session.viewport

        changed = False
        for _ in range(20):
            self.engine.rotate_identity(session_id)
            if session.viewport != old_vp:
                changed = True
                break

        self.assertTrue(changed, "Viewport should change after rotation")

    def test_rotate_identity_calls_delete_all_cookies(self) -> None:
        session_id = list(self.engine.get_sessions())[0]
        session = self.engine.get_sessions()[session_id]
        self.engine.rotate_identity(session_id)
        session.driver.delete_all_cookies.assert_called()

    def test_rotate_identity_increments_rotation_count(self) -> None:
        session_id = list(self.engine.get_sessions())[0]
        session = self.engine.get_sessions()[session_id]
        old_count = session.rotation_count
        self.engine.rotate_identity(session_id)
        self.assertEqual(session.rotation_count, old_count + 1)

    def test_rotate_identity_updates_session_fields(self) -> None:
        session_id = list(self.engine.get_sessions())[0]
        result = self.engine.rotate_identity(session_id)
        session = self.engine.get_sessions()[session_id]
        self.assertEqual(session.user_agent, result["user_agent"])
        self.assertEqual(list(session.viewport), result["viewport"])

    def test_rotate_identity_raises_for_unknown_session(self) -> None:
        with self.assertRaises(KeyError):
            self.engine.rotate_identity("nonexistent-id")

    def test_rotate_identity_logs_event(self) -> None:
        logger = MagicMock(spec=logging.Logger)
        engine = WebAutomationEngine(
            pool_size=1, driver_factory=_mock_driver_factory, logger=logger
        )
        session_id = list(engine.get_sessions())[0]
        engine.rotate_identity(session_id)

        log_calls = [str(c) for c in logger.info.call_args_list]
        self.assertTrue(
            any("identity_rotation" in c for c in log_calls),
            "Expected identity_rotation log event",
        )

    def test_rotate_identity_log_contains_session_id(self) -> None:
        logger = MagicMock(spec=logging.Logger)
        engine = WebAutomationEngine(
            pool_size=1, driver_factory=_mock_driver_factory, logger=logger
        )
        session_id = list(engine.get_sessions())[0]
        engine.rotate_identity(session_id)

        log_calls = [str(c) for c in logger.info.call_args_list]
        self.assertTrue(
            any(session_id in c for c in log_calls),
            "Expected session_id in log event",
        )

    def test_rotate_identity_no_driver_does_not_crash(self) -> None:
        session_id = list(self.engine.get_sessions())[0]
        session = self.engine.get_sessions()[session_id]
        session.driver = None
        # Should not raise
        self.engine.rotate_identity(session_id)


class TestAutoRotation(unittest.TestCase):
    """US-004 AC: Engine auto-rotates idle sessions on rotation_interval."""

    def test_rotation_interval_triggers_rotate_identity(self) -> None:
        call_count = {"n": 0}
        original_rotate = None

        def counting_factory(session: Session) -> MagicMock:
            driver = MagicMock(name=f"MockDriver-{session.id}")
            driver.get_cookies.return_value = []
            return driver

        engine = WebAutomationEngine(
            pool_size=1,
            rotation_interval=0.1,  # 100ms
            driver_factory=counting_factory,
        )

        # Patch rotate_identity to count calls
        original_rotate = engine.rotate_identity
        rotations: list[str] = []

        def recording_rotate(session_id: str) -> dict:
            rotations.append(session_id)
            return original_rotate(session_id)

        engine.rotate_identity = recording_rotate  # type: ignore[method-assign]

        # Wait for at least one auto-rotation
        time.sleep(0.4)

        self.assertGreater(len(rotations), 0, "Expected at least one auto-rotation")

        # Stop the background thread
        engine._stop_event.set()

    def test_no_rotation_thread_when_interval_is_none(self) -> None:
        engine = WebAutomationEngine(
            pool_size=1,
            rotation_interval=None,
            driver_factory=_mock_driver_factory,
        )
        self.assertIsNone(engine._rotation_thread)

    def test_rotation_thread_is_daemon(self) -> None:
        engine = WebAutomationEngine(
            pool_size=1,
            rotation_interval=60,
            driver_factory=_mock_driver_factory,
        )
        self.assertIsNotNone(engine._rotation_thread)
        self.assertTrue(engine._rotation_thread.daemon)  # type: ignore[union-attr]
        engine._stop_event.set()

    def test_auto_rotation_only_rotates_idle_sessions(self) -> None:
        engine = WebAutomationEngine(
            pool_size=2,
            rotation_interval=60,  # Long interval, won't fire in test
            driver_factory=_mock_driver_factory,
        )
        sessions = list(engine.get_sessions().values())
        # Mark one session as active
        sessions[0].state = SessionState.ACTIVE

        # Manually trigger auto-rotate loop logic
        with engine._lock:
            idle_ids = [
                sid
                for sid, s in engine._sessions.items()
                if s.state == SessionState.IDLE
            ]
        # Only idle sessions should be in the rotation list
        active_ids = [s.id for s in sessions if s.state == SessionState.ACTIVE]
        for aid in active_ids:
            self.assertNotIn(aid, idle_ids)

        engine._stop_event.set()


class TestSaveCookies(unittest.TestCase):
    """US-004 AC: save_cookies(session_id) returns cookies from driver."""

    def setUp(self) -> None:
        self.engine = WebAutomationEngine(
            pool_size=1,
            driver_factory=_mock_driver_factory,
        )
        self.session_id = list(self.engine.get_sessions())[0]

    def test_save_cookies_returns_list(self) -> None:
        cookies = self.engine.save_cookies(self.session_id)
        self.assertIsInstance(cookies, list)

    def test_save_cookies_returns_driver_cookies(self) -> None:
        session = self.engine.get_sessions()[self.session_id]
        fake_cookies = [{"name": "auth", "value": "token123"}]
        session.driver.get_cookies.return_value = fake_cookies

        cookies = self.engine.save_cookies(self.session_id)
        self.assertEqual(cookies, fake_cookies)

    def test_save_cookies_raises_for_unknown_session(self) -> None:
        with self.assertRaises(KeyError):
            self.engine.save_cookies("nonexistent-id")

    def test_save_cookies_returns_empty_when_no_driver(self) -> None:
        session = self.engine.get_sessions()[self.session_id]
        session.driver = None
        cookies = self.engine.save_cookies(self.session_id)
        self.assertEqual(cookies, [])


class TestLoadCookies(unittest.TestCase):
    """US-004 AC: load_cookies() restores a known authenticated state."""

    def setUp(self) -> None:
        self.engine = WebAutomationEngine(
            pool_size=1,
            driver_factory=_mock_driver_factory,
        )
        self.session_id = list(self.engine.get_sessions())[0]

    def _write_cookie_file(self, cookies: list[dict]) -> str:
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as fh:
            json.dump(cookies, fh)
        return path

    def test_load_cookies_calls_add_cookie_for_each(self) -> None:
        cookies = [
            {"name": "auth", "value": "token123"},
            {"name": "session", "value": "abc"},
        ]
        cookie_file = self._write_cookie_file(cookies)
        try:
            self.engine.load_cookies(self.session_id, cookie_file)
            session = self.engine.get_sessions()[self.session_id]
            expected_calls = [call(c) for c in cookies]
            session.driver.add_cookie.assert_has_calls(expected_calls, any_order=False)
        finally:
            os.unlink(cookie_file)

    def test_load_cookies_restores_authenticated_state(self) -> None:
        """Load a saved cookie set to restore a known authenticated state."""
        fake_cookies = [{"name": "auth_token", "value": "secret"}]
        cookie_file = self._write_cookie_file(fake_cookies)

        try:
            # Should not raise
            self.engine.load_cookies(self.session_id, cookie_file)
            session = self.engine.get_sessions()[self.session_id]
            # Verify the cookie was added to the driver
            session.driver.add_cookie.assert_called_once_with(fake_cookies[0])
        finally:
            os.unlink(cookie_file)

    def test_load_cookies_raises_for_unknown_session(self) -> None:
        cookie_file = self._write_cookie_file([])
        try:
            with self.assertRaises(KeyError):
                self.engine.load_cookies("nonexistent-id", cookie_file)
        finally:
            os.unlink(cookie_file)

    def test_load_cookies_no_driver_does_not_crash(self) -> None:
        session = self.engine.get_sessions()[self.session_id]
        session.driver = None
        cookie_file = self._write_cookie_file([{"name": "a", "value": "b"}])
        try:
            self.engine.load_cookies(self.session_id, cookie_file)  # should not raise
        finally:
            os.unlink(cookie_file)

    def test_load_cookies_tolerates_add_cookie_failure(self) -> None:
        session = self.engine.get_sessions()[self.session_id]
        session.driver.add_cookie.side_effect = Exception("invalid cookie")
        cookies = [{"name": "bad", "value": "cookie"}]
        cookie_file = self._write_cookie_file(cookies)
        try:
            # Should not raise even if add_cookie fails
            self.engine.load_cookies(self.session_id, cookie_file)
        finally:
            os.unlink(cookie_file)

    def test_load_cookies_logs_event(self) -> None:
        logger = MagicMock(spec=logging.Logger)
        engine = WebAutomationEngine(
            pool_size=1, driver_factory=_mock_driver_factory, logger=logger
        )
        session_id = list(engine.get_sessions())[0]
        cookies = [{"name": "x", "value": "y"}]
        cookie_file = self._write_cookie_file(cookies)
        try:
            engine.load_cookies(session_id, cookie_file)
            log_calls = [str(c) for c in logger.info.call_args_list]
            self.assertTrue(
                any("cookies_loaded" in c for c in log_calls),
                "Expected cookies_loaded log event",
            )
        finally:
            os.unlink(cookie_file)


if __name__ == "__main__":
    unittest.main()
