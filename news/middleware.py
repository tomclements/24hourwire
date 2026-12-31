"""Analytics middleware for tracking page views without collecting personal data.

Captures:
- Event type (page_view, share, feed_access, widget_load)
- URL path
- Language from query param or detected language
- Country code from Cloudflare or proxy headers
- User agent (truncated)

No IP addresses, cookies, or session data stored.
"""

import threading
import time

from django.db import close_old_connections, connection

from .analytics import (
    BEACON_EVENT_TYPES,
    BOT_PATTERNS,
    classify_request,
    get_country_code,
    is_behavior_bot,
    is_bot_user_agent,
    mark_browser_activity,
)
from .models import AnalyticsEvent


def _write_analytics_event(payload, close_connections=False):
    """INSERT analytics row. close_connections=True when running in a worker thread."""
    if close_connections:
        close_old_connections()
    try:
        AnalyticsEvent.objects.create(**payload)
    except Exception:
        pass
    finally:
        if close_connections:
            # close_old_connections() only closes connections whose lifetime
            # exceeds CONN_MAX_AGE, so a freshly opened connection in a daemon
            # thread would stay open until garbage collection. Close it now.
            close_old_connections()
            connection.close()


def _schedule_analytics_write(payload):
    """Off-request-path INSERT on Postgres/gunicorn; same-connection in tests.

    Django TestCase wraps each test in a transaction. A daemon thread using a
    second SQLite connection causes "database table is locked". Production
    (PostgreSQL, ATOMIC_REQUESTS off) is not in an atomic block, so the write
    runs on a daemon thread and does not block the client.
    """
    from django.db import transaction
    if transaction.get_connection().in_atomic_block:
        _write_analytics_event(payload)
        return
    threading.Thread(
        target=_write_analytics_event,
        args=(payload, True),
        daemon=True,
    ).start()


class AnalyticsMiddleware:
    """Lightweight analytics tracking middleware."""
    
    # Paths to skip tracking
    SKIP_PATHS = [
        '/static/',
        '/media/',
        '/admin/',
        '/favicon',
        '/robots.txt',
        '/sitemap',
        '/news-sitemap',
        '/ads.txt',
        '/healthz',
        '/analytics/visit/',
    ]

    # Backward-compatible public constant; classification lives in analytics.py.
    BOT_PATTERNS = BOT_PATTERNS
    
    def __init__(self, get_response):
        self.get_response = get_response
    
    def __call__(self, request):
        response = self.get_response(request)
        
        # Static requests are not events, but are a useful live browser signal.
        path = request.path
        if path.startswith('/static/'):
            mark_browser_activity(request, 'static')

        # Skip tracking for certain paths (including the visit beacon itself).
        if any(path.startswith(skip) for skip in self.SKIP_PATHS):
            return response
        
        # Skip non-success responses
        if response.status_code != 200:
            return response
        
        # Determine event type from path
        event_type = self._get_event_type(path)
        
        # Get language
        language = request.GET.get('lang', getattr(request, 'detected_language', 'en'))
        
        classification = classify_request(
            request, path=path, event_type=event_type, now=time.time()
        )
        country_code = classification['country_code']

        payload = {
            "event_type": event_type,
            "path": path[:500],
            "language": language[:5] if language else "",
            "country_code": country_code[:5] if country_code else "",
            "user_agent": classification['user_agent'],
            "is_bot": classification['is_bot'],
            # NULL means legacy or not applicable; False awaits the JS beacon.
            "js_confirmed": False if event_type in BEACON_EVENT_TYPES else None,
        }
        _schedule_analytics_write(payload)

        return response
    
    def _is_bot(self, user_agent):
        """Detect if user agent is a bot/crawler."""
        return is_bot_user_agent(user_agent)

    def _is_behavior_bot(self, request):
        """Run shared cache-only behavior checks (kept for callers/tests)."""
        return is_behavior_bot(request, now=time.time())

    def _get_event_type(self, path):
        """Determine event type from URL path."""
        if path.startswith('/feed'):
            return 'feed_access'
        if path.startswith('/widget.js'):
            return 'widget_load'
        if path.startswith('/go/'):
            return 'share'
        return 'page_view'
    
    def _get_country_code(self, request):
        """Extract proxy-supplied country through the shared implementation."""
        return get_country_code(request)
