"""Browser session dataclass and state definitions."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from selenium.webdriver.remote.webdriver import WebDriver


class SessionState(Enum):
    """Possible states for a browser session."""

    IDLE = "idle"
    ACTIVE = "active"
    ROTATING = "rotating"
    ERROR = "error"


@dataclass
class Session:
    """Represents a single isolated browser session.

    Attributes:
        id: Unique session identifier.
        driver: Selenium WebDriver instance (None until initialized).
        proxy: Proxy URL assigned to this session (e.g., 'http://host:port').
        user_agent: User-Agent string assigned to this session.
        viewport: (width, height) tuple for this session's browser window.
        state: Current session state.
        created_at: Timestamp when the session was created.
        task_start_at: Timestamp when the current task started (None if idle).
        rotation_count: Number of times this session's identity has been rotated.
        profile_dir: Path to the unique temporary profile directory.
        current_task: Name of the task currently running on this session (None if idle).
    """

    id: str
    driver: Optional[Any]  # selenium WebDriver at runtime
    proxy: Optional[str]
    user_agent: str
    viewport: tuple[int, int]
    state: SessionState
    created_at: datetime
    task_start_at: Optional[datetime]
    rotation_count: int
    profile_dir: str
    current_task: Optional[str]

    @classmethod
    def create(
        cls,
        session_id: str,
        user_agent: str,
        viewport: tuple[int, int],
        proxy: Optional[str] = None,
    ) -> "Session":
        """Create a new Session with a fresh temporary profile directory."""
        profile_dir = tempfile.mkdtemp(prefix=f"wae_session_{session_id}_")
        return cls(
            id=session_id,
            driver=None,
            proxy=proxy,
            user_agent=user_agent,
            viewport=viewport,
            state=SessionState.IDLE,
            created_at=datetime.utcnow(),
            task_start_at=None,
            rotation_count=0,
            profile_dir=profile_dir,
            current_task=None,
        )
