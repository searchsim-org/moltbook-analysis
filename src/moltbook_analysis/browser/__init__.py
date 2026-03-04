"""
Browser automation module using Camoufox.

Provides headless browser capabilities for JavaScript-rendered pages,
with optional proxy rotation for large-scale crawling.
"""

from moltbook_analysis.browser.manager import BrowserConfig, BrowserManager, BrowserPage
from moltbook_analysis.browser.proxy import ProxyInfo, ProxyRotator

__all__ = [
    "BrowserConfig",
    "BrowserManager",
    "BrowserPage",
    "ProxyInfo",
    "ProxyRotator",
]
