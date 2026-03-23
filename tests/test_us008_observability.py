"""Tests for US-008: Session and Task Observability."""

import logging
import threading
import time
import unittest

from web_automation_engine import SessionState, WebAutomationEngine


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_mock_driver():
    """Return a simple mock driver object."""
    class MockDriver:
        def quit(self):
            pass
        def delete_all_cookies(self):
            pass
        def get_cookies(self):
            return []
    return MockDriver()


def make_engine(pool_size=3, **kwargs):
    """Create a test engine with mock drivers and minimal logging."""
    def factory(session):
        return make_mock_driver()

    return WebAutomationEngine(
        pool_size=pool_size,
        driver_factory=factory,
        expiry_check_interval=9999,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# AC1: engine.status() keys
# ---------------------------------------------------------------------------

class TestStatusKeys(unittest.TestCase):
    def setUp(self):
        self.engine = make_engine(pool_size=3)
        self.engine.register_task("noop", lambda d: None)

    def tearDown(self):
        self.engine._stop_event.set()

    def test_status_returns_dict(self):
        s = self.engine.status()
        self.assertIsInstance(s, dict)

    def test_status_has_all_keys(self):
        s = self.engine.status()
        for key in ("total_sessions", "idle", "active", "error", "queue_depth"):
            self.assertIn(key, s)

    def test_status_total_matches_pool_size(self):
        s = self.engine.status()
        self.assertEqual(s["total_sessions"], 3)

    def test_status_all_idle_at_start(self):
        s = self.engine.status()
        self.assertEqual(s["idle"], 3)
        self.assertEqual(s["active"], 0)
        self.assertEqual(s["error"], 0)

    def test_status_queue_depth_zero_at_start(self):
        s = self.engine.status()
        self.assertEqual(s["queue_depth"], 0)

    def test_status_active_increments_during_task(self):
        started = threading.Event()
        done = threading.Event()

        def slow_task(driver):
            started.set()
            done.wait(timeout=5)

        self.engine.register_task("slow", slow_task)
        self.engine.run("slow")
        self.assertTrue(started.wait(timeout=2))

        s = self.engine.status()
        self.assertGreaterEqual(s["active"], 1)
        self.assertLessEqual(s["idle"], 2)

        done.set()

    def test_status_active_decrements_after_task(self):
        result = self.engine.run("noop")
        result.result(timeout=2)
        time.sleep(0.05)  # allow finally block to restore state

        s = self.engine.status()
        self.assertEqual(s["active"], 0)
        self.assertEqual(s["idle"], 3)


# ---------------------------------------------------------------------------
# AC1: queue_depth tracking
# ---------------------------------------------------------------------------

class TestQueueDepth(unittest.TestCase):
    def setUp(self):
        # Single-session engine so second run() must wait
        self.engine = make_engine(pool_size=1)
        self.release = threading.Event()

        def blocking_task(driver):
            self.release.wait(timeout=5)

        self.engine.register_task("block", blocking_task)

    def tearDown(self):
        self.release.set()
        self.engine._stop_event.set()

    def test_queue_depth_nonzero_while_waiting(self):
        # Fill the single session
        self.engine.run("block")
        # Wait until the session is ACTIVE
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if self.engine.status()["active"] == 1:
                break
            time.sleep(0.01)

        # Launch a second run() in a background thread — it will queue
        t = threading.Thread(target=lambda: self.engine.run("block"), daemon=True)
        t.start()
        time.sleep(0.15)  # give thread time to enter polling loop

        s = self.engine.status()
        self.assertGreaterEqual(s["queue_depth"], 1)

        # Unblock
        self.release.set()
        t.join(timeout=3)

    def test_queue_depth_returns_to_zero_after_dispatch(self):
        result = self.engine.run("block")
        self.release.set()
        result.result(timeout=2)
        time.sleep(0.05)

        self.assertEqual(self.engine.status()["queue_depth"], 0)


# ---------------------------------------------------------------------------
# AC2: engine.session_info() keys and values
# ---------------------------------------------------------------------------

class TestSessionInfo(unittest.TestCase):
    def setUp(self):
        self.engine = make_engine(pool_size=2, proxy_pool=["http://proxy:8080"])
        self.engine.register_task("noop", lambda d: None)

    def tearDown(self):
        self.engine._stop_event.set()

    def _first_session_id(self):
        return next(iter(self.engine.get_sessions()))

    def test_session_info_returns_dict(self):
        sid = self._first_session_id()
        info = self.engine.session_info(sid)
        self.assertIsInstance(info, dict)

    def test_session_info_has_all_keys(self):
        sid = self._first_session_id()
        info = self.engine.session_info(sid)
        for key in ("proxy", "user_agent", "age", "current_task", "rotation_count"):
            self.assertIn(key, info)

    def test_session_info_proxy(self):
        sid = self._first_session_id()
        info = self.engine.session_info(sid)
        self.assertEqual(info["proxy"], "http://proxy:8080")

    def test_session_info_user_agent_is_string(self):
        sid = self._first_session_id()
        info = self.engine.session_info(sid)
        self.assertIsInstance(info["user_agent"], str)
        self.assertGreater(len(info["user_agent"]), 0)

    def test_session_info_age_is_nonnegative_float(self):
        sid = self._first_session_id()
        info = self.engine.session_info(sid)
        self.assertIsInstance(info["age"], float)
        self.assertGreaterEqual(info["age"], 0.0)

    def test_session_info_age_increases_over_time(self):
        sid = self._first_session_id()
        age1 = self.engine.session_info(sid)["age"]
        time.sleep(0.05)
        age2 = self.engine.session_info(sid)["age"]
        self.assertGreater(age2, age1)

    def test_session_info_current_task_none_when_idle(self):
        sid = self._first_session_id()
        info = self.engine.session_info(sid)
        self.assertIsNone(info["current_task"])

    def test_session_info_rotation_count_starts_at_zero(self):
        sid = self._first_session_id()
        info = self.engine.session_info(sid)
        self.assertEqual(info["rotation_count"], 0)

    def test_session_info_current_task_set_during_task(self):
        started = threading.Event()
        done = threading.Event()

        def slow_task(driver):
            started.set()
            done.wait(timeout=5)

        self.engine.register_task("slow", slow_task)
        self.engine.run("slow")
        self.assertTrue(started.wait(timeout=2))

        # Find the ACTIVE session
        active_sid = None
        for sid, s in self.engine.get_sessions().items():
            if s.state == SessionState.ACTIVE:
                active_sid = sid
                break

        self.assertIsNotNone(active_sid)
        info = self.engine.session_info(active_sid)
        self.assertEqual(info["current_task"], "slow")

        done.set()

    def test_session_info_current_task_cleared_after_task(self):
        result = self.engine.run("noop")
        result.result(timeout=2)
        time.sleep(0.05)

        for sid in self.engine.get_sessions():
            info = self.engine.session_info(sid)
            self.assertIsNone(info["current_task"])

    def test_session_info_unknown_id_raises_key_error(self):
        with self.assertRaises(KeyError):
            self.engine.session_info("nonexistent-id")

    def test_session_info_rotation_count_after_rotate_identity(self):
        sid = self._first_session_id()
        self.engine.rotate_identity(sid)
        info = self.engine.session_info(sid)
        self.assertEqual(info["rotation_count"], 1)


# ---------------------------------------------------------------------------
# AC3: Structured JSON log events
# ---------------------------------------------------------------------------

class TestStructuredLogs(unittest.TestCase):
    """Verify major events emit JSON-compatible log lines at INFO level."""

    def _capture_engine(self, pool_size=1, **kwargs):
        records = []

        class ListHandler(logging.Handler):
            def emit(self, record):
                records.append(record)

        logger = logging.getLogger(f"test_us008_{id(self)}")
        logger.setLevel(logging.DEBUG)
        handler = ListHandler()
        logger.addHandler(handler)

        def factory(session):
            return make_mock_driver()

        engine = WebAutomationEngine(
            pool_size=pool_size,
            driver_factory=factory,
            expiry_check_interval=9999,
            logger=logger,
            **kwargs,
        )
        return engine, records

    def _events(self, records):
        """Extract 'event' values from log messages."""
        import json
        events = []
        for r in records:
            try:
                msg = r.getMessage()
                # Grab the JSON portion: first '{' to last '}'
                start = msg.index("{")
                end = msg.rindex("}") + 1
                data = json.loads(msg[start:end])
                events.append(data.get("event"))
            except (ValueError, json.JSONDecodeError):
                pass
        return events

    def test_session_start_logged(self):
        engine, records = self._capture_engine()
        engine._stop_event.set()
        events = self._events(records)
        self.assertIn("session_start", events)

    def test_pool_ready_logged(self):
        engine, records = self._capture_engine()
        engine._stop_event.set()
        events = self._events(records)
        self.assertIn("pool_ready", events)

    def test_task_start_logged(self):
        engine, records = self._capture_engine()
        engine.register_task("noop", lambda d: None)
        result = engine.run("noop")
        result.result(timeout=2)
        engine._stop_event.set()

        events = self._events(records)
        self.assertIn("task_start", events)

    def test_task_end_logged(self):
        engine, records = self._capture_engine()
        engine.register_task("noop", lambda d: None)
        result = engine.run("noop")
        result.result(timeout=2)
        engine._stop_event.set()

        events = self._events(records)
        self.assertIn("task_end", events)

    def test_task_error_logged(self):
        engine, records = self._capture_engine()

        def bad_task(driver):
            raise RuntimeError("boom")

        engine.register_task("bad", bad_task)
        result = engine.run("bad")
        result.exception()
        engine._stop_event.set()

        events = self._events(records)
        self.assertIn("task_error", events)

    def test_session_stop_logged(self):
        engine, records = self._capture_engine()
        sid = next(iter(engine.get_sessions()))
        engine.teardown_session(sid)
        engine._stop_event.set()

        events = self._events(records)
        self.assertIn("session_stop", events)

    def test_identity_rotation_logged(self):
        engine, records = self._capture_engine()
        sid = next(iter(engine.get_sessions()))
        engine.rotate_identity(sid)
        engine._stop_event.set()

        events = self._events(records)
        self.assertIn("identity_rotation", events)


# ---------------------------------------------------------------------------
# AC4: configurable logger argument
# ---------------------------------------------------------------------------

class TestConfigurableLogger(unittest.TestCase):
    def test_accepts_custom_logger(self):
        custom_logger = logging.getLogger("custom.wae")
        custom_logger.setLevel(logging.DEBUG)

        def factory(session):
            return make_mock_driver()

        engine = WebAutomationEngine(
            pool_size=1,
            driver_factory=factory,
            expiry_check_interval=9999,
            logger=custom_logger,
        )
        self.assertIs(engine._logger, custom_logger)
        engine._stop_event.set()

    def test_default_logger_created_if_not_provided(self):
        def factory(session):
            return make_mock_driver()

        engine = WebAutomationEngine(
            pool_size=1,
            driver_factory=factory,
            expiry_check_interval=9999,
        )
        self.assertIsInstance(engine._logger, logging.Logger)
        engine._stop_event.set()

    def test_custom_logger_receives_events(self):
        records = []

        class Capture(logging.Handler):
            def emit(self, r):
                records.append(r)

        logger = logging.getLogger(f"capture_{id(self)}")
        logger.setLevel(logging.DEBUG)
        logger.addHandler(Capture())

        def factory(session):
            return make_mock_driver()

        engine = WebAutomationEngine(
            pool_size=1,
            driver_factory=factory,
            expiry_check_interval=9999,
            logger=logger,
        )
        engine._stop_event.set()

        self.assertGreater(len(records), 0)


if __name__ == "__main__":
    unittest.main()
