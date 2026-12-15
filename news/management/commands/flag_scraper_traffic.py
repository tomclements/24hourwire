from datetime import datetime, time, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count
from django.db.models.functions import TruncMinute
from django.utils import timezone

from news.models import AnalyticsEvent


class Command(BaseCommand):
    help = (
        "Flag retrospective scraper bursts by user agent and minute. A qualifying "
        "bucket has at least --min-per-minute page views and distinct paths for at "
        "least 70% of its events; adjacent buckets in the same run are included. "
        "Dry-run by default; use --apply to update rows."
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
        buckets = (
            AnalyticsEvent.objects.filter(
                event_type='page_view',
                is_bot=False,
                timestamp__gte=start,
                timestamp__lt=end,
            )
            .annotate(minute=TruncMinute('timestamp'))
            .values('user_agent', 'minute')
            .annotate(
                event_count=Count('id'),
                distinct_paths=Count('path', distinct=True),
            )
            .order_by('user_agent', 'minute')
            .iterator(chunk_size=1000)
        )

        burst_count = 0
        candidate_count = 0
        updated_count = 0
        for user_agent, run_start, run_end, event_count in self._bursts(
            buckets, min_per_minute
        ):
            burst_count += 1
            candidate_count += event_count
            display_agent = user_agent or '(empty user agent)'
            self.stdout.write(
                f'{display_agent} | {run_start:%Y-%m-%d %H:%M} to '
                f'{run_end:%Y-%m-%d %H:%M} | {event_count} events'
            )
            if options['apply']:
                updated_count += AnalyticsEvent.objects.filter(
                    event_type='page_view',
                    is_bot=False,
                    user_agent=user_agent,
                    timestamp__gte=run_start,
                    timestamp__lt=run_end + timedelta(minutes=1),
                ).update(is_bot=True)

        if options['apply']:
            self.stdout.write(self.style.SUCCESS(
                f'Flagged {updated_count} page-view event(s) in '
                f'{burst_count} burst(s).'
            ))
        else:
            self.stdout.write(self.style.SUCCESS(
                f'Dry run: WOULD flag {candidate_count} page-view event(s) in '
                f'{burst_count} burst(s). No rows changed.'
            ))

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
