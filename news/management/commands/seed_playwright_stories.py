"""Seed a few recent English stories so Playwright CI has .story-card rows.

Usage:
    python manage.py seed_playwright_stories
"""

import hashlib

from django.core.management.base import BaseCommand
from django.utils import timezone

from news.models import (
    Story,
    StoryBrief,
    StoryBriefLink,
    StoryCategory,
    StoryCluster,
    normalize_url,
    title_fingerprint,
)


PLAYWRIGHT_BRIEF_IDS = {'en': 987001, 'es': 987002}


SEED_STORIES = [
    {
        'source': 'Reuters',
        'title': 'Playwright seed: global markets open higher after trade talks',
        'excerpt': 'A fixture English story used only to populate the homepage for Playwright tests.',
        'url': 'https://example.com/playwright-seed/1',
        'category': 'world',
        'slugs': ['world'],
    },
    {
        'source': 'BBC',
        'title': 'Playwright seed: new chip design speeds up data centers',
        'excerpt': 'A second fixture English story so Different Angle tests can use two cards.',
        'url': 'https://example.com/playwright-seed/2',
        'category': 'technology',
        'slugs': ['technology'],
    },
    {
        'source': 'AP',
        'title': 'Playwright seed: lawmakers debate budget ahead of deadline',
        'excerpt': 'A third fixture English story so category tabs have more than one group.',
        'url': 'https://example.com/playwright-seed/3',
        'category': 'politics',
        'slugs': ['politics'],
    },
]


class Command(BaseCommand):
    help = 'Seed recent English stories for Playwright homepage tests'

    def handle(self, *args, **options):
        now = timezone.now()
        created = 0
        updated = 0
        seeded_stories = []

        for data in SEED_STORIES:
            slugs = data['slugs']
            url = data['url']
            url_hash = hashlib.sha256(normalize_url(url).encode()).hexdigest()
            fp = title_fingerprint(data['title'])
            defaults = {
                'source': data['source'],
                'title': data['title'],
                'excerpt': data['excerpt'],
                'language': 'en',
                'category': data['category'],
                'published': now,
                'url_hash': url_hash,
                'title_fingerprint': fp,
            }
            story, was_created = Story.objects.update_or_create(
                url=url,
                defaults=defaults,
            )
            if was_created:
                created += 1
            else:
                updated += 1
            for slug in slugs:
                StoryCategory.objects.get_or_create(story=story, slug=slug)
            seeded_stories.append(story)

        cluster, _created = StoryCluster.objects.update_or_create(
            language='en',
            representative_story=seeded_stories[0],
            defaults={
                'source_count': len(seeded_stories),
                'sources': [story.source for story in seeded_stories],
            },
        )
        cluster.stories.set(seeded_stories)

        snapshots = [{
            'source': story.source,
            'bias_label': 'Center',
            'title': story.title,
            'url': story.url,
            'published': story.published.isoformat(),
            'url_hash': story.url_hash,
        } for story in seeded_stories]
        brief_fixtures = {
            'en': {
                'slug': 'playwright-seed-story-brief',
                'headline': 'Playwright brief: outlets compare a developing story',
                'summary': (
                    'Reuters, BBC and AP provide fixture coverage for this browser test. '
                    'Their reports emphasize different parts of the same developing event.\n\n'
                    'This second paragraph checks text wrapping, including '
                    'ExtraLongUnbrokenBriefTokenForMobileOverflowValidationThatMustWrapCleanly.'
                ),
                'differences': [
                    'Reuters focuses on the central development.',
                    'BBC highlights reaction from the community.',
                    'AP considers details that remain unresolved.',
                ],
                'unclear': 'The final outcome remains uncertain in this fixture.',
                'sources': snapshots,
            },
            'es': {
                'slug': 'playwright-resumen-de-prueba',
                'headline': 'Resumen de Playwright: las fuentes comparan una noticia',
                'summary': (
                    'Las fuentes ofrecen cobertura de prueba para comprobar el diseño móvil. '
                    'Cada medio destaca un aspecto distinto del mismo acontecimiento.\n\n'
                    'Este párrafo comprueba el ajuste del texto en una pantalla estrecha.'
                ),
                'differences': [
                    'Reuters destaca el acontecimiento principal.',
                    'BBC destaca la reacción de la comunidad.',
                    'AP examina los detalles pendientes.',
                ],
                'unclear': 'El resultado final sigue pendiente en esta prueba.',
                'sources': snapshots,
            },
        }
        for language, fixture in brief_fixtures.items():
            brief, _created = StoryBrief.objects.update_or_create(
                pk=PLAYWRIGHT_BRIEF_IDS[language],
                defaults={
                    **fixture,
                    'language': language,
                    'category': 'world',
                    'source_count': len(fixture['sources']),
                    'first_seen': now,
                    'generated_at': now,
                    'status': 'ok',
                    'quality': {'ok': True, 'reasons': [], 'scores': {}},
                    'is_indexable': True,
                },
            )
            if language == 'en':
                for story in seeded_stories:
                    StoryBriefLink.objects.update_or_create(
                        brief=brief,
                        url_hash=story.url_hash,
                        defaults={'story_id': story.id},
                    )

        self.stdout.write(self.style.SUCCESS(
            f'Seeded Playwright stories and briefs: created={created} updated={updated}'
        ))
