"""Shared, privacy-preserving bot classification for analytics writers.

Only hashes of client IPs are put in the short-lived shared cache. Raw IPs,
cookies, and session data are never persisted by this module.
"""

import hashlib
import time

from django.conf import settings

from core.cache_utils import cache_get, cache_set, increment_shared_counter
from core.throttle import get_client_ip


BEACON_EVENT_TYPES = ('page_view', 'poll_view')

# Lowercase substrings. Avoid short tokens such as "moz" (matches Mozilla).
BOT_PATTERNS = [
    'bot', 'crawler', 'spider', 'slurp', 'scraper',
    'feed', 'rss', 'aggregator',
    'facebookexternalhit', 'twitterbot', 'linkedinbot',
    'whatsapp', 'telegrambot', 'slackbot',
    'googlebot', 'bingbot', 'yandex', 'baidu',
    'ahrefs', 'semrush', 'rogerbot',
    'python-requests', 'python-urllib', 'curl', 'wget', 'httpie',
    'aiohttp', 'httpx', 'go-http-client', 'okhttp', 'scrapy',
    'java/', 'libwww', 'phantomjs',
    'scan', 'audit', 'check',
    'headless',
    'meta-webindexer', 'meta-externalagent',
    'geedoshopproductfinder', 'dataprovider',
]


def is_bot_user_agent(user_agent):
    ua_lower = (user_agent or '').lower()
    return any(pattern in ua_lower for pattern in BOT_PATTERNS)


def is_browser_user_agent(user_agent):
    ua_lower = (user_agent or '').lower()
    return 'mozilla/' in ua_lower and any(
        engine in ua_lower for engine in ('chrome/', 'safari/', 'firefox/')
    )


def is_tor_browser(user_agent, country_code):
    """Treat browser-like traffic through Cloudflare Tor exits as automated.

    This deliberately favors excluding anonymized traffic from human analytics;
    it can also exclude a real Tor Browser reader.
    """
    return (country_code or '').upper() == 'T1' and is_browser_user_agent(user_agent)


def get_country_code(request):
    """Read a proxy-supplied country code without deriving or storing location."""
    country = request.META.get('HTTP_CF_IPCOUNTRY')
    if country and country != 'XX':
        return country
    return (
        request.META.get('HTTP_CLOUDFRONT_VIEWER_COUNTRY')
        or request.META.get('HTTP_X_VERCEL_IP_COUNTRY')
        or ''
    )


def _ip_hash(request):
    return hashlib.sha256(get_client_ip(request).encode('utf-8')).hexdigest()


def _ua_hash(user_agent):
    return hashlib.sha256(user_agent.encode('utf-8')).hexdigest()


def mark_browser_activity(request, source):
    """Remember a static asset or valid beacon for this hashed IP briefly."""
    if source not in ('static', 'beacon') or not get_client_ip(request):
        return
    key = f'analytics-browser-activity:{_ip_hash(request)}'
    cache_set(key, source, timeout=3600)


