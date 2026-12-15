import time

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse


class PerIPThrottleMiddleware:
    """Apply a light fixed-window request limit without database access."""

    SKIP_PATHS = (
        '/static/',
        '/media/',
        '/healthz',
        '/favicon',
        '/robots.txt',
        '/admin/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith(self.SKIP_PATHS):
            return self.get_response(request)

        limit = settings.THROTTLE_REQUESTS_PER_MINUTE
        if limit == 0:
            return self.get_response(request)

        ip = request.META.get('HTTP_CF_CONNECTING_IP', '').strip()
        if not ip:
            forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR', '')
            ip = forwarded_for.split(',')[0].strip()
        if not ip:
            ip = request.META.get('REMOTE_ADDR', '')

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
