"""Web Automation Engine - main engine class."""

from __future__ import annotations

import dataclasses
import json
import logging
import shutil
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from web_automation_engine.session import Session, SessionState


class TaskResult:
    """Future-like container for a dispatched task's result.

    Call ``done()`` to poll, ``result()`` to block until completion
    (raises if the task raised), or ``exception()`` to retrieve the
    exception without re-raising.
    """

    def __init__(self) -> None:
        self._event = threading.Event()
        self._value: Any = None
        self._exc: Optional[BaseException] = None

    def _set_result(self, value: Any) -> None:
        self._value = value
        self._event.set()

    def _set_exception(self, exc: BaseException) -> None:
        self._exc = exc
        self._event.set()

    def done(self) -> bool:
        """Return True if the task has completed (success or error)."""
        return self._event.is_set()

    def result(self, timeout: Optional[float] = None) -> Any:
        """Block until done and return the result.

        Raises the task's exception if it raised, or TimeoutError if the
        optional *timeout* (seconds) expires before the task completes.
        """
        if not self._event.wait(timeout):
            raise TimeoutError("Task did not complete within the given timeout")
        if self._exc is not None:
            raise self._exc
        return self._value

    def exception(self) -> Optional[BaseException]:
        """Block until done and return the exception, or None on success."""
        self._event.wait()
        return self._exc


class ProxyConnectionError(Exception):
    """Raised by a driver_factory when a proxy fails to connect.

    Raising this exception causes the engine to retry session creation
    with the next available proxy from the pool.
    """


@dataclasses.dataclass
class ScheduleEntry:
    """Internal state for a scheduled task.

    Attributes:
        name: Task name (must be registered via register_task).
        interval: Repeat interval in seconds, or None for one-shot tasks.
        next_run: When the task should next be dispatched (UTC).
        last_run: When the task was last dispatched (UTC), or None.
        last_result: TaskResult from the most recent dispatch, or None.
        kwargs: Extra keyword arguments forwarded to the task function.
    """

    name: str
    interval: Optional[float]
    next_run: datetime
    last_run: Optional[datetime]
    last_result: Optional[TaskResult]
    kwargs: dict


# Default pool configuration
DEFAULT_POOL_SIZE = 10
MAX_POOL_SIZE = 100

# Default user-agent pool
DEFAULT_USER_AGENTS: list[str] = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.3; rv:123.0) Gecko/20100101 Firefox/123.0",
    "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:123.0) Gecko/20100101 Firefox/123.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36 Edg/122.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.3 Safari/605.1.15",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_3 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.3 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Mobile Safari/537.36",
]

# Default viewport range
DEFAULT_VIEWPORT_MIN = (1024, 768)
DEFAULT_VIEWPORT_MAX = (1920, 1080)


def _default_driver_factory(session: Session) -> Any:
    """Create a Selenium ChromeDriver for the given session.

    This is the production driver factory. It requires selenium and
    chromedriver to be installed.
    """
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
    except ImportError as exc:
        raise RuntimeError(
            "selenium is not installed. Install it with: pip install selenium"
        ) from exc

    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument(f"--user-data-dir={session.profile_dir}")
    options.add_argument(f"--user-agent={session.user_agent}")
    w, h = session.viewport
    options.add_argument(f"--window-size={w},{h}")
    if session.proxy:
        options.add_argument(f"--proxy-server={session.proxy}")

    driver = webdriver.Chrome(options=options)
    return driver


