"""
Pytest configuration for Playwright tests.
"""

import pytest


@pytest.fixture(scope="session")
def base_url():
    """Base URL for the local Django test server."""
    return "http://127.0.0.1:8000"


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    """Configure browser context for all tests."""
    return {
        **browser_context_args,
        "viewport": {
            "width": 1280,
            "height": 720,
        },
    }


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    """Configure browser launch arguments."""
    return {
        **browser_type_launch_args,
        "headless": True,
    }
