"""Microsoft Copilot Web (copilot.cloud.microsoft) lightweight CDP driver."""
from .driver import (
    COPILOT_HOME_URL,
    CopilotWebDriver,
    CopilotWebResult,
    is_copilot_url,
    list_copilot_tabs,
)

__all__ = [
    "COPILOT_HOME_URL",
    "CopilotWebDriver",
    "CopilotWebResult",
    "is_copilot_url",
    "list_copilot_tabs",
]
