"""Small, fail-open helpers for cache state shared by all web workers."""

from django.conf import settings
from django.core.cache import caches
from django.core.cache.backends.base import InvalidCacheBackendError


def get_shared_cache():
    """Return the analytics cache, falling back to default in custom test settings."""
    alias = getattr(settings, 'ANALYTICS_CACHE_ALIAS', 'analytics')
    try:
        return caches[alias]
    except (InvalidCacheBackendError, KeyError):
        return caches['default']


def cache_get(key, default=None):
    try:
        return get_shared_cache().get(key, default)
    except Exception:
        return default


def cache_set(key, value, timeout):
    try:
        get_shared_cache().set(key, value, timeout=timeout)
        return True
    except Exception:
        return False


def increment_shared_counter(key, timeout):
    """Increment a shared fixed-window counter, or return None if cache is unavailable."""
    backend = get_shared_cache()
    try:
        if backend.add(key, 1, timeout=timeout):
            return 1
        try:
            return backend.incr(key)
        except ValueError:
            # DatabaseCache, like LocMemCache, raises when an expired key is gone.
            backend.add(key, 1, timeout=timeout)
            return 1
    except Exception:
        # Analytics and throttling must never take down the page being measured.
        return None
