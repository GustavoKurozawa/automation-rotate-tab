"""Tests for US-001: Browser Session Pool Initialization."""

import os
import sys
import unittest
from unittest.mock import MagicMock

# Ensure the workspace root is on the path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from web_automation_engine.engine import MAX_POOL_SIZE, WebAutomationEngine
from web_automation_engine.session import Session, SessionState


def _mock_driver_factory(session: Session) -> MagicMock:
    """Return a mock WebDriver instead of launching a real browser."""
    return MagicMock(name=f"MockDriver-{session.id}")


class TestSessionPoolInitialization(unittest.TestCase):
    """US-001: Engine initializes a configurable pool of browser sessions."""

    def _make_engine(self, pool_size: int = 3) -> WebAutomationEngine:
        return WebAutomationEngine(
            pool_size=pool_size,
            driver_factory=_mock_driver_factory,
        )

    # ------------------------------------------------------------------
    # Acceptance criterion: default pool_size=10, max 100
    # ------------------------------------------------------------------

    def test_default_pool_size(self) -> None:
        engine = WebAutomationEngine(driver_factory=_mock_driver_factory)
        self.assertEqual(engine.pool_size, 10)

    def test_custom_pool_size(self) -> None:
        engine = self._make_engine(pool_size=5)
        self.assertEqual(engine.pool_size, 5)
        self.assertEqual(len(engine.get_sessions()), 5)

    def test_max_pool_size_is_100(self) -> None:
        self.assertEqual(MAX_POOL_SIZE, 100)

    def test_pool_size_above_max_raises(self) -> None:
        with self.assertRaises(ValueError):
            WebAutomationEngine(pool_size=101, driver_factory=_mock_driver_factory)

    def test_pool_size_zero_raises(self) -> None:
        with self.assertRaises(ValueError):
            WebAutomationEngine(pool_size=0, driver_factory=_mock_driver_factory)

    # ------------------------------------------------------------------
    # Acceptance criterion: unique temp profile directories
    # ------------------------------------------------------------------

    def test_each_session_has_unique_profile_dir(self) -> None:
        engine = self._make_engine(pool_size=5)
        dirs = [s.profile_dir for s in engine.get_sessions().values()]
        # All profile dirs must be distinct
        self.assertEqual(len(set(dirs)), len(dirs))
        # All profile dirs must actually exist
        for d in dirs:
            self.assertTrue(os.path.isdir(d), f"Profile dir missing: {d}")

    # ------------------------------------------------------------------
    # Acceptance criterion: session states tracked in pool
    # ------------------------------------------------------------------

    def test_sessions_start_in_idle_state(self) -> None:
        engine = self._make_engine(pool_size=4)
        for session in engine.get_sessions().values():
            self.assertEqual(session.state, SessionState.IDLE)

    def test_all_state_values_defined(self) -> None:
        states = {s.value for s in SessionState}
        self.assertIn("idle", states)
        self.assertIn("active", states)
        self.assertIn("rotating", states)
        self.assertIn("error", states)

    # ------------------------------------------------------------------
    # Acceptance criterion: Session dataclass fields
    # ------------------------------------------------------------------

    def test_session_dataclass_fields(self) -> None:
        engine = self._make_engine(pool_size=1)
        session = next(iter(engine.get_sessions().values()))
        # All required fields must be present and non-null (except optionals)
        self.assertIsNotNone(session.id)
        self.assertIsNotNone(session.driver)
        self.assertIsNotNone(session.user_agent)
        self.assertIsNotNone(session.viewport)
        self.assertIsNotNone(session.state)
        self.assertIsNotNone(session.created_at)
        self.assertIsNone(session.task_start_at)  # not started yet
        self.assertEqual(session.rotation_count, 0)
        self.assertIsNotNone(session.profile_dir)

    def test_sessions_have_unique_ids(self) -> None:
        engine = self._make_engine(pool_size=10)
        ids = [s.id for s in engine.get_sessions().values()]
        self.assertEqual(len(set(ids)), len(ids))

    def test_sessions_have_unique_user_agents_when_pool_large_enough(self) -> None:
        # With 5 sessions and 10 default UAs, first 5 should be distinct
        engine = self._make_engine(pool_size=5)
        uas = [s.user_agent for s in engine.get_sessions().values()]
        self.assertEqual(len(set(uas)), len(uas))

    def test_sessions_have_viewports_as_tuples(self) -> None:
        engine = self._make_engine(pool_size=3)
        for session in engine.get_sessions().values():
            self.assertIsInstance(session.viewport, tuple)
            self.assertEqual(len(session.viewport), 2)
            w, h = session.viewport
            self.assertGreater(w, 0)
            self.assertGreater(h, 0)

    # ------------------------------------------------------------------
    # Acceptance criterion: pool_size constructor argument
    # ------------------------------------------------------------------

    def test_pool_size_constructor_arg(self) -> None:
        for size in [1, 5, 20, 50, 100]:
            engine = WebAutomationEngine(
                pool_size=size, driver_factory=_mock_driver_factory
            )
            self.assertEqual(len(engine.get_sessions()), size)


if __name__ == "__main__":
    unittest.main()
