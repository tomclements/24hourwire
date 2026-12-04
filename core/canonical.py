from django.http import HttpResponsePermanentRedirect

CANONICAL_HOST = "24hourwire.news"
HEALTHZ_PATHS = frozenset({"/healthz", "/healthz/"})
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]", "testserver"})
CANONICAL_HOSTS = frozenset({"24hourwire.news", "www.24hourwire.news"})


def _hostname(host):
    """Return a lowercase hostname with any port stripped."""
    if not host:
        return ""
    host = host.split(",")[0].strip().lower()
    if host.startswith("[") and "]" in host:
        return host[1:host.index("]")]
    if host.count(":") == 1:
        return host.rsplit(":", 1)[0]
    return host


def _should_redirect(host):
    hostname = _hostname(host)
    if not hostname or hostname in LOCAL_HOSTS or hostname in CANONICAL_HOSTS:
        return False
    return hostname == "two4hourwire.onrender.com" or hostname.endswith(".onrender.com")


class CanonicalHostMiddleware:
    """301-redirect Render default hostnames to https://24hourwire.news.

    Runs immediately after HealthzMiddleware so /healthz is never redirected
    and the probe stays a 200 for Render. Local/dev/test hosts are left alone.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path in HEALTHZ_PATHS:
            return self.get_response(request)
        if _should_redirect(request.META.get("HTTP_HOST", "")):
            return HttpResponsePermanentRedirect(
                f"https://{CANONICAL_HOST}{request.get_full_path()}"
            )
        return self.get_response(request)
