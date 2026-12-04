from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings

from core.canonical import CanonicalHostMiddleware

ONRENDER_HOSTS = [
    "two4hourwire.onrender.com",
    "24hourwire.news",
    "www.24hourwire.news",
    "testserver",
    "localhost",
    "127.0.0.1",
    "some-preview.onrender.com",
]


class CanonicalHostMiddlewarePositionTests(TestCase):
    def test_middleware_order(self):
        from django.conf import settings

        self.assertEqual(settings.MIDDLEWARE[0], "core.healthz.HealthzMiddleware")
        self.assertEqual(settings.MIDDLEWARE[1], "core.canonical.CanonicalHostMiddleware")


@override_settings(ALLOWED_HOSTS=ONRENDER_HOSTS)
class CanonicalHostRedirectTests(TestCase):
    def test_onrender_topic_path_preserves_query(self):
        response = self.client.get(
            "/topic/ukraine-conflict/?lang=en",
            HTTP_HOST="two4hourwire.onrender.com",
        )
        self.assertEqual(response.status_code, 301)
        self.assertEqual(
            response["Location"],
            "https://24hourwire.news/topic/ukraine-conflict/?lang=en",
        )

    def test_onrender_root(self):
        response = self.client.get("/", HTTP_HOST="two4hourwire.onrender.com")
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], "https://24hourwire.news/")

    def test_onrender_host_with_port(self):
        response = self.client.get("/about/", HTTP_HOST="two4hourwire.onrender.com:443")
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], "https://24hourwire.news/about/")

    def test_other_onrender_host_preserves_path_and_query(self):
        response = self.client.get(
            "/search/?q=test",
            HTTP_HOST="some-preview.onrender.com",
        )
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], "https://24hourwire.news/search/?q=test")

    def test_localhost_is_not_redirected(self):
        response = self.client.get("/", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.has_header("Location"))

    def test_loopback_is_not_redirected(self):
        response = self.client.get("/", HTTP_HOST="127.0.0.1")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.has_header("Location"))

    def test_testserver_is_not_redirected(self):
        response = self.client.get("/", HTTP_HOST="testserver")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.has_header("Location"))

    def test_canonical_host_is_not_redirected(self):
        response = self.client.get("/", HTTP_HOST="24hourwire.news")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.has_header("Location"))

    def test_www_canonical_host_is_not_redirected(self):
        response = self.client.get("/", HTTP_HOST="www.24hourwire.news")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.has_header("Location"))

    def test_healthz_on_onrender_host_is_not_redirected(self):
        for path in ("/healthz", "/healthz/"):
            with self.subTest(path=path):
                with self.assertNumQueries(0):
                    response = self.client.get(
                        path, HTTP_HOST="two4hourwire.onrender.com"
                    )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content.decode(), "ok")
                self.assertEqual(response["Content-Type"], "text/plain")
                self.assertEqual(response["Cache-Control"], "no-store")


class CanonicalHostMiddlewareUnitTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.called = []

        def get_response(_request):
            self.called.append("get_response")
            return HttpResponse("ok")

        self.middleware = CanonicalHostMiddleware(get_response)

    def test_healthz_skips_redirect_and_calls_get_response(self):
        request = self.factory.get("/healthz", HTTP_HOST="two4hourwire.onrender.com")
        response = self.middleware(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.decode(), "ok")
        self.assertEqual(self.called, ["get_response"])

    def test_onrender_path_redirects_without_calling_get_response(self):
        request = self.factory.get(
            "/topic/ukraine-conflict/?lang=en",
            HTTP_HOST="two4hourwire.onrender.com",
        )
        response = self.middleware(request)
        self.assertEqual(response.status_code, 301)
        self.assertEqual(
            response["Location"],
            "https://24hourwire.news/topic/ukraine-conflict/?lang=en",
        )
        self.assertEqual(self.called, [])