def _rate_behavior_bot(request, ip_hash, now):
    limit = settings.ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE
    if limit <= 0:
        return False

    flagged_key = f'analytics-bot-flagged:{ip_hash}'
    if cache_get(flagged_key):
        return True

    minute = int(now // 60)
    count = increment_shared_counter(
        f'analytics-pageviews:{ip_hash}:{minute}', timeout=60
    )
    if count is not None and count > limit:
        cache_set(flagged_key, 1, timeout=3600)
        return True
    return False


def _distributed_ua_bot(user_agent, country_code, ip_hash, path, now):
    """Detect a high-volume, high-cardinality UA cohort in a fixed short window."""
    min_events = settings.ANALYTICS_DISTRIBUTED_MIN_EVENTS
    window_seconds = settings.ANALYTICS_DISTRIBUTED_WINDOW_SECONDS
    if not user_agent or min_events <= 0 or window_seconds <= 0:
        return False

    ua_hash = _ua_hash(user_agent)
    flagged_key = f'analytics-distributed-flagged:{ua_hash}'
    if cache_get(flagged_key):
        return True

    window = int(now // window_seconds)
    state_key = f'analytics-distributed:{ua_hash}:{window}'
    state = cache_get(state_key, {})
    if not isinstance(state, dict):
        state = {}
    count = state.get('count', 0)
    # Decide at the configured volume. This bounds cached path cardinality and
    # prevents a later duplicate-heavy tail from changing the path ratio.
    if count >= min_events:
        return False

    paths = state.get('paths') or set()
    countries = state.get('countries') or set()
    ips = state.get('ips') or set()
    paths.add(path)
    if country_code:
        countries.add(country_code)
    if ip_hash:
        ips.add(ip_hash)
    count += 1

    state = {'count': count, 'paths': paths, 'countries': countries, 'ips': ips}
    if not cache_set(state_key, state, timeout=window_seconds):
        return False

    qualifies = (
        count >= min_events
        and len(paths) * 100 >= count * settings.ANALYTICS_DISTINCT_PATH_PERCENT
        and len(countries) >= settings.ANALYTICS_DISTRIBUTED_MIN_COUNTRIES
        and len(ips) >= settings.ANALYTICS_DISTRIBUTED_MIN_IPS
    )
    if qualifies:
        cache_set(flagged_key, 1, timeout=window_seconds)
    return qualifies


def _no_browser_activity_bot(request, user_agent, ip_hash, path, now):
    """Flag repeat browser-like page crawling with no static or beacon activity."""
    min_events = settings.ANALYTICS_NO_ASSET_MIN_EVENTS
    window_seconds = settings.ANALYTICS_DISTRIBUTED_WINDOW_SECONDS
    if (
        min_events <= 0
        or window_seconds <= 0
        or not get_client_ip(request)
        or not is_browser_user_agent(user_agent)
    ):
        return False

    flagged_key = f'analytics-no-asset-flagged:{ip_hash}'
    if cache_get(flagged_key):
        return True
    if cache_get(f'analytics-browser-activity:{ip_hash}'):
        return False

    window = int(now // window_seconds)
    state_key = f'analytics-no-asset:{ip_hash}:{window}'
    state = cache_get(state_key, {})
    if not isinstance(state, dict):
        state = {}
    count = state.get('count', 0)
    if count >= min_events:
        return False

    paths = state.get('paths') or set()
    paths.add(path)
    count += 1
    if not cache_set(
        state_key, {'count': count, 'paths': paths}, timeout=window_seconds
    ):
        return False

    qualifies = (
        count >= min_events
        and len(paths) >= settings.ANALYTICS_NO_ASSET_MIN_PATHS
    )
    if qualifies:
        cache_set(flagged_key, 1, timeout=window_seconds)
    return qualifies


def is_behavior_bot(
    request, path=None, country_code=None, user_agent=None,
    event_type='page_view', now=None,
):
    """Run cheap cache-only rate, distributed, and missing-activity checks."""
    now = time.time() if now is None else now
    path = request.path if path is None else path
    user_agent = (
        request.META.get('HTTP_USER_AGENT', '')[:200]
        if user_agent is None else user_agent
    )
    country_code = (
        get_country_code(request) if country_code is None else country_code
    )
    ip_hash = _ip_hash(request)

    if _rate_behavior_bot(request, ip_hash, now):
        return True
    if event_type not in BEACON_EVENT_TYPES:
        return False
    if _distributed_ua_bot(user_agent, country_code, ip_hash, path, now):
        return True
    return _no_browser_activity_bot(request, user_agent, ip_hash, path, now)


def classify_request(request, path=None, event_type='page_view', now=None):
    """Return the common analytics metadata and bot decision for a request."""
    user_agent = request.META.get('HTTP_USER_AGENT', '')[:200]
    country_code = get_country_code(request)
    path = request.path if path is None else path
    is_bot = (
        is_bot_user_agent(user_agent)
        or is_tor_browser(user_agent, country_code)
        or is_behavior_bot(
            request,
            path=path,
            country_code=country_code,
            user_agent=user_agent,
            event_type=event_type,
            now=now,
        )
    )
    return {
        'user_agent': user_agent,
        'country_code': country_code,
        'is_bot': is_bot,
    }