class WebAutomationEngine:
    """High-performance concurrent browser session pool.

    Args:
        pool_size: Number of browser sessions to pre-warm on startup.
            Must be between 1 and MAX_POOL_SIZE (100). Defaults to 10.
        proxy_pool: List of proxy URLs to assign to sessions.
        user_agent_pool: List of User-Agent strings. Cycles through them.
        viewport_min: Minimum (width, height) for random viewport assignment.
        viewport_max: Maximum (width, height) for random viewport assignment.
        logger: Python logger to use. Creates a default one if not provided.
        driver_factory: Callable(session) -> WebDriver. Override for testing.
    """

    def __init__(
        self,
        pool_size: int = DEFAULT_POOL_SIZE,
        proxy_pool: Optional[list[str]] = None,
        user_agent_pool: Optional[list[str]] = None,
        viewport_min: tuple[int, int] = DEFAULT_VIEWPORT_MIN,
        viewport_max: tuple[int, int] = DEFAULT_VIEWPORT_MAX,
        rotation_interval: Optional[float] = None,
        max_session_age: float = 1800.0,
        expiry_check_interval: float = 60.0,
        reauth_fn: Optional[Callable[[Any], bool]] = None,
        logger: Optional[logging.Logger] = None,
        driver_factory: Optional[Callable[[Session], Any]] = None,
    ) -> None:
        if pool_size < 1 or pool_size > MAX_POOL_SIZE:
            raise ValueError(
                f"pool_size must be between 1 and {MAX_POOL_SIZE}, got {pool_size}"
            )

        self._pool_size = pool_size
        self._proxy_pool: list[str] = proxy_pool or []
        self._user_agent_pool: list[str] = user_agent_pool or DEFAULT_USER_AGENTS
        self._viewport_min = viewport_min
        self._viewport_max = viewport_max
        self._rotation_interval = rotation_interval
        self._max_session_age = max_session_age
        self._expiry_check_interval = expiry_check_interval
        self._reauth_fn = reauth_fn
        self._logger = logger or logging.getLogger(__name__)
        self._driver_factory = driver_factory or _default_driver_factory

        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

        # Shutdown flag: True after shutdown() is called; blocks new run() calls
        self._shutdown: bool = False

        # Registered task registry
        self._tasks: dict[str, Callable[..., Any]] = {}

        # Scheduler state: name -> ScheduleEntry
        self._schedules: dict[str, ScheduleEntry] = {}
        self._scheduler_lock = threading.Lock()

        # Round-robin counter for proxy assignment (separate lock to avoid
        # nesting inside self._lock)
        self._proxy_counter: int = 0
        self._proxy_counter_lock = threading.Lock()

        # Queue depth: number of run() calls currently waiting for a session
        self._queue_depth: int = 0
        self._queue_depth_lock = threading.Lock()

        # Stop event for background threads
        self._stop_event = threading.Event()

        self._logger.info(
            '{"event": "engine_init", "pool_size": %d}', pool_size
        )
        self._initialize_pool()

        # Start background auto-rotation thread if interval is configured
        self._rotation_thread: Optional[threading.Thread] = None
        if rotation_interval is not None and rotation_interval > 0:
            self._rotation_thread = threading.Thread(
                target=self._auto_rotate_loop,
                daemon=True,
                name="wae-auto-rotate",
            )
            self._rotation_thread.start()

        # Start background session-expiry check thread
        self._expiry_thread = threading.Thread(
            target=self._expiry_check_loop,
            daemon=True,
            name="wae-expiry-check",
        )
        self._expiry_thread.start()

        # Start background scheduler thread
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            daemon=True,
            name="wae-scheduler",
        )
        self._scheduler_thread.start()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _pick_user_agent(self, index: int) -> str:
        """Pick a user-agent from the pool by index (cycling)."""
        return self._user_agent_pool[index % len(self._user_agent_pool)]

    def _pick_proxy(self, index: int) -> Optional[str]:
        """Pick a proxy from the pool by index, or None if pool is empty."""
        if not self._proxy_pool:
            return None
        return self._proxy_pool[index % len(self._proxy_pool)]

    def _next_proxy(self) -> Optional[str]:
        """Advance the round-robin proxy counter and return the next proxy.

        Thread-safe. Returns None if no proxy pool is configured.
        Supports HTTP (http://host:port) and SOCKS5 (socks5://host:port) formats;
        the proxy string is passed directly to Chrome's --proxy-server option.
        """
        if not self._proxy_pool:
            return None
        with self._proxy_counter_lock:
            idx = self._proxy_counter
            self._proxy_counter += 1
        proxy = self._proxy_pool[idx % len(self._proxy_pool)]
        return proxy

    def _pick_viewport(self, index: int) -> tuple[int, int]:
        """Pick a viewport size, varying it across sessions."""
        import random

        rng = random.Random(index)
        w = rng.randint(self._viewport_min[0], self._viewport_max[0])
        h = rng.randint(self._viewport_min[1], self._viewport_max[1])
        return (w, h)

    def _pick_user_agent_random(self) -> str:
        """Pick a random user-agent from the pool."""
        import random

        return random.choice(self._user_agent_pool)

    def _pick_viewport_random(self) -> tuple[int, int]:
        """Pick a random viewport within the configured range."""
        import random

        w = random.randint(self._viewport_min[0], self._viewport_max[0])
        h = random.randint(self._viewport_min[1], self._viewport_max[1])
        return (w, h)

    def _auto_rotate_loop(self) -> None:
        """Background thread: rotate idle sessions on the configured interval."""
        while not self._stop_event.wait(self._rotation_interval):
            with self._lock:
                idle_ids = [
                    sid
                    for sid, s in self._sessions.items()
                    if s.state == SessionState.IDLE
                ]
            for session_id in idle_ids:
                try:
                    self.rotate_identity(session_id)
                except Exception:  # noqa: BLE001
                    pass

    def _expiry_check_loop(self) -> None:
        """Background thread: check for expired sessions and re-authenticate."""
        while not self._stop_event.wait(self._expiry_check_interval):
            with self._lock:
                session_ids = list(self._sessions.keys())

            for session_id in session_ids:
                with self._lock:
                    session = self._sessions.get(session_id)
                if session is None:
                    continue

                age = (datetime.utcnow() - session.created_at).total_seconds()
                if age <= self._max_session_age:
                    continue

                self._logger.info(
                    '{"event": "session_expired", "session_id": "%s", "age_seconds": %.1f}',
                    session_id,
                    age,
                )

                if self._reauth_fn is None:
                    self._logger.warning(
                        '{"event": "session_expired_no_reauth", "session_id": "%s"}',
                        session_id,
                    )
                    continue

                reauth_ok = False
                try:
                    reauth_ok = bool(self._reauth_fn(session.driver))
                except Exception as exc:  # noqa: BLE001
                    self._logger.error(
                        '{"event": "reauth_error", "session_id": "%s", "error": "%s"}',
                        session_id,
                        str(exc),
                    )

                if reauth_ok:
                    session.created_at = datetime.utcnow()
                    self._logger.info(
                        '{"event": "reauth_success", "session_id": "%s"}',
                        session_id,
                    )
                else:
                    self._logger.error(
                        '{"event": "reauth_failed", "session_id": "%s"}',
                        session_id,
                    )
                    session.state = SessionState.ERROR
                    self.teardown_session(session_id)

    def _scheduler_loop(self) -> None:
        """Background thread: dispatch scheduled tasks when they become due."""
        while not self._stop_event.wait(0.1):
            now = datetime.utcnow()
            with self._scheduler_lock:
                due = [
                    entry
                    for entry in self._schedules.values()
                    if entry.next_run <= now
                ]

            for entry in due:
                self._dispatch_scheduled(entry)

    def _dispatch_scheduled(self, entry: ScheduleEntry) -> None:
        """Dispatch a single schedule entry in a background thread.

        For recurring tasks, advances next_run before dispatching.
        For one-shot tasks, removes the entry from the schedule.
        """
        with self._scheduler_lock:
            # Guard: may have been cancelled between loop scan and here
            current = self._schedules.get(entry.name)
            if current is not entry:
                return

            now = datetime.utcnow()
            entry.last_run = now

            if entry.interval is not None:
                # Recurring: advance next_run by interval from now
                entry.next_run = now + timedelta(seconds=entry.interval)
            else:
                # One-shot: remove before dispatching
                del self._schedules[entry.name]

        self._logger.info(
            '{"event": "schedule_dispatch", "task": "%s", "recurring": %s}',
            entry.name,
            str(entry.interval is not None).lower(),
        )

        def _run() -> None:
            try:
                result = self.run(entry.name, **entry.kwargs)
                with self._scheduler_lock:
                    live = self._schedules.get(entry.name)
                    if live is not None:
                        live.last_result = result
            except Exception as exc:  # noqa: BLE001
                self._logger.error(
                    '{"event": "schedule_dispatch_error", "task": "%s", "error": "%s"}',
                    entry.name,
                    str(exc),
                )

        t = threading.Thread(
            target=_run, daemon=True, name=f"wae-sched-{entry.name}"
        )
        t.start()

    def _create_session(self, index: int) -> Session:
        """Create a new Session and initialize its WebDriver.

        If the driver_factory raises ProxyConnectionError, the session is
        retried with the next available proxy (up to len(proxy_pool) times).
        """
        session_id = str(uuid.uuid4())
        user_agent = self._pick_user_agent(index)
        viewport = self._pick_viewport(index)
        proxy = self._next_proxy()

        session = Session.create(
            session_id=session_id,
            user_agent=user_agent,
            viewport=viewport,
            proxy=proxy,
        )

        max_attempts = len(self._proxy_pool) if self._proxy_pool else 1

        for attempt in range(max_attempts):
            if attempt > 0:
                proxy = self._next_proxy()
                session.proxy = proxy
                self._logger.info(
                    '{"event": "proxy_retry", "session_id": "%s", "proxy": "%s", "attempt": %d}',
                    session_id,
                    proxy,
                    attempt,
                )

            self._logger.info(
                '{"event": "session_proxy_assigned", "session_id": "%s", "proxy": "%s"}',
                session_id,
                proxy,
            )
            self._logger.info(
                '{"event": "session_start", "session_id": "%s", "proxy": "%s", "user_agent": "%.40s...", "viewport": [%d, %d]}',
                session_id,
                proxy,
                user_agent,
                viewport[0],
                viewport[1],
            )

            try:
                session.driver = self._driver_factory(session)
                session.state = SessionState.IDLE
                return session
            except ProxyConnectionError as exc:
                self._logger.warning(
                    '{"event": "proxy_connection_error", "session_id": "%s", "proxy": "%s", "attempt": %d, "error": "%s"}',
                    session_id,
                    proxy,
                    attempt,
                    str(exc),
                )
                # Fall through to retry with next proxy
            except Exception as exc:
                session.state = SessionState.ERROR
                self._logger.error(
                    '{"event": "session_error", "session_id": "%s", "error": "%s"}',
                    session_id,
                    str(exc),
                )
                return session

        # All proxies exhausted
        session.state = SessionState.ERROR
        self._logger.error(
            '{"event": "all_proxies_failed", "session_id": "%s"}', session_id
        )
        return session

    def _initialize_pool(self) -> None:
        """Pre-warm the session pool up to pool_size sessions."""
        for i in range(self._pool_size):
            session = self._create_session(i)
            with self._lock:
                self._sessions[session.id] = session

        idle_count = sum(
            1 for s in self._sessions.values() if s.state == SessionState.IDLE
        )
        self._logger.info(
            '{"event": "pool_ready", "total": %d, "idle": %d}',
            len(self._sessions),
            idle_count,
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def pool_size(self) -> int:
        """Configured pool size."""
        return self._pool_size

    def get_sessions(self) -> dict[str, Session]:
        """Return a snapshot of all sessions (thread-safe copy)."""
        with self._lock:
            return dict(self._sessions)

    def get_idle_sessions(self) -> list[Session]:
        """Return all sessions currently in IDLE state."""
        with self._lock:
            return [s for s in self._sessions.values() if s.state == SessionState.IDLE]

    def teardown_session(self, session_id: str) -> None:
        """Close and clean up a single session.

        Quits the WebDriver, deletes the temporary profile directory, and
        removes the session from the pool.

        Args:
            session_id: The ID of the session to tear down.
        """
        with self._lock:
            session = self._sessions.pop(session_id, None)

        if session is None:
            self._logger.warning(
                '{"event": "teardown_not_found", "session_id": "%s"}', session_id
            )
            return

        # Quit the browser process
        if session.driver is not None:
            try:
                session.driver.quit()
            except Exception as exc:  # noqa: BLE001
                self._logger.warning(
                    '{"event": "driver_quit_error", "session_id": "%s", "error": "%s"}',
                    session_id,
                    str(exc),
                )

        # Remove the temporary profile directory
        try:
            shutil.rmtree(session.profile_dir, ignore_errors=True)
        except Exception as exc:  # noqa: BLE001
            self._logger.warning(
                '{"event": "profile_dir_cleanup_error", "session_id": "%s", "error": "%s"}',
                session_id,
                str(exc),
            )

        self._logger.info(
            '{"event": "session_stop", "session_id": "%s", "profile_dir": "%s"}',
            session_id,
            session.profile_dir.replace('\\', '\\\\'),
        )

    def rotate_proxy(self, session_id: str) -> Optional[str]:
        """Rotate the proxy for an existing session.

        Picks the next proxy from the pool (round-robin), quits the current
        driver, creates a new driver with the new proxy, and updates the
        session state. The session's rotation_count is incremented.

        Args:
            session_id: The ID of the session whose proxy to rotate.

        Returns:
            The new proxy URL, or None if no proxy pool is configured.

        Raises:
            KeyError: If session_id does not exist in the pool.
        """
        with self._lock:
            session = self._sessions.get(session_id)

        if session is None:
            raise KeyError(f"Session not found: {session_id}")

        old_proxy = session.proxy
        new_proxy = self._next_proxy()

        session.state = SessionState.ROTATING

        self._logger.info(
            '{"event": "proxy_rotation_start", "session_id": "%s", "old_proxy": "%s", "new_proxy": "%s"}',
            session_id,
            old_proxy,
            new_proxy,
        )

        # Quit the current driver
        if session.driver is not None:
            try:
                session.driver.quit()
            except Exception as exc:  # noqa: BLE001
                self._logger.warning(
                    '{"event": "driver_quit_error", "session_id": "%s", "error": "%s"}',
                    session_id,
                    str(exc),
                )

        session.proxy = new_proxy
        session.rotation_count += 1

        try:
            session.driver = self._driver_factory(session)
            session.state = SessionState.IDLE
        except Exception as exc:
            session.state = SessionState.ERROR
            self._logger.error(
                '{"event": "proxy_rotation_error", "session_id": "%s", "error": "%s"}',
                session_id,
                str(exc),
            )
            raise

        self._logger.info(
            '{"event": "proxy_rotation_complete", "session_id": "%s", "new_proxy": "%s", "rotation_count": %d}',
            session_id,
            new_proxy,
            session.rotation_count,
        )

        return new_proxy

    def rotate_identity(self, session_id: str) -> dict[str, Any]:
        """Rotate the identity (UA, viewport, cookies) for an existing session.

        Assigns a new random user-agent and viewport from the configured pools,
        clears all cookies via the driver, increments rotation_count, and logs
        the rotation event.

        Args:
            session_id: The ID of the session whose identity to rotate.

        Returns:
            A dict summarising the new identity:
            ``{"user_agent": ..., "viewport": [...], "rotation_count": ...}``.

        Raises:
            KeyError: If session_id does not exist in the pool.
        """
        with self._lock:
            session = self._sessions.get(session_id)

        if session is None:
            raise KeyError(f"Session not found: {session_id}")

        new_ua = self._pick_user_agent_random()
        new_viewport = self._pick_viewport_random()

        session.user_agent = new_ua
        session.viewport = new_viewport
        session.rotation_count += 1

        if session.driver is not None:
            try:
                session.driver.delete_all_cookies()
            except Exception as exc:  # noqa: BLE001
                self._logger.warning(
                    '{"event": "clear_cookies_error", "session_id": "%s", "error": "%s"}',
                    session_id,
                    str(exc),
                )

        identity_summary: dict[str, Any] = {
            "user_agent": new_ua,
            "viewport": list(new_viewport),
            "rotation_count": session.rotation_count,
        }

        self._logger.info(
            '{"event": "identity_rotation", "session_id": "%s", "timestamp": "%s",'
            ' "user_agent": "%.40s...", "viewport": [%d, %d], "rotation_count": %d}',
            session_id,
            datetime.utcnow().isoformat(),
            new_ua,
            new_viewport[0],
            new_viewport[1],
            session.rotation_count,
        )

        return identity_summary

    def save_cookies(self, session_id: str) -> list[dict[str, Any]]:
        """Return the cookies from a session's driver.

        Args:
            session_id: The ID of the session whose cookies to retrieve.

        Returns:
            A list of cookie dicts as returned by WebDriver.get_cookies().
            Returns an empty list if the session has no driver.

        Raises:
            KeyError: If session_id does not exist in the pool.
        """
        with self._lock:
            session = self._sessions.get(session_id)

        if session is None:
            raise KeyError(f"Session not found: {session_id}")

        if session.driver is None:
            return []

        cookies: list[dict[str, Any]] = session.driver.get_cookies()
        self._logger.info(
            '{"event": "cookies_saved", "session_id": "%s", "cookie_count": %d}',
            session_id,
            len(cookies),
        )
        return cookies

    def load_cookies(self, session_id: str, cookie_file: str) -> None:
        """Load cookies from a JSON file into a session's driver.

        Reads a JSON file containing a list of cookie dicts and calls
        ``driver.add_cookie()`` for each entry, restoring an authenticated state.

        Args:
            session_id: The ID of the session to load cookies into.
            cookie_file: Path to a JSON file containing a list of cookie dicts.

        Raises:
            KeyError: If session_id does not exist in the pool.
        """
        with self._lock:
            session = self._sessions.get(session_id)

        if session is None:
            raise KeyError(f"Session not found: {session_id}")

        if session.driver is None:
            return

        with open(cookie_file, "r", encoding="utf-8") as fh:
            cookies: list[dict[str, Any]] = json.load(fh)

        loaded = 0
        for cookie in cookies:
            try:
                session.driver.add_cookie(cookie)
                loaded += 1
            except Exception as exc:  # noqa: BLE001
                self._logger.warning(
                    '{"event": "load_cookie_error", "session_id": "%s", "error": "%s"}',
                    session_id,
                    str(exc),
                )

        self._logger.info(
            '{"event": "cookies_loaded", "session_id": "%s", "cookie_count": %d}',
            session_id,
            loaded,
        )

    # ------------------------------------------------------------------
    # Task registration and dispatch (US-006)
    # ------------------------------------------------------------------

    def _acquire_idle_session(
        self, timeout: Optional[float] = None
    ) -> Optional[Session]:
        """Claim and return an idle session, blocking until one is free.

        Sets the session state to ACTIVE and records task_start_at.
        Returns None only if *timeout* (seconds) expires before any session
        becomes idle.
        """
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        while True:
            with self._lock:
                for session in self._sessions.values():
                    if session.state == SessionState.IDLE:
                        session.state = SessionState.ACTIVE
                        session.task_start_at = datetime.utcnow()
                        return session

            if deadline is not None and time.monotonic() >= deadline:
                return None

            time.sleep(0.05)  # poll every 50 ms

    def register_task(self, name: str, fn: Callable[..., Any]) -> None:
        """Register a Python callable as a named automation task.

        Args:
            name: Unique task name used to dispatch via ``run()``/``run_all()``.
            fn: Callable with signature ``(driver: WebDriver, **kwargs) -> Any``.
        """
        self._tasks[name] = fn
        self._logger.info('{"event": "task_registered", "task": "%s"}', name)

    def run(
        self, name: str, timeout: Optional[float] = None, **kwargs: Any
    ) -> TaskResult:
        """Dispatch a registered task to an available idle session.

        Blocks until a session becomes idle (or *timeout* expires). The task
        runs in a background thread; its result or exception is available via
        the returned :class:`TaskResult`.

        Args:
            name: Name of a previously registered task.
            timeout: Maximum seconds to wait for an idle session. None = wait
                forever. If no session becomes available within the timeout a
                TimeoutError is set on the returned TaskResult.
            **kwargs: Extra keyword arguments forwarded to the task function.

        Returns:
            A :class:`TaskResult` that resolves when the task completes.

        Raises:
            KeyError: If *name* has not been registered.
        """
        if self._shutdown:
            raise RuntimeError("Engine is shut down; no new tasks accepted")

        if name not in self._tasks:
            raise KeyError(f"Task not registered: {name}")

        fn = self._tasks[name]
        task_result: TaskResult = TaskResult()

        with self._queue_depth_lock:
            self._queue_depth += 1

        session = self._acquire_idle_session(timeout=timeout)

        with self._queue_depth_lock:
            self._queue_depth -= 1

        if session is None:
            task_result._set_exception(
                TimeoutError(
                    f"No idle session became available within {timeout}s"
                )
            )
            return task_result

        session.current_task = name

        def _run_task() -> None:
            self._logger.info(
                '{"event": "task_start", "task": "%s", "session_id": "%s"}',
                name,
                session.id,
            )
            try:
                value = fn(session.driver, **kwargs)
                task_result._set_result(value)
                self._logger.info(
                    '{"event": "task_end", "task": "%s", "session_id": "%s"}',
                    name,
                    session.id,
                )
            except Exception as exc:  # noqa: BLE001
                self._logger.error(
                    '{"event": "task_error", "task": "%s", "session_id": "%s",'
                    ' "error": "%s"}',
                    name,
                    session.id,
                    str(exc),
                )
                task_result._set_exception(exc)
            finally:
                with self._lock:
                    live = self._sessions.get(session.id)
                    if live is not None and live.state == SessionState.ACTIVE:
                        live.state = SessionState.IDLE
                        live.task_start_at = None
                        live.current_task = None

        t = threading.Thread(target=_run_task, daemon=True, name=f"wae-task-{name}")
        t.start()
        return task_result

    def run_all(
        self, name: str, count: int, **kwargs: Any
    ) -> list[TaskResult]:
        """Dispatch *count* parallel executions of a registered task.

        Each execution is dispatched to its own idle session. Calls
        ``run()`` once per slot; if fewer idle sessions are available than
        *count* some calls will block until sessions become free.

        Args:
            name: Name of a previously registered task.
            count: Number of parallel task instances to dispatch.
            **kwargs: Extra keyword arguments forwarded to each task function.

        Returns:
            A list of *count* :class:`TaskResult` objects.
        """
        return [self.run(name, **kwargs) for _ in range(count)]

    # ------------------------------------------------------------------
    # Task scheduling (US-007)
    # ------------------------------------------------------------------

    def schedule(self, name: str, interval: float, **kwargs: Any) -> None:
        """Run a registered task on a recurring interval.

        The first execution fires *interval* seconds from now. Subsequent
        executions are scheduled *interval* seconds after each dispatch.
        If a schedule with the same name already exists it is replaced.

        Scheduled tasks respect pool availability: each dispatch calls
        ``run()`` which blocks (in its own thread) until a session is free.

        Args:
            name: Name of a previously registered task.
            interval: Repeat interval in seconds.
            **kwargs: Extra keyword arguments forwarded to the task function.

        Raises:
            KeyError: If *name* has not been registered.
        """
        if name not in self._tasks:
            raise KeyError(f"Task not registered: {name}")

        entry = ScheduleEntry(
            name=name,
            interval=interval,
            next_run=datetime.utcnow() + timedelta(seconds=interval),
            last_run=None,
            last_result=None,
            kwargs=dict(kwargs),
        )
        with self._scheduler_lock:
            self._schedules[name] = entry

        self._logger.info(
            '{"event": "schedule_created", "task": "%s", "interval": %s}',
            name,
            interval,
        )

    def schedule_at(self, name: str, timestamp: datetime, **kwargs: Any) -> None:
        """Run a registered task once at a specific UTC datetime.

        If the timestamp is in the past the task fires on the next scheduler
        tick (within ~100 ms). The schedule entry is removed after the task
        is dispatched.

        Args:
            name: Name of a previously registered task.
            timestamp: UTC datetime at which to fire the task.
            **kwargs: Extra keyword arguments forwarded to the task function.

        Raises:
            KeyError: If *name* has not been registered.
        """
        if name not in self._tasks:
            raise KeyError(f"Task not registered: {name}")

        entry = ScheduleEntry(
            name=name,
            interval=None,  # one-shot
            next_run=timestamp,
            last_run=None,
            last_result=None,
            kwargs=dict(kwargs),
        )
        with self._scheduler_lock:
            self._schedules[name] = entry

        self._logger.info(
            '{"event": "schedule_at_created", "task": "%s", "run_at": "%s"}',
            name,
            timestamp.isoformat(),
        )

    def cancel_schedule(self, name: str) -> None:
        """Stop a recurring (or pending one-shot) schedule by task name.

        If no schedule exists with *name* this is a no-op.

        Args:
            name: Task name whose schedule should be cancelled.
        """
        with self._scheduler_lock:
            removed = self._schedules.pop(name, None)

        if removed is not None:
            self._logger.info(
                '{"event": "schedule_cancelled", "task": "%s"}', name
            )

    def list_schedules(self) -> list[dict[str, Any]]:
        """Return the current state of all active schedules.

        Each entry is a dict with keys:
        ``name``, ``interval``, ``next_run``, ``last_run``, ``last_result``.

        Returns:
            A list of schedule-state dicts, one per active schedule.
        """
        with self._scheduler_lock:
            entries = list(self._schedules.values())

        result: list[dict[str, Any]] = []
        for e in entries:
            result.append(
                {
                    "name": e.name,
                    "interval": e.interval,
                    "next_run": e.next_run,
                    "last_run": e.last_run,
                    "last_result": e.last_result,
                }
            )
        return result

    # ------------------------------------------------------------------
    # Observability (US-008)
    # ------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """Return a snapshot of the engine's current health.

        Returns a dict with the following keys:

        * ``total_sessions`` – total number of sessions in the pool.
        * ``idle`` – number of sessions in the IDLE state.
        * ``active`` – number of sessions in the ACTIVE state.
        * ``error`` – number of sessions in the ERROR state.
        * ``queue_depth`` – number of ``run()`` calls currently waiting for a
          free session.
        """
        with self._lock:
            sessions = list(self._sessions.values())

        with self._queue_depth_lock:
            queue_depth = self._queue_depth

        total = len(sessions)
        idle = sum(1 for s in sessions if s.state == SessionState.IDLE)
        active = sum(1 for s in sessions if s.state == SessionState.ACTIVE)
        error = sum(1 for s in sessions if s.state == SessionState.ERROR)

        return {
            "total_sessions": total,
            "idle": idle,
            "active": active,
            "error": error,
            "queue_depth": queue_depth,
        }

    def session_info(self, session_id: str) -> dict[str, Any]:
        """Return runtime details for a single session.

        Returns a dict with the following keys:

        * ``proxy`` – proxy URL assigned to the session (or None).
        * ``user_agent`` – current User-Agent string.
        * ``age`` – session age in seconds (float).
        * ``current_task`` – name of the task currently running on this session,
          or None if the session is idle.
        * ``rotation_count`` – number of identity/proxy rotations performed.

        Args:
            session_id: The ID of the session to inspect.

        Raises:
            KeyError: If session_id does not exist in the pool.
        """
        with self._lock:
            session = self._sessions.get(session_id)

        if session is None:
            raise KeyError(f"Session not found: {session_id}")

        age = (datetime.utcnow() - session.created_at).total_seconds()

        return {
            "proxy": session.proxy,
            "user_agent": session.user_agent,
            "age": age,
            "current_task": session.current_task,
            "rotation_count": session.rotation_count,
        }

    # ------------------------------------------------------------------
    # Graceful shutdown (US-009)
    # ------------------------------------------------------------------

    def shutdown(self, wait: bool = True) -> None:
        """Shut down the engine, terminating all browser sessions.

        Stops accepting new tasks via ``run()``, optionally waits for active
        tasks to complete, then tears down all sessions (closes browsers and
        removes temp profile directories).

        Must complete within 10 seconds regardless of pool size.

        Args:
            wait: If True (default), wait for active tasks to finish before
                closing sessions. Waits at most 10 seconds total.
                If False, close all sessions immediately even if tasks are
                still running.
        """
        # Stop accepting new tasks
        self._shutdown = True

        # Signal all background threads to stop
        self._stop_event.set()

        self._logger.info(
            '{"event": "engine_shutdown_start", "wait": %s}', str(wait).lower()
        )

        if wait:
            # Wait up to 10 s for active sessions to become idle
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                with self._lock:
                    active = sum(
                        1
                        for s in self._sessions.values()
                        if s.state == SessionState.ACTIVE
                    )
                if active == 0:
                    break
                time.sleep(0.05)

        # Tear down all remaining sessions
        with self._lock:
            session_ids = list(self._sessions.keys())

        for session_id in session_ids:
            self.teardown_session(session_id)

        self._logger.info(
            '{"event": "engine_shutdown_complete", "wait": %s}', str(wait).lower()
        )
