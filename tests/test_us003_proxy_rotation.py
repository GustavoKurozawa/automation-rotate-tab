"""Tests for US-003: Proxy Rotation Per Session."""

from __future__ import annotations

import logging
import os
import sys
import unittest
from unittest.mock import MagicMock, call

# Ensure the workspace root is on the path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from web_automation_engine.engine import WebAutomationEngine, ProxyConnectionError
from web_automation_engine.session import Session, SessionState


def _mock_driver_factory(session: Session) -> MagicMock:
    """Return a distinct mock WebDriver per session."""
    return MagicMock(name=f"MockDriver-{session.id}")


class TestProxyPool(unittest.TestCase):
    """US-003 AC: Engine accepts proxy_pool at init and assigns proxies to sessions."""

    def test_proxy_pool_accepted_at_init(self) -> None:
        proxies = ["http://proxy1:8080", "http://proxy2:8080"]
        engine = WebAutomationEngine(
            pool_size=2,
            proxy_pool=proxies,
            driver_factory=_mock_driver_factory,
        )
        sessions = list(engine.get_sessions().values())
        self.assertEqual(len(sessions), 2)

    def test_each_session_assigned_a_proxy(self) -> None:
        proxies = ["http://p1:8080", "http://p2:8080", "http://p3:8080"]
        engine = WebAutomationEngine(
            pool_size=3,
            proxy_pool=proxies,
            driver_factory=_mock_driver_factory,
        )
        for session in engine.get_sessions().values():
            self.assertIn(session.proxy, proxies)

    def test_proxies_assigned_round_robin(self) -> None:
        proxies = ["http://p1:8080", "http://p2:8080"]
        engine = WebAutomationEngine(
            pool_size=4,
            proxy_pool=proxies,
            driver_factory=_mock_driver_factory,
        )
        assigned = [s.proxy for s in engine.get_sessions().values()]
        for proxy in assigned:
            self.assertIn(proxy, proxies)
        # Both proxies should appear (4 sessions across 2 proxies)
        self.assertEqual(len(set(assigned)), 2)

    def test_no_proxy_when_pool_empty(self) -> None:
        engine = WebAutomationEngine(
            pool_size=3,
            proxy_pool=[],
            driver_factory=_mock_driver_factory,
        )
        for session in engine.get_sessions().values():
            self.assertIsNone(session.proxy)

    def test_http_proxy_format_accepted(self) -> None:
        proxies = ["http://user:pass@proxy.example.com:8080"]
        engine = WebAutomationEngine(
            pool_size=1,
            proxy_pool=proxies,
            driver_factory=_mock_driver_factory,
        )
        session = next(iter(engine.get_sessions().values()))
        self.assertEqual(session.proxy, proxies[0])

    def test_socks5_proxy_format_accepted(self) -> None:
        proxies = ["socks5://proxy.example.com:1080"]
        engine = WebAutomationEngine(
            pool_size=1,
            proxy_pool=proxies,
            driver_factory=_mock_driver_factory,
        )
        session = next(iter(engine.get_sessions().values()))
        self.assertEqual(session.proxy, proxies[0])


class TestProxyRotateMethod(unittest.TestCase):
    """US-003 AC: rotate_proxy() rotates proxy on explicit trigger."""

    def _make_engine(self, proxies: list[str], pool_size: int = 2) -> WebAutomationEngine:
        return WebAutomationEngine(
            pool_size=pool_size,
            proxy_pool=proxies,
            driver_factory=_mock_driver_factory,
        )

    def test_rotate_proxy_changes_proxy(self) -> None:
        proxies = ["http://p1:8080", "http://p2:8080", "http://p3:8080"]
        engine = self._make_engine(proxies, pool_size=1)
        session = next(iter(engine.get_sessions().values()))
        old_proxy = session.proxy

        new_proxy = engine.rotate_proxy(session.id)

        self.assertIsNotNone(new_proxy)
        self.assertIn(new_proxy, proxies)
        self.assertNotEqual(new_proxy, old_proxy)

    def test_rotate_proxy_updates_session_proxy(self) -> None:
        proxies = ["http://p1:8080", "http://p2:8080"]
        engine = self._make_engine(proxies, pool_size=1)
        session = next(iter(engine.get_sessions().values()))

        new_proxy = engine.rotate_proxy(session.id)

        self.assertEqual(session.proxy, new_proxy)

    def test_rotate_proxy_increments_rotation_count(self) -> None:
        proxies = ["http://p1:8080", "http://p2:8080"]
        engine = self._make_engine(proxies, pool_size=1)
        session = next(iter(engine.get_sessions().values()))
        self.assertEqual(session.rotation_count, 0)

        engine.rotate_proxy(session.id)

        self.assertEqual(session.rotation_count, 1)

    def test_rotate_proxy_quits_old_driver(self) -> None:
        proxies = ["http://p1:8080", "http://p2:8080"]
        engine = self._make_engine(proxies, pool_size=1)
        session = next(iter(engine.get_sessions().values()))
        old_driver = session.driver

        engine.rotate_proxy(session.id)

        old_driver.quit.assert_called_once()

    def test_rotate_proxy_creates_new_driver(self) -> None:
        proxies = ["http://p1:8080", "http://p2:8080"]
        engine = self._make_engine(proxies, pool_size=1)
        session = next(iter(engine.get_sessions().values()))
        old_driver = session.driver

        engine.rotate_proxy(session.id)

        self.assertIsNot(session.driver, old_driver)

    def test_rotate_proxy_session_state_returns_idle(self) -> None:
        proxies = ["http://p1:8080", "http://p2:8080"]
        engine = self._make_engine(proxies, pool_size=1)
        session = next(iter(engine.get_sessions().values()))

        engine.rotate_proxy(session.id)

        self.assertEqual(session.state, SessionState.IDLE)

    def test_rotate_proxy_invalid_session_raises_key_error(self) -> None:
        proxies = ["http://p1:8080"]
        engine = self._make_engine(proxies, pool_size=1)

        with self.assertRaises(KeyError):
            engine.rotate_proxy("nonexistent-session-id")

    def test_rotate_proxy_returns_new_proxy_string(self) -> None:
        proxies = ["http://p1:8080", "http://p2:8080"]
        engine = self._make_engine(proxies, pool_size=1)
        session = next(iter(engine.get_sessions().values()))

        result = engine.rotate_proxy(session.id)

        self.assertIsInstance(result, str)
        self.assertIn(result, proxies)


