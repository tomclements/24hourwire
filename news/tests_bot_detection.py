from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.throttle import PerIPThrottleMiddleware
from news.middleware import AnalyticsMiddleware
from news.models import AnalyticsEvent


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

    def record(self, ip, path='/', user_agent=CHROME_UA):
        request = self.factory.get(
            path,
            HTTP_CF_CONNECTING_IP=ip,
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

    def create_events(self, user_agent, timestamps, paths):
        events = AnalyticsEvent.objects.bulk_create([
            AnalyticsEvent(
                event_type='page_view',
                path=path,
                language='en',
                user_agent=user_agent,
                is_bot=False,
            )
            for path in paths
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
