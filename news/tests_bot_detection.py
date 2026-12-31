from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.http import HttpResponse
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.cache_utils import get_shared_cache, increment_shared_counter
from core.throttle import PerIPThrottleMiddleware
from news.middleware import AnalyticsMiddleware
from news.models import AnalyticsEvent, Poll


CHROME_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36'
)
TEST_CACHE = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'behavior-bot-tests',
    },
}


class NewScraperUserAgentTests(SimpleTestCase):
    def test_new_scraper_user_agents_are_bots(self):
        middleware = AnalyticsMiddleware(lambda request: HttpResponse('ok'))
        for user_agent in (
            'Meta-WebIndexer/1.0',
            'meta-externalagent/1.0',
            'GeedoShopProductFinder/2.0',
            'DataProvider/3.0',
        ):
            with self.subTest(user_agent=user_agent):
                self.assertTrue(middleware._is_bot(user_agent))


@override_settings(CACHES=TEST_CACHE)
class BehaviorBotMiddlewareTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.factory = RequestFactory()
        self.middleware = AnalyticsMiddleware(lambda request: HttpResponse('ok'))
        time_patcher = patch('news.middleware.time.time', return_value=1_800_000_000)
        time_patcher.start()
        self.addCleanup(time_patcher.stop)

    def record(self, ip, path='/', user_agent=CHROME_UA, country=''):
        request = self.factory.get(
            path,
            HTTP_CF_CONNECTING_IP=ip,
            HTTP_CF_IPCOUNTRY=country,
            HTTP_USER_AGENT=user_agent,
        )
        return self.middleware(request)

    @override_settings(ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE=2)
    def test_crossing_threshold_flags_current_and_subsequent_events(self):
        for index in range(4):
            self.record('203.0.113.10', f'/story/{index}/')

        self.assertEqual(
            list(AnalyticsEvent.objects.order_by('id').values_list('is_bot', flat=True)),
            [False, False, True, True],
        )

    @override_settings(ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE=3)
    def test_below_threshold_human_stays_human(self):
        for index in range(3):
            self.record('203.0.113.11', f'/story/{index}/')

        self.assertFalse(AnalyticsEvent.objects.filter(is_bot=True).exists())
        self.assertEqual(AnalyticsEvent.objects.count(), 3)

    @override_settings(ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE=1)
    def test_different_ips_have_independent_counters(self):
        self.record('203.0.113.12', '/first/')
        self.record('203.0.113.12', '/second/')
        self.record('203.0.113.13', '/first/')

        events = AnalyticsEvent.objects.order_by('id')
        self.assertEqual(
            [(event.path, event.is_bot) for event in events],
            [('/first/', False), ('/second/', True), ('/first/', False)],
        )

    @override_settings(ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE=0)
    def test_zero_threshold_disables_behavior_detection(self):
        for index in range(5):
            self.record('203.0.113.14', f'/story/{index}/')

        self.assertEqual(AnalyticsEvent.objects.count(), 5)
        self.assertFalse(AnalyticsEvent.objects.filter(is_bot=True).exists())

    @override_settings(
        ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE=0,
        ANALYTICS_DISTRIBUTED_MIN_EVENTS=6,
        ANALYTICS_DISTRIBUTED_MIN_COUNTRIES=3,
        ANALYTICS_DISTRIBUTED_MIN_IPS=3,
        ANALYTICS_DISTINCT_PATH_PERCENT=80,
        ANALYTICS_NO_ASSET_MIN_EVENTS=100,
    )
    def test_distributed_ua_countries_and_ips_flag_scraper_pattern(self):
        countries = ('US', 'CA', 'GB', 'US', 'CA', 'GB')
        for index in range(6):
            self.record(
                f'203.0.113.{100 + index}',
                f'/distributed/story/{index}/',
                country=countries[index],
            )

        self.assertEqual(
            list(AnalyticsEvent.objects.order_by('id').values_list('is_bot', flat=True)),
            [False, False, False, False, False, True],
        )

    @override_settings(
        ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE=0,
        ANALYTICS_DISTRIBUTED_MIN_EVENTS=6,
        ANALYTICS_DISTRIBUTED_MIN_COUNTRIES=3,
        ANALYTICS_DISTRIBUTED_MIN_IPS=3,
        ANALYTICS_DISTINCT_PATH_PERCENT=80,
        ANALYTICS_NO_ASSET_MIN_EVENTS=100,
    )
    def test_normal_shared_browser_ua_traffic_is_not_flagged(self):
        safari = (
            'Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) '
            'AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 '
            'Mobile/15E148 Safari/604.1'
        )
        countries = ('US', 'CA', 'GB', 'US', 'CA', 'GB')
        # A viral page has many countries/IPs but a low distinct-path ratio.
        for index in range(6):
            self.record(
                f'198.51.100.{10 + index}', '/viral/story/',
                user_agent=safari, country=countries[index],
            )
        # Distinct pages from one ordinary reader lack distributecountry/IP signals.
        for index in range(6):
            self.record(
                '198.51.100.50', f'/reader/story/{index}/',
                user_agent='Mozilla/5.0 (Macintosh) Safari/605.1.15', country='US',
            )

        self.assertFalse(AnalyticsEvent.objects.filter(is_bot=True).exists())
        self.assertEqual(AnalyticsEvent.objects.count(), 12)

    @override_settings(
        ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE=0,
        ANALYTICS_DISTRIBUTED_MIN_EVENTS=100,
        ANALYTICS_NO_ASSET_MIN_EVENTS=3,
        ANALYTICS_NO_ASSET_MIN_PATHS=2,
    )
    def test_repeat_crawl_without_static_or_beacon_is_flagged(self):
        for index in range(3):
            self.record('192.0.2.10', f'/no-assets/story/{index}/')
        self.assertEqual(
            list(AnalyticsEvent.objects.order_by('id').values_list('is_bot', flat=True)),
            [False, False, True],
        )

        AnalyticsEvent.objects.all().delete()
        static_request = self.factory.get(
            '/static/news/js/app.js', HTTP_CF_CONNECTING_IP='192.0.2.11',
            HTTP_USER_AGENT=CHROME_UA,
        )
        self.middleware(static_request)
        for index in range(3):
            self.record('192.0.2.11', f'/with-assets/story/{index}/')
        self.assertFalse(AnalyticsEvent.objects.filter(is_bot=True).exists())

    def test_tor_browser_is_bot_but_non_browser_t1_is_not(self):
        self.record('192.0.2.20', '/tor/', country='T1')
        self.record(
            '192.0.2.21', '/tor-api/', user_agent='ExampleAgent/1.0', country='T1',
        )
        self.record('192.0.2.22', '/us/', country='US')

        events = AnalyticsEvent.objects.order_by('id')
        self.assertEqual(
            [(event.path, event.is_bot) for event in events],
            [('/tor/', True), ('/tor-api/', False), ('/us/', False)],
        )

    @override_settings(
        THROTTLE_REQUESTS_PER_MINUTE=1,
        ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE=20,
    )
    def test_throttled_429_response_is_never_recorded(self):
        middleware = PerIPThrottleMiddleware(self.middleware)
        with patch('core.throttle.time.time', return_value=1_800_000_000):
            first = middleware(self.factory.get(
                '/first/', HTTP_CF_CONNECTING_IP='203.0.113.15'
            ))
            second = middleware(self.factory.get(
                '/second/', HTTP_CF_CONNECTING_IP='203.0.113.15'
            ))

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 429)
        self.assertEqual(AnalyticsEvent.objects.count(), 1)
        self.assertEqual(AnalyticsEvent.objects.get().path, '/first/')