class TestProxyRotationLogging(unittest.TestCase):
    """US-003 AC: Proxy assignment is logged per session ID."""

    def test_proxy_assignment_logged_on_session_start(self) -> None:
        log_records: list[logging.LogRecord] = []

        class CapturingHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                log_records.append(record)

        logger = logging.getLogger("test_proxy_log_start")
        logger.addHandler(CapturingHandler())
        logger.setLevel(logging.DEBUG)

        proxies = ["http://p1:8080"]
        engine = WebAutomationEngine(
            pool_size=1,
            proxy_pool=proxies,
            logger=logger,
            driver_factory=_mock_driver_factory,
        )
        session = next(iter(engine.get_sessions().values()))

        messages = [r.getMessage() for r in log_records]
        assignment_logged = any(
            "session_proxy_assigned" in m and session.id in m
            for m in messages
        )
        self.assertTrue(assignment_logged, f"Expected proxy assignment log; got: {messages}")

    def test_proxy_rotation_logged(self) -> None:
        log_records: list[logging.LogRecord] = []

        class CapturingHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                log_records.append(record)

        logger = logging.getLogger("test_proxy_log_rotate")
        logger.addHandler(CapturingHandler())
        logger.setLevel(logging.DEBUG)

        proxies = ["http://p1:8080", "http://p2:8080"]
        engine = WebAutomationEngine(
            pool_size=1,
            proxy_pool=proxies,
            logger=logger,
            driver_factory=_mock_driver_factory,
        )
        session = next(iter(engine.get_sessions().values()))

        log_records.clear()
        engine.rotate_proxy(session.id)

        messages = [r.getMessage() for r in log_records]
        rotation_logged = any(
            "proxy_rotation" in m and session.id in m
            for m in messages
        )
        self.assertTrue(rotation_logged, f"Expected proxy rotation log; got: {messages}")


class TestProxyRetryOnConnectionError(unittest.TestCase):
    """US-003 AC: If proxy fails with connection error, retry with next proxy."""

    def test_retries_with_next_proxy_on_connection_error(self) -> None:
        proxies = ["http://bad:8080", "http://good:8080"]
        call_count = 0

        def failing_then_good_factory(session: Session) -> MagicMock:
            nonlocal call_count
            call_count += 1
            if session.proxy == "http://bad:8080":
                raise ProxyConnectionError("Connection refused")
            return MagicMock(name="GoodDriver")

        engine = WebAutomationEngine(
            pool_size=1,
            proxy_pool=proxies,
            driver_factory=failing_then_good_factory,
        )

        session = next(iter(engine.get_sessions().values()))
        # Should have retried and ended up on the good proxy
        self.assertEqual(session.proxy, "http://good:8080")
        self.assertEqual(session.state, SessionState.IDLE)
        self.assertGreater(call_count, 1)

    def test_session_marked_error_when_all_proxies_fail(self) -> None:
        proxies = ["http://bad1:8080", "http://bad2:8080"]

        def always_fail(session: Session) -> MagicMock:
            raise ProxyConnectionError("All proxies bad")

        engine = WebAutomationEngine(
            pool_size=1,
            proxy_pool=proxies,
            driver_factory=always_fail,
        )

        session = next(iter(engine.get_sessions().values()))
        self.assertEqual(session.state, SessionState.ERROR)

    def test_non_proxy_error_does_not_retry(self) -> None:
        proxies = ["http://p1:8080", "http://p2:8080"]
        call_count = 0

        def fail_with_generic_error(session: Session) -> MagicMock:
            nonlocal call_count
            call_count += 1
            raise RuntimeError("Generic non-proxy error")

        engine = WebAutomationEngine(
            pool_size=1,
            proxy_pool=proxies,
            driver_factory=fail_with_generic_error,
        )

        # Should NOT retry on generic errors
        self.assertEqual(call_count, 1)

    def test_proxy_connection_error_is_exportable(self) -> None:
        from web_automation_engine import ProxyConnectionError as ExportedError

        err = ExportedError("test")
        self.assertIsInstance(err, Exception)


if __name__ == "__main__":
    unittest.main()
