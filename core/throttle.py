import time

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse


def get_client_ip(request):
    """Use the same proxy-aware client address for throttling and analytics."""
    ip = request.META.get('HTTP_CF_CONNECTING_IP', '').strip()
    if not ip:
        forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR', '')
        ip = forwarded_for.split(',')[-1].strip()
    if not ip:
        ip = request.META.get('REMOTE_ADDR', '')
    return ip


class PerIPThrottleMiddleware:
    """Apply a light fixed-window request limit without database access."""

    SKIP_PATHS = (
        '/static/',
        '/media/',
        '/healthz',
        '/favicon',
        '/robots.txt',
        '/ads.txt',
        '/sitemap',
        '/news-sitemap',
        '/admin/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith(self.SKIP_PATHS):
            return self.get_response(request)

        user_agent = request.META.get('HTTP_USER_AGENT', '').lower()
        # UA-only checks are spoofable (a spoofer bypasses this app throttle, which is the main
        # defense here: Render's edge can't be configured);
        # these routes are cached/cheap or bounded by the DB statement timeout.
        if any(bot in user_agent for bot in (
            'mediapartners-google', 'adsbot-google', 'googlebot',
        )):
            return self.get_response(request)

        limit = settings.THROTTLE_REQUESTS_PER_MINUTE
        if limit <= 0:
            return self.get_response(request)

        ip = get_client_ip(request)

        minute = int(time.time() // 60)
        key = f'per-ip-throttle:{ip}:{minute}'
        if cache.add(key, 1, timeout=60):
            count = 1
        else:
            try:
                count = cache.incr(key)
            except ValueError:
                cache.add(key, 1, timeout=60)
                count = 1

        if count > limit:
            response = HttpResponse(
                'Too many requests', status=429, content_type='text/plain'
            )
            response['Retry-After'] = '60'
            return response
        return self.get_response(request)
