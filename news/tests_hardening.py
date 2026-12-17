import json
import os
import runpy
import subprocess
import sys
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from core.throttle import PerIPThrottleMiddleware
from news.middleware import AnalyticsMiddleware


class StatementTimeoutSettingsTests(SimpleTestCase):
    def _settings_snapshot(self, import_manage=False, **environment):
        env = os.environ.copy()
        env.update({
            'DATABASE_URL': 'postgresql://user:pass@localhost:5432/dbname',
            'DEBUG': 'True',
            'SECRET_KEY': 'test',
        })
        env.pop('DB_STATEMENT_TIMEOUT_MS', None)
        for name, value in environment.items():
            env[name] = str(value)

        import_manage_code = 'import manage; ' if import_manage else ''
        code = (
            f'import json, os; {import_manage_code}from core import settings; '
            'print(json.dumps({'
            "'options': settings.DATABASES['default']['OPTIONS'], "
            "'statement_timeout': settings._statement_timeout_ms(), "
            "'throttle': settings.THROTTLE_REQUESTS_PER_MINUTE, "
            "'timeout_env': os.environ.get('DB_STATEMENT_TIMEOUT_MS'), "
            '}))'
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

    def _database_options(self, timeout_ms=None):
        environment = {} if timeout_ms is None else {
            'DB_STATEMENT_TIMEOUT_MS': timeout_ms,
        }
        return self._settings_snapshot(**environment)['options']

    def test_statement_timeout_added_when_enabled(self):
        options = self._database_options(10000)
        self.assertEqual(options['sslmode'], 'require')
        self.assertEqual(options['options'], '-c statement_timeout=10000')

    def test_statement_timeout_absent_by_default(self):
        options = self._database_options()
        self.assertEqual(options['sslmode'], 'require')
        self.assertNotIn('options', options)

    def test_invalid_statement_timeout_falls_back_to_disabled(self):
        for value in ('not-a-number', ''):
            with self.subTest(value=value):
                snapshot = self._settings_snapshot(DB_STATEMENT_TIMEOUT_MS=value)
                self.assertEqual(snapshot['statement_timeout'], 0)
                self.assertNotIn('options', snapshot['options'])

    def test_invalid_throttle_limit_falls_back_to_default(self):
        for value in ('not-a-number', ''):
            with self.subTest(value=value):
                snapshot = self._settings_snapshot(THROTTLE_REQUESTS_PER_MINUTE=value)
                self.assertEqual(snapshot['throttle'], 30)

    def test_manage_import_does_not_enable_statement_timeout(self):
        snapshot = self._settings_snapshot(import_manage=True)
        self.assertIsNone(snapshot['timeout_env'])
        self.assertEqual(snapshot['statement_timeout'], 0)
        self.assertNotIn('options', snapshot['options'])


LOC_MEM_CACHE = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'hardening-tests',
    },
}


@override_settings(CACHES=LOC_MEM_CACHE)
class AuthenticatedHomeCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username='cache-test-admin', password='testpass', is_staff=True,
        )

    def tearDown(self):
        cache.clear()

    def test_authenticated_home_bypasses_shared_cache(self):
        anonymous_first = self.client.get('/?lang=en')
        self.assertEqual(anonymous_first.status_code, 200)
        self.assertNotContains(anonymous_first, self.user.username)

        self.client.login(username='cache-test-admin', password='testpass')
        authenticated = self.client.get('/?lang=en')
        self.assertEqual(authenticated.status_code, 200)
        self.assertContains(authenticated, self.user.username)
        self.assertContains(authenticated, 'Logout')
        self.assertEqual(authenticated['Cache-Control'], 'private, no-cache')

        self.client.logout()
        anonymous_later = self.client.get('/?lang=en')
        self.assertEqual(anonymous_later.status_code, 200)
        self.assertNotContains(anonymous_later, self.user.username)
        self.assertNotContains(anonymous_later, 'Logout')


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

    def test_exempt_paths_are_never_throttled(self):
        with override_settings(THROTTLE_REQUESTS_PER_MINUTE=1):
            for path in (
                '/healthz', '/static/news/site.css', '/ads.txt',
                '/sitemap.xml', '/news-sitemap.xml',
            ):
                with self.subTest(path=path):
                    for _ in range(3):
                        self.assertEqual(self.request(path).status_code, 200)
            self.assertEqual(self.request().status_code, 200)
            self.assertEqual(self.request().status_code, 429)

    def test_google_crawler_user_agents_are_never_throttled(self):
        user_agents = (
            'Mozilla/5.0 (compatible; Mediapartners-Google/2.1)',
            'Mozilla/5.0 (compatible; AdsBot-Google/2.1)',
            'Mozilla/5.0 (compatible; Googlebot/2.1)',
        )
        with override_settings(THROTTLE_REQUESTS_PER_MINUTE=1):
            for user_agent in user_agents:
                with self.subTest(user_agent=user_agent):
                    for _ in range(3):
                        response = self.request(HTTP_USER_AGENT=user_agent)
                        self.assertEqual(response.status_code, 200)
            self.assertEqual(self.request().status_code, 200)
            self.assertEqual(self.request().status_code, 429)

    def test_non_positive_limit_disables_throttling(self):
        for limit in (0, -1):
            with self.subTest(limit=limit):
                with override_settings(THROTTLE_REQUESTS_PER_MINUTE=limit):
                    for _ in range(3):
                        self.assertEqual(self.request().status_code, 200)
        self.assertEqual(self.get_response.call_count, 6)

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

    def test_forwarded_for_fallback_uses_last_entry(self):
        with override_settings(THROTTLE_REQUESTS_PER_MINUTE=1):
            first = self.request(
                HTTP_X_FORWARDED_FOR='203.0.113.1, 198.51.100.10',
            )
            same_proxy = self.request(
                HTTP_X_FORWARDED_FOR='203.0.113.2, 198.51.100.10',
            )
            other_proxy = self.request(
                HTTP_X_FORWARDED_FOR='203.0.113.1, 198.51.100.11',
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(same_proxy.status_code, 429)
        self.assertEqual(other_proxy.status_code, 200)


class GenerateNowEnvironmentTests(TestCase):
    def test_generate_now_removes_statement_timeout_from_child_env(self):
        get_user_model().objects.create_user(
            username='env-poll-staff', password='testpass', is_staff=True,
        )
        self.client.login(username='env-poll-staff', password='testpass')

        with mock.patch.dict(
            os.environ, {'DB_STATEMENT_TIMEOUT_MS': '10000'}, clear=False,
        ):
            with mock.patch('subprocess.Popen') as mock_popen:
                response = self.client.post('/polls/manage/', {
                    'action': 'generate_now',
                })
            self.assertEqual(os.environ['DB_STATEMENT_TIMEOUT_MS'], '10000')

        self.assertEqual(response.status_code, 302)
        mock_popen.assert_called_once()
        kwargs = mock_popen.call_args.kwargs
        self.assertIn('env', kwargs)
        self.assertNotIn('DB_STATEMENT_TIMEOUT_MS', kwargs['env'])
        self.assertEqual(kwargs['env'].get('PATH'), os.environ.get('PATH'))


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
        self.assertFalse(request_logger['propagate'])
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
