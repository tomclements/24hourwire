import json
import os
import runpy
import subprocess
import sys
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, override_settings

from core.throttle import PerIPThrottleMiddleware
from news.middleware import AnalyticsMiddleware


class StatementTimeoutSettingsTests(SimpleTestCase):
    def _database_options(self, timeout_ms=None):
        env = os.environ.copy()
        env.update({
            'DATABASE_URL': 'postgresql://user:pass@localhost:5432/dbname',
            'DEBUG': 'True',
            'SECRET_KEY': 'test',
        })
        env.pop('DB_STATEMENT_TIMEOUT_MS', None)
        if timeout_ms is not None:
            env['DB_STATEMENT_TIMEOUT_MS'] = str(timeout_ms)

        code = (
            'import json; from core import settings; '
            "print(json.dumps(settings.DATABASES['default']['OPTIONS']))"
        )
        result = subprocess.run(
            [sys.executable, '-c', code],
            cwd=settings.BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        return json.loads(result.stdout)

    def test_statement_timeout_added_when_enabled(self):
        options = self._database_options(10000)
        self.assertEqual(options['sslmode'], 'require')
        self.assertEqual(options['options'], '-c statement_timeout=10000')

    def test_statement_timeout_absent_by_default(self):
        options = self._database_options()
        self.assertEqual(options['sslmode'], 'require')
        self.assertNotIn('options', options)


LOC_MEM_CACHE = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'hardening-tests',
    },
}


@override_settings(CACHES=LOC_MEM_CACHE)
class PerIPThrottleMiddlewareTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.factory = RequestFactory()
        self.get_response = mock.Mock(return_value=HttpResponse('ok'))
        self.middleware = PerIPThrottleMiddleware(self.get_response)

    def request(self, path='/', **extra):
        return self.middleware(self.factory.get(path, **extra))

    def test_under_limit_and_over_limit(self):
        with override_settings(THROTTLE_REQUESTS_PER_MINUTE=2):
            responses = [self.request() for _ in range(3)]

        self.assertEqual([r.status_code for r in responses], [200, 200, 429])
        self.assertEqual(responses[-1].content, b'Too many requests')
        self.assertEqual(responses[-1]['Retry-After'], '60')
        self.assertEqual(self.get_response.call_count, 2)

    def test_healthz_and_static_paths_are_never_throttled(self):
        with override_settings(THROTTLE_REQUESTS_PER_MINUTE=1):
            for path in ('/healthz', '/static/news/site.css'):
                with self.subTest(path=path):
                    for _ in range(3):
                        self.assertEqual(self.request(path).status_code, 200)
            self.assertEqual(self.request().status_code, 200)
            self.assertEqual(self.request().status_code, 429)

    def test_zero_limit_disables_throttling(self):
        with override_settings(THROTTLE_REQUESTS_PER_MINUTE=0):
            for _ in range(3):
                self.assertEqual(self.request().status_code, 200)
        self.assertEqual(self.get_response.call_count, 3)

    def test_cloudflare_connecting_ip_takes_precedence(self):
        with override_settings(THROTTLE_REQUESTS_PER_MINUTE=1):
            first = self.request(
                HTTP_CF_CONNECTING_IP='198.51.100.10',
                HTTP_X_FORWARDED_FOR='203.0.113.1',
            )
            second = self.request(
                HTTP_CF_CONNECTING_IP='198.51.100.10',
                HTTP_X_FORWARDED_FOR='203.0.113.2',
            )
            other_ip = self.request(HTTP_CF_CONNECTING_IP='198.51.100.11')

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 429)
        self.assertEqual(other_ip.status_code, 200)


class HardeningConfigurationTests(SimpleTestCase):
    def test_middleware_order(self):
        self.assertEqual(settings.MIDDLEWARE[0], 'core.healthz.HealthzMiddleware')
        self.assertEqual(settings.MIDDLEWARE[1], 'core.canonical.CanonicalHostMiddleware')
        self.assertEqual(settings.MIDDLEWARE[2], 'core.throttle.PerIPThrottleMiddleware')

    def test_django_request_errors_log_to_stdout(self):
        logging_config = settings.LOGGING
        console = logging_config['handlers']['console']
        request_logger = logging_config['loggers']['django.request']

        self.assertEqual(console['class'], 'logging.StreamHandler')
        self.assertEqual(console['stream'], 'ext://sys.stdout')
        self.assertIn('console', request_logger['handlers'])
        self.assertEqual(request_logger['level'], 'ERROR')
        self.assertTrue(request_logger['propagate'])
        self.assertFalse(logging_config['disable_existing_loggers'])
        self.assertNotIn('django.db.backends', logging_config['loggers'])

    def test_new_scraper_user_agents_are_bots(self):
        middleware = AnalyticsMiddleware(lambda request: HttpResponse('ok'))
        user_agents = (
            'python-urllib/3.12',
            'aiohttp/3.9',
            'python-httpx/0.27',
            'Go-http-client/2.0',
            'okhttp/4.12.0',
            'Scrapy/2.11.0',
            'Java/17',
            'libwww-perl/6.68',
            'PhantomJS/2.1.1',
        )
        for user_agent in user_agents:
            with self.subTest(user_agent=user_agent):
                self.assertTrue(middleware._is_bot(user_agent))

    def test_gunicorn_timeout_and_web_statement_timeout_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('DB_STATEMENT_TIMEOUT_MS', None)
            config = runpy.run_path(str(settings.BASE_DIR / 'gunicorn.conf.py'))
            self.assertEqual(os.environ['DB_STATEMENT_TIMEOUT_MS'], '10000')

        self.assertEqual(config['timeout'], 30)
