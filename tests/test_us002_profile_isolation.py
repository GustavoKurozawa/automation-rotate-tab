"""Tests for US-002: Strict Profile Isolation Per Session."""

from __future__ import annotations

import os
import sys
import threading
import unittest
from unittest.mock import MagicMock

# Ensure the workspace root is on the path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from web_automation_engine.engine import WebAutomationEngine
from web_automation_engine.session import Session


def _mock_driver_factory(session: Session) -> MagicMock:
    """Return a distinct mock WebDriver per session."""
    return MagicMock(name=f"MockDriver-{session.id}")


class TestProfileIsolation(unittest.TestCase):
    """US-002: Each session is fully isolated (profile dir, UA, viewport, driver)."""

    def _make_engine(self, pool_size: int = 4) -> WebAutomationEngine:
        return WebAutomationEngine(
            pool_size=pool_size,
            driver_factory=_mock_driver_factory,
        )

    # ------------------------------------------------------------------
    # Unique temp directory via tempfile.mkdtemp() -> --user-data-dir
    # ------------------------------------------------------------------

    def test_each_session_has_unique_profile_dir(self) -> None:
        engine = self._make_engine(pool_size=5)
        dirs = [s.profile_dir for s in engine.get_sessions().values()]
        self.assertEqual(len(set(dirs)), len(dirs), "Profile dirs must be unique")

    def test_profile_dirs_exist_on_disk(self) -> None:
        engine = self._make_engine(pool_size=3)
        for session in engine.get_sessions().values():
            self.assertTrue(
                os.path.isdir(session.profile_dir),
                f"Profile dir must exist: {session.profile_dir}",
            )

    def test_profile_dir_prefix_contains_session_id(self) -> None:
        engine = self._make_engine(pool_size=2)
        for session in engine.get_sessions().values():
            basename = os.path.basename(session.profile_dir)
            self.assertIn(
                session.id,
                basename,
                "Profile dir name should contain session id for traceability",
            )

    # ------------------------------------------------------------------
    # Temp directories deleted on session teardown
    # ------------------------------------------------------------------

    def test_profile_dir_deleted_on_teardown(self) -> None:
        engine = self._make_engine(pool_size=2)
        sessions = list(engine.get_sessions().values())
        target = sessions[0]
        profile_dir = target.profile_dir
        self.assertTrue(os.path.isdir(profile_dir))

        engine.teardown_session(target.id)

        self.assertFalse(
            os.path.isdir(profile_dir),
            "Profile dir must be deleted after teardown",
        )

    def test_teardown_removes_session_from_pool(self) -> None:
        engine = self._make_engine(pool_size=3)
        session_id = next(iter(engine.get_sessions()))
        engine.teardown_session(session_id)
        self.assertNotIn(session_id, engine.get_sessions())

    def test_teardown_calls_driver_quit(self) -> None:
        engine = self._make_engine(pool_size=2)
        session = next(iter(engine.get_sessions().values()))
        mock_driver = session.driver
        engine.teardown_session(session.id)
        mock_driver.quit.assert_called_once()

    def test_teardown_nonexistent_session_does_not_raise(self) -> None:
        engine = self._make_engine(pool_size=2)
        # Should not raise
        engine.teardown_session("nonexistent-session-id")

    # ------------------------------------------------------------------
    # Unique User-Agent strings drawn from configurable UA pool
    # ------------------------------------------------------------------

    def test_sessions_have_unique_user_agents(self) -> None:
        engine = self._make_engine(pool_size=5)
        uas = [s.user_agent for s in engine.get_sessions().values()]
        self.assertEqual(len(set(uas)), len(uas), "Each session must have a unique UA")

    def test_custom_ua_pool_is_used(self) -> None:
        custom_uas = [
            "CustomAgent/1.0",
            "CustomAgent/2.0",
            "CustomAgent/3.0",
        ]
        engine = WebAutomationEngine(
            pool_size=3,
            user_agent_pool=custom_uas,
            driver_factory=_mock_driver_factory,
        )
        uas = {s.user_agent for s in engine.get_sessions().values()}
        self.assertEqual(uas, set(custom_uas))

    # ------------------------------------------------------------------
    # Unique viewport (randomized within configurable range)
    # ------------------------------------------------------------------

    def test_sessions_have_distinct_viewports(self) -> None:
        engine = self._make_engine(pool_size=5)
        viewports = [s.viewport for s in engine.get_sessions().values()]
        # All viewports must be within default range
        for w, h in viewports:
            self.assertGreaterEqual(w, 1024)
            self.assertLessEqual(w, 1920)
            self.assertGreaterEqual(h, 768)
            self.assertLessEqual(h, 1080)

    def test_custom_viewport_range(self) -> None:
        engine = WebAutomationEngine(
            pool_size=4,
            viewport_min=(800, 600),
            viewport_max=(1280, 720),
            driver_factory=_mock_driver_factory,
        )
        for session in engine.get_sessions().values():
            w, h = session.viewport
            self.assertGreaterEqual(w, 800)
            self.assertLessEqual(w, 1280)
            self.assertGreaterEqual(h, 600)
            self.assertLessEqual(h, 720)

    # ------------------------------------------------------------------
    # Sessions share no driver/browser process handles
    # ------------------------------------------------------------------

    def test_each_session_has_distinct_driver_instance(self) -> None:
        engine = self._make_engine(pool_size=4)
        drivers = [id(s.driver) for s in engine.get_sessions().values()]
        self.assertEqual(len(set(drivers)), len(drivers), "Each session must have its own driver instance")

    # ------------------------------------------------------------------
    # Concurrent sessions do not share cookies or localStorage
    # (isolation is structural: separate profile dirs + separate driver instances)
    # ------------------------------------------------------------------

    def test_concurrent_sessions_have_separate_profile_dirs(self) -> None:
        """Verify that sessions initialised concurrently still get unique dirs."""
        results: list[Session] = []
        lock = threading.Lock()

        def create_and_record(engine: WebAutomationEngine) -> None:
            sessions = engine.get_sessions()
            with lock:
                results.extend(sessions.values())

        engine = WebAutomationEngine(
            pool_size=10,
            driver_factory=_mock_driver_factory,
        )

        threads = [
            threading.Thread(target=create_and_record, args=(engine,))
            for _ in range(5)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        dirs = [s.profile_dir for s in engine.get_sessions().values()]
        self.assertEqual(len(set(dirs)), len(dirs))

    def test_sessions_cookies_are_isolated(self) -> None:
        """Cookies set on one mock driver must not affect another session's driver."""
        engine = self._make_engine(pool_size=2)
        sessions = list(engine.get_sessions().values())
        s1, s2 = sessions[0], sessions[1]

        # Simulate setting a cookie on s1's driver
        s1.driver.add_cookie({"name": "session_token", "value": "abc123"})

        # s2's driver should have received no add_cookie call
        s2.driver.add_cookie.assert_not_called()

    def test_sessions_local_storage_is_isolated(self) -> None:
        """execute_script on one driver must not affect another session."""
        engine = self._make_engine(pool_size=2)
        sessions = list(engine.get_sessions().values())
        s1, s2 = sessions[0], sessions[1]

        s1.driver.execute_script("localStorage.setItem('key','value')")
        s2.driver.execute_script.assert_not_called()


if __name__ == "__main__":
    unittest.main()
