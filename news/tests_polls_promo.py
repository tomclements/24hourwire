import re
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from news.models import Poll, Story


class PollsPromoTests(TestCase):
    def setUp(self):
        # Clear cache to prevent cross-test contamination from cache_page.
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _create_poll(
        self,
        question,
        language='en',
        status='active',
        is_active=True,
        ends_at=None,
    ):
        if ends_at is None:
            ends_at = timezone.now() + timedelta(days=7)
        return Poll.objects.create(
            language=language,
            question=question,
            options=['Option 1', 'Option 2'],
            status=status,
            is_active=is_active,
            ends_at=ends_at,
        )

    def _create_stories(self, language='en', source='BBC'):
        for i in range(12):
            Story.objects.create(
                source=source,
                title=f'Test story {i}',
                excerpt='Test',
                url=f'https://example.com/s{i}',
                language=language,
                category='world',
                published=timezone.now(),
                url_hash=f'h{i}',
                title_fingerprint=f'f{i}',
            )

    def _get_promo_markup(self, response):
        match = re.search(
            r'<a class="polls-promo"[^>]*>.*?</a>',
            response.content.decode(),
            re.S,
        )
        self.assertIsNotNone(match, 'Expected a polls promo anchor')
        return match.group()

    def test_homepage_shows_active_english_poll_promo(self):
        poll = self._create_poll('Which story should we cover next?')

        response = self.client.get('/')

        self.assertEqual(response.status_code, 200)
        promo = self._get_promo_markup(response)
        self.assertIn(poll.question, promo)
        self.assertIn('href="/polls/?lang=en"', promo)
        self.assertIn(f'data-poll-id="{poll.pk}"', promo)

    def test_promo_uses_latest_active_poll_by_created_at(self):
        older = self._create_poll('Older active poll?')
        latest = self._create_poll('Latest active poll?')
        now = timezone.now()
        Poll.objects.filter(pk=older.pk).update(created_at=now - timedelta(days=2))
        Poll.objects.filter(pk=latest.pk).update(created_at=now - timedelta(days=1))
        self._create_stories()

        response = self.client.get('/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'poll-card-inline')
        promo = self._get_promo_markup(response)
        self.assertIn(f'data-poll-id="{latest.pk}"', promo)
        self.assertNotIn(f'data-poll-id="{older.pk}"', promo)
        self.assertIn(latest.question, promo)

    def test_promo_ignores_expired_unapproved_and_inactive_polls(self):
        self._create_poll(
            'Expired poll?',
            ends_at=timezone.now() - timedelta(minutes=1),
        )
        self._create_poll('Pending poll?', status='pending_review')
        self._create_poll('Rejected poll?', status='rejected')
        self._create_poll('Inactive poll?', is_active=False)

        response = self.client.get('/')

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'polls-promo')

    def test_promo_hidden_when_no_polls_exist(self):
        response = self.client.get('/')

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'polls-promo')

    def test_spanish_homepage_uses_spanish_poll_and_link(self):
        english = self._create_poll('English active poll?')
        spanish = self._create_poll(
            '¿Qué opinas de las noticias?',
            language='es',
        )
        self._create_stories(language='es', source='BBC Mundo')

        response = self.client.get('/?lang=es')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'poll-card-inline')
        promo = self._get_promo_markup(response)
        self.assertIn(spanish.question, promo)
        self.assertIn('href="/polls/?lang=es"', promo)
        self.assertIn(f'data-poll-id="{spanish.pk}"', promo)
        self.assertNotIn(f'data-poll-id="{english.pk}"', promo)

    def test_french_homepage_hides_promo_with_only_english_polls(self):
        self._create_poll('English only active poll?')

        response = self.client.get('/?lang=fr')

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'polls-promo')