@override_settings(
    CACHES=TEST_CACHE,
    ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE=0,
    THROTTLE_REQUESTS_PER_MINUTE=0,
)
class AnalyticsDashboardHumanCountTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_all_human_dashboard_lists_exclude_bot_events(self):
        AnalyticsEvent.objects.create(
            event_type='page_view', path='/human/', language='en', is_bot=False
        )
        AnalyticsEvent.objects.create(
            event_type='page_view', path='/bot/', language='en', is_bot=True
        )
        user = get_user_model().objects.create_user(
            username='behavior-dashboard-staff', password='testpass', is_staff=True
        )
        self.client.force_login(user)

        response = self.client.get(reverse('analytics_dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['summary']['today'], 1)
        self.assertEqual(response.context['summary']['total'], 1)
        self.assertEqual(
            [page['path'] for page in response.context['top_pages']], ['/human/']
        )
        self.assertEqual(
            [event.path for event in response.context['recent_events']], ['/human/']
        )
        self.assertEqual(response.context['bot_stats']['today_bots'], 1)
        self.assertEqual(response.context['bot_stats']['today_human'], 1)


class FlagScraperTrafficCommandTests(TestCase):
    scraper_agent = CHROME_UA
    normal_agent = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605.1.15'
    viral_agent = 'Mozilla/5.0 (Android 14) AppleWebKit/537.36 Chrome/131.0.0.0 Mobile'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.start = timezone.now().replace(
            hour=12, minute=0, second=0, microsecond=0
        ) - timedelta(days=1)
        self.date_options = {
            'since': self.start.date().isoformat(),
            'until': self.start.date().isoformat(),
        }

    def create_events(
        self, user_agent, timestamps, paths, countries=None, js_confirmed=None
    ):
        countries = countries or [''] * len(paths)
        events = AnalyticsEvent.objects.bulk_create([
            AnalyticsEvent(
                event_type='page_view',
                path=path,
                language='en',
                country_code=country,
                user_agent=user_agent,
                is_bot=False,
                js_confirmed=js_confirmed,
            )
            for path, country in zip(paths, countries)
        ])
        ids_by_timestamp = {}
        for event, timestamp in zip(events, timestamps):
            ids_by_timestamp.setdefault(timestamp, []).append(event.pk)
        for timestamp, ids in ids_by_timestamp.items():
            AnalyticsEvent.objects.filter(pk__in=ids).update(timestamp=timestamp)
        return {event.pk for event in events}

    def create_640_event_burst(self):
        timestamps = [
            self.start + timedelta(minutes=index // 32, seconds=index % 32)
            for index in range(640)
        ]
        self.scraper_ids = self.create_events(
            self.scraper_agent,
            timestamps,
            [f'/scraper/story/{index}/' for index in range(640)],
        )
        self.normal_ids = self.create_events(
            self.normal_agent,
            [self.start + timedelta(minutes=index) for index in range(3)],
            ['/normal/one/', '/normal/two/', '/normal/three/'],
        )
        self.viral_ids = self.create_events(
            self.viral_agent,
            [self.start + timedelta(hours=1, seconds=index) for index in range(30)],
            ['/viral/story/'] * 30,
        )

    def test_dry_run_apply_and_idempotent_second_run(self):
        self.create_640_event_burst()
        out = StringIO()

        call_command('flag_scraper_traffic', stdout=out, **self.date_options)

        self.assertIn('WOULD flag 640 page-view event(s) in 1 burst(s)', out.getvalue())
        self.assertIn(self.scraper_agent, out.getvalue())
        self.assertFalse(AnalyticsEvent.objects.filter(is_bot=True).exists())

        out = StringIO()
        call_command('flag_scraper_traffic', '--apply', stdout=out, **self.date_options)

        self.assertIn('Flagged 640 page-view event(s) in 1 burst(s)', out.getvalue())
        self.assertEqual(
            AnalyticsEvent.objects.filter(pk__in=self.scraper_ids, is_bot=True).count(),
            640,
        )
        self.assertEqual(
            AnalyticsEvent.objects.filter(pk__in=self.normal_ids, is_bot=False).count(),
            3,
        )
        self.assertEqual(
            AnalyticsEvent.objects.filter(pk__in=self.viral_ids, is_bot=False).count(),
            30,
        )

        out = StringIO()
        call_command('flag_scraper_traffic', '--apply', stdout=out, **self.date_options)

        self.assertIn('Flagged 0 page-view event(s) in 0 burst(s)', out.getvalue())
        self.assertEqual(AnalyticsEvent.objects.filter(is_bot=True).count(), 640)

    @override_settings(
        ANALYTICS_DISTRIBUTED_MIN_EVENTS=6,
        ANALYTICS_DISTRIBUTED_MIN_COUNTRIES=3,
        ANALYTICS_DISTINCT_PATH_PERCENT=80,
        ANALYTICS_RETRO_UNCONFIRMED_MIN_EVENTS=6,
    )
    def test_dry_run_reports_each_rule_without_double_counting(self):
        timestamps = [self.start + timedelta(seconds=index) for index in range(6)]
        distributed_ids = self.create_events(
            self.scraper_agent,
            timestamps,
            [f'/distributed/{index}/' for index in range(6)],
            countries=['T1', 'CA', 'GB', 'T1', 'CA', 'GB'],
        )
        known_ids = self.create_events(
            'Meta-WebIndexer/1.0',
            timestamps[:2],
            ['/known/one/', '/known/two/'],
        )
        unconfirmed_ids = self.create_events(
            self.normal_agent,
            timestamps,
            [f'/unconfirmed/{index}/' for index in range(6)],
            countries=['US'] * 6,
            js_confirmed=False,
        )
        remaining_ids = self.create_events(
            self.viral_agent,
            timestamps[:2],
            ['/viral/story/', '/viral/story/'],
            js_confirmed=True,
        )
        self.assertEqual(
            len(distributed_ids | known_ids | unconfirmed_ids | remaining_ids), 16
        )

        out = StringIO()
        call_command('flag_scraper_traffic', stdout=out, **self.date_options)
        output = out.getvalue()

        self.assertIn('Rule ua_minute_burst: 0 event(s)', output)
        self.assertIn('Rule known_user_agent: 2 event(s)', output)
        self.assertIn('Rule tor_browser: 2 event(s)', output)
        self.assertIn('Rule distributed_ua: 6 event(s)', output)
        self.assertIn('Rule unconfirmed_ua: 6 event(s)', output)
        self.assertIn('Total distinct events: 14', output)
        self.assertIn(
            'Page-view events that would remain is_bot=False in window: 2', output
        )
        self.assertIn('WOULD flag 14 page-view event(s) in 0 burst(s)', output)
        self.assertFalse(AnalyticsEvent.objects.filter(is_bot=True).exists())
        self.assertEqual(AnalyticsEvent.objects.count(), 16)

    def test_adjacent_minutes_join_qualifying_run_but_gapped_bucket_does_not(self):
        timestamps = [
            self.start + timedelta(seconds=0),
            self.start + timedelta(seconds=1),
            self.start + timedelta(seconds=2),
            self.start + timedelta(minutes=1),
            self.start + timedelta(minutes=1, seconds=1),
            self.start + timedelta(minutes=2),
        ]
        run_ids = self.create_events(
            self.scraper_agent,
            timestamps,
            ['/run/one/', '/run/two/', '/run/three/', '/run/repeat/', '/run/repeat/', '/run/end/'],
        )
        isolated_ids = self.create_events(
            self.scraper_agent,
            [self.start + timedelta(minutes=4)],
            ['/run/isolated/'],
        )

        out = StringIO()
        call_command(
            'flag_scraper_traffic',
            '--apply',
            '--min-per-minute',
            3,
            stdout=out,
            **self.date_options,
        )

        self.assertIn('Flagged 6 page-view event(s) in 1 burst(s)', out.getvalue())
        self.assertEqual(
            AnalyticsEvent.objects.filter(pk__in=run_ids, is_bot=True).count(), 6
        )
        self.assertEqual(
            AnalyticsEvent.objects.filter(pk__in=isolated_ids, is_bot=False).count(), 1
        )


@override_settings(
    CACHES=TEST_CACHE,
    ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE=0,
    THROTTLE_REQUESTS_PER_MINUTE=0,
)
class DashboardConfirmationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        user = get_user_model().objects.create_user(
            username='confirmation-dashboard-staff', password='testpass', is_staff=True
        )
        self.client.force_login(user)

    def test_dashboard_counts_confirmed_but_not_unconfirmed_browser_views(self):
        for path, event_type, confirmed in (
            ('/confirmed/', 'page_view', True),
            ('/unconfirmed/', 'page_view', False),
            ('/legacy/', 'page_view', None),
            ('/share/', 'share', None),
        ):
            AnalyticsEvent.objects.create(
                event_type=event_type,
                path=path,
                language='en',
                is_bot=False,
                js_confirmed=confirmed,
            )

        response = self.client.get(reverse('analytics_dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['summary']['today'], 3)
        self.assertEqual(response.context['confirmation_stats']['today_confirmed'], 1)
        self.assertEqual(response.context['confirmation_stats']['today_unconfirmed'], 1)
        self.assertEqual(response.context['confirmation_stats']['today_legacy'], 1)
        self.assertEqual(
            {page['path'] for page in response.context['top_pages']},
            {'/confirmed/', '/legacy/'},
        )
        self.assertNotIn(
            '/unconfirmed/',
            {event.path for event in response.context['recent_events']},
        )
        self.assertContains(response, 'Confirmed Human')
        self.assertContains(response, 'Unconfirmed Non-bot')
        self.assertContains(response, 'Legacy Non-bot (pre-beacon)')


@override_settings(
    CACHES=TEST_CACHE,
    ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE=0,
    THROTTLE_REQUESTS_PER_MINUTE=0,
    STORAGES={
        'staticfiles': {
            'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage',
        },
    },
)
class VisitBeaconTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client = Client(enforce_csrf_checks=True)
        self.cookie_response = self.client.get('/terms/', HTTP_USER_AGENT=CHROME_UA)
        self.csrf_token = self.client.cookies['csrftoken'].value
        AnalyticsEvent.objects.all().delete()

    def create_event(self, **overrides):
        values = {
            'event_type': 'page_view',
            'path': '/story/',
            'language': 'en',
            'user_agent': CHROME_UA,
            'is_bot': False,
            'js_confirmed': False,
        }
        values.update(overrides)
        return AnalyticsEvent.objects.create(**values)

    def post_beacon(self, path='/story/'):
        return self.client.post(
            reverse('visit_beacon'),
            {'path': path, 'csrfmiddlewaretoken': self.csrf_token},
            HTTP_USER_AGENT=CHROME_UA,
            HTTP_CF_CONNECTING_IP='203.0.113.200',
        )

    def test_public_page_loads_beacon_and_sets_csrf_cookie(self):
        self.assertEqual(self.cookie_response.status_code, 200)
        self.assertContains(self.cookie_response, 'news/js/visit-beacon.js')
        self.assertIn('csrftoken', self.cookie_response.cookies)

    def test_beacon_confirms_recent_match_without_creating_or_caching_event(self):
        event = self.create_event()

        response = self.post_beacon()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['confirmed'])
        event.refresh_from_db()
        self.assertTrue(event.js_confirmed)
        self.assertEqual(AnalyticsEvent.objects.count(), 1)
        self.assertIn('no-store', response['Cache-Control'])

    def test_beacon_rejects_bad_csrf(self):
        event = self.create_event()
        client = Client(enforce_csrf_checks=True)

        response = client.post(
            reverse('visit_beacon'), {'path': '/story/'},
            HTTP_USER_AGENT=CHROME_UA,
        )

        self.assertEqual(response.status_code, 403)
        event.refresh_from_db()
        self.assertFalse(event.js_confirmed)
        self.assertEqual(AnalyticsEvent.objects.count(), 1)

    def test_beacon_does_not_confirm_bot_stale_legacy_or_mismatched_rows(self):
        bot = self.create_event(is_bot=True)
        stale = self.create_event(path='/stale/')
        AnalyticsEvent.objects.filter(pk=stale.pk).update(
            timestamp=timezone.now() - timedelta(minutes=10)
        )
        legacy = self.create_event(js_confirmed=None)
        wrong_path = self.create_event(path='/other/')
        wrong_agent = self.create_event(user_agent='DifferentBrowser/1.0')

        response = self.post_beacon()

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['confirmed'])
        for event in (bot, stale, legacy, wrong_path, wrong_agent):
            event.refresh_from_db()
            self.assertNotEqual(event.js_confirmed, True)
        self.assertEqual(AnalyticsEvent.objects.count(), 5)

    def test_beacon_confirms_only_newest_matching_page_or_poll_view(self):
        older = self.create_event()
        newer_poll = self.create_event(event_type='poll_view')

        response = self.post_beacon()

        self.assertTrue(response.json()['confirmed'])
        older.refresh_from_db()
        newer_poll.refresh_from_db()
        self.assertFalse(older.js_confirmed)
        self.assertTrue(newer_poll.js_confirmed)
        self.assertEqual(AnalyticsEvent.objects.count(), 2)


@override_settings(
    CACHES=TEST_CACHE,
    ANALYTICS_BOT_PAGEVIEWS_PER_MINUTE=0,
    THROTTLE_REQUESTS_PER_MINUTE=0,
    STORAGES={
        'staticfiles': {
            'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage',
        },
    },
)
class PollAnalyticsClassificationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.poll = Poll.objects.create(
            language='en',
            question='Bot classification?',
            options=['Yes', 'No'],
            status='active',
            is_active=True,
            ends_at=timezone.now() + timedelta(days=1),
        )

    def test_poll_view_stores_metadata_and_flags_bot_ua(self):
        user_agent = 'Meta-WebIndexer/1.0'
        response = self.client.get(
            f'/poll/{self.poll.id}/',
            HTTP_USER_AGENT=user_agent,
            HTTP_CF_IPCOUNTRY='US',
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'news/js/visit-beacon.js')
        event = AnalyticsEvent.objects.get(event_type='poll_view')
        self.assertEqual(event.user_agent, user_agent)
        self.assertEqual(event.country_code, 'US')
        self.assertTrue(event.is_bot)
        self.assertFalse(event.js_confirmed)

    def test_poll_vote_uses_shared_classification(self):
        user_agent = 'meta-externalagent/1.0'
        response = self.client.post(
            f'/poll/{self.poll.id}/vote/',
            {'option': '0'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_USER_AGENT=user_agent,
            HTTP_CF_IPCOUNTRY='CA',
        )

        self.assertEqual(response.status_code, 200)
        event = AnalyticsEvent.objects.get(event_type='poll_vote')
        self.assertEqual(event.user_agent, user_agent)
        self.assertEqual(event.country_code, 'CA')
        self.assertTrue(event.is_bot)
        self.assertIsNone(event.js_confirmed)


class SharedAnalyticsCacheTests(TestCase):
    def test_database_alias_is_configured_and_counter_is_shared(self):
        self.assertEqual(settings.ANALYTICS_CACHE_ALIAS, 'analytics')
        self.assertEqual(
            settings.CACHES['analytics']['BACKEND'],
            'django.core.cache.backends.db.DatabaseCache',
        )
        self.assertEqual(settings.CACHES['analytics']['LOCATION'], 'django_cache')

        backend = get_shared_cache()
        key = 'analytics-test-shared-counter'
        backend.delete(key)
        self.addCleanup(backend.delete, key)
        self.assertEqual(increment_shared_counter(key, timeout=60), 1)
        self.assertEqual(increment_shared_counter(key, timeout=60), 2)


class CacheFailureTests(SimpleTestCase):
    @override_settings(THROTTLE_REQUESTS_PER_MINUTE=1)
    def test_throttle_fails_open_when_shared_counter_fails(self):
        middleware = PerIPThrottleMiddleware(lambda request: HttpResponse('ok'))
        factory = RequestFactory()
        with patch('core.throttle.increment_shared_counter', return_value=None):
            first = middleware(factory.get('/first/', REMOTE_ADDR='192.0.2.250'))
            second = middleware(factory.get('/second/', REMOTE_ADDR='192.0.2.250'))

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)

    def test_analytics_runs_before_whitenoise_for_static_activity(self):
        self.assertLess(
            settings.MIDDLEWARE.index('news.middleware.AnalyticsMiddleware'),
            settings.MIDDLEWARE.index('whitenoise.middleware.WhiteNoiseMiddleware'),
        )
