"""Web Automation Engine - High-performance concurrent browser session management."""

from web_automation_engine.session import Session, SessionState
from web_automation_engine.engine import WebAutomationEngine, ProxyConnectionError, TaskResult, ScheduleEntry

__all__ = ["Session", "SessionState", "WebAutomationEngine", "ProxyConnectionError", "TaskResult", "ScheduleEntry"]
