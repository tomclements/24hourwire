"""Generate persistent multi-source briefs without ever failing the cron chain."""

import logging

from django.core.management.base import BaseCommand

from news.briefs.generate import generate_briefs
from news.llm import redact_text


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'Generate original multi-source story briefs'

    def add_arguments(self, parser):
        parser.add_argument('--language', type=str, help='Only process this configured language')
        parser.add_argument('--max-calls', type=int, default=None, help='Maximum AI calls for this run')
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Print planned calls and estimated input tokens without network or database changes',
        )
        parser.add_argument('--time-box', type=float, default=None, help='Maximum run time in seconds')

    def handle(self, *args, **options):
        stats = {
            'ok': 0,
            'failed': 0,
            'rejected': 0,
            'skipped': 0,
            'calls': 0,
            'tokens_in': 0,
            'tokens_out': 0,
            'provider_fallback': 0,
        }
        try:
            stats = generate_briefs(
                language=options.get('language'),
                max_calls=options.get('max_calls'),
                dry_run=options.get('dry_run', False),
                time_box=options.get('time_box'),
            )
            if options.get('dry_run'):
                for planned in stats['planned']:
                    self.stdout.write(
                        'briefs-dry-run: '
                        f"cluster={planned['cluster_id']} brief={planned['brief_id'] or 'new'} "
                        f"regenerate={str(planned['regenerate']).lower()} "
                        f"estimated_tokens_in={planned['estimated_tokens_in']}"
                    )
                self.stdout.write(
                    f"briefs-dry-run: planned_calls={stats['planned_calls']} "
                    f"estimated_input_tokens={stats['estimated_tokens_in']}"
                )
        except Exception as exc:
            logger.error(
                'Brief generation failed; the cluster cron will continue: %s',
                redact_text(str(exc) or exc.__class__.__name__),
            )

        self.stdout.write(
            f"briefs: ok={stats['ok']} failed={stats['failed']} rejected={stats['rejected']} "
            f"skipped={stats['skipped']} calls={stats['calls']} tokens_in={stats['tokens_in']} "
            f"tokens_out={stats['tokens_out']} provider_fallback={stats['provider_fallback']}"
        )
