"""Report or flag non-bot page views with several retrospective rules.

Rules and their visibility:
- ua_minute_burst: persisted UA, minute, and >=70% distinct paths.
- known_user_agent: persisted UA matched case-insensitively to BOT_PATTERNS.
- tor_browser: persisted country T1 plus a browser-like UA.
- distributed_ua: fixed five-minute UA windows with high volume, >=80% distinct
  paths, and many countries. Historical rows have no IP, so the live distinct-IP
  requirement cannot be applied here.
- unconfirmed_ua: post-beacon fixed-window UA cohorts with many unconfirmed,
  path-distinct events and zero confirmed events. Legacy NULL rows are ignored,
  as are rows inside the beacon grace window. It approximates missing browser
  activity by UA cohort; static requests and individual clients are not stored.

Per-rule counts can overlap. The total and --apply use distinct event IDs. The
command is dry-run unless --apply is explicitly supplied.
"""

from datetime import datetime, time, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Q
from django.db.models.functions import TruncMinute
from django.utils import timezone

from news.analytics import BOT_PATTERNS, is_browser_user_agent
from news.models import AnalyticsEvent


class Command(BaseCommand):
    help = __doc__

    RULE_NAMES = (
        'ua_minute_burst',
        'known_user_agent',
        'tor_browser',
        'distributed_ua',
        'unconfirmed_ua',
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--since',
            help='First UTC date to inspect, YYYY-MM-DD (default: 30 days ago).',
        )
        parser.add_argument(
            '--until',
            help='Last UTC date to inspect, inclusive, YYYY-MM-DD (default: today).',
        )
        parser.add_argument(
            '--min-per-minute',
            type=int,
            default=20,
            help='Minimum events in a qualifying minute bucket (default: 20).',
        )
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Update matching non-bot rows. Without this flag, only report.',
        )

    def handle(self, *args, **options):
        min_per_minute = options['min_per_minute']
        if min_per_minute < 1:
            raise CommandError('--min-per-minute must be at least 1')

        today = timezone.localdate()
        since = self._parse_date(options['since'], '--since', today - timedelta(days=30))
        until = self._parse_date(options['until'], '--until', today)
        if since > until:
            raise CommandError('--since must not be later than --until')

        current_tz = timezone.get_current_timezone()
        start = timezone.make_aware(datetime.combine(since, time.min), current_tz)
        end = timezone.make_aware(
            datetime.combine(until + timedelta(days=1), time.min), current_tz
        )
        base_qs = AnalyticsEvent.objects.filter(
            event_type='page_view',
            is_bot=False,
            timestamp__gte=start,
            timestamp__lt=end,
        )
        initial_nonbot_count = base_qs.count()
        rule_ids = {name: set() for name in self.RULE_NAMES}

        burst_count = self._collect_minute_bursts(
            base_qs, min_per_minute, rule_ids['ua_minute_burst']
        )
        self._collect_known_user_agents(base_qs, rule_ids['known_user_agent'])
        self._collect_tor_browsers(base_qs, rule_ids['tor_browser'])
        self._collect_distributed_windows(base_qs, rule_ids['distributed_ua'])
        self._collect_unconfirmed_windows(base_qs, rule_ids['unconfirmed_ua'])

        all_ids = set()
        for name in self.RULE_NAMES:
            self.stdout.write(f'Rule {name}: {len(rule_ids[name])} event(s)')
            all_ids.update(rule_ids[name])

        remaining_count = initial_nonbot_count - len(all_ids)
        self.stdout.write(f'Total distinct events: {len(all_ids)}')
        self.stdout.write(
            'Page-view events that would remain is_bot=False in window: '
            f'{remaining_count}'
        )

        if options['apply']:
            updated_count = self._apply(all_ids)
            self.stdout.write(self.style.SUCCESS(
                f'Flagged {updated_count} page-view event(s) in '
                f'{burst_count} burst(s).'
            ))
        else:
            self.stdout.write(self.style.SUCCESS(
                f'Dry run: WOULD flag {len(all_ids)} page-view event(s) in '
                f'{burst_count} burst(s). No rows changed.'
            ))

    def _collect_minute_bursts(self, base_qs, min_per_minute, destination):
        buckets = (
            base_qs.annotate(minute=TruncMinute('timestamp'))
            .values('user_agent', 'minute')
            .annotate(
                event_count=Count('id'),
                distinct_paths=Count('path', distinct=True),
            )
            .order_by('user_agent', 'minute')
            .iterator(chunk_size=1000)
        )

        burst_count = 0
        for user_agent, run_start, run_end, event_count in self._bursts(
            buckets, min_per_minute
        ):
            burst_count += 1
            display_agent = user_agent or '(empty user agent)'
            self.stdout.write(
                f'{display_agent} | {run_start:%Y-%m-%d %H:%M} to '
                f'{run_end:%Y-%m-%d %H:%M} | {event_count} events'
            )
            ids = base_qs.filter(
                user_agent=user_agent,
                timestamp__gte=run_start,
                timestamp__lt=run_end + timedelta(minutes=1),
            ).values_list('id', flat=True)
            destination.update(ids.iterator(chunk_size=1000))
        return burst_count

    @staticmethod
    def _collect_known_user_agents(base_qs, destination):
        user_agent_q = Q()
        for pattern in BOT_PATTERNS:
            user_agent_q |= Q(user_agent__icontains=pattern)
        ids = base_qs.filter(user_agent_q).values_list('id', flat=True)
        destination.update(ids.iterator(chunk_size=1000))

    @staticmethod
    def _collect_tor_browsers(base_qs, destination):
        rows = base_qs.filter(country_code__iexact='T1').values_list(
            'id', 'user_agent'
        )
        destination.update(
            event_id for event_id, user_agent in rows.iterator(chunk_size=1000)
            if is_browser_user_agent(user_agent)
        )

    def _collect_distributed_windows(self, base_qs, destination):
        min_events = settings.ANALYTICS_DISTRIBUTED_MIN_EVENTS
        window_seconds = settings.ANALYTICS_DISTRIBUTED_WINDOW_SECONDS
        if min_events <= 0 or window_seconds <= 0:
            return
        rows = self._window_rows(base_qs)
        for window in self._ua_windows(rows, window_seconds):
            event_count = len(window['ids'])
            if (
                event_count >= min_events
                and len(window['paths']) * 100 >= (
                    event_count * settings.ANALYTICS_DISTINCT_PATH_PERCENT
                )
                and len(window['countries']) >= (
                    settings.ANALYTICS_DISTRIBUTED_MIN_COUNTRIES
                )
            ):
                destination.update(window['ids'])

    def _collect_unconfirmed_windows(self, base_qs, destination):
        min_events = settings.ANALYTICS_RETRO_UNCONFIRMED_MIN_EVENTS
        window_seconds = settings.ANALYTICS_DISTRIBUTED_WINDOW_SECONDS
        if min_events <= 0 or window_seconds <= 0:
            return
        grace_cutoff = timezone.now() - timedelta(
            seconds=settings.ANALYTICS_BEACON_MATCH_SECONDS
        )
        rows = self._window_rows(base_qs.filter(
            js_confirmed__isnull=False,
            timestamp__lt=grace_cutoff,
        ))
        for window in self._ua_windows(rows, window_seconds):
            event_count = len(window['unconfirmed_ids'])
            if (
                event_count >= min_events
                and window['confirmed_count'] == 0
                and len(window['unconfirmed_paths']) * 100 >= (
                    event_count * settings.ANALYTICS_DISTINCT_PATH_PERCENT
                )
            ):
                destination.update(window['unconfirmed_ids'])

    @staticmethod
    def _window_rows(queryset):
        return queryset.values(
            'id', 'user_agent', 'path', 'country_code', 'timestamp', 'js_confirmed'
        ).order_by('user_agent', 'timestamp').iterator(chunk_size=1000)

    @staticmethod
    def _ua_windows(rows, window_seconds):
        """Stream one fixed UA/time window at a time from ordered rows."""
        current_key = None
        window = None
        for row in rows:
            bucket = int(row['timestamp'].timestamp() // window_seconds)
            key = (row['user_agent'], bucket)
            if key != current_key:
                if window is not None:
                    yield window
                current_key = key
                window = {
                    'ids': [],
                    'paths': set(),
                    'countries': set(),
                    'confirmed_count': 0,
                    'unconfirmed_ids': [],
                    'unconfirmed_paths': set(),
                }
            window['ids'].append(row['id'])
            window['paths'].add(row['path'])
            if row['country_code']:
                window['countries'].add(row['country_code'].upper())
            if row['js_confirmed'] is True:
                window['confirmed_count'] += 1
            elif row['js_confirmed'] is False:
                window['unconfirmed_ids'].append(row['id'])
                window['unconfirmed_paths'].add(row['path'])
        if window is not None:
            yield window

    @staticmethod
    def _apply(event_ids):
        updated_count = 0
        ordered_ids = sorted(event_ids)
        for offset in range(0, len(ordered_ids), 500):
            batch = ordered_ids[offset:offset + 500]
            updated_count += AnalyticsEvent.objects.filter(
                id__in=batch,
                event_type='page_view',
                is_bot=False,
            ).update(is_bot=True)
        return updated_count

    @staticmethod
    def _parse_date(value, option_name, default):
        if not value:
            return default
        try:
            return datetime.strptime(value, '%Y-%m-%d').date()
        except ValueError as exc:
            raise CommandError(f'{option_name} must use YYYY-MM-DD') from exc

    @staticmethod
    def _bursts(buckets, min_per_minute):
        """Stream continuous UA runs, yielding only runs with a qualifying bucket."""
        current_agent = None
        run_start = None
        previous_minute = None
        run_count = 0
        run_qualifies = False

        for bucket in buckets:
            user_agent = bucket['user_agent']
            minute = bucket['minute']
            new_agent = user_agent != current_agent
            gap = (
                previous_minute is not None
                and minute != previous_minute + timedelta(minutes=1)
            )
            if new_agent or gap:
                if run_qualifies:
                    yield current_agent, run_start, previous_minute, run_count
                run_start = minute
                run_count = 0
                run_qualifies = False

            current_agent = user_agent
            previous_minute = minute
            run_count += bucket['event_count']
            event_count = bucket['event_count']
            if (
                event_count >= min_per_minute
                and bucket['distinct_paths'] * 10 >= event_count * 7
            ):
                run_qualifies = True

        if run_qualifies:
            yield current_agent, run_start, previous_minute, run_count
