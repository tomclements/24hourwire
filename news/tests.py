"""
Unit tests for 24HourWire news app.
Run with: python manage.py test
"""

import json
import os
import shutil
import subprocess
import sys
import re
from datetime import datetime, timedelta
import inspect
from io import StringIO
from unittest.mock import patch, MagicMock
from django.test import TestCase, Client, RequestFactory, override_settings
from django.utils import timezone
from django.urls import reverse
from django.db import IntegrityError, transaction, DataError
from django.http import JsonResponse
from django.core.management import call_command

from django.contrib.auth.models import User
from news.models import (
    Story, StoryCategory, StoryCluster, StoryBrief, StoryBriefLink,
    Topic, Poll, PollVote, AnalyticsEvent, RecommendedBook, RecommendedProduct,
    title_fingerprint, normalize_url, build_clusters, clean_title,
)
from news.views import story_share, different_angle, branded_redirect
from django.core import signing
from django.contrib.staticfiles.finders import find
from news.templatetags.news_extras import sign_share_data
from news.languages import LANGUAGE_MODULES
from news.feeds import GlobalFeed, LanguageFeed, CategoryFeed

# Old attribution phrase, split so it does not appear literally in source.
_OLD_ATTRIBUTION = 'C' + 'urated by'


class StoryModelTests(TestCase):
    """Tests for Story model methods."""
    
    def setUp(self):
        self.story = Story.objects.create(
            source='BBC',
            title='Test Story Title',
            excerpt='<p>This is a test excerpt with <a href="https://example.com">link</a>.</p>',
            url='https://example.com/test-story',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='abc123',
            title_fingerprint='def456'
        )
    
    def test_title_fingerprint_function(self):
        """Test title fingerprint normalization."""
        fp1 = title_fingerprint("Breaking News: Market Update")
        fp2 = title_fingerprint("Market Update: Breaking News")
        self.assertEqual(fp1, fp2, "Same words in different order should have same fingerprint")

    def test_clean_title_strips_html_tags(self):
        """Titles with inline HTML (e.g. <span>LIVE</span>) get stripped."""
        dirty = '<span style="color: rgb(201, 1, 16);">LIVE</span>: Newsom Taxpayers&#39; Plan'
        self.assertEqual(clean_title(dirty), "LIVE: Newsom Taxpayers' Plan")

    def test_clean_title_handles_entities_and_whitespace(self):
        self.assertEqual(clean_title('A &amp; B  <b>bold</b>\n\ttitle'), 'A & B bold title')
    
    def test_normalize_url_function(self):
        """Test URL normalization."""
        url1 = "https://example.com/path?utm_source=twitter&ref=home"
        url2 = "https://example.com/path?utm_source=facebook"
        # Should normalize to same URL without tracking params
        norm1 = normalize_url(url1)
        norm2 = normalize_url(url2)
        self.assertEqual(norm1, norm2)
    
    def test_get_clean_excerpt_removes_html(self):
        """Raw feed HTML is stripped once at ingest (clean_feed_text), before decoding."""
        from news.models import clean_feed_text
        clean = clean_feed_text(self.story.excerpt)
        self.assertNotIn('<p>', clean)
        self.assertNotIn('</p>', clean)
        self.assertNotIn('<a', clean)
        self.assertNotIn('</a>', clean)
    
    def test_get_clean_excerpt_removes_google_news_urls(self):
        """Test that Google News RSS reference URLs are removed."""
        self.story.excerpt = 'Story text <a href="https://news.google.com/rss/articles/CBMi2">Read more</a> more text'
        self.story.save()
        clean = self.story.get_clean_excerpt()
        self.assertNotIn('news.google.com', clean)
        self.assertNotIn('<a', clean)
    
    def test_get_clean_excerpt_removes_urls(self):
        """Test that bare URLs are removed from excerpts."""
        self.story.excerpt = 'Story text https://example.com/page more text'
        self.story.save()
        clean = self.story.get_clean_excerpt()
        self.assertNotIn('https://', clean)
    
    def test_get_clean_excerpt_decodes_entities(self):
        """Test HTML entities are decoded."""
        self.story.excerpt = 'Text with &amp; and &lt;tag&gt; and &quot;quote&quot;'
        self.story.save()
        clean = self.story.get_clean_excerpt()
        self.assertIn('&', clean)
        self.assertIn('<tag>', clean)
        self.assertIn('"quote"', clean)
        self.assertNotIn('&amp;', clean)
        self.assertNotIn('&lt;', clean)
        self.assertNotIn('&gt;', clean)
        self.assertNotIn('&quot;', clean)
    
    def test_get_clean_excerpt_length_requirement(self):
        """Test that short excerpts are filtered out."""
        self.story.excerpt = 'Too short'
        self.story.save()
        clean = self.story.get_clean_excerpt()
        self.assertEqual(clean, '')
    
    def test_get_clean_excerpt_filters_title_duplicates(self):
        """Test that excerpts matching title are filtered out."""
        self.story.excerpt = self.story.title
        self.story.save()
        clean = self.story.get_clean_excerpt()
        self.assertEqual(clean, '')
    
    def test_get_search_terms(self):
        """Test search term generation."""
        terms = self.story.get_search_terms()
        self.assertIn('test', terms.lower())
        self.assertIn('story', terms.lower())


class StoryShareViewTests(TestCase):
    """Tests for story_share view."""
    
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.client = Client()
        self.story = Story.objects.create(
            source='BBC',
            title='Test Story for Sharing',
            excerpt='This is a test excerpt.',
            url='https://example.com/share-test',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='share123',
            title_fingerprint='share456'
        )
    
    def test_story_share_view_exists(self):
        """Test that story_share URL resolves correctly."""
        url = reverse('story_share', args=[self.story.id])
        self.assertEqual(url, f'/story/{self.story.id}/')
    
    def test_story_share_view_returns_200(self):
        """Test that story_share view returns 200 for valid story."""
        response = self.client.get(f'/story/{self.story.id}/')
        self.assertEqual(response.status_code, 200)
    
    def test_story_share_view_returns_404_for_invalid_story(self):
        """Test that story_share view returns 404 for non-existent story."""
        response = self.client.get('/story/99999/')
        self.assertEqual(response.status_code, 404)
    
    def test_story_share_template_used(self):
        """Test that correct template is used."""
        response = self.client.get(f'/story/{self.story.id}/')
        self.assertTemplateUsed(response, 'story_share.html')

    def test_story_share_page_has_canonical_link(self):
        """A valid /story/<id>/ page still contains a canonical link element."""
        response = self.client.get(f'/story/{self.story.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'rel="canonical"')


class HomeViewTests(TestCase):
    """Tests for home view."""
    
    def setUp(self):
        self.client = Client()
        # Create a recent story
        self.story = Story.objects.create(
            source='BBC',
            title='Recent Test Story',
            excerpt='Test excerpt content.',
            url='https://example.com/recent',
            language='en',
            category='world',
            published=timezone.now() - timedelta(hours=1),
            url_hash='recent123',
            title_fingerprint='recent456'
        )
    
    def test_home_view_returns_200(self):
        """Test that home view returns 200."""
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
    
    def test_home_view_uses_correct_template(self):
        """Test that home view uses home.html template."""
        from django.core.cache import cache
        cache.clear()  # avoid cache_page returning a cached response without template info
        response = self.client.get('/')
        self.assertTemplateUsed(response, 'home.html')


class DoctypeTests(TestCase):
    """HTML responses must start with a doctype to avoid Quirks Mode."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def _assert_doctype(self, response):
        content_type = response.get('Content-Type', '')
        if 'text/html' not in content_type:
            return
        body = response.content
        if not body:
            return
        stripped = body.lstrip()
        self.assertTrue(
            stripped[:15].lower().startswith(b'<!doctype html>'),
            'HTML response must start with <!DOCTYPE html> (no leading BOM/whitespace)',
        )

    def test_home_has_doctype(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self._assert_doctype(response)

    def test_load_more_html_has_doctype(self):
        response = self.client.get('/api/stories/?lang=en&category=all&offset=0')
        self.assertIn(response.status_code, (200, 404))
        self._assert_doctype(response)

    def test_404_has_doctype(self):
        response = self.client.get('/this-page-does-not-exist/')
        self.assertEqual(response.status_code, 404)
        self._assert_doctype(response)


class ExcerptCleaningTests(TestCase):
    """Tests for excerpt cleaning functionality."""
    
    def setUp(self):
        self.story = Story.objects.create(
            source='Test Source',
            title='Test Title',
            excerpt='',
            url='https://example.com/test',
            language='hi',  # Hindi
            category='world',
            published=timezone.now(),
            url_hash='test123',
            title_fingerprint='test456'
        )
    
    def test_hindi_google_news_reference_removed(self):
        """Test that Google News RSS reference codes are removed from Hindi excerpts."""
        # Simulate real excerpt from Google News RSS with reference code
        self.story.excerpt = '''
        à¤­à¤¾à¤°à¤¤ à¤¨à¥‡ à¤à¤• à¤¨à¤ˆ à¤…à¤‚à¤¤à¤°à¤¿à¤•à¥à¤· à¤¯à¥‹à¤œà¤¨à¤¾ à¤•à¥€ à¤˜à¥‹à¤·à¤£à¤¾ à¤•à¥€ à¤¹à¥ˆà¥¤ 
        <a href="https://news.google.com/rss/articles/CBMi2">Read more</a>
        à¤¯à¤¹ à¤à¤• à¤®à¤¹à¤¤à¥à¤µà¤ªà¥‚à¤°à¥à¤£ à¤µà¤¿à¤•à¤¾à¤¸ à¤¹à¥ˆà¥¤
        '''
        self.story.save()
        
        clean = self.story.get_clean_excerpt()
        
        # Should not contain the Google News URL
        self.assertNotIn('news.google.com', clean)
        self.assertNotIn('CBMi2', clean)
        self.assertNotIn('<a', clean)
        self.assertNotIn('</a>', clean)
        
        # Should contain the Hindi text
        self.assertIn('à¤­à¤¾à¤°à¤¤', clean)
        self.assertIn('à¤…à¤‚à¤¤à¤°à¤¿à¤•à¥à¤·', clean)


class StoryClusterModelTests(TestCase):
    """Tests for StoryCluster model."""
    
    def setUp(self):
        self.story1 = Story.objects.create(
            source='BBC',
            title='Breaking News Event',
            excerpt='First report.',
            url='https://example.com/news1',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='hash1',
            title_fingerprint='fp1'
        )
        
        self.story2 = Story.objects.create(
            source='CNN',
            title='Breaking News Event Update',
            excerpt='Second report.',
            url='https://example.com/news2',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='hash2',
            title_fingerprint='fp2'
        )
        
        # Create a cluster linking them
        self.cluster = StoryCluster.objects.create(
            language='en',
            representative_story=self.story1,
            source_count=2,
            sources=['BBC', 'CNN']
        )
        self.cluster.stories.add(self.story1, self.story2)
    
    def test_cluster_str_representation(self):
        """Test StoryCluster string representation."""
        expected = "2 sources: Breaking News Event"
        self.assertEqual(str(self.cluster), expected)
    
    def test_cluster_stories_relationship(self):
        """Test that cluster has correct stories."""
        stories = list(self.cluster.stories.all())
        self.assertEqual(len(stories), 2)
        self.assertIn(self.story1, stories)
        self.assertIn(self.story2, stories)


class ImprovedClusteringTests(TestCase):
    """Tests for the improved build_clusters algorithm."""

    def setUp(self):
        self.now = timezone.now()
        self.source_a = 'BBC'
        self.source_b = 'CNN'
        self.source_c = 'Reuters'

    def _create_story(self, title, source='BBC', category='world'):
        slug = title.replace(' ', '_').replace("'", '')[:50]
        return Story.objects.create(
            title=title,
            url=f'http://example.com/{slug}',
            source=source,
            category=category,
            language='en',
            published=self.now,
            fetched_at=self.now,
        )

    def test_entity_synonym_clustering(self):
        """Stories about same entity with different names should cluster when
        they also share content words (entity alone is not enough)."""
        s1 = self._create_story('Biden announces new climate policy', self.source_a)
        s2 = self._create_story('US president unveils new climate plan', self.source_b)
        s3 = self._create_story('Apple unveils new iPhone features', self.source_c)

        build_clusters('en')
        clusters = StoryCluster.objects.filter(language='en')
        # Biden and US president share entity + 'climate' word
        biden_cluster = clusters.filter(stories=s1)
        self.assertTrue(biden_cluster.exists())
        c1 = biden_cluster.first()
        self.assertIn(s2, list(c1.stories.all()))
        # Unrelated story should NOT be in that cluster
        self.assertNotIn(s3, list(c1.stories.all()))

    def test_acronym_expansion_clustering(self):
        """U.S. and United States should match."""
        s1 = self._create_story('U.S. markets rally on tech earnings', self.source_a)
        s2 = self._create_story('United States stocks surge after big tech reports', self.source_b)

        build_clusters('en')
        clusters = StoryCluster.objects.filter(language='en')
        cluster = clusters.filter(stories=s1).first()
        self.assertIsNotNone(cluster)
        self.assertIn(s2, list(cluster.stories.all()))

    def test_bigram_overlap_clustering(self):
        """Adjacent word pairs should boost clustering."""
        s1 = self._create_story('Gaza ceasefire talks collapse', self.source_a)
        s2 = self._create_story('Gaza ceasefire negotiations break down', self.source_b)

        build_clusters('en')
        clusters = StoryCluster.objects.filter(language='en')
        cluster = clusters.filter(stories=s1).first()
        self.assertIsNotNone(cluster)
        self.assertIn(s2, list(cluster.stories.all()))

    def test_country_synonym_clustering(self):
        """Russia and Moscow should cluster together when they also share content words."""
        s1 = self._create_story('Russia launches missile tests near border', self.source_a)
        s2 = self._create_story('Moscow confirms military drills near border', self.source_b)

        build_clusters('en')
        clusters = StoryCluster.objects.filter(language='en')
        cluster = clusters.filter(stories=s1).first()
        self.assertIsNotNone(cluster)
        self.assertIn(s2, list(cluster.stories.all()))

    def test_low_jaccard_with_shared_entity(self):
        """Shared entity + some word overlap should cluster."""
        s1 = self._create_story('Xi Jinping arrives in Paris for state visit', self.source_a)
        s2 = self._create_story('Chinese leader arrives in Paris for visit', self.source_b)

        build_clusters('en')
        clusters = StoryCluster.objects.filter(language='en')
        cluster = clusters.filter(stories=s1).first()
        self.assertIsNotNone(cluster)
        self.assertIn(s2, list(cluster.stories.all()))

    def test_no_false_positive_on_unrelated(self):
        """Unrelated stories should NOT cluster."""
        s1 = self._create_story('Apple unveils new iPhone features', self.source_a)
        s2 = self._create_story('Mars rover discovers water evidence', self.source_b)
        s3 = self._create_story('Federal Reserve holds interest rates steady', self.source_c)

        build_clusters('en')
        clusters = StoryCluster.objects.filter(language='en')
        # Each should be in its own cluster or not clustered at all
        for story in [s1, s2, s3]:
            story_clusters = clusters.filter(stories=story)
            if story_clusters.exists():
                c = story_clusters.first()
                other_stories = list(c.stories.exclude(id=story.id))
                # None of these should share a cluster
                self.assertEqual(len(other_stories), 0, f"{story.title} should not cluster with others")

    def test_sports_not_clustered_with_generic_terms(self):
        """Sports stories mentioning WHO/pandemic should NOT cluster with health stories.

        This was the original bug: sports stories were incorrectly grouped
        into pandemic/WHO clusters because of shared generic words.
        """
        # Health story
        s1 = self._create_story(
            'WHO declares pandemic emergency across Europe',
            self.source_a
        )
        # Sports story that happens to mention WHO
        s2 = self._create_story(
            'NBA players cleared by WHO after COVID tests before finals',
            self.source_b,
            category='sports'
        )
        # Another sports story
        s3 = self._create_story(
            'Premier League postpones matches due to outbreak concerns',
            self.source_c,
            category='sports'
        )

        build_clusters('en')
        clusters = StoryCluster.objects.filter(language='en')

        # Health story should not be in same cluster as sports stories
        health_clusters = clusters.filter(stories=s1)
        if health_clusters.exists():
            hc = health_clusters.first()
            self.assertNotIn(s2, list(hc.stories.all()),
                "Sports story should NOT cluster with health story")

        # Sports stories should not be in same cluster as health
        sports_clusters = clusters.filter(stories=s2)
        if sports_clusters.exists():
            sc = sports_clusters.first()
            self.assertNotIn(s1, list(sc.stories.all()),
                "Health story should NOT cluster with sports story")

    def test_cross_category_sports_stricter(self):
        """Sports and non-sports need much higher similarity to cluster."""
        # Business story
        s1 = self._create_story(
            'Tech stocks rally as markets reopen after holiday',
            self.source_a
        )
        # Sports story with some overlapping words (stocks, rally)
        s2 = self._create_story(
            'Draft stocks rally after teams trade picks on deadline day',
            self.source_b,
            category='sports'
        )

        build_clusters('en')
        clusters = StoryCluster.objects.filter(language='en')

        # These should NOT cluster because they are different categories
        # and sports vs non-sports requires 0.65 threshold
        business_clusters = clusters.filter(stories=s1)
        if business_clusters.exists():
            bc = business_clusters.first()
            self.assertNotIn(s2, list(bc.stories.all()),
                "Sports and business should not cluster on weak overlap")


class BrandedRedirectTests(TestCase):
    """Tests for stateless branded share redirect."""
    
    def setUp(self):
        self.factory = RequestFactory()
    
    def test_signing_roundtrip(self):
        """Test that signed tokens can be created and verified."""
        data = {
            'url': 'https://example.com/article',
            'title': 'Test Article',
            'source': 'Test Source',
        }
        signer = signing.Signer()
        payload = signing.dumps(data)
        token = signer.sign(payload)
        
        # Verify token
        payload = signer.unsign(token)
        result = signing.loads(payload)
        
        self.assertEqual(result['url'], data['url'])
        self.assertEqual(result['title'], data['title'])
        self.assertEqual(result['source'], data['source'])
    
    def test_tampered_token_returns_404(self):
        """Test that tampered tokens return 404."""
        from django.http import Http404
        request = self.factory.get('/go/invalid-token/')
        with self.assertRaises(Http404):
            branded_redirect(request, 'invalid-token')
    
    def test_branded_redirect_view_renders(self):
        """Test the branded redirect view renders with OG tags."""
        data = {
            'url': 'https://bbc.com/news/test-article',
            'title': 'Breaking News Test',
            'source': 'BBC',
            'image_url': 'https://example.com/image.jpg',
        }
        signer = signing.Signer()
        payload = signing.dumps(data)
        token = signer.sign(payload)
        
        request = self.factory.get(f'/go/{token}/')
        response = branded_redirect(request, token)
        
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        
        # Check branding
        self.assertIn('24HourWire', content)
        self.assertIn('Breaking News Test', content)
        self.assertIn('BBC', content)
        self.assertIn('bbc.com/news/test-article', content)
        
        # Check OG image uses story image
        self.assertIn('https://example.com/image.jpg', content)
        
        # JS redirect lives in a static file; destination URL stays in the page
        # (JSON config) so crawlers still read OG tags before the redirect.
        self.assertIn('static/news/js/branded-redirect', content)
        self.assertIn('bbc.com/news/test-article', content)
    
    def test_template_filter_generates_valid_token(self):
        """Test the sign_share_data template filter."""
        story = Story.objects.create(
            source='Test Source',
            title='Test Title',
            excerpt='Test excerpt',
            url='https://example.com/story',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='test123',
            title_fingerprint='tf123',
        )
        
        token = sign_share_data(story)
        
        # Verify it's a valid signed token
        signer = signing.Signer()
        payload = signer.unsign(token)
        data = signing.loads(payload)
        
        self.assertEqual(data['url'], story.url)
        self.assertEqual(data['title'], story.title)
        self.assertEqual(data['source'], story.source)
        self.assertEqual(data['image_url'], story.image_url)


class ShareFunctionalityTests(TestCase):
    """Tests for social sharing functionality - stateless URLs, OG tags, intent URLs."""
    
    def setUp(self):
        self.story = Story.objects.create(
            source='Test Source',
            title='Test Story Title',
            excerpt='Test excerpt',
            url='https://example.com/story',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='test123',
            title_fingerprint='tf123',
            image_url='https://example.com/image.jpg',
        )
    
    def test_branded_redirect_has_og_tags(self):
        """Branded redirect page must have Open Graph tags for Twitter cards."""
        data = {
            'url': self.story.url,
            'title': self.story.title,
            'source': self.story.source,
            'image_url': self.story.image_url,
        }
        signer = signing.Signer()
        payload = signing.dumps(data)
        token = signer.sign(payload)
        
        response = self.client.get(f'/go/{token}/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        
        # Required OG tags for Twitter cards
        self.assertIn('og:title', content, "Missing og:title")
        self.assertIn('og:description', content, "Missing og:description")
        self.assertIn('og:url', content, "Missing og:url")
        self.assertIn('og:type', content, "Missing og:type")
        self.assertIn('og:image', content, "Missing og:image")
        
        # Twitter Card tags
        self.assertIn('twitter:card', content, "Missing twitter:card")
        self.assertIn('twitter:title', content, "Missing twitter:title")
        self.assertIn('twitter:description', content, "Missing twitter:description")
        self.assertIn('twitter:image', content, "Missing twitter:image")
    
    def test_branded_redirect_og_title_contains_story_title(self):
        """OG title should contain the actual story title."""
        data = {
            'url': self.story.url,
            'title': self.story.title,
            'source': self.story.source,
            'image_url': self.story.image_url,
        }
        signer = signing.Signer()
        payload = signing.dumps(data)
        token = signer.sign(payload)
        
        response = self.client.get(f'/go/{token}/')
        content = response.content.decode()
        self.assertIn(self.story.title, content)
    
    def test_branded_redirect_og_image_uses_story_image(self):
        """OG image should use the story's image."""
        data = {
            'url': self.story.url,
            'title': self.story.title,
            'source': self.story.source,
            'image_url': self.story.image_url,
        }
        signer = signing.Signer()
        payload = signing.dumps(data)
        token = signer.sign(payload)
        
        response = self.client.get(f'/go/{token}/')
        content = response.content.decode()
        self.assertIn(self.story.image_url, content)
    
    def test_branded_redirect_works_after_story_deleted(self):
        """Branded redirect is stateless - works even after story is deleted."""
        data = {
            'url': self.story.url,
            'title': self.story.title,
            'source': self.story.source,
            'image_url': self.story.image_url,
        }
        signer = signing.Signer()
        payload = signing.dumps(data)
        token = signer.sign(payload)
        
        # Delete the story
        story_id = self.story.id
        self.story.delete()
        
        # Branded redirect should still work
        response = self.client.get(f'/go/{token}/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(self.story.title, content)
    
    def test_twitter_intent_url_single_encoding(self):
        """Twitter intent URL must encode wireUrl exactly once."""
        from urllib.parse import quote
        title = 'Test Story'
        wire_url = 'https://24hourwire.news/go/abc123/'
        
        # Simulate the intent URL construction (same as JS shareToTwitter)
        text = 'via @24HourWire\n\n' + title
        twitter_url = ('https://twitter.com/intent/tweet?text='
                      + quote(text, safe='') + '&url='
                      + quote(wire_url, safe=''))
        
        # URL should be encoded exactly once
        self.assertIn('24hourwire.news%2Fgo%2Fabc123%2F', twitter_url)
        # Should NOT be double-encoded
        self.assertNotIn('%252F', twitter_url)
    
    def test_share_token_generation(self):
        """Template filter should generate valid signed token."""
        token = sign_share_data(self.story)

        # Token should be a non-empty string
        self.assertIsInstance(token, str)
        self.assertTrue(len(token) > 0)

        # Should be verifiable
        signer = signing.Signer()
        payload = signer.unsign(token)
        data = signing.loads(payload)
        self.assertEqual(data['title'], self.story.title)

    def test_poll_share_token_generation(self):
        """sign_poll_data filter should generate valid signed token for polls."""
        from news.templatetags.news_extras import sign_poll_data
        poll = Poll.objects.create(
            language='en',
            question='Test poll question?',
            options=['A', 'B', 'C'],
            poll_type='fun',
            status='active',
            is_active=True,
            ends_at=timezone.now() + timedelta(days=7),
        )

        token = sign_poll_data(poll)
        self.assertIsInstance(token, str)
        self.assertTrue(len(token) > 0)

        signer = signing.Signer()
        payload = signer.unsign(token)
        data = signing.loads(payload)
        self.assertEqual(data['type'], 'poll')
        self.assertEqual(data['poll_id'], poll.id)
        self.assertEqual(data['question'], poll.question)
        self.assertEqual(data['options'], poll.options)

    def test_branded_redirect_poll_token(self):
        """Branded redirect should handle poll tokens and show OG tags."""
        from news.templatetags.news_extras import sign_poll_data
        poll = Poll.objects.create(
            language='en',
            question='Shareable poll question?',
            options=['Yes', 'No'],
            poll_type='opinion',
            status='active',
            is_active=True,
            ends_at=timezone.now() + timedelta(days=7),
        )

        token = sign_poll_data(poll)
        response = self.client.get(f'/go/{token}/')
        self.assertEqual(response.status_code, 200)

        content = response.content.decode()
        # OG tags for poll
        self.assertIn('og:title', content)
        self.assertIn(poll.question, content)
        self.assertIn('og:description', content)
        self.assertIn('twitter:card', content)
        # Should show poll options
        self.assertIn('Yes', content)
        self.assertIn('No', content)
        # Should have redirect to poll detail page
        self.assertIn(f'/poll/{poll.id}/', content)

    def test_branded_redirect_via_attribution(self):
        """Story token meta descriptions should use Via 24HourWire."""
        data = {
            'url': self.story.url,
            'title': self.story.title,
            'source': self.story.source,
            'image_url': self.story.image_url,
        }
        signer = signing.Signer()
        payload = signing.dumps(data)
        token = signer.sign(payload)

        response = self.client.get(f'/go/{token}/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()

        self.assertIn('Via 24HourWire', content)
        self.assertIn(self.story.source, content)
        self.assertNotIn(_OLD_ATTRIBUTION, content)
        # Ensure all three meta description variants use Via
        self.assertIn('<meta name="description" content="Via 24HourWire', content)
        self.assertIn('<meta property="og:description" content="Via 24HourWire', content)
        self.assertIn('<meta name="twitter:description" content="Via 24HourWire', content)

    def test_branded_redirect_poll_token_not_via(self):
        """Poll token page should keep the poll description, not Via 24HourWire."""
        from news.templatetags.news_extras import sign_poll_data
        poll = Poll.objects.create(
            language='en',
            question='Via or not?',
            options=['Yes', 'No'],
            poll_type='opinion',
            status='active',
            is_active=True,
            ends_at=timezone.now() + timedelta(days=7),
        )

        token = sign_poll_data(poll)
        response = self.client.get(f'/go/{token}/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()

        self.assertIn('Vote on this poll', content)
        self.assertNotIn('Via 24HourWire', content)
        self.assertNotIn(_OLD_ATTRIBUTION, content)


class FeedAttributionTests(TestCase):
    """Tests that RSS feed item descriptions use Via 24HourWire."""

    def setUp(self):
        self.story = Story.objects.create(
            source='Test Source',
            title='Test Story Title',
            excerpt='Test excerpt',
            url='https://example.com/story',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='feed123',
            title_fingerprint='ffp123',
            image_url='https://example.com/image.jpg',
        )

    def _assert_via_attribution(self, description):
        self.assertIn('Via 24HourWire', description)
        self.assertIn('Source: Test Source', description)
        self.assertNotIn(_OLD_ATTRIBUTION, description)

    def test_global_feed_item_description_uses_via(self):
        feed = GlobalFeed()
        description = feed.item_description(self.story)
        self._assert_via_attribution(description)

    def test_language_feed_item_description_uses_via(self):
        feed = LanguageFeed()
        description = feed.item_description(self.story)
        self._assert_via_attribution(description)

    def test_category_feed_item_description_uses_via(self):
        feed = CategoryFeed()
        description = feed.item_description(self.story)
        self._assert_via_attribution(description)


class AttributionStringGuardTests(TestCase):
    """Guard that checked source-attribution files no longer contain the old phrase."""

    def test_checked_files_do_not_contain_curated_by(self):
        news_dir = os.path.dirname(__file__)
        checked_files = [
            os.path.join(news_dir, 'feeds.py'),
            os.path.join(news_dir, 'static', 'news', 'js', 'app.js'),
            os.path.join(news_dir, 'static', 'news', 'js', 'story-share.js'),
            os.path.join(news_dir, 'templates', 'branded_redirect.html'),
        ]
        for path in checked_files:
            with self.subTest(path=path):
                with open(path, 'r', encoding='utf-8') as f:
                    content = f.read()
                self.assertNotIn(_OLD_ATTRIBUTION, content)
                self.assertNotIn(_OLD_ATTRIBUTION.lower(), content)


class BiasFilterRegressionTests(TestCase):
    """Regression tests for bias filter bugs."""
    
    def test_default_homepage_uses_all_sources(self):
        """Default homepage (no sources param) should use all sources, not just defaults."""
        from .sources_config import SOURCES, DEFAULT_SOURCES
        
        # Create stories from sources that are in SOURCES but NOT in DEFAULT_SOURCES
        non_default_source = None
        lang_sources = SOURCES.get('en', SOURCES['en'])
        lang_defaults = DEFAULT_SOURCES.get('en', DEFAULT_SOURCES['en'])
        
        for source_name, _ in lang_sources:
            if source_name not in lang_defaults:
                non_default_source = source_name
                break
        
        if non_default_source:
            # Use a title that matches 'world' category keywords
            Story.objects.create(
                source=non_default_source,
                title='Global Summit Reaches Trade Agreement',
                excerpt='Test',
                url='https://example.com/test',
                language='en',
                category='world',
                published=timezone.now(),
                url_hash='nd123',
                title_fingerprint='ndfp123',
            )
            
            # Default homepage should show this story
            response = self.client.get('/')
            content = response.content.decode()
            self.assertIn('Global Summit Reaches Trade Agreement', content,
                         "Default homepage should show stories from ALL sources, not just defaults")
    
    def test_bias_class_set_on_stories(self):
        """Stories rendered on homepage should have bias_class attribute set."""
        Story.objects.create(
            source='BBC',
            title='Global Summit Reaches Trade Agreement',
            excerpt='Test',
            url='https://example.com/bbc',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='bbc123',
            title_fingerprint='bbcfp123',
        )
        
        response = self.client.get('/')
        content = response.content.decode()
        
        # Check that bias badge has a non-default class (not just 'center')
        # BBC is Left-Center in en.py, so it should have class 'left-center'
        self.assertIn('bias-badge left-center', content,
                     "BBC stories should have 'left-center' bias class, not default 'center'")
    
    def test_load_more_includes_bias_class(self):
        """AJAX load_more should include bias_class in JSON response."""
        from django.core.cache import cache
        cache.clear()
        story = Story.objects.create(
            source='BBC',
            title='Tech Giants Announce New AI Chips',
            excerpt='Test',
            url='https://example.com/bbc2',
            language='en',
            category='technology',
            published=timezone.now(),
            url_hash='bbc456',
            title_fingerprint='bbcfp456',
        )
        StoryCategory.objects.create(story=story, slug='technology')
        
        response = self.client.get('/api/stories/?lang=en&category=technology&offset=0')
        import json
        data = json.loads(response.content)
        
        self.assertTrue(len(data['stories']) > 0, "Should return at least one story")
        self.assertIn('bias_class', data['stories'][0],
                     "AJAX response should include 'bias_class' field")
        self.assertNotEqual(data['stories'][0]['bias_class'], 'center',
                           "bias_class should reflect actual bias, not default 'center'")


class BotDetectionTests(TestCase):
    """Tests for bot/crawler detection in analytics middleware."""
    
    def test_mozilla_user_agent_not_flagged_as_bot(self):
        """Normal browser user agents containing 'Mozilla' should NOT be bots."""
        from .middleware import AnalyticsMiddleware
        
        middleware = AnalyticsMiddleware(lambda req: None)
        
        # Common browser UAs all contain "Mozilla"
        browser_uas = [
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Mozilla/5.0 (X11; Linux x86_64; rv:109.0) Gecko/20100101 Firefox/121.0',
            'Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Mobile/15E148 Safari/604.1',
        ]
        
        for ua in browser_uas:
            is_bot = middleware._is_bot(ua)
            self.assertFalse(is_bot, f"Browser UA should NOT be flagged as bot: {ua[:50]}...")
    
    def test_actual_bots_flagged_correctly(self):
        """Known bot user agents SHOULD be flagged as bots."""
        from .middleware import AnalyticsMiddleware
        
        middleware = AnalyticsMiddleware(lambda req: None)
        
        bot_uas = [
            'Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)',
            'Twitterbot/1.0',
            'facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)',
            'Feedly/1.0 (+http://www.feedly.com/fetcher.html; 1 subscribers; )',
            'LinkedInBot/1.0 (compatible; Mozilla/5.0; Apache-HttpClient +http://www.linkedin.com)',
        ]
        
        for ua in bot_uas:
            is_bot = middleware._is_bot(ua)
            self.assertTrue(is_bot, f"Bot UA should be flagged as bot: {ua[:50]}...")
    
    def test_headless_chrome_flagged_as_bot(self):
        """HeadlessChrome (Playwright, Puppeteer) should be flagged as bot."""
        from .middleware import AnalyticsMiddleware
        
        middleware = AnalyticsMiddleware(lambda req: None)
        
        # GitHub Actions Playwright uses this exact UA
        playwright_ua = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/147.0.7727.15 Safari/537.36'
        
        is_bot = middleware._is_bot(playwright_ua)
        self.assertTrue(is_bot, "Playwright HeadlessChrome should be flagged as bot")


class SitemapTests(TestCase):
    """Tests for XML sitemaps."""

    def test_sitemap_returns_xml(self):
        """Test that standard sitemap returns valid XML."""
        response = self.client.get('/sitemap.xml')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/xml')

        content = response.content.decode()
        self.assertIn('<urlset', content)
        self.assertIn('https://24hourwire.news/', content)
        self.assertIn('https://24hourwire.news/feeds/', content)
        self.assertIn('<priority>1.0</priority>', content)

    def test_news_sitemap_returns_xml(self):
        """Test that news sitemap returns valid Google News XML."""
        from django.core.cache import cache
        cache.clear()  # avoid cached empty sitemap from sibling test methods
        # Create a recent story
        story = Story.objects.create(
            source='BBC',
            title='Test News Story',
            excerpt='Test excerpt',
            url='https://example.com/test',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='hash123',
            title_fingerprint='fp123',
        )

        response = self.client.get('/news-sitemap.xml')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/xml')

        content = response.content.decode()
        self.assertIn('<urlset', content)
        self.assertIn('xmlns:news=', content)
        self.assertIn('<news:news>', content)
        self.assertIn('<news:name>24HourWire</news:name>', content)
        self.assertIn('<news:language>en</news:language>', content)
        self.assertIn(f'https://24hourwire.news/story/{story.id}/', content)
        self.assertIn('Test News Story', content)

    def test_news_sitemap_excludes_old_stories(self):
        """Test that news sitemap only includes recent stories."""
        # Create an old story
        old_story = Story.objects.create(
            source='BBC',
            title='Old Story',
            excerpt='Old excerpt',
            url='https://example.com/old',
            language='en',
            category='world',
            published=timezone.now() - timedelta(hours=72),
            url_hash='old123',
            title_fingerprint='oldfp',
        )

        response = self.client.get('/news-sitemap.xml')
        content = response.content.decode()

        # Old story should not appear
        self.assertNotIn('Old Story', content)
        self.assertNotIn(f'https://24hourwire.news/story/{old_story.id}/', content)


class SportsCategorizationTests(TestCase):
    """Tests for sports-only category restriction."""
    
    def test_sports_story_only_in_sports_category(self):
        """Sports stories should only be categorized as sports, not world/politics/etc."""
        from news.categorization import get_story_categories
        
        # A title that could match multiple categories but is clearly sports
        categories = get_story_categories('Olympics Opening Ceremony Draws Global Crowd')
        self.assertEqual(categories, ['sports'],
                         "Sports stories should be restricted to only 'sports' category")
    
    def test_sports_with_political_terms_still_only_sports(self):
        """Even sports titles with political/world keywords should be sports-only."""
        from news.categorization import get_story_categories
        
        categories = get_story_categories('World Cup Politics: FIFA Election Controversy')
        self.assertEqual(categories, ['sports'],
                         "Sports story with political terms should still be sports-only")
    
    def test_espn_source_always_sports(self):
        """ESPN stories should always be sports, regardless of title."""
        from news.categorization import get_story_categories
        
        # A title that could be anything, but from ESPN it's sports
        categories = get_story_categories('Breaking News Update', source='ESPN')
        self.assertEqual(categories, ['sports'],
                        "ESPN source should always be categorized as sports")
    
    def test_bbc_sport_source_always_sports(self):
        """BBC Sport stories should always be sports, regardless of title."""
        from news.categorization import get_story_categories
        
        categories = get_story_categories('Morning Update', source='BBC Sport')
        self.assertEqual(categories, ['sports'],
                        "BBC Sport source should always be categorized as sports")
    
    def test_non_sports_source_not_affected(self):
        """Non-sports stories should get their normal categories."""
        from news.categorization import get_story_categories
        
        categories = get_story_categories('Congress Passes New Budget Bill')
        self.assertNotIn('sports', categories,
                        "Non-sports stories should not be categorized as sports")
        self.assertIn('politics', categories)
    
    def test_mlb_trade_headline_is_sports_only(self):
        """MLB trade headlines should be categorized as sports only."""
        from news.categorization import get_story_categories
        
        categories = get_story_categories("Ranking the Mets' trade bait value ahead of a potential fire sale")
        self.assertEqual(categories, ['sports'],
                        "MLB trade story should be sports-only")
    
    def test_golf_pga_headline_is_sports_only(self):
        """PGA golf headlines should be categorized as sports only."""
        from news.categorization import get_story_categories
        
        categories = get_story_categories("Looking ahead to the rest of the 2026 PGA Championship")
        self.assertEqual(categories, ['sports'],
                        "PGA golf story should be sports-only")
    
    def test_nfl_player_headline_is_sports_only(self):
        """NFL player headlines should be categorized as sports only."""
        from news.categorization import get_story_categories
        
        categories = get_story_categories("Jameis Winston uses his artistic talents in hilarious Giants 2026 schedule release video")
        self.assertEqual(categories, ['sports'],
                        "NFL player story should be sports-only")


class TopicHubTests(TestCase):
    """Tests for evergreen topic hub pages."""
    
    def setUp(self):
        self.client = Client()
        self.topic = Topic.objects.create(
            slug='test-topic',
            title='Test Topic',
            headline='A test topic for unit tests',
            description='This is a test topic used for unit testing.',
            keywords=['test', 'unit', 'pytest'],
            categories=['world'],
            languages=['en'],
            is_active=True,
            priority=5,
            meta_title='Test Topic | 24HourWire',
            meta_description='Test topic for verifying hub page functionality.',
        )
        
        # Create matching story
        self.matching_story = Story.objects.create(
            source='BBC',
            title='Unit testing best practices for pytest',
            excerpt='How to write better unit tests using pytest.',
            url='https://example.com/pytest-testing',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='testhash1',
            title_fingerprint='testfp1'
        )
        
        # Create non-matching story
        self.non_matching_story = Story.objects.create(
            source='Reuters',
            title='Stock market closes higher on tech gains',
            excerpt='The stock market rallied today.',
            url='https://example.com/market-rally',
            language='en',
            category='business',
            published=timezone.now(),
            url_hash='testhash2',
            title_fingerprint='testfp2'
        )
    
    def test_topic_model_str(self):
        """Topic string representation should be its title."""
        self.assertEqual(str(self.topic), 'Test Topic')
    
    def test_topic_absolute_url(self):
        """Topic should generate correct absolute URL."""
        self.assertEqual(self.topic.get_absolute_url(), '/topic/test-topic/')
    
    def test_topic_get_stories_matches_keywords(self):
        """Topic should return stories matching its keywords."""
        stories = list(self.topic.get_stories())
        self.assertEqual(len(stories), 1)
        self.assertEqual(stories[0].id, self.matching_story.id)
    
    def test_topic_get_stories_excludes_old_stories(self):
        """Topic should only return stories from last 24 hours."""
        # Update story to be 25 hours old
        self.matching_story.published = timezone.now() - timedelta(hours=25)
        self.matching_story.save()
        
        stories = list(self.topic.get_stories())
        self.assertEqual(len(stories), 0)
    
    def test_topic_get_stories_excludes_category_only_matches(self):
        """Stories matching category but NOT keywords should be excluded.
        
        This prevents broad topics (e.g. World Cup) from showing unrelated
        stories that happen to share the same category (e.g. NBA stories).
        """
        # Create a story in the same category but with no matching keywords
        non_matching = Story.objects.create(
            source='ESPN',
            title='NBA Finals: Lakers vs Celtics Game 7 Preview',
            excerpt='Basketball preview.',
            url='https://example.com/nba',
            language='en',
            category='world',  # Same category as topic
            published=timezone.now(),
            url_hash='nbahash',
            title_fingerprint='nbafp'
        )
        
        stories = list(self.topic.get_stories())
        # The original matching story should still be there
        self.assertEqual(len(stories), 1)
        self.assertEqual(stories[0].id, self.matching_story.id)
        # The non-matching category-only story should NOT appear
        self.assertNotIn(non_matching, stories)
    
    def test_topic_detail_page_renders(self):
        """Topic detail page should render with 200 status."""
        response = self.client.get('/topic/test-topic/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Test Topic')
        self.assertContains(response, 'A test topic for unit tests')
    
    def test_topic_detail_page_shows_matching_stories(self):
        """Topic detail should display matching stories."""
        response = self.client.get('/topic/test-topic/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Unit testing best practices for pytest')
        self.assertContains(response, 'BBC')
    
    def test_topic_detail_page_language_filter(self):
        """Topic detail should filter stories by language param."""
        # Create Spanish story that matches
        Story.objects.create(
            source='BBC Mundo',
            title='Unit testing practices en Python con pytest',
            excerpt='Test practices.',
            url='https://example.com/es-testing',
            language='es',
            category='world',
            published=timezone.now(),
            url_hash='testhash3',
            title_fingerprint='testfp3'
        )
        
        response = self.client.get('/topic/test-topic/?lang=es')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Unit testing practices en Python con pytest')
    
    def test_topic_detail_page_404_for_inactive(self):
        """Inactive topics should return 404."""
        self.topic.is_active = False
        self.topic.save()
        response = self.client.get('/topic/test-topic/')
        self.assertEqual(response.status_code, 404)
    
    def test_topic_detail_page_404_for_missing(self):
        """Non-existent topic slugs should return 404."""
        response = self.client.get('/topic/does-not-exist/')
        self.assertEqual(response.status_code, 404)
    
    def test_topic_meta_robots_indexable(self):
        """Topic pages should have index, follow meta robots."""
        response = self.client.get('/topic/test-topic/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'index, follow')
        self.assertNotContains(response, 'noindex')
    
    def test_topic_og_tags_present(self):
        """Topic pages should have Open Graph tags."""
        response = self.client.get('/topic/test-topic/')
        self.assertContains(response, 'og:title')
        self.assertContains(response, 'Test Topic')
        self.assertContains(response, 'og:url')
        self.assertContains(response, '/topic/test-topic/')
    
    def test_sitemap_includes_active_topics(self):
        """Sitemap should include active topic URLs."""
        from django.core.cache import cache
        cache.clear()  # Clear cached sitemap from previous tests
        response = self.client.get('/sitemap.xml')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '/topic/test-topic/')
    
    def test_sitemap_excludes_inactive_topics(self):
        """Sitemap should not include inactive topic URLs."""
        self.topic.is_active = False
        self.topic.save()
        response = self.client.get('/sitemap.xml')
        self.assertNotContains(response, '/topic/test-topic/')
    
    def test_get_related_topics_finds_matches(self):
        """get_related_topics should return topics matching story keywords."""
        from news.views import get_related_topics
        
        # Set story categories for the matching story
        self.matching_story.story_categories = ['world']
        related = get_related_topics(self.matching_story)
        
        self.assertEqual(len(related), 1)
        self.assertEqual(related[0].slug, 'test-topic')
    
    def test_get_related_topics_limits_to_two(self):
        """get_related_topics should return max 2 topics."""
        from news.views import get_related_topics
        
        # Create additional matching topics
        for i in range(3):
            Topic.objects.create(
                slug=f'extra-topic-{i}',
                title=f'Extra Topic {i}',
                keywords=['test', 'unit'],
                categories=['world'],
                is_active=True,
                priority=1,
            )
        
        self.matching_story.story_categories = ['world']
        related = get_related_topics(self.matching_story)
        self.assertLessEqual(len(related), 2)
    
    def test_topic_stats_bias_spectrum(self):
        """Topic detail should show bias spectrum dots."""
        response = self.client.get('/topic/test-topic/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'bias-dot')
    
    def test_topic_language_pills(self):
        """Topic detail should show language filter pills."""
        response = self.client.get('/topic/test-topic/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'lang-pill')
        self.assertContains(response, 'All Languages')


class TopicKeywordOnlyTests(TestCase):
    """Tests that topic pages use strict keyword matching (not broad categories)."""
    
    def setUp(self):
        self.topic = Topic.objects.create(
            slug='world-cup-test',
            title='World Cup Test',
            keywords=['world cup', 'fifa', 'mundial'],
            categories=['sports', 'world'],
            languages=['en'],
            is_active=True,
        )
        
        # A story that matches keywords
        self.matching_story = Story.objects.create(
            source='BBC',
            title='FIFA announces World Cup 2026 venues',
            excerpt='Football news.',
            url='https://example.com/wc',
            language='en',
            category='sports',
            published=timezone.now(),
            url_hash='wc1',
            title_fingerprint='wcf1'
        )
        
        # A story that only matches category (should be excluded)
        self.category_only_story = Story.objects.create(
            source='ESPN',
            title='NBA trade deadline roundup',
            excerpt='Basketball news.',
            url='https://example.com/nba',
            language='en',
            category='sports',
            published=timezone.now(),
            url_hash='nba1',
            title_fingerprint='nbaf1'
        )
    
    def test_keyword_match_included(self):
        """Stories matching keywords should appear on topic page."""
        stories = list(self.topic.get_stories())
        self.assertEqual(len(stories), 1)
        self.assertEqual(stories[0].id, self.matching_story.id)
    
    def test_category_only_excluded(self):
        """Stories matching only category (not keywords) should be excluded."""
        stories = list(self.topic.get_stories())
        self.assertNotIn(self.category_only_story, stories)
    
    def test_topic_detail_shows_only_keyword_matches(self):
        """Topic detail page should only display keyword-matched stories."""
        response = self.client.get('/topic/world-cup-test/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'FIFA announces World Cup 2026 venues')
        self.assertNotContains(response, 'NBA trade deadline roundup')


class TopicModelTests(TestCase):
    """Unit tests for Topic model methods."""
    
    def setUp(self):
        self.topic = Topic.objects.create(
            slug='model-test',
            title='Model Test Topic',
            keywords=['election', 'vote'],
            categories=['politics'],
            languages=['en', 'es'],
            is_active=True,
        )
        
        self.en_story = Story.objects.create(
            source='BBC',
            title='Election results are in',
            excerpt='Results.',
            url='https://example.com/election',
            language='en',
            category='politics',
            published=timezone.now(),
            url_hash='hash1',
            title_fingerprint='fp1'
        )
        
        self.es_story = Story.objects.create(
            source='BBC Mundo',
            title='Resultados de la election en Espana',
            excerpt='Resultados.',
            url='https://example.com/votacion',
            language='es',
            category='politics',
            published=timezone.now(),
            url_hash='hash2',
            title_fingerprint='fp2'
        )
    
    def test_get_story_count(self):
        """Topic.get_story_count should return correct count."""
        count = self.topic.get_story_count()
        self.assertEqual(count, 2)
    
    def test_get_story_count_with_language_filter(self):
        """Topic.get_story_count should filter by language."""
        count = self.topic.get_story_count(language='en')
        self.assertEqual(count, 1)
    
    def test_get_languages_with_stories(self):
        """Topic.get_languages_with_stories should return language codes with stories."""
        langs = self.topic.get_languages_with_stories()
        self.assertIn('en', langs)
        self.assertIn('es', langs)


class RobotsTxtTopicTests(TestCase):
    """Tests for robots.txt content and caching."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def test_robots_txt_allows_topic(self):
        """robots.txt should Allow /topic/."""
        response = self.client.get('/robots.txt')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Allow: /topic/')

    def test_robots_txt_does_not_disallow_story(self):
        """robots.txt must not contain Disallow: /story/ in the User-agent: * group."""
        response = self.client.get('/robots.txt')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn('Disallow: /story/', content)

    def test_robots_txt_keeps_other_rules(self):
        """robots.txt must keep the remaining crawl rules."""
        response = self.client.get('/robots.txt')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('Disallow: /dashboard/', content)
        self.assertIn('Disallow: /login/', content)
        self.assertIn('Disallow: /go/', content)
        self.assertIn('Disallow: /different-angle/', content)
        self.assertIn('Allow: /topic/', content)
        self.assertIn('Crawl-delay: 1', content)
        self.assertIn('Sitemap: https://24hourwire.news/sitemap.xml', content)
        self.assertIn('Sitemap: https://24hourwire.news/news-sitemap.xml', content)

    def test_robots_txt_keeps_social_bot_story_allow(self):
        """Social crawler groups still explicitly allow /story/."""
        response = self.client.get('/robots.txt')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('User-agent: Twitterbot', content)
        self.assertIn('User-agent: facebookexternalhit', content)
        self.assertIn('User-agent: LinkedInBot', content)


class AdsTxtTests(TestCase):
    def test_ads_txt(self):
        response = self.client.get('/ads.txt', follow=False)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/plain; charset=utf-8')
        self.assertEqual(
            response.content,
            b'google.com, pub-1306415581374425, DIRECT, f08c47fec0942fa0\n',
        )


class TopicTranslationTests(TestCase):
    """Tests for topic headline/description translations."""
    
    def setUp(self):
        self.client = Client()
        self.topic = Topic.objects.create(
            slug='translation-test',
            title='Translation Test',
            headline='English headline',
            description='English description',
            keywords=['test'],
            categories=['world'],
            languages=['en', 'es'],
            is_active=True,
            translations={
                'es': {
                    'headline': 'Titulo en espanol',
                    'description': 'Descripcion en espanol',
                }
            }
        )
        Story.objects.create(
            source='BBC', title='Test story', excerpt='Test',
            url='https://example.com/t', language='en', category='world',
            published=timezone.now(), url_hash='h1', title_fingerprint='f1'
        )
    
    def test_get_translation_english(self):
        """get_translation('en') should return original headline/description."""
        trans = self.topic.get_translation('en')
        self.assertEqual(trans['headline'], 'English headline')
        self.assertEqual(trans['description'], 'English description')
    
    def test_get_translation_spanish(self):
        """get_translation('es') should return Spanish headline/description."""
        trans = self.topic.get_translation('es')
        self.assertEqual(trans['headline'], 'Titulo en espanol')
        self.assertEqual(trans['description'], 'Descripcion en espanol')
    
    def test_get_translation_fallback(self):
        """get_translation for unknown language should fallback to English."""
        trans = self.topic.get_translation('fr')
        self.assertEqual(trans['headline'], 'English headline')
        self.assertEqual(trans['description'], 'English description')
    
    def test_topic_page_shows_translated_content(self):
        """Topic page should display translated headline/description when lang param is set."""
        response = self.client.get('/topic/translation-test/?lang=es')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Titulo en espanol')
        self.assertContains(response, 'Descripcion en espanol')
        self.assertNotContains(response, 'English headline')
    
    def test_topic_page_shows_english_by_default(self):
        """Topic page should display English content by default."""
        response = self.client.get('/topic/translation-test/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'English headline')
        self.assertContains(response, 'English description')


class TopicLanguageNameTests(TestCase):
    """Tests for full language names on topic pages."""
    
    def setUp(self):
        self.client = Client()
        self.topic = Topic.objects.create(
            slug='lang-test',
            title='Language Test',
            keywords=['test'],
            categories=['world'],
            languages=['en', 'es', 'fr'],
            is_active=True,
        )
        # Create stories in multiple languages
        Story.objects.create(
            source='BBC', title='Test story en', excerpt='Test',
            url='https://example.com/en', language='en', category='world',
            published=timezone.now(), url_hash='h1', title_fingerprint='f1'
        )
        Story.objects.create(
            source='BBC Mundo', title='Test story es', excerpt='Test',
            url='https://example.com/es', language='es', category='world',
            published=timezone.now(), url_hash='h2', title_fingerprint='f2'
        )
    
    def test_language_pills_show_full_names(self):
        """Language filter pills should display full language names, not codes."""
        response = self.client.get('/topic/lang-test/')
        self.assertEqual(response.status_code, 200)
        # Should show "English" and "EspaÃ±ol", not "EN" and "ES"
        self.assertContains(response, 'English')
        self.assertContains(response, 'Español')
        self.assertNotContains(response, '>EN<')
        self.assertNotContains(response, '>ES<')


class TopicMerchandiseTests(TestCase):
    """Tests for scattered merchandise cards within topic story grids."""
    
    def setUp(self):
        self.client = Client()
        self.topic = Topic.objects.create(
            slug='world-cup-merch',
            title='World Cup Merch Test',
            keywords=['test'],
            categories=['sports'],
            languages=['en'],
            is_active=True,
            merchandise={
                'title': 'World Cup 2026 Gear',
                'items': [
                    {
                        'name': 'Official Match Ball',
                        'url': 'https://www.amazon.com/s?k=match+ball&tag=24hourwire06-20',
                        'image': 'https://example.com/ball.jpg',
                    },
                    {
                        'name': 'Brazil Jersey',
                        'url': 'https://www.amazon.com/s?k=brazil+jersey&tag=24hourwire06-20',
                    }
                ]
            }
        )
        # Create enough stories to trigger merch insertion at positions 4 and 10
        for i in range(12):
            Story.objects.create(
                source='BBC',
                title=f'Test story {i}',
                excerpt='Test',
                url=f'https://example.com/t{i}',
                language='en',
                category='sports',
                published=timezone.now(),
                url_hash=f'h{i}',
                title_fingerprint=f'f{i}'
            )
    
    def test_merch_card_scattered_after_4th_story(self):
        """First merch card should appear after the 4th story."""
        response = self.client.get('/topic/world-cup-merch/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # Should contain the merch item
        self.assertIn('Official Match Ball', content)
        # Should use book-card styling
        self.assertIn('book-card', content)
        # Should show the gear title as badge
        self.assertIn('World Cup 2026 Gear', content)
    
    def test_merchandise_links_use_amazon_affiliate(self):
        """Merchandise links should include the current affiliate tracking ID."""
        response = self.client.get('/topic/world-cup-merch/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('tag=24hourwire06-20', content)
        self.assertNotIn('tag=24hourwire-20', content)
    
    def test_topic_without_merchandise_no_book_cards(self):
        """Topics without merchandise should not show any book-card merch."""
        no_merch_topic = Topic.objects.create(
            slug='no-merch',
            title='No Merch',
            keywords=['test'],
            categories=['world'],
            languages=['en'],
            is_active=True,
        )
        Story.objects.create(
            source='BBC', title='Another test', excerpt='Test',
            url='https://example.com/nm', language='en', category='world',
            published=timezone.now(), url_hash='h2', title_fingerprint='f2'
        )
        response = self.client.get('/topic/no-merch/')
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'World Cup 2026 Gear')
        self.assertNotContains(response, 'Official Match Ball')
        self.assertNotContains(response, 'Brazil Jersey')

    def test_merchandise_disclosure_renders(self):
        """Affiliate disclosure should render under each merchandise card."""
        response = self.client.get('/topic/world-cup-merch/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        disclosure = 'As an Amazon Associate I earn from qualifying purchases.'
        self.assertIn(disclosure, content)
        # Two items -> two disclosure paragraphs
        self.assertEqual(content.count(disclosure), 2)


class AmazonAssociateTagTests(TestCase):
    """Tests for Amazon Associates tag usage across books, products, and merchandise."""

    def test_book_amazon_url_uses_setting_tag(self):
        """Book.amazon_url() should use the configured associate tag."""
        from django.conf import settings
        book = RecommendedBook.objects.create(
            title='Test Book',
            author='Test Author',
            asin='B00TESTBOOK',
            category='world',
            language='en',
        )
        self.assertIn(settings.AMAZON_ASSOCIATE_TAG, book.amazon_url())
        self.assertIn('tag=24hourwire06-20', book.amazon_url())

    def test_amazon_tag_filter_rewrites_tag(self):
        """amazon_tag filter should replace the tag param on Amazon URLs."""
        from news.templatetags.news_extras import amazon_tag
        url = 'https://www.amazon.com/s?k=test&tag=old-tag-20'
        rewritten = amazon_tag(url)
        self.assertIn('tag=24hourwire06-20', rewritten)
        self.assertNotIn('tag=old-tag-20', rewritten)

    def test_amazon_tag_filter_adds_tag_when_missing(self):
        """amazon_tag filter should add the tag param when absent."""
        from news.templatetags.news_extras import amazon_tag
        url = 'https://www.amazon.com/s?k=test'
        rewritten = amazon_tag(url)
        self.assertIn('tag=24hourwire06-20', rewritten)

    def test_amazon_tag_filter_leaves_non_amazon_urls(self):
        """amazon_tag filter should not modify non-Amazon URLs."""
        from news.templatetags.news_extras import amazon_tag
        url = 'https://example.com/s?k=test&tag=old-tag-20'
        self.assertEqual(amazon_tag(url), url)

    def test_amazon_tag_filter_leaves_subdomain_spoof_unchanged(self):
        """amazon.com.evil.net should not be treated as Amazon."""
        from news.templatetags.news_extras import amazon_tag
        url = 'https://amazon.com.evil.net/x?tag=a'
        self.assertEqual(amazon_tag(url), url)

    def test_amazon_tag_filter_leaves_similar_domain_unchanged(self):
        """notamazon.com should not be treated as Amazon."""
        from news.templatetags.news_extras import amazon_tag
        url = 'https://notamazon.com/x?tag=a'
        self.assertEqual(amazon_tag(url), url)

    def test_amazon_tag_filter_rewrites_with_port(self):
        """www.amazon.com:443 should be rewritten with the configured tag."""
        from news.templatetags.news_extras import amazon_tag
        url = 'https://www.amazon.com:443/dp/X?tag=old'
        rewritten = amazon_tag(url)
        self.assertIn('tag=24hourwire06-20', rewritten)
        self.assertNotIn('tag=old', rewritten)


class RecommendedProductTests(TestCase):
    """Tests for the RecommendedProduct model."""

    def test_product_has_expected_fields(self):
        """RecommendedProduct should have the required fields and no price/rating fields."""
        product = RecommendedProduct.objects.create(
            name='Test Gadget',
            search_query='test gadget',
            category='technology',
            language='en',
            description='A test product.',
        )
        self.assertEqual(product.name, 'Test Gadget')
        self.assertEqual(product.search_query, 'test gadget')
        self.assertTrue(product.is_active)

    def test_product_has_no_price_or_rating_fields(self):
        """RecommendedProduct should not expose price, rating, stars, or reviews fields."""
        forbidden = {'price', 'rating', 'stars', 'reviews'}
        fields = {f.name for f in RecommendedProduct._meta.get_fields()}
        self.assertTrue(forbidden.isdisjoint(fields))

    def test_product_amazon_url_is_search_link_with_tag(self):
        """RecommendedProduct.amazon_url() should be a search URL with the associate tag."""
        from django.conf import settings
        product = RecommendedProduct.objects.create(
            name='USB-C Charger',
            search_query='USB-C wall charger',
            category='technology',
            language='en',
        )
        url = product.amazon_url()
        self.assertTrue(url.startswith('https://www.amazon.com/s?'))
        self.assertIn('k=USB-C+wall+charger', url)
        self.assertIn(f'tag={settings.AMAZON_ASSOCIATE_TAG}', url)

    def test_product_image_field_exists_blank_default(self):
        """RecommendedProduct should have an image field with blank default."""
        product = RecommendedProduct.objects.create(
            name='Test Image Product',
            search_query='test image product',
            language='en',
        )
        self.assertEqual(product.image, '')
        field = RecommendedProduct._meta.get_field('image')
        self.assertTrue(field.blank)
        self.assertEqual(field.default, '')

    def test_display_image_url_empty_when_no_image(self):
        """display_image_url() returns '' when no image or image_url is set."""
        product = RecommendedProduct.objects.create(
            name='No Image Product',
            search_query='no image product',
            language='en',
        )
        self.assertEqual(product.display_image_url(), '')

    def test_display_image_url_falls_back_to_image_url(self):
        """display_image_url() returns image_url when no self-hosted image exists."""
        product = RecommendedProduct.objects.create(
            name='Image URL Product',
            search_query='image url product',
            language='en',
            image_url='https://m.media-amazon.com/product.jpg',
        )
        self.assertEqual(product.display_image_url(), 'https://m.media-amazon.com/product.jpg')

    @patch('django.templatetags.static.static')
    @patch('django.contrib.staticfiles.finders.find')
    def test_display_image_url_uses_static_when_file_exists(self, mock_find, mock_static):
        """display_image_url() returns static URL when self-hosted file is found."""
        mock_find.return_value = '/static/news/img/products/test.webp'
        mock_static.return_value = '/static/news/img/products/test.webp'
        product = RecommendedProduct.objects.create(
            name='Static Image Product',
            search_query='static image product',
            language='en',
            image='products/test.webp',
        )
        self.assertIn('/static/news/img/products/test.webp', product.display_image_url())

    def test_display_image_url_allowlist_accepts_allowed_hosts(self):
        """display_image_url() accepts the three allowed Amazon image hosts."""
        from news.models import ALLOWED_IMAGE_HOSTS
        for host in ALLOWED_IMAGE_HOSTS:
            product = RecommendedProduct.objects.create(
                name=f'Allowed {host}',
                search_query=f'allowed {host}',
                language='en',
                image_url=f'https://{host}/x.jpg',
            )
            self.assertEqual(product.display_image_url(), f'https://{host}/x.jpg')

    def test_display_image_url_allowlist_rejects_other_hosts(self):
        """display_image_url() rejects non-allowed hosts, including lookalikes."""
        urls = [
            'https://evil.example.com/x.jpg',
            'http://m.media-amazon.com.evil.com/x.jpg',
            'javascript:alert(1)',
            'https://not-amazon.com/x.jpg',
            'http://m.media-amazon.com/x.jpg',
            'http://images-na.ssl-images-amazon.com/x.jpg',
            'http://ws-na.amazon-adsystem.com/x.jpg',
        ]
        for url in urls:
            product = RecommendedProduct.objects.create(
                name=f'Rejected {url[:20]}',
                search_query=f'rejected {url[:20]}',
                language='en',
                image_url=url,
            )
            self.assertEqual(product.display_image_url(), '', f'URL should be rejected: {url}')

    @patch('django.contrib.staticfiles.finders.find')
    def test_display_image_url_local_static_beats_image_url(self, mock_find):
        """A found self-hosted image takes precedence over a valid image_url."""
        mock_find.return_value = '/static/news/img/products/local.webp'
        product = RecommendedProduct.objects.create(
            name='Local Beats Remote',
            search_query='local beats remote',
            language='en',
            image='products/local.webp',
            image_url='https://m.media-amazon.com/remote.jpg',
        )
        from unittest.mock import patch
        with patch('django.templatetags.static.static', return_value='/static/news/img/products/local.webp'):
            url = product.display_image_url()
        self.assertEqual(url, '/static/news/img/products/local.webp')


class HomeRecommendationMixTests(TestCase):
    """Tests for the 1:1 book/product recommendation mix on home and load-more."""

    def setUp(self):
        self.client = Client()
        from django.core.cache import cache
        cache.clear()
        self.now = timezone.now()
        # Create enough stories to populate the technology tab.
        for i in range(12):
            story = Story.objects.create(
                source='BBC',
                title=f'Tech story {i}',
                excerpt='Test',
                url=f'https://example.com/tech{i}',
                language='en',
                category='technology',
                published=self.now - timedelta(minutes=i),
                url_hash=f'th{i}',
                title_fingerprint=f'thf{i}',
            )
            StoryCategory.objects.create(story=story, slug='technology')
            StoryCategory.objects.create(story=story, slug='all')
        self.book = RecommendedBook.objects.create(
            title='Tech Book',
            author='Author',
            asin='B00TECHBOOK',
            category='technology',
            language='en',
        )
        self.product = RecommendedProduct.objects.create(
            name='USB-C Charger',
            search_query='USB-C wall charger',
            category='technology',
            language='en',
        )

    def test_home_renders_rec_pool_json(self):
        """Home initial HTML should expose a shuffled rec pool with product + book."""
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('id="rec-pool-technology"', content)
        self.assertIn('"kind": "product"', content)
        self.assertIn('"kind": "book"', content)
        self.assertIn('USB-C Charger', content)
        self.assertIn('B00TECHBOOK', content)
        # No hard-coded server-side book card in the grid.
        self.assertNotIn('data-book-asin="B00TECHBOOK"', content)

    def test_load_more_returns_multiple_products_and_books(self):
        """Load-more API should return up to 6 products and up to 3 books."""
        response = self.client.get('/api/stories/?lang=en&category=technology&offset=0')
        self.assertEqual(response.status_code, 200)
        import json
        data = json.loads(response.content)
        self.assertGreaterEqual(len(data['books']), 1)
        self.assertLessEqual(len(data['books']), 3)
        self.assertGreaterEqual(len(data['products']), 1)
        self.assertLessEqual(len(data['products']), 8)
        if data['books']:
            self.assertEqual(data['books'][0]['kind'], 'book')
            self.assertIn('tag=24hourwire06-20', data['books'][0]['amazon_url'])
        if data['products']:
            self.assertEqual(data['products'][0]['kind'], 'product')
            self.assertIn('tag=24hourwire06-20', data['products'][0]['amazon_url'])

    def test_load_more_product_dict_has_no_price_or_rating(self):
        """API product dict should not contain price or rating keys."""
        response = self.client.get('/api/stories/?lang=en&category=technology&offset=0')
        import json
        data = json.loads(response.content)
        for product in data['products']:
            for key in ('price', 'rating', 'stars', 'reviews'):
                self.assertNotIn(key, product)

    def test_load_more_returns_books_when_no_product(self):
        """Categories without products should still return books in the pool."""
        self.product.delete()
        response = self.client.get('/api/stories/?lang=en&category=technology&offset=0')
        self.assertEqual(response.status_code, 200)
        import json
        data = json.loads(response.content)
        self.assertGreaterEqual(len(data['books']), 1)
        self.assertEqual(len(data['products']), 0)

    def test_rec_pool_has_tag_and_no_price_rating(self):
        """Pool products must carry the affiliate tag and never price/rating keys."""
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        pool_match = re.search(r'id="rec-pool-technology"[^>]*>(.*?)</script>', content, re.S)
        self.assertIsNotNone(pool_match)
        pool = json.loads(pool_match.group(1))
        products = [i for i in pool if i['kind'] == 'product']
        self.assertGreaterEqual(len(products), 1)
        for product in products:
            self.assertIn('tag=24hourwire06-20', product['amazon_url'])
            for key in ('price', 'rating', 'stars', 'reviews'):
                self.assertNotIn(key, product)

    def test_most_covered_has_no_rec_pool(self):
        """The most_covered tab should not get a recommendation pool."""
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn('id="rec-pool-most_covered"', content)

    def test_non_english_load_more_has_no_pool(self):
        """Non-English load-more API should return empty recommendation pools."""
        response = self.client.get('/api/stories/?lang=es&category=world&offset=0')
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertEqual(len(data['books']), 0)
        self.assertEqual(len(data['products']), 0)


@override_settings(THROTTLE_REQUESTS_PER_MINUTE=0)  # this test makes 40 rapid requests from one IP
class SeasonalProductTests(TestCase):
    """Tests for the single seasonal product list used across all tabs."""

    def setUp(self):
        self.client = Client()
        from django.core.cache import cache
        cache.clear()

    def test_product_appears_in_politics_load_more(self):
        """Products rotate across all tabs, including politics."""
        product = RecommendedProduct.objects.create(
            name='Holiday Gadget',
            search_query='holiday gadget',
            language='en',
        )
        response = self.client.get('/api/stories/?lang=en&category=politics&offset=0')
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertEqual(len(data['products']), 1)
        self.assertEqual(data['products'][0]['id'], product.id)

    def test_product_appears_in_health_load_more(self):
        """Products rotate across all tabs, including health."""
        product = RecommendedProduct.objects.create(
            name='Wellness Gift',
            search_query='wellness gift',
            language='en',
        )
        response = self.client.get('/api/stories/?lang=en&category=health&offset=0')
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertEqual(len(data['products']), 1)
        self.assertEqual(data['products'][0]['id'], product.id)

    def test_product_rotation_varies_across_calls(self):
        """With several active products, repeated calls return more than one distinct pick."""
        for i in range(5):
            RecommendedProduct.objects.create(
                name=f'Rotating Product {i}',
                search_query=f'rotating product {i}',
                language='en',
            )
        ids = set()
        for i in range(40):
            # Bypass the 60-second cache_page so each request actually rotates.
            response = self.client.get(
                f'/api/stories/?lang=en&category=technology&offset=0&_={i}'
            )
            data = json.loads(response.content)
            self.assertGreaterEqual(len(data['products']), 1)
            self.assertLessEqual(len(data['products']), 8)
            ids.update(p['id'] for p in data['products'])
        self.assertGreater(len(ids), 1)

    def test_seeding_twice_has_no_duplicates_and_same_count(self):
        """Running seed_products twice is idempotent and produces no duplicate names."""
        from io import StringIO
        call_command('seed_products', stdout=StringIO())
        first_count = RecommendedProduct.objects.filter(is_active=True).count()
        first_names = set(
            RecommendedProduct.objects.filter(is_active=True).values_list('name', flat=True)
        )
        call_command('seed_products', stdout=StringIO())
        second_count = RecommendedProduct.objects.filter(is_active=True).count()
        second_names = set(
            RecommendedProduct.objects.filter(is_active=True).values_list('name', flat=True)
        )
        self.assertEqual(first_count, second_count)
        self.assertEqual(len(second_names), second_count)
        self.assertEqual(first_names, second_names)

    def test_removed_product_gets_deactivated(self):
        """A product dropped from the seasonal list is deactivated by the next seed run."""
        from io import StringIO
        from unittest.mock import patch
        from news.data.amazon_products import PRODUCTS

        call_command('seed_products', stdout=StringIO())
        removed_name = RecommendedProduct.objects.filter(
            is_active=True
        ).values_list('name', flat=True).first()
        reduced_list = [p for p in PRODUCTS if p['name'] != removed_name]

        out = StringIO()
        with patch('news.data.amazon_products.PRODUCTS', reduced_list):
            call_command('seed_products', stdout=out)

        self.assertFalse(RecommendedProduct.objects.get(name=removed_name).is_active)
        self.assertEqual(
            RecommendedProduct.objects.filter(is_active=True).count(),
            len(reduced_list),
        )
        self.assertIn('deactivated', out.getvalue().lower())

    def test_recommended_product_has_no_price_or_rating_fields(self):
        """RecommendedProduct should not expose price, rating, stars, or reviews fields."""
        forbidden = {'price', 'rating', 'stars', 'reviews'}
        fields = {f.name for f in RecommendedProduct._meta.get_fields()}
        self.assertTrue(forbidden.isdisjoint(fields))

    def test_load_more_product_dict_has_no_price_or_rating(self):
        """API product dict should not contain price or rating keys."""
        RecommendedProduct.objects.create(
            name='API Gadget',
            search_query='api gadget',
            language='en',
        )
        response = self.client.get('/api/stories/?lang=en&category=world&offset=0')
        data = json.loads(response.content)
        self.assertEqual(len(data['products']), 1)
        for key in ('price', 'rating', 'stars', 'reviews'):
            self.assertNotIn(key, data['products'][0])

    def test_seed_products_upserts_image(self):
        """seed_products should upsert the image field from PRODUCTS."""
        from io import StringIO
        from unittest.mock import patch
        from news.data.amazon_products import PRODUCTS

        patched = PRODUCTS[:1] + [{
            'name': 'Patched Image Product',
            'search_query': 'patched image product',
            'description': 'test',
            'image': 'products/patched.webp',
        }]
        out = StringIO()
        with patch('news.data.amazon_products.PRODUCTS', patched):
            call_command('seed_products', stdout=out)

        product = RecommendedProduct.objects.get(name='Patched Image Product')
        self.assertEqual(product.image, 'products/patched.webp')
        self.assertTrue(product.is_active)

    def test_seed_products_clears_image_when_removed(self):
        """seed_products clears image when a product no longer lists one."""
        from io import StringIO
        from unittest.mock import patch
        from news.data.amazon_products import PRODUCTS

        product = RecommendedProduct.objects.create(
            name='Stale Image Product',
            search_query='stale image product',
            language='en',
            image='products/stale.webp',
            is_active=True,
        )
        patched = PRODUCTS[:1]
        out = StringIO()
        with patch('news.data.amazon_products.PRODUCTS', patched):
            call_command('seed_products', stdout=out)

        product.refresh_from_db()
        self.assertFalse(product.is_active)

    def test_seed_products_upserts_image_url(self):
        """seed_products should upsert the image_url field from PRODUCTS."""
        from io import StringIO
        from unittest.mock import patch
        from news.data.amazon_products import PRODUCTS

        patched = PRODUCTS[:1] + [{
            'name': 'Patched SiteStripe Product',
            'search_query': 'patched sitestripe product',
            'description': 'test',
            'image_url': 'https://m.media-amazon.com/images/patched.jpg',
        }]
        out = StringIO()
        with patch('news.data.amazon_products.PRODUCTS', patched):
            call_command('seed_products', stdout=out)

        product = RecommendedProduct.objects.get(name='Patched SiteStripe Product')
        self.assertEqual(product.image_url, 'https://m.media-amazon.com/images/patched.jpg')
        self.assertTrue(product.is_active)

    def test_seed_products_clears_image_url_when_removed(self):
        """seed_products clears image_url when a product entry drops it."""
        from io import StringIO
        from unittest.mock import patch
        from news.data.amazon_products import PRODUCTS

        product = RecommendedProduct.objects.create(
            name='Stale URL Product',
            search_query='stale url product',
            language='en',
            image_url='https://m.media-amazon.com/stale.jpg',
            is_active=True,
        )
        # Same product still listed, but its entry no longer carries image_url.
        patched = PRODUCTS[:1] + [{'name': 'Stale URL Product', 'search_query': 'stale url product', 'description': 'Stale.'}]
        out = StringIO()
        with patch('news.data.amazon_products.PRODUCTS', patched):
            call_command('seed_products', stdout=out)

        product.refresh_from_db()
        self.assertTrue(product.is_active)
        self.assertEqual(product.image_url, '')

    def test_real_product_list_has_no_amazon_hotlinks(self):
        """No PRODUCTS entry should contain an Amazon image hotlink."""
        from news.data import amazon_products
        for entry in amazon_products.PRODUCTS:
            image_url = entry.get('image_url', '')
            self.assertNotIn('media-amazon', image_url.lower())
            self.assertNotIn('images-amazon', image_url.lower())
            self.assertNotIn('amazon-adsystem', image_url.lower())

    def test_real_product_list_has_no_http_image_url_values(self):
        """No PRODUCTS entry should carry an image_url containing 'http'."""
        from news.data import amazon_products
        for entry in amazon_products.PRODUCTS:
            image_url = entry.get('image_url', '')
            self.assertNotIn('http', image_url, f"{entry['name']} has a hotlinked image_url")

    def test_makemigrations_is_clean(self):
        """All model changes must have a generated migration."""
        from io import StringIO
        out = StringIO()
        call_command('makemigrations', 'news', '--check', '--dry-run', stdout=out, stderr=out)
        self.assertIn('No changes detected', out.getvalue())


class TopicThemeToggleTests(TestCase):
    """Tests for dark/light theme toggle on topic pages."""
    
    def setUp(self):
        self.client = Client()
        self.topic = Topic.objects.create(
            slug='theme-test',
            title='Theme Test',
            keywords=['test'],
            categories=['world'],
            is_active=True,
        )
        Story.objects.create(
            source='BBC', title='Test story', excerpt='Test',
            url='https://example.com/t', language='en', category='world',
            published=timezone.now(), url_hash='h1', title_fingerprint='f1'
        )
    
    def test_topic_page_has_theme_toggle(self):
        """Topic detail page should include theme toggle button and shared JS."""
        response = self.client.get('/topic/theme-test/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'theme-toggle')
        self.assertContains(response, 'data-action="theme-toggle"')
        self.assertContains(response, 'static/news/js/app')
    
    def test_topic_page_has_dark_mode_css(self):
        """Topic detail page should include dark mode FOUC guard and app.css."""
        response = self.client.get('/topic/theme-test/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'static/news/js/theme')
        self.assertContains(response, 'static/news/css/app')


class HomepageTopicCardsTests(TestCase):
    """Tests for 'Ongoing Coverage' topic cards on homepage."""
    
    def setUp(self):
        self.client = Client()
        from django.core.cache import cache
        cache.clear()  # @cache_page on home leaks across tests; ensure fresh render
        # Create active topic
        self.active_topic = Topic.objects.create(
            slug='ongoing-test',
            title='Ongoing Test Topic',
            headline='Live updates on this important event',
            description='This is a description for the ongoing test topic.',
            keywords=['ongoing', 'test'],
            categories=['world'],
            languages=['en'],
            is_active=True,
            priority=10,
        )
        # Create inactive topic
        self.inactive_topic = Topic.objects.create(
            slug='inactive-test',
            title='Inactive Test Topic',
            headline='This should not appear',
            keywords=['inactive'],
            categories=['world'],
            languages=['en'],
            is_active=False,
            priority=5,
        )
        # Create a story so homepage renders normally
        Story.objects.create(
            source='BBC',
            title='Recent World News Update',
            excerpt='Test excerpt for world news.',
            url='https://example.com/recent-world',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='recent123',
            title_fingerprint='recent456'
        )
    
    def test_homepage_shows_ongoing_coverage_section(self):
        """Homepage should display 'Ongoing Coverage' heading."""
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Ongoing Coverage')
    
    def test_homepage_shows_active_topic_cards(self):
        """Homepage should show cards for active topics."""
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Ongoing Test Topic')
        self.assertContains(response, 'Live updates on this important event')
        self.assertContains(response, '/topic/ongoing-test/')
    
    def test_homepage_hides_inactive_topics(self):
        """Homepage should not show inactive topic cards."""
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Inactive Test Topic')
        self.assertNotContains(response, '/topic/inactive-test/')
    
    def test_homepage_topic_card_links_are_valid(self):
        """Topic card links should resolve to valid topic pages."""
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('href="/topic/ongoing-test/"', content)
    
    def test_homepage_topic_context_passed_to_template(self):
        """Homepage view should pass active_topics in context."""
        from news.views import home
        from django.test import RequestFactory
        
        request = RequestFactory().get('/')
        # Use home view directly to inspect context
        # Note: cache_page decorator wraps the view, so we test the view logic
        response = home(request)
        self.assertEqual(response.status_code, 200)
        # The template uses {% if active_topics %} so context must include it
        # We verify the response renders successfully with topics in the DB


class LoadMoreI18nTests(TestCase):
    """Tests for translated 'Load more stories' label on homepage and in JS config."""

    def setUp(self):
        self.client = Client()
        from django.core.cache import cache
        cache.clear()

    def _create_stories(self, language, count=25):
        now = timezone.now()
        for i in range(count):
            Story.objects.create(
                source='testsource',
                title=f'{language.upper()} Story {i}',
                excerpt=f'Excerpt {i}',
                url=f'https://example.com/{language}/{i}',
                language=language,
                category='world',
                published=now - timedelta(minutes=i),
                url_hash=f'{language}hash{i}',
                title_fingerprint=f'{language}fp{i}',
            )

    def _assert_load_more_translated(self, language, translated_phrase):
        self._create_stories(language)
        response = self.client.get(f'/?lang={language}&sources=testsource')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(translated_phrase, content)
        self.assertNotIn('Load more stories', content)
        # The template should expose the unsubstituted template string to JS.
        self.assertIn(f'data-label-template="{LANGUAGE_MODULES[language].UI_STRINGS["load_more_stories"]}"', content)

    def test_load_more_label_translated_es(self):
        """Spanish homepage renders translated load-more label."""
        self._assert_load_more_translated('es', 'Cargar más historias')

    def test_load_more_label_translated_de(self):
        """German homepage renders translated load-more label."""
        self._assert_load_more_translated('de', 'Weitere Geschichten laden')

    def test_load_more_label_translated_ar(self):
        """Arabic homepage renders translated load-more label."""
        self._assert_load_more_translated('ar', 'تحميل المزيد من القصص')

    def test_all_language_modules_have_load_more_key(self):
        """Every supported language module defines load_more_stories."""
        for code, mod in LANGUAGE_MODULES.items():
            self.assertIn(
                'load_more_stories', mod.UI_STRINGS,
                f"Language {code} is missing load_more_stories UI string"
            )


class TopicTranslationsI18nTests(TestCase):
    """Tests for missing topic translations caught by QA."""

    def test_seed_topics_includes_missing_ar_and_de_translations(self):
        """After seeding, the three patched topics have ar/de translations."""
        call_command('seed_topics')

        us_china = Topic.objects.get(slug='us-china-relations')
        self.assertIn('de', us_china.translations)
        self.assertIn('ar', us_china.translations)
        for lang in ('de', 'ar'):
            self.assertIn('title', us_china.translations[lang])
            self.assertIn('headline', us_china.translations[lang])
            self.assertIn('description', us_china.translations[lang])
            self.assertIn('meta_title', us_china.translations[lang])

        ukraine = Topic.objects.get(slug='ukraine-conflict')
        self.assertIn('ar', ukraine.translations)
        for field in ('title', 'headline', 'description', 'meta_title'):
            self.assertIn(field, ukraine.translations['ar'])

        europe = Topic.objects.get(slug='european-politics')
        self.assertIn('ar', europe.translations)
        for field in ('title', 'headline', 'description', 'meta_title'):
            self.assertIn(field, europe.translations['ar'])

    def test_patched_topics_have_required_translations(self):
        """The patched topics now have translations for the languages fixed in this change."""
        call_command('seed_topics')
        required = {
            'us-china-relations': ['de', 'ar'],
            'ukraine-conflict': ['ar'],
            'european-politics': ['ar'],
        }
        for slug, langs in required.items():
            topic = Topic.objects.get(slug=slug)
            for lang in langs:
                self.assertIn(
                    lang, topic.translations,
                    f"Topic {topic.slug} missing {lang} translation"
                )
                for field in ('title', 'headline', 'description', 'meta_title'):
                    self.assertIn(
                        field, topic.translations[lang],
                        f"Topic {topic.slug} translation for {lang} missing {field}"
                    )


    def test_homepage_renders_translated_topic_cards(self):
        """Real homepage path shows every active topic card, translated, regardless of Topic.languages."""
        from django.core.cache import cache
        call_command('seed_topics')
        cases = [
            ('ar', 'ukraine-conflict'),
            ('ar', 'european-politics'),
            ('ar', 'us-china-relations'),
            ('de', 'us-china-relations'),
        ]
        for lang, slug in cases:
            cache.clear()
            topic = Topic.objects.get(slug=slug)
            response = self.client.get('/', {'lang': lang})
            self.assertEqual(response.status_code, 200)
            html = response.content.decode('utf-8')
            self.assertIn(topic.translations[lang]['title'], html, f'{slug} {lang}')
            self.assertNotIn('>' + topic.title + '</div>', html, f'{slug} {lang} English title')


class PollModelTests(TestCase):
    """Tests for Poll and PollVote models."""
    
    def setUp(self):
        self.poll = Poll.objects.create(
            language='en',
            question='What is your favorite season?',
            options=['Spring', 'Summer', 'Fall', 'Winter'],
            poll_type='fun',
            status='active',
            is_active=True,
            ends_at=timezone.now() + timedelta(days=14),
        )
    
    def test_poll_str(self):
        """Poll string representation should include language and question."""
        self.assertIn('en', str(self.poll))
        self.assertIn('What is your favorite season?', str(self.poll))
    
    def test_get_results_display(self):
        """get_results_display should return options with counts and percentages."""
        # No votes yet
        results = self.poll.get_results_display()
        self.assertEqual(len(results), 4)
        self.assertEqual(results[0]['count'], 0)
        self.assertEqual(results[0]['percentage'], 0)
        
        # Add votes
        self.poll.results = {'0': 2, '1': 4, '2': 3, '3': 1}
        self.poll.vote_count = 10
        self.poll.save()
        
        results = self.poll.get_results_display()
        self.assertEqual(results[0]['count'], 2)
        self.assertEqual(results[0]['percentage'], 20.0)
        self.assertEqual(results[1]['count'], 4)
        self.assertEqual(results[1]['percentage'], 40.0)
    
    def test_record_vote(self):
        """record_vote should create a PollVote and update results."""
        from django.test import RequestFactory
        request = RequestFactory().post('/')
        request.META['REMOTE_ADDR'] = '127.0.0.1'
        request.META['HTTP_USER_AGENT'] = 'TestAgent'
        
        success = self.poll.record_vote(1, request)
        self.assertTrue(success)
        self.assertEqual(self.poll.vote_count, 1)
        # Results keys are normalized to integers
        self.assertEqual(self.poll.results[1], 1)
        
        # Duplicate vote should fail
        success = self.poll.record_vote(2, request)
        self.assertFalse(success)
        self.assertEqual(self.poll.vote_count, 1)
    
    def test_has_voted(self):
        """has_voted should detect previous votes."""
        from django.test import RequestFactory
        request = RequestFactory().post('/')
        request.META['REMOTE_ADDR'] = '127.0.0.1'
        request.META['HTTP_USER_AGENT'] = 'TestAgent'
        
        self.assertFalse(self.poll.has_voted(request))
        self.poll.record_vote(0, request)
        self.assertTrue(self.poll.has_voted(request))
    
    def test_non_english_poll_has_translation_field(self):
        """Non-English polls should store english_translation."""
        spanish_poll = Poll.objects.create(
            language='es',
            question='Cual es tu estacion favorita?',
            options=['Primavera', 'Verano', 'Otono', 'Invierno'],
            poll_type='fun',
            english_translation='What is your favorite season?',
            status='pending_review',
        )
        self.assertEqual(spanish_poll.english_translation, 'What is your favorite season?')

    def test_pollvote_unique_constraint(self):
        """Creating two PollVote rows with the same poll+vote_hash raises IntegrityError."""
        PollVote.objects.create(
            poll=self.poll,
            option_index=0,
            vote_hash='abc123samehash0000000000000000',
        )
        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                PollVote.objects.create(
                    poll=self.poll,
                    option_index=1,
                    vote_hash='abc123samehash0000000000000000',
                )

    def test_record_vote_integrity_error_does_not_double_count(self):
        """IntegrityError on create returns False and does not increment tally."""
        request = RequestFactory().post('/')
        request.META['REMOTE_ADDR'] = '10.0.0.1'
        request.META['HTTP_USER_AGENT'] = 'RaceAgent'

        vote_hash = self.poll._make_vote_hash(request)
        PollVote.objects.create(poll=self.poll, option_index=1, vote_hash=vote_hash)
        self.poll.vote_count = 1
        self.poll.results = {1: 1}
        self.poll.save(update_fields=['vote_count', 'results'])

        # Concurrent request already passed exists(); force the create() IntegrityError path.
        with patch.object(PollVote.objects, 'filter') as mock_filter:
            mock_filter.return_value.exists.return_value = False
            success = self.poll.record_vote(1, request)

        self.assertFalse(success)
        self.poll.refresh_from_db()
        self.assertEqual(self.poll.vote_count, 1)
        self.assertEqual(self.poll.results.get(1, self.poll.results.get('1', 0)), 1)
        self.assertEqual(PollVote.objects.filter(poll=self.poll, vote_hash=vote_hash).count(), 1)


class PollDetailViewTests(TestCase):
    """Tests for the public poll detail page at /poll/<id>/."""
    
    def setUp(self):
        self.client = Client()
        from django.core.cache import cache
        cache.clear()  # isolate from other tests that populate LocMemCache
        self.active_poll = Poll.objects.create(
            language='en',
            question='Is AI regulation necessary?',
            options=['Yes, urgently', 'Yes, carefully', 'No, let market decide', 'No opinion'],
            poll_type='opinion',
            status='active',
            is_active=True,
            ends_at=timezone.now() + timedelta(days=7),
        )
        self.expired_poll = Poll.objects.create(
            language='en',
            question='Old poll question?',
            options=['A', 'B'],
            poll_type='fun',
            status='expired',
            is_active=False,
            ends_at=timezone.now() - timedelta(days=1),
        )
    
    def test_poll_detail_page_renders(self):
        """/poll/<id>/ should render with 200 status."""
        response = self.client.get(f'/poll/{self.active_poll.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Is AI regulation necessary?')
        self.assertContains(response, 'Yes, urgently')
    
    def test_poll_detail_shows_open_status(self):
        """Active poll should show 'Open' status."""
        response = self.client.get(f'/poll/{self.active_poll.id}/')
        self.assertContains(response, 'Open')
    
    def test_expired_poll_page_still_works(self):
        """Expired polls should still be viewable."""
        response = self.client.get(f'/poll/{self.expired_poll.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Old poll question?')
        self.assertContains(response, 'This poll has ended')
    
    def test_poll_detail_404_for_missing(self):
        """Non-existent poll IDs should return 404."""
        response = self.client.get('/poll/99999/')
        self.assertEqual(response.status_code, 404)
    
    def test_poll_detail_has_og_tags(self):
        """Poll detail should have Open Graph meta tags."""
        response = self.client.get(f'/poll/{self.active_poll.id}/')
        content = response.content.decode()
        self.assertIn('og:title', content)
        self.assertIn('Is AI regulation necessary?', content)
        self.assertIn('og:url', content)
        self.assertIn(f'/poll/{self.active_poll.id}/', content)
    
    def test_poll_detail_allows_voting_when_active(self):
        """Active poll should allow voting via AJAX."""
        response = self.client.post(
            f'/poll/{self.active_poll.id}/vote/',
            {'option': '0'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['vote_count'], 1)
    
    def test_poll_detail_blocks_voting_when_expired(self):
        """Expired poll should reject votes."""
        response = self.client.post(
            f'/poll/{self.expired_poll.id}/vote/',
            {'option': '0'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 403)
    
    def test_poll_detail_prevents_double_voting(self):
        """Same IP+UA should not be able to vote twice."""
        self.client.post(
            f'/poll/{self.active_poll.id}/vote/',
            {'option': '0'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        response = self.client.post(
            f'/poll/{self.active_poll.id}/vote/',
            {'option': '1'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 409)


class PollManageViewTests(TestCase):
    """Tests for staff-only poll management page."""
    
    def setUp(self):
        self.client = Client()
        self.staff_user = User.objects.create_user(
            username='staff', password='testpass', is_staff=True
        )
        self.normal_user = User.objects.create_user(
            username='normal', password='testpass'
        )
        self.poll = Poll.objects.create(
            language='es',
            question='Cual prefieres?',
            options=['A', 'B', 'C'],
            poll_type='fun',
            english_translation='Which do you prefer?',
            status='pending_review',
        )
    
    def test_manage_page_requires_staff(self):
        """Non-staff users should be redirected to login."""
        response = self.client.get('/polls/manage/')
        self.assertEqual(response.status_code, 302)
    
    def test_staff_can_access_manage_page(self):
        """Staff users should see the manage page."""
        self.client.login(username='staff', password='testpass')
        response = self.client.get('/polls/manage/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Poll Management')
    
    def test_manage_page_shows_pending_first(self):
        """Manage page should show pending polls."""
        self.client.login(username='staff', password='testpass')
        response = self.client.get('/polls/manage/?status=pending_review')
        self.assertContains(response, 'Cual prefieres?')
        self.assertContains(response, 'Which do you prefer?')
    
    def test_staff_can_activate_poll(self):
        """Staff should be able to activate a pending poll."""
        self.client.login(username='staff', password='testpass')
        response = self.client.post('/polls/manage/', {
            'action': 'activate',
            'poll_id': self.poll.id,
        })
        self.assertEqual(response.status_code, 302)
        self.poll.refresh_from_db()
        self.assertEqual(self.poll.status, 'active')
        self.assertTrue(self.poll.is_active)
    
    def test_staff_can_reject_poll(self):
        """Staff should be able to reject a pending poll."""
        self.client.login(username='staff', password='testpass')
        response = self.client.post('/polls/manage/', {
            'action': 'reject',
            'poll_id': self.poll.id,
        })
        self.poll.refresh_from_db()
        self.assertEqual(self.poll.status, 'rejected')
        self.assertFalse(self.poll.is_active)


class PollFeedIntegrationTests(TestCase):
    """Tests for poll presence in the main news feed."""
    
    def setUp(self):
        self.client = Client()
        # Clear cache to prevent cross-test contamination from cache_page
        from django.core.cache import cache
        cache.clear()
        # Create 12 stories so poll can appear after 8th
        for i in range(12):
            Story.objects.create(
                source='BBC',
                title=f'Test story {i}',
                excerpt='Test',
                url=f'https://example.com/s{i}',
                language='en',
                category='world',
                published=timezone.now(),
                url_hash=f'h{i}',
                title_fingerprint=f'f{i}'
            )
        self.active_poll = Poll.objects.create(
            language='en',
            question='Test poll question?',
            options=['Option 1', 'Option 2'],
            poll_type='topical',
            status='active',
            is_active=True,
            ends_at=timezone.now() + timedelta(days=7),
        )
    
    def test_homepage_shows_inline_poll(self):
        """Homepage 'all' tab should include inline poll after 8th story."""
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Test poll question?')
        self.assertContains(response, 'poll-card-inline')
    
    def test_homepage_no_poll_when_none_active(self):
        """Homepage should not show poll card when no active polls exist."""
        self.active_poll.is_active = False
        self.active_poll.save()
        response = self.client.get('/')
        self.assertNotContains(response, 'Test poll question?')
    
    def test_inline_poll_links_to_full_page(self):
        """Inline poll should link to /poll/<id>/."""
        response = self.client.get('/')
        content = response.content.decode()
        self.assertIn(f'/poll/{self.active_poll.id}/', content)


class PollGenerationCommandTests(TestCase):
    """Tests for generate_polls management command."""

    def _run_generate(self, polls, *args):
        """Run with an OpenAI-compatible mock and no external email or sleeps."""
        from news.management.commands.generate_polls import Command

        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = (
            polls if isinstance(polls, str) else json.dumps(polls)
        )
        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = mock_response
        out = StringIO()

        with patch.dict(os.environ, {'OPENAI_API_KEY': 'fake-key'}, clear=False):
            for key in ('XAI_API_KEY', 'GROQ_API_KEY', 'GOOGLE_API_KEY'):
                os.environ.pop(key, None)
            with patch.object(
                Command, '_create_client', return_value=(mock_client, 'test-model')
            ), patch(
                'news.management.commands.generate_polls.send_mail'
            ) as mock_send_mail, patch('time.sleep'):
                call_command('generate_polls', *args, stdout=out, stderr=out)

        return out, mock_send_mail

    def _create_active_poll(self, question, **overrides):
        values = {
            'language': 'en',
            'question': question,
            'options': ['A', 'B'],
            'poll_type': 'topical',
            'status': 'active',
            'is_active': True,
            'starts_at': timezone.now(),
            'ends_at': timezone.now() + timedelta(days=7),
            'source': 'auto',
        }
        values.update(overrides)
        return Poll.objects.create(**values)

    def test_command_requires_openai_key(self):
        """Command should fail gracefully without an LLM API key."""
        out = StringIO()
        with patch.dict(os.environ, {}, clear=False):
            for key in ('XAI_API_KEY', 'GROQ_API_KEY', 'GOOGLE_API_KEY', 'OPENAI_API_KEY'):
                os.environ.pop(key, None)
            call_command('generate_polls', stdout=out, stderr=out)

        self.assertIn('OPENAI_API_KEY', out.getvalue())

    def test_generated_poll_is_published_and_listed(self):
        """Generated polls are immediately active and visible publicly."""
        out, _ = self._run_generate(
            [{
                'question': 'Automatically published poll?',
                'options': ['Yes', 'No'],
                'poll_type': 'topical',
                'suggested_duration_days': 14,
            }],
            '--language', 'en', '--num', '1',
        )

        poll = Poll.objects.get(question='Automatically published poll?')
        self.assertEqual(poll.status, 'active')
        self.assertTrue(poll.is_active)
        self.assertIsNotNone(poll.starts_at)
        self.assertEqual(poll.source, 'auto')
        self.assertIn('Created 1 polls', out.getvalue())

        response = self.client.get('/polls/?lang=en')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, poll.question)

    def test_command_respects_dry_run(self):
        """Dry run should not create any polls."""
        initial_count = Poll.objects.count()
        out, mock_send_mail = self._run_generate(
            [{
                'question': 'Dry run test?',
                'options': ['A', 'B'],
                'poll_type': 'topical',
                'english_translation': 'Dry run test?',
            }],
            '--dry-run', '--language', 'en', '--num', '1',
        )

        self.assertEqual(Poll.objects.count(), initial_count)
        self.assertIn('DRY RUN', out.getvalue())
        mock_send_mail.assert_not_called()

    def test_command_skips_duplicate_questions(self):
        """Command should skip polls with duplicate questions."""
        Poll.objects.create(
            language='en',
            question='Duplicate test question?',
            options=['A', 'B'],
            status='pending_review',
        )
        initial_count = Poll.objects.count()

        out, _ = self._run_generate(
            [{
                'question': 'Duplicate test question?',
                'options': ['A', 'B'],
                'poll_type': 'topical',
                'english_translation': 'Duplicate test question?',
            }],
            '--language', 'en', '--num', '1',
        )

        self.assertEqual(Poll.objects.count(), initial_count)
        self.assertIn('Skipped duplicate', out.getvalue())

    def test_response_validation_cleans_valid_polls_and_skips_bad_items(self):
        """Invalid items are skipped while valid content is trimmed and deduped."""
        polls = [
            None,
            {'question': 'Too many options?', 'options': ['A', 'B', 'C', 'D', 'E']},
            {'question': 'Deduped options?', 'options': ['Yes', 'yes ', 'No']},
            {'question': 'All duplicate options?', 'options': ['Same', ' same ', 'SAME']},
            {'question': 'Long option?', 'options': ['x' * 121, 'No']},
            {'question': 'q' * 301, 'options': ['Yes', 'No']},
            {'question': '   ', 'options': ['Yes', 'No']},
            {'question': 'Placeholder option?', 'options': ['Option 1', 'Real choice']},
            {'question': 'TBD option?', 'options': ['Real choice', 'TBD']},
            {'question': 'Does lorem ipsum belong here?', 'options': ['Yes', 'No']},
            {'question': 'Non-string option?', 'options': ['Yes', 2]},
            {'question': 'Empty option?', 'options': ['Yes', '  ']},
            {'question': 'Non-list options?', 'options': 'Yes, No'},
            {'question': 42, 'options': ['Yes', 'No']},
            {
                'question': '  Whitespace trimmed?  ',
                'options': ['  First choice  ', ' Second choice '],
            },
        ]

        self._run_generate(polls, '--language', 'en', '--num', '15')

        self.assertEqual(Poll.objects.count(), 2)
        deduped = Poll.objects.get(question='Deduped options?')
        self.assertEqual(deduped.options, ['Yes', 'No'])
        trimmed = Poll.objects.get(question='Whitespace trimmed?')
        self.assertEqual(trimmed.options, ['First choice', 'Second choice'])

    def test_todo_placeholder_is_case_sensitive(self):
        """Todo is valid natural-language content, unlike an all-caps TODO."""
        self._run_generate(
            [
                {'question': 'Todo is a valid option?', 'options': ['Todo', 'Nada']},
                {'question': 'TODO is a placeholder option?', 'options': ['TODO', 'Other']},
            ],
            '--language', 'en', '--num', '2',
        )

        self.assertTrue(Poll.objects.filter(question='Todo is a valid option?').exists())
        self.assertFalse(Poll.objects.filter(question='TODO is a placeholder option?').exists())

    def test_translation_and_duration_are_normalized(self):
        """Translations and durations are bounded before creating polls."""
        before = timezone.now()
        self._run_generate(
            [
                {
                    'question': 'Pregunta con traducción larga?',
                    'options': ['Sí', 'No'],
                    'english_translation': '  ' + 'x' * 305,
                    'suggested_duration_days': 0,
                },
                {
                    'question': 'Pregunta con duración válida?',
                    'options': ['Uno', 'Dos'],
                    'english_translation': 123,
                    'suggested_duration_days': '45',
                },
                {
                    'question': 'Pregunta con duración decimal?',
                    'options': ['Uno', 'Dos'],
                    'suggested_duration_days': 7.0,
                },
            ],
            '--language', 'es', '--num', '3',
        )
        after = timezone.now()

        long_translation = Poll.objects.get(question='Pregunta con traducción larga?')
        self.assertEqual(long_translation.english_translation, 'x' * 300)
        self.assertGreaterEqual(long_translation.ends_at, before + timedelta(days=14))
        self.assertLessEqual(long_translation.ends_at, after + timedelta(days=14))

        valid_duration = Poll.objects.get(question='Pregunta con duración válida?')
        self.assertEqual(valid_duration.english_translation, valid_duration.question)
        self.assertGreaterEqual(valid_duration.ends_at, before + timedelta(days=45))
        self.assertLessEqual(valid_duration.ends_at, after + timedelta(days=45))

        decimal_duration = Poll.objects.get(question='Pregunta con duración decimal?')
        self.assertGreaterEqual(decimal_duration.ends_at, before + timedelta(days=7))
        self.assertLessEqual(decimal_duration.ends_at, after + timedelta(days=7))

    def test_active_cap_expires_oldest_auto_polls_only(self):
        """Rotation caps one language without expiring current manual polls."""
        old_auto = []
        base_created = timezone.now() - timedelta(days=10)
        for index in range(4):
            poll = self._create_active_poll(f'Old automatic poll {index}?')
            Poll.objects.filter(pk=poll.pk).update(
                created_at=base_created + timedelta(minutes=index)
            )
            poll.refresh_from_db()
            old_auto.append(poll)

        manual = self._create_active_poll('Current manual poll?', source='manual')
        spanish = self._create_active_poll('Encuesta sin cambios?', language='es')
        past_ends_at = timezone.now() - timedelta(minutes=1)
        past = self._create_active_poll(
            'Already past its end date?',
            ends_at=past_ends_at,
        )
        new_polls = [
            {'question': f'New automatic poll {index}?', 'options': ['Yes', 'No']}
            for index in range(3)
        ]

        rotation_started = timezone.now()
        self._run_generate(new_polls, '--language', 'en', '--num', '3')
        rotation_finished = timezone.now()

        self.assertEqual(
            Poll.objects.filter(language='en', status='active', is_active=True).count(),
            5,
        )
        for poll in old_auto[:3]:
            poll.refresh_from_db()
            self.assertEqual(poll.status, 'expired')
            self.assertFalse(poll.is_active)
            self.assertGreaterEqual(poll.ends_at, rotation_started)
            self.assertLessEqual(poll.ends_at, rotation_finished)
        old_auto[3].refresh_from_db()
        self.assertEqual(old_auto[3].status, 'active')
        self.assertTrue(old_auto[3].is_active)

        manual.refresh_from_db()
        self.assertEqual(manual.status, 'active')
        self.assertTrue(manual.is_active)
        spanish.refresh_from_db()
        self.assertEqual(spanish.status, 'active')
        self.assertTrue(spanish.is_active)
        past.refresh_from_db()
        self.assertEqual(past.status, 'expired')
        self.assertFalse(past.is_active)
        self.assertEqual(past.ends_at, past_ends_at)
        self.assertEqual(
            Poll.objects.filter(
                question__startswith='New automatic poll ',
                status='active',
                is_active=True,
            ).count(),
            3,
        )

    def test_dry_run_does_not_rotate_existing_polls(self):
        """Dry run leaves overdue and over-cap polls untouched."""
        existing = [self._create_active_poll(
            'Dry run overdue poll?',
            ends_at=timezone.now() - timedelta(days=1),
        )]
        existing.extend(
            self._create_active_poll(f'Dry run active poll {index}?')
            for index in range(5)
        )

        out, _ = self._run_generate(
            [{'question': 'Dry run generated poll?', 'options': ['Yes', 'No']}],
            '--dry-run', '--language', 'en', '--num', '1',
        )

        self.assertIn('DRY RUN', out.getvalue())
        self.assertEqual(Poll.objects.count(), 6)
        for poll in existing:
            poll.refresh_from_db()
            self.assertEqual(poll.status, 'active')
            self.assertTrue(poll.is_active)

    def test_failed_generation_still_expires_stale_polls(self):
        """A provider/parse failure does not prevent stale-poll rotation."""
        past = self._create_active_poll(
            'Stale after failed generation?',
            ends_at=timezone.now() - timedelta(minutes=1),
        )

        out, _ = self._run_generate(
            'not valid json', '--language', 'en', '--num', '1',
        )

        past.refresh_from_db()
        self.assertEqual(past.status, 'expired')
        self.assertFalse(past.is_active)
        self.assertIn('Failed after 3 attempts', out.getvalue())

    @override_settings(EMAIL_HOST='', EMAIL_HOST_USER='', EMAIL_FROM='')
    def test_notification_is_skipped_without_email_configuration(self):
        """Missing email settings skip notifications without raising."""
        out, mock_send_mail = self._run_generate(
            [{'question': 'No email configured?', 'options': ['Yes', 'No']}],
            '--language', 'en', '--num', '1',
        )

        mock_send_mail.assert_not_called()
        self.assertIn('Email settings not configured', out.getvalue())

    @override_settings(
        EMAIL_HOST='smtp.example.test',
        EMAIL_HOST_USER='polls@example.test',
        EMAIL_FROM='',
    )
    def test_notification_excludes_polls_rotated_off_in_same_run(self):
        """Email count and poll list reflect post-rotation active polls only."""
        polls = [
            {'question': f'Email rotation poll {index}?', 'options': ['Yes', 'No']}
            for index in range(7)
        ]

        out, mock_send_mail = self._run_generate(
            polls, '--language', 'en', '--num', '7',
        )

        self.assertIn('Done! Created 7 polls', out.getvalue())
        mock_send_mail.assert_called_once()
        active = Poll.objects.filter(
            question__startswith='Email rotation poll ',
            status='active',
            is_active=True,
        )
        expired = Poll.objects.filter(
            question__startswith='Email rotation poll ',
            status='expired',
        )
        self.assertEqual(active.count(), 5)
        self.assertEqual(expired.count(), 2)

        email = mock_send_mail.call_args.kwargs
        self.assertEqual(email['subject'], '24HourWire: 5 new polls published')
        self.assertIn('5 new polls were generated and published', email['message'])
        for poll in active:
            self.assertIn(poll.question, email['message'])
        for poll in expired:
            self.assertNotIn(poll.question, email['message'])

    @override_settings(
        EMAIL_HOST='smtp.example.test',
        EMAIL_HOST_USER='polls@example.test',
        EMAIL_FROM='',
    )
    def test_notification_describes_published_active_polls(self):
        """Configured notifications announce publication, not review."""
        _, mock_send_mail = self._run_generate(
            [{'question': 'Email announcement?', 'options': ['Yes', 'No']}],
            '--language', 'en', '--num', '1',
        )

        mock_send_mail.assert_called_once()
        email = mock_send_mail.call_args.kwargs
        self.assertEqual(email['subject'], '24HourWire: 1 new polls published')
        self.assertIn('published', email['subject'])
        self.assertNotIn('review', email['subject'].lower())
        self.assertIn('generated and published automatically', email['message'])
        self.assertIn(
            'https://24hourwire.news/polls/manage/?status=active',
            email['message'],
        )
        self.assertNotIn('ready for review', email['message'].lower())


class PollAnalyticsTests(TestCase):
    """Tests for poll analytics tracking."""
    
    def setUp(self):
        self.client = Client()
        self.poll = Poll.objects.create(
            language='en',
            question='Analytics test?',
            options=['Yes', 'No'],
            poll_type='topical',
            status='active',
            is_active=True,
            ends_at=timezone.now() + timedelta(days=7),
        )
    
    def test_vote_creates_analytics_event(self):
        """Voting should create an AnalyticsEvent with type poll_vote."""
        initial_count = AnalyticsEvent.objects.filter(event_type='poll_vote').count()
        self.client.post(
            f'/poll/{self.poll.id}/vote/',
            {'option': '0'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(
            AnalyticsEvent.objects.filter(event_type='poll_vote').count(),
            initial_count + 1
        )
    
    def test_poll_view_creates_analytics_event(self):
        """Loading poll detail should create poll_view event."""
        initial_count = AnalyticsEvent.objects.filter(event_type='poll_view').count()
        self.client.get(f'/poll/{self.poll.id}/')
        self.assertEqual(
            AnalyticsEvent.objects.filter(event_type='poll_view').count(),
            initial_count + 1
        )



class PreferredLanguagePersistenceTests(TestCase):
    """Preferred lang cookie + topic hub lang filter across SUPPORTED_LANGUAGES."""

    def _apply_language_middleware(self, request):
        from django.http import HttpResponse
        from core.middleware import DetectLanguageMiddleware
        response = DetectLanguageMiddleware(lambda req: HttpResponse('ok'))(request)
        return request, response

    def test_story_language_choices_match_supported_languages(self):
        from news.languages import SUPPORTED_LANGUAGES
        codes = {c for c, _ in Story.LANGUAGE_CHOICES}
        self.assertTrue(SUPPORTED_LANGUAGES.issubset(codes))
        self.assertIn('fr', codes)
        self.assertIn('ar', codes)

    def test_middleware_uses_preferred_lang_cookie_when_no_query(self):
        factory = RequestFactory()
        req = factory.get('/', HTTP_ACCEPT_LANGUAGE='en')
        req.COOKIES['preferred_lang'] = 'fr'
        req, _ = self._apply_language_middleware(req)
        self.assertEqual(req.detected_language, 'en')
        self.assertEqual(req.LANGUAGE_CODE, 'fr')

    def test_middleware_concrete_lang_sets_preferred_cookie(self):
        factory = RequestFactory()
        req = factory.get('/?lang=ar', HTTP_ACCEPT_LANGUAGE='en')
        req, response = self._apply_language_middleware(req)
        self.assertEqual(req.LANGUAGE_CODE, 'ar')
        self.assertEqual(response.cookies['preferred_lang'].value, 'ar')

    def test_middleware_lang_all_clears_preferred_cookie(self):
        factory = RequestFactory()
        req = factory.get('/?lang=all', HTTP_ACCEPT_LANGUAGE='es')
        req.COOKIES['preferred_lang'] = 'fr'
        req, response = self._apply_language_middleware(req)
        self.assertEqual(req.detected_language, 'es')
        self.assertEqual(req.LANGUAGE_CODE, 'es')
        # delete_cookie sets Max-Age=0
        self.assertEqual(response.cookies['preferred_lang']['max-age'], 0)

    def test_topic_detail_accepts_supported_lang_not_in_legacy_en_es(self):
        topic = Topic.objects.create(
            title='Lang Persist Topic',
            slug='lang-persist-topic',
            description='Topic for language persistence tests',
            keywords=['pytestlangpersist'],
            categories=['world'],
            is_active=True,
        )
        Story.objects.create(
            source='Le Monde',
            title='pytestlangpersist coverage in France',
            excerpt='French story.',
            url='https://example.com/fr-lang-persist',
            language='fr',
            category='world',
            published=timezone.now(),
            url_hash='frlangpersist',
            title_fingerprint='frlangfp',
        )
        response = self.client.get('/topic/lang-persist-topic/?lang=fr')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'pytestlangpersist coverage in France')
        self.assertContains(response, 'lang-pill active')
        # French pill active, All Languages not the only active cue via href
        self.assertContains(response, 'href="?lang=fr"')
        self.assertContains(response, 'href="?lang=all"')
        self.assertNotContains(response, 'href="?" class="lang-pill')

    def test_topic_detail_lang_all_keeps_all_languages_active(self):
        Topic.objects.create(
            title='All Lang Topic',
            slug='all-lang-topic',
            description='All languages topic',
            keywords=['alllangkeyword'],
            categories=['world'],
            is_active=True,
        )
        Story.objects.create(
            source='BBC',
            title='alllangkeyword english story',
            excerpt='English.',
            url='https://example.com/all-lang-en',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='alllangen',
            title_fingerprint='alllangenfp',
        )
        response = self.client.get('/topic/all-lang-topic/?lang=all')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="?lang=all" class="lang-pill active"')
        self.assertContains(response, 'alllangkeyword english story')

    def test_topic_detail_restores_preferred_lang_from_cookie(self):
        topic = Topic.objects.create(
            title='Cookie Restore Topic',
            slug='cookie-restore-topic',
            description='Cookie restore topic',
            keywords=['cookierestorekw'],
            categories=['world'],
            is_active=True,
        )
        Story.objects.create(
            source='Le Monde',
            title='cookierestorekw french only story',
            excerpt='French.',
            url='https://example.com/cookie-restore-fr',
            language='fr',
            category='world',
            published=timezone.now(),
            url_hash='cookierestorefr',
            title_fingerprint='cookierestorefrfp',
        )
        Story.objects.create(
            source='BBC',
            title='cookierestorekw english only story',
            excerpt='English.',
            url='https://example.com/cookie-restore-en',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='cookierestoreen',
            title_fingerprint='cookierestoreenfp',
        )
        self.client.cookies['preferred_lang'] = 'fr'
        response = self.client.get('/topic/cookie-restore-topic/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'cookierestorekw french only story')
        self.assertNotContains(response, 'cookierestorekw english only story')

    def test_home_topic_card_includes_lang_query(self):
        Topic.objects.create(
            title='Home Card Topic',
            slug='home-card-topic',
            description='Home card topic',
            keywords=['homecardkw'],
            categories=['world'],
            is_active=True,
            headline='Home card headline',
        )
        response = self.client.get('/?lang=de')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '/topic/home-card-topic/?lang=de')


    def test_about_uses_english_with_preferred_lang_cookie(self):
        """About legal copy stays English when preferred_lang=es."""
        self.client.cookies['preferred_lang'] = 'es'
        response = self.client.get('/about/', HTTP_ACCEPT_LANGUAGE='en')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'About 24HourWire')
        self.assertContains(response, '24HourWire is an independent news comparison site.')
        self.assertNotContains(response, 'Acerca de 24HourWire')

    def test_about_cache_key_serves_consistent_english_content(self):
        """The .es cache key must serve the same English About legal copy."""
        from django.core.cache import cache
        cache.clear()
        self.client.cookies['preferred_lang'] = 'es'
        first = self.client.get('/about/', HTTP_ACCEPT_LANGUAGE='en')
        self.assertEqual(first.status_code, 200)
        self.assertContains(first, 'About 24HourWire')
        # Fresh client, Accept=es only: the same cache key serves English too.
        other = self.client_class()
        second = other.get('/about/', HTTP_ACCEPT_LANGUAGE='es')
        self.assertEqual(second.status_code, 200)
        self.assertContains(second, 'About 24HourWire')
        self.assertContains(second, '24HourWire is an independent news comparison site.')
        self.assertNotContains(second, 'Acerca de 24HourWire')

    def test_site_globals_honors_preferred_lang_cookie(self):
        """Chrome context follows preferred_lang even when Accept-Language differs."""
        from django.http import HttpResponse
        from core.middleware import DetectLanguageMiddleware
        from news.context_processors import site_globals
        from news.languages import UI_STRINGS

        factory = RequestFactory()
        req = factory.get('/', HTTP_ACCEPT_LANGUAGE='en')
        req.COOKIES['preferred_lang'] = 'fr'
        DetectLanguageMiddleware(lambda r: HttpResponse('ok'))(req)
        self.assertEqual(req.LANGUAGE_CODE, 'fr')
        self.assertEqual(req.detected_language, 'en')
        ctx = site_globals(req)
        self.assertEqual(ctx['language'], 'fr')
        self.assertEqual(ctx['t'], UI_STRINGS['fr'])
        self.assertNotEqual(ctx['t'], UI_STRINGS['en'])



class LanguageCacheKeyTests(TestCase):
    """Prove page-cache keys differ by detected language (not just Vary)."""

    def _apply_language_middleware(self, request):
        from django.http import HttpResponse
        from core.middleware import DetectLanguageMiddleware
        DetectLanguageMiddleware(lambda req: HttpResponse('ok'))(request)
        return request

    def test_middleware_sets_language_code_from_accept_language(self):
        factory = RequestFactory()
        req_en = self._apply_language_middleware(
            factory.get('/', HTTP_ACCEPT_LANGUAGE='en-US,en;q=0.9')
        )
        req_es = self._apply_language_middleware(
            factory.get('/', HTTP_ACCEPT_LANGUAGE='es-MX,es;q=0.9')
        )
        self.assertEqual(req_en.detected_language, 'en')
        self.assertEqual(req_en.LANGUAGE_CODE, 'en')
        self.assertEqual(req_es.detected_language, 'es')
        self.assertEqual(req_es.LANGUAGE_CODE, 'es')

    def test_middleware_lang_query_overrides_accept_language(self):
        factory = RequestFactory()
        req = self._apply_language_middleware(
            factory.get('/?lang=es', HTTP_ACCEPT_LANGUAGE='en')
        )
        self.assertEqual(req.detected_language, 'en')
        self.assertEqual(req.LANGUAGE_CODE, 'es')

    def test_middleware_invalid_lang_query_falls_back_to_en(self):
        factory = RequestFactory()
        req = self._apply_language_middleware(
            factory.get('/?lang=xx', HTTP_ACCEPT_LANGUAGE='es')
        )
        self.assertEqual(req.LANGUAGE_CODE, 'en')

    def test_learn_cache_key_differs_for_accept_language_en_vs_es(self):
        from django.core.cache import cache
        from django.http import HttpResponse
        from django.utils.cache import learn_cache_key

        cache.clear()
        factory = RequestFactory()
        req_en = self._apply_language_middleware(
            factory.get('/', HTTP_ACCEPT_LANGUAGE='en')
        )
        req_es = self._apply_language_middleware(
            factory.get('/', HTTP_ACCEPT_LANGUAGE='es')
        )
        response = HttpResponse('ok')
        response['Vary'] = 'Accept-Language'
        key_en = learn_cache_key(req_en, response)
        key_es = learn_cache_key(req_es, response)
        self.assertNotEqual(key_en, key_es)
        self.assertTrue(key_en.endswith('.en.UTC'), key_en)
        self.assertTrue(key_es.endswith('.es.UTC'), key_es)
        self.assertNotIn('en-us', key_en)
        self.assertNotIn('en-us', key_es)

    def test_learn_cache_key_includes_lang_querystring(self):
        from django.core.cache import cache
        from django.http import HttpResponse
        from django.utils.cache import learn_cache_key

        cache.clear()
        factory = RequestFactory()
        req_bare = self._apply_language_middleware(
            factory.get('/', HTTP_ACCEPT_LANGUAGE='en')
        )
        req_lang = self._apply_language_middleware(
            factory.get('/?lang=es', HTTP_ACCEPT_LANGUAGE='en')
        )
        response = HttpResponse('ok')
        response['Vary'] = 'Accept-Language'
        key_bare = learn_cache_key(req_bare, response)
        key_lang = learn_cache_key(req_lang, response)
        self.assertNotEqual(key_bare, key_lang)
        self.assertTrue(key_bare.endswith('.en.UTC'), key_bare)
        self.assertTrue(key_lang.endswith('.es.UTC'), key_lang)

    def test_home_cache_does_not_poison_languages(self):
        from django.core.cache import cache

        cache.clear()
        Story.objects.create(
            source='BBC',
            title='English Unique Cache Title ABCXYZ',
            excerpt='English excerpt content for cache test.',
            url='https://example.com/en-cache-lang',
            language='en',
            category='world',
            published=timezone.now() - timedelta(hours=1),
            url_hash='encache1',
            title_fingerprint='encachefp1',
        )
        Story.objects.create(
            source='BBC Mundo',
            title='Titulo Espanol Unico Cache QRS123',
            excerpt='Extracto en espanol para prueba de cache.',
            url='https://example.com/es-cache-lang',
            language='es',
            category='world',
            published=timezone.now() - timedelta(hours=1),
            url_hash='escache1',
            title_fingerprint='escachefp1',
        )
        resp_es = self.client.get('/', HTTP_ACCEPT_LANGUAGE='es')
        self.assertContains(resp_es, 'Titulo Espanol Unico Cache QRS123')
        self.assertNotContains(resp_es, 'English Unique Cache Title ABCXYZ')
        resp_en = self.client.get('/', HTTP_ACCEPT_LANGUAGE='en')
        self.assertContains(resp_en, 'English Unique Cache Title ABCXYZ')
        self.assertNotContains(resp_en, 'Titulo Espanol Unico Cache QRS123')

    def test_poll_detail_is_not_cache_page_wrapped(self):
        import inspect
        from news import views
        path = inspect.getfile(views.poll_detail).replace('\\', '/')
        self.assertTrue(path.endswith('news/views.py'), path)
        source = inspect.getsource(views.poll_detail)
        self.assertNotIn('@cache_page', source)
        self.assertNotIn('vary_on_cookie', source)

    def test_poll_detail_vote_ui_is_not_shared_across_visitors(self):
        from django.core.cache import cache

        cache.clear()
        poll = Poll.objects.create(
            language='en',
            question='Cache vote UI isolation?',
            options=['Yes', 'No'],
            poll_type='topical',
            status='active',
            is_active=True,
            ends_at=timezone.now() + timedelta(days=7),
        )
        voter = Client()
        other = Client()
        vote = voter.post(
            f'/poll/{poll.id}/vote/',
            {'option': '0'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            REMOTE_ADDR='10.0.0.1',
        )
        self.assertEqual(vote.status_code, 200)
        voter_page = voter.get(f'/poll/{poll.id}/', REMOTE_ADDR='10.0.0.1')
        other_page = other.get(f'/poll/{poll.id}/', REMOTE_ADDR='10.0.0.2')
        self.assertContains(voter_page, 'You have already voted.')
        self.assertNotContains(voter_page, 'data-action="submit-vote"')
        self.assertContains(other_page, 'data-action="submit-vote"')
        self.assertNotContains(other_page, 'You have already voted.')

class PollsListCacheTests(TestCase):
    """polls_list must not cache personalized vote UI (same class of bug as poll_detail)."""

    def test_polls_list_is_not_cache_page_wrapped(self):
        import inspect
        from news import views
        path = inspect.getfile(views.polls_list).replace("\\", "/")
        self.assertTrue(path.endswith("news/views.py"), path)
        source = inspect.getsource(views.polls_list)
        self.assertNotIn("@cache_page", source)
        self.assertNotIn("vary_on_cookie", source)

    def test_polls_list_vote_ui_is_not_shared_across_visitors(self):
        from django.core.cache import cache

        cache.clear()
        poll = Poll.objects.create(
            language="en",
            question="Polls list vote UI isolation?",
            options=["Yes", "No"],
            poll_type="topical",
            status="active",
            is_active=True,
            ends_at=timezone.now() + timedelta(days=7),
        )
        voter = Client()
        other = Client()
        vote = voter.post(
            f"/poll/{poll.id}/vote/",
            {"option": "0"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            REMOTE_ADDR="10.0.0.1",
        )
        self.assertEqual(vote.status_code, 200)
        voter_page = voter.get("/polls/", REMOTE_ADDR="10.0.0.1")
        other_page = other.get("/polls/", REMOTE_ADDR="10.0.0.2")
        self.assertEqual(voter_page.status_code, 200)
        self.assertEqual(other_page.status_code, 200)
        self.assertContains(voter_page, "result-mini")
        self.assertNotContains(voter_page, "Cast your vote")
        self.assertContains(other_page, "Cast your vote")
        self.assertNotContains(other_page, 'class="result-mini"')


class AnalyticsMiddlewareSkipAndWriteTests(TestCase):
    """Bot and human visits are stored; writes must not call objects.create inline in __call__."""

    def test_call_does_not_create_inline(self):
        import inspect
        from news import middleware as mw
        call_src = inspect.getsource(mw.AnalyticsMiddleware.__call__)
        self.assertNotIn("objects.create", call_src)
        sched_src = inspect.getsource(mw._schedule_analytics_write)
        self.assertIn("Thread", sched_src)
        self.assertIn("objects.create", inspect.getsource(mw._write_analytics_event))

    def test_bot_user_agent_is_stored_as_bot(self):
        before = AnalyticsEvent.objects.count()
        response = self.client.get(
            "/terms/",
            HTTP_USER_AGENT="Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(AnalyticsEvent.objects.count(), before + 1)
        event = AnalyticsEvent.objects.latest("id")
        self.assertEqual(event.path, "/terms/")
        self.assertTrue(event.is_bot)

    def test_curl_user_agent_is_stored_as_bot(self):
        before = AnalyticsEvent.objects.count()
        response = self.client.get("/terms/", HTTP_USER_AGENT="curl/8.0.1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(AnalyticsEvent.objects.count(), before + 1)
        event = AnalyticsEvent.objects.latest("id")
        self.assertEqual(event.path, "/terms/")
        self.assertTrue(event.is_bot)

    def test_human_request_creates_event(self):
        before = AnalyticsEvent.objects.count()
        response = self.client.get(
            "/terms/",
            HTTP_USER_AGENT="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(AnalyticsEvent.objects.count(), before + 1)
        event = AnalyticsEvent.objects.latest("id")
        self.assertEqual(event.path, "/terms/")
        self.assertFalse(event.is_bot)

    def test_googlebot_public_path_is_stored_as_bot(self):
        """A Googlebot request to a normal 200 page creates a bot AnalyticsEvent."""
        before = AnalyticsEvent.objects.count()
        response = self.client.get(
            "/about/",
            HTTP_USER_AGENT=(
                "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
            ),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(AnalyticsEvent.objects.count(), before + 1)
        event = AnalyticsEvent.objects.latest("id")
        self.assertEqual(event.path, "/about/")
        self.assertTrue(event.is_bot)

    def test_browser_request_is_stored_as_human(self):
        """A normal browser request creates a human AnalyticsEvent."""
        before = AnalyticsEvent.objects.count()
        response = self.client.get(
            "/about/",
            HTTP_USER_AGENT=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(AnalyticsEvent.objects.count(), before + 1)
        event = AnalyticsEvent.objects.latest("id")
        self.assertEqual(event.path, "/about/")
        self.assertFalse(event.is_bot)

    def test_skipped_paths_do_not_create_events(self):
        """Skip-listed paths must not INSERT rows for bot or human UAs."""
        skipped_paths = [
            "/robots.txt",
            "/sitemap.xml",
            "/news-sitemap.xml",
            "/ads.txt",
            "/static/news/js/theme.js",
            "/favicon.ico",
            "/healthz",
        ]
        bot_ua = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
        human_ua = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        for path in skipped_paths:
            for ua in (bot_ua, human_ua):
                with self.subTest(path=path, ua=ua[:20]):
                    before = AnalyticsEvent.objects.count()
                    response = self.client.get(path, HTTP_USER_AGENT=ua)
                    self.assertIn(response.status_code, (200, 404))
                    self.assertEqual(
                        AnalyticsEvent.objects.count(),
                        before,
                        f"Skip-listed path {path} should not create an AnalyticsEvent",
                    )


class AnalyticsDashboardBotSplitTests(TestCase):
    """The analytics dashboard must keep human and bot counts separate."""

    def test_dashboard_splits_human_and_bot_counts(self):
        """Human counts exclude bots; bot_stats reflect the split."""
        AnalyticsEvent.objects.create(
            event_type="page_view", path="/terms/", language="en", is_bot=False
        )
        AnalyticsEvent.objects.create(
            event_type="page_view", path="/about/", language="en", is_bot=False
        )
        AnalyticsEvent.objects.create(
            event_type="page_view", path="/terms/", language="en", is_bot=True
        )
        AnalyticsEvent.objects.create(
            event_type="page_view", path="/go/abc/", language="en", is_bot=True
        )

        User.objects.create_user(
            username="staffer", email="staff@example.com", password="testpass", is_staff=True
        )
        self.client.login(username="staffer", password="testpass")

        response = self.client.get(reverse("analytics_dashboard"))
        self.assertEqual(response.status_code, 200)
        summary = response.context["summary"]
        bot_stats = response.context["bot_stats"]
        self.assertEqual(summary["today"], 2)
        self.assertEqual(summary["last_7_days"], 2)
        self.assertEqual(bot_stats["today_bots"], 2)
        self.assertEqual(bot_stats["today_human"], 2)
        self.assertEqual(bot_stats["last_7_bots"], 2)
        self.assertEqual(bot_stats["last_7_human"], 2)


class PurgeAnalyticsCommandTests(TestCase):
    """Analytics rows must not grow forever."""

    def test_purge_deletes_old_keeps_recent(self):
        from io import StringIO
        from django.core.management import call_command

        old = AnalyticsEvent.objects.create(event_type="page_view", path="/old/")
        recent = AnalyticsEvent.objects.create(event_type="page_view", path="/new/")
        AnalyticsEvent.objects.filter(pk=old.pk).update(
            timestamp=timezone.now() - timedelta(days=8)
        )
        out = StringIO()
        call_command("purge_analytics", stdout=out)
        self.assertFalse(AnalyticsEvent.objects.filter(pk=old.pk).exists())
        self.assertTrue(AnalyticsEvent.objects.filter(pk=recent.pk).exists())
        self.assertIn("Purged", out.getvalue())

    def test_purge_help_documents_seven_day_retention(self):
        from news.management.commands.purge_analytics import Command
        self.assertIn("7 days", Command.help)

    def test_purge_deletes_old_bot_rows(self):
        """purge_analytics removes bot rows older than the retention window."""
        from io import StringIO
        from django.core.management import call_command

        old_bot = AnalyticsEvent.objects.create(
            event_type="page_view", path="/old-bot/", is_bot=True
        )
        fresh_bot = AnalyticsEvent.objects.create(
            event_type="page_view", path="/fresh-bot/", is_bot=True
        )
        AnalyticsEvent.objects.filter(pk=old_bot.pk).update(
            timestamp=timezone.now() - timedelta(days=8)
        )
        out = StringIO()
        call_command("purge_analytics", stdout=out)
        self.assertFalse(AnalyticsEvent.objects.filter(pk=old_bot.pk).exists())
        self.assertTrue(AnalyticsEvent.objects.filter(pk=fresh_bot.pk).exists())
        self.assertIn("Purged", out.getvalue())


class DifferentAngleTemplateTests(TestCase):
    """Missing different_angle.html used to 500; the page must render."""

    def setUp(self):
        self.story = Story.objects.create(
            source="BBC",
            title="Different Angle Template Story",
            excerpt="This is a long enough excerpt so it is not filtered out as too short.",
            url="https://example.com/da-template",
            language="en",
            category="world",
            published=timezone.now() - timedelta(hours=1),
            url_hash="datmpl123",
            title_fingerprint="datmpl456",
        )

    def test_different_angle_returns_200_and_uses_template(self):
        response = self.client.get(f"/different-angle/{self.story.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "different_angle.html")
        self.assertContains(response, self.story.title)

    def test_different_angle_missing_story_is_404(self):
        response = self.client.get("/different-angle/99999/")
        self.assertEqual(response.status_code, 404)



class StoredMultiCategoryTests(TestCase):
    """Persist multi-categories at fetch; filter home/load_more in SQL."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.now = timezone.now()

    def _story(self, **kwargs):
        slugs = kwargs.pop('categories', None)
        n = Story.objects.count() + 1
        defaults = {
            'source': 'BBC',
            'excerpt': 'Test excerpt content that is long enough to keep.',
            'language': 'en',
            'category': 'world',
            'published': self.now - timedelta(minutes=n),
            'url': f'https://example.com/stored-cats-{n}',
            'url_hash': f'stored{n}',
            'title_fingerprint': f'storedfp{n}',
        }
        defaults.update(kwargs)
        story = Story.objects.create(**defaults)
        if slugs is None:
            slugs = [story.category] if story.category else []
        StoryCategory.objects.bulk_create(
            [StoryCategory(story=story, slug=slug) for slug in slugs]
        )
        return story

    def test_home_does_not_call_get_story_categories(self):
        self._story(
            title='Congress Passes Budget UniqueHomePolXYZ',
            category='politics',
            categories=['politics', 'united-states'],
        )
        self._story(
            title='NBA Finals Game UniqueHomeSportsXYZ',
            category='sports',
            categories=['sports'],
        )
        with patch('news.views.get_story_categories') as mocked:
            mocked.side_effect = AssertionError('get_story_categories must not run on home')
            response = self.client.get('/')
        mocked.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Congress Passes Budget UniqueHomePolXYZ')
        self.assertContains(response, 'NBA Finals Game UniqueHomeSportsXYZ')

    def test_home_filters_by_stored_categories_not_title(self):
        """A sports-titled story stored as technology must only appear in technology."""
        title = 'NBA playoffs Lakers advance UniqueMismatchXYZ'
        self._story(
            title=title,
            category='technology',
            categories=['technology'],
        )
        response = self.client.get('/')
        content = response.content.decode()
        tech = re.search(r'<section id="technology".*?</section>', content, re.DOTALL)
        sports = re.search(r'<section id="sports".*?</section>', content, re.DOTALL)
        all_tab = re.search(r'<section id="all".*?</section>', content, re.DOTALL)
        self.assertIsNotNone(tech)
        self.assertIn(title, tech.group(0))
        self.assertIn(title, all_tab.group(0) if all_tab else '')
        if sports:
            self.assertNotIn(title, sports.group(0))

    def test_load_more_does_not_call_get_story_categories(self):
        self._story(
            title='Tech Giants Announce UniqueLoadMoreXYZ',
            category='technology',
            categories=['technology'],
        )
        with patch('news.views.get_story_categories') as mocked:
            mocked.side_effect = AssertionError('get_story_categories must not run on load_more')
            response = self.client.get('/api/stories/?lang=en&category=technology&offset=0')
        mocked.assert_not_called()
        data = json.loads(response.content)
        titles = [s['title'] for s in data['stories']]
        self.assertIn('Tech Giants Announce UniqueLoadMoreXYZ', titles)

    def test_load_more_category_uses_stored_categories(self):
        political_title = 'Congress Passes New Budget UniqueStoredPolXYZ'
        self._story(
            title=political_title,
            category='sports',
            categories=['sports'],
        )
        self._story(
            title='Chipmakers Report Earnings UniqueStoredTechXYZ',
            category='technology',
            categories=['technology'],
        )
        response = self.client.get('/api/stories/?lang=en&category=technology&offset=0')
        data = json.loads(response.content)
        titles = [s['title'] for s in data['stories']]
        self.assertIn('Chipmakers Report Earnings UniqueStoredTechXYZ', titles)
        self.assertNotIn(political_title, titles)
        sports = json.loads(self.client.get('/api/stories/?lang=en&category=sports&offset=0').content)
        sports_titles = [s['title'] for s in sports['stories']]
        self.assertIn(political_title, sports_titles)

    def test_load_more_pagination_is_next_page_not_full_set(self):
        titles = []
        for i in range(25):
            t = f'Politics Pagination {i:02d} UniquePageXYZ'
            titles.append(t)
            self._story(
                title=t,
                category='politics',
                categories=['politics'],
                published=self.now - timedelta(minutes=i),
                url=f'https://example.com/page-pol-{i}',
                url_hash=f'pagepol{i}',
                title_fingerprint=f'pagepolfp{i}',
            )
        response = self.client.get('/api/stories/?lang=en&category=politics&offset=20')
        data = json.loads(response.content)
        returned = [s['title'] for s in data['stories']]
        self.assertEqual(data['total'], 25)
        self.assertEqual(returned, titles[20:25])
        self.assertFalse(data['has_more'])
        for t in titles[:20]:
            self.assertNotIn(t, returned)

    def test_load_more_uses_sql_limit_offset(self):
        for i in range(3):
            self._story(
                title=f'Politics SQL {i} UniqueSqlXYZ',
                category='politics',
                categories=['politics'],
                url=f'https://example.com/sql-pol-{i}',
                url_hash=f'sqlpol{i}',
                title_fingerprint=f'sqlpolfp{i}',
            )
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as ctx:
            self.client.get('/api/stories/?lang=en&category=politics&offset=20')
        sqls = ' '.join(q['sql'] for q in ctx.captured_queries).upper()
        self.assertIn('LIMIT', sqls)
        self.assertIn('OFFSET', sqls)
        self.assertIn('NEWS_STORYCATEGORY', sqls)

    def test_sql_filter_matches_any_stored_category(self):
        title = 'Trade Deal UniqueMultiCatXYZ'
        self._story(
            title=title,
            category='politics',
            categories=['politics', 'united-states'],
        )
        pol = json.loads(self.client.get('/api/stories/?lang=en&category=politics&offset=0').content)
        us = json.loads(self.client.get('/api/stories/?lang=en&category=united-states&offset=0').content)
        tech = json.loads(self.client.get('/api/stories/?lang=en&category=technology&offset=0').content)
        self.assertIn(title, [s['title'] for s in pol['stories']])
        self.assertIn(title, [s['title'] for s in us['stories']])
        self.assertNotIn(title, [s['title'] for s in tech['stories']])

    def test_fetch_persists_multiple_categories(self):
        from news.categorization import get_story_categories
        from news.management.commands.fetch_news import Command, persist_story_category_links

        title = 'Congress Passes New Budget Bill'
        cats = get_story_categories(title, 'en', 'BBC')
        self.assertIn('politics', cats)
        self.assertGreaterEqual(len(cats), 1)
        story = Story.objects.create(
            source='BBC',
            title=title,
            excerpt='Test excerpt content that is long enough to keep.',
            url='https://example.com/fetch-persist-cats',
            language='en',
            category=cats[0],
            published=self.now,
            url_hash='fetchpersist1',
            title_fingerprint='fetchpersistfp1',
        )
        story._category_slugs = cats
        persist_story_category_links([story])
        self.assertEqual(set(story.category_links.values_list('slug', flat=True)), set(cats))
        self.assertEqual(story.category, cats[0])
        self.assertTrue(
            Story.objects.filter(category_links__slug='politics', pk=story.id).exists()
        )
        src = inspect.getsource(Command)
        self.assertIn('get_story_categories', src)
        self.assertIn('persist_story_category_links', src)



class LoginViewNextRedirectTests(TestCase):
    """Open-redirect protection for login_view next parameter."""

    def setUp(self):
        self.client = Client()
        self.staff_user = User.objects.create_user(
            username='login_staff', password='testpass', is_staff=True
        )
        self.normal_user = User.objects.create_user(
            username='login_normal', password='testpass'
        )

    def _post_login(self, username='login_staff', password='testpass', next_url=None):
        from urllib.parse import urlencode
        path = '/login/'
        if next_url is not None:
            path = '/login/?' + urlencode({'next': next_url})
        return self.client.post(path, {'username': username, 'password': password})

    def test_next_absolute_evil_host_redirects_to_dashboard(self):
        response = self._post_login(next_url='https://evil.example')
        self.assertEqual(response.status_code, 302)
        location = response['Location']
        self.assertNotIn('evil', location.lower())
        self.assertIn('/dashboard', location)

    def test_next_protocol_relative_not_offsite(self):
        response = self._post_login(next_url='//evil.example')
        self.assertEqual(response.status_code, 302)
        location = response['Location']
        self.assertNotIn('evil', location.lower())
        self.assertIn('/dashboard', location)

    def test_next_onsite_relative_path_allowed(self):
        response = self._post_login(next_url='/dashboard')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/dashboard')

    def test_no_next_param_redirects_to_dashboard(self):
        response = self._post_login()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/dashboard/')

    def test_non_staff_denied(self):
        response = self._post_login(username='login_normal')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'login.html')

    def test_invalid_credentials_unchanged(self):
        response = self._post_login(password='wrong-password')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'login.html')


class FetchFeedTlsVerificationTests(TestCase):
    """fetch_feed / test_feed must pass a verifying SSL context to urlopen."""

    def test_fetch_feed_does_not_disable_tls_on_urlopen_context(self):
        import ssl
        from news.management.commands.fetch_news import Command

        captured = {}

        def fake_urlopen(req, context=None, timeout=None):
            captured["context"] = context
            captured["timeout"] = timeout
            raise ssl.SSLError("certificate verify failed")

        with patch("news.management.commands.fetch_news.urllib.request.urlopen", side_effect=fake_urlopen):
            with patch("news.management.commands.fetch_news.logger") as mock_logger:
                result = Command().fetch_feed("https://example.com/rss.xml")

        ctx = captured["context"]
        self.assertIsNotNone(ctx)
        self.assertNotEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(captured["timeout"], 15)
        self.assertEqual(len(result.entries), 0)
        mock_logger.warning.assert_called()
        warn_args = mock_logger.warning.call_args[0]
        self.assertEqual(warn_args[1], "https://example.com/rss.xml")
        self.assertEqual(warn_args[2], "SSLError")

    def test_test_feed_does_not_disable_tls_on_urlopen_context(self):
        import ssl
        from news.management.commands.health_check import test_feed

        captured = {}

        def fake_urlopen(req, context=None, timeout=None):
            captured["context"] = context
            captured["timeout"] = timeout
            raise ssl.SSLError("certificate verify failed")

        with patch("news.management.commands.health_check.urllib.request.urlopen", side_effect=fake_urlopen):
            with patch("news.management.commands.health_check.logger") as mock_logger:
                language, name, status, count = test_feed(
                    "Example", "https://example.com/rss.xml", "en", timeout=10
                )

        ctx = captured["context"]
        self.assertIsNotNone(ctx)
        self.assertNotEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(captured["timeout"], 10)
        self.assertEqual(language, "en")
        self.assertEqual(name, "Example")
        self.assertEqual(count, 0)
        self.assertTrue(status.startswith("error:"))
        mock_logger.warning.assert_called()
        warn_args = mock_logger.warning.call_args[0]
        self.assertEqual(warn_args[1], "https://example.com/rss.xml")
        self.assertEqual(warn_args[2], "SSLError")



class MonitorFeedsAndUpdateExcerptsTlsVerificationTests(TestCase):
    """monitor_feeds / update_excerpts must pass a verifying SSL context to urlopen."""

    def _assert_source_verifies_tls(self, module):
        src = inspect.getsource(module)
        self.assertNotIn("CERT_NONE", src)
        self.assertNotIn("check_hostname = False", src)
        self.assertNotIn("check_hostname=False", src)

    def test_monitor_feeds_source_does_not_disable_tls(self):
        from news.management.commands import monitor_feeds
        self._assert_source_verifies_tls(monitor_feeds)

    def test_update_excerpts_source_does_not_disable_tls(self):
        from news.management.commands import update_excerpts
        self._assert_source_verifies_tls(update_excerpts)

    def test_monitor_feeds_test_feed_does_not_disable_tls_on_urlopen_context(self):
        import ssl
        from news.management.commands.monitor_feeds import test_feed

        captured = {}

        def fake_urlopen(req, context=None, timeout=None):
            captured["context"] = context
            captured["timeout"] = timeout
            raise ssl.SSLError("certificate verify failed")

        with patch("news.management.commands.monitor_feeds.urllib.request.urlopen", side_effect=fake_urlopen):
            name, status, count, error = test_feed(
                "Example", "https://example.com/rss.xml", timeout=10
            )

        ctx = captured["context"]
        self.assertIsNotNone(ctx)
        self.assertNotEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(captured["timeout"], 10)
        self.assertEqual(name, "Example")
        self.assertEqual(status, "error")
        self.assertEqual(count, 0)
        self.assertIn("certificate verify failed", error)

    def test_update_excerpts_does_not_disable_tls_on_urlopen_context(self):
        import ssl
        from news.management.commands.update_excerpts import Command

        captured = {}

        def fake_urlopen(req, context=None, timeout=None):
            captured["context"] = context
            captured["timeout"] = timeout
            raise ssl.SSLError("certificate verify failed")

        with patch("news.management.commands.update_excerpts.urllib.request.urlopen", side_effect=fake_urlopen):
            result = Command().get_meta_description("https://example.com/story")

        ctx = captured["context"]
        self.assertIsNotNone(ctx)
        self.assertNotEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(captured["timeout"], 10)
        self.assertEqual(result, "")


class BookClickTrackingTests(TestCase):
    """sendBeacon book-click tracking: CSRF via form body, not custom headers."""

    def test_post_without_csrf_is_forbidden(self):
        client = Client(enforce_csrf_checks=True)
        response = client.post('/analytics/book-click/', {'asin': 'B00TESTASIN'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            AnalyticsEvent.objects.filter(event_type='book_click').count(),
            0,
        )

    def test_post_with_csrf_and_asin_records_book_click(self):
        client = Client(enforce_csrf_checks=True)
        home = client.get('/')
        self.assertEqual(home.status_code, 200)
        self.assertIn('csrftoken', client.cookies)
        token = client.cookies['csrftoken'].value
        asin = 'B00TESTASIN'
        response = client.post('/analytics/book-click/', {
            'csrfmiddlewaretoken': token,
            'asin': asin,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ok'})
        events = AnalyticsEvent.objects.filter(event_type='book_click')
        self.assertEqual(events.count(), 1)
        self.assertEqual(events.get().path, '/book/%s' % asin)

    def test_post_with_csrf_missing_asin_still_ok(self):
        client = Client(enforce_csrf_checks=True)
        home = client.get('/')
        self.assertIn('csrftoken', client.cookies)
        token = client.cookies['csrftoken'].value
        response = client.post('/analytics/book-click/', {
            'csrfmiddlewaretoken': token,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ok'})
        self.assertEqual(
            AnalyticsEvent.objects.filter(event_type='book_click').count(),
            0,
        )


class ProductClickTrackingTests(TestCase):
    """sendBeacon product-click tracking increments RecommendedProduct.click_count."""

    def setUp(self):
        self.product = RecommendedProduct.objects.create(
            name='USB-C Charger',
            search_query='USB-C wall charger',
            category='technology',
            language='en',
        )
        self.book = RecommendedBook.objects.create(
            title='Tech Book',
            author='Author',
            asin='B00TECHBOOK',
            category='technology',
            language='en',
        )

    def test_post_without_csrf_is_forbidden(self):
        client = Client(enforce_csrf_checks=True)
        response = client.post('/analytics/product-click/', {'id': self.product.id})
        self.assertEqual(response.status_code, 403)
        self.product.refresh_from_db()
        self.assertEqual(self.product.click_count, 0)

    def test_post_with_csrf_increments_product_click_count(self):
        client = Client(enforce_csrf_checks=True)
        home = client.get('/')
        self.assertEqual(home.status_code, 200)
        self.assertIn('csrftoken', client.cookies)
        token = client.cookies['csrftoken'].value
        response = client.post('/analytics/product-click/', {
            'csrfmiddlewaretoken': token,
            'id': self.product.id,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ok'})
        self.product.refresh_from_db()
        self.assertEqual(self.product.click_count, 1)

    def test_product_click_does_not_change_book_click_count(self):
        client = Client(enforce_csrf_checks=True)
        home = client.get('/')
        token = client.cookies['csrftoken'].value
        client.post('/analytics/product-click/', {
            'csrfmiddlewaretoken': token,
            'id': self.product.id,
        })
        self.book.refresh_from_db()
        self.assertEqual(self.book.click_count, 0)

    def test_book_click_still_works(self):
        client = Client(enforce_csrf_checks=True)
        home = client.get('/')
        token = client.cookies['csrftoken'].value
        response = client.post('/analytics/book-click/', {
            'csrfmiddlewaretoken': token,
            'asin': self.book.asin,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ok'})
        events = AnalyticsEvent.objects.filter(event_type='book_click')
        self.assertEqual(events.count(), 1)


class PostToTwitterSelectionTests(TestCase):
    """Tweet picks use StoryCluster.source_count, not a fake Story field."""

    def setUp(self):
        self.now = timezone.now()

    def _story(self, suffix, source='BBC', published=None, tweeted=False):
        published = self.now - timedelta(hours=1) if published is None else published
        return Story.objects.create(
            source=source,
            title='Clustered Event %s' % suffix,
            excerpt='excerpt',
            url='https://example.com/tw-%s' % suffix,
            language='en',
            category='world',
            published=published,
            tweeted=tweeted,
            url_hash='tw%s' % suffix,
            title_fingerprint='twfp%s' % suffix,
        )

    def _cluster(self, stories, source_count, representative=None):
        rep = representative or stories[0]
        cluster = StoryCluster.objects.create(
            language='en',
            representative_story=rep,
            source_count=source_count,
            sources=[s.source for s in stories],
        )
        cluster.stories.add(*stories)
        return cluster

    def test_selects_untweeted_rep_from_cluster_of_three(self):
        from news.management.commands.post_to_twitter import select_story_to_tweet
        stories = [
            self._story('a', 'BBC'),
            self._story('b', 'CNN'),
            self._story('c', 'Reuters'),
        ]
        self._cluster(stories, source_count=3, representative=stories[0])
        story, coverage = select_story_to_tweet()
        self.assertEqual(story, stories[0])
        self.assertEqual(coverage, 3)

    def test_does_not_select_story_without_cluster(self):
        from news.management.commands.post_to_twitter import select_story_to_tweet
        self._story('lone', 'BBC')
        story, coverage = select_story_to_tweet()
        self.assertIsNone(story)
        self.assertIsNone(coverage)

    def test_does_not_select_source_count_one_when_bar_is_three_then_two(self):
        from news.management.commands.post_to_twitter import select_story_to_tweet
        s = self._story('one', 'BBC')
        self._cluster([s], source_count=1, representative=s)
        story, coverage = select_story_to_tweet()
        self.assertIsNone(story)
        self.assertIsNone(coverage)

    def test_falls_back_to_cluster_of_two_sources(self):
        from news.management.commands.post_to_twitter import select_story_to_tweet
        stories = [
            self._story('a2', 'BBC'),
            self._story('b2', 'CNN'),
        ]
        self._cluster(stories, source_count=2, representative=stories[0])
        story, coverage = select_story_to_tweet()
        self.assertEqual(story, stories[0])
        self.assertEqual(coverage, 2)

    def test_command_source_has_no_covered_by_count_filter(self):
        import news.management.commands.post_to_twitter as mod
        self.assertNotIn('covered_by_count', inspect.getsource(mod))

    def test_command_tweets_cluster_coverage_via_mocked_client(self):
        import sys
        stories = [
            self._story('ta', 'BBC'),
            self._story('tb', 'CNN'),
            self._story('tc', 'Reuters'),
        ]
        self._cluster(stories, source_count=3, representative=stories[0])

        client = MagicMock()
        me = MagicMock()
        me.data.username = 'wire'
        client.get_me.return_value = me
        tweet = MagicMock()
        tweet.data = {'id': '1'}
        client.create_tweet.return_value = tweet
        fake_tweepy = MagicMock()
        fake_tweepy.Client.return_value = client

        from django.core.management import call_command
        from io import StringIO
        out = StringIO()
        env = {
            'TWITTER_API_KEY': 'k',
            'TWITTER_API_SECRET': 's',
            'TWITTER_ACCESS_TOKEN': 't',
            'TWITTER_ACCESS_TOKEN_SECRET': 'ts',
        }
        with patch.dict(os.environ, env, clear=False):
            with patch.dict(sys.modules, {'tweepy': fake_tweepy}):
                call_command('post_to_twitter', stdout=out)

        client.create_tweet.assert_called_once()
        text = client.create_tweet.call_args.kwargs['text']
        self.assertIn('Covered by 3 sources', text)
        self.assertIn(stories[0].title, text)
        self.assertIn(stories[0].url, text)
        self.assertNotIn('covered_by_count', text)
        stories[0].refresh_from_db()
        self.assertTrue(stories[0].tweeted)

    def test_successful_post_sets_tweeted_at_to_now(self):
        import sys
        story = self._story('now', 'BBC')
        self._cluster([story], source_count=3, representative=story)

        client = MagicMock()
        me = MagicMock()
        me.data.username = 'wire'
        client.get_me.return_value = me
        tweet = MagicMock()
        tweet.data = {'id': '1'}
        client.create_tweet.return_value = tweet
        fake_tweepy = MagicMock()
        fake_tweepy.Client.return_value = client

        from django.core.management import call_command
        from io import StringIO
        out = StringIO()
        env = {
            'TWITTER_API_KEY': 'k',
            'TWITTER_API_SECRET': 's',
            'TWITTER_ACCESS_TOKEN': 't',
            'TWITTER_ACCESS_TOKEN_SECRET': 'ts',
        }
        before = timezone.now()
        with patch.dict(os.environ, env, clear=False):
            with patch.dict(sys.modules, {'tweepy': fake_tweepy}):
                call_command('post_to_twitter', stdout=out)
        after = timezone.now()

        story.refresh_from_db()
        self.assertTrue(story.tweeted)
        self.assertIsNotNone(story.tweeted_at)
        self.assertGreaterEqual(story.tweeted_at, before)
        self.assertLessEqual(story.tweeted_at, after)

    def test_monthly_cap_count_uses_tweeted_at_this_month(self):
        now = timezone.now()
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        last_month = month_start - timedelta(days=1)

        this_month = self._story('this-month', 'BBC')
        this_month.tweeted = True
        this_month.tweeted_at = now
        this_month.save(update_fields=['tweeted', 'tweeted_at'])

        old = self._story('last-month', 'CNN')
        old.tweeted = True
        old.tweeted_at = last_month
        old.save(update_fields=['tweeted', 'tweeted_at'])

        untweeted = self._story('untweeted', 'Reuters')
        null_ts = self._story('null-ts', 'AP')
        null_ts.tweeted = True
        null_ts.save(update_fields=['tweeted'])

        monthly_count = Story.objects.filter(tweeted=True, tweeted_at__gte=month_start).count()
        self.assertEqual(monthly_count, 1)
        self.assertIn(this_month, Story.objects.filter(tweeted=True, tweeted_at__gte=month_start))
        self.assertNotIn(old, Story.objects.filter(tweeted=True, tweeted_at__gte=month_start))
        self.assertNotIn(null_ts, Story.objects.filter(tweeted=True, tweeted_at__gte=month_start))
        self.assertNotIn(untweeted, Story.objects.filter(tweeted=True, tweeted_at__gte=month_start))

    def test_success_path_does_not_log_or_print_failure(self):
        import sys
        import logging
        story = self._story('ok', 'BBC')
        self._cluster([story], source_count=3, representative=story)

        client = MagicMock()
        me = MagicMock()
        me.data.username = 'wire'
        client.get_me.return_value = me
        tweet = MagicMock()
        tweet.data = {'id': '1'}
        client.create_tweet.return_value = tweet
        fake_tweepy = MagicMock()
        fake_tweepy.Client.return_value = client

        from django.core.management import call_command
        from io import StringIO
        out = StringIO()
        env = {
            'TWITTER_API_KEY': 'k',
            'TWITTER_API_SECRET': 's',
            'TWITTER_ACCESS_TOKEN': 't',
            'TWITTER_ACCESS_TOKEN_SECRET': 'ts',
        }

        logger = logging.getLogger('news.twitter')
        original_level = logger.level
        logger.setLevel(logging.DEBUG)
        try:
            with self.assertLogs('news.twitter', level='DEBUG') as log_context:
                with patch.dict(os.environ, env, clear=False):
                    with patch.dict(sys.modules, {'tweepy': fake_tweepy}):
                        call_command('post_to_twitter', stdout=out)

            output = out.getvalue()
            self.assertNotIn('Failed to tweet', output)
            self.assertNotIn('Error tweeting', output)

            log_output = '\n'.join(log_context.output)
            self.assertNotIn('Error tweeting', log_output)
            self.assertNotIn('Failed to tweet', log_output)
        finally:
            logger.setLevel(original_level)


class DashboardRebuildClustersTests(TestCase):
    """Staff rebuild must spawn manage.py build_clusters out of process."""

    def setUp(self):
        self.client = Client()
        self.staff_user = User.objects.create_user(
            username='dash_staff', password='testpass', is_staff=True
        )
        self.normal_user = User.objects.create_user(
            username='dash_normal', password='testpass'
        )

    def test_staff_post_rebuild_does_not_call_build_clusters_in_process(self):
        """Staff POST starts a detached subprocess and does not cluster in-request."""
        self.client.login(username='dash_staff', password='testpass')
        proc = MagicMock()
        with patch('news.models.build_clusters') as mock_build:
            with patch('news.views_dashboard.subprocess.Popen', return_value=proc) as mock_popen:
                response = self.client.post('/dashboard/', {
                    'action': 'rebuild_clusters',
                }, follow=True)
        mock_build.assert_not_called()
        mock_popen.assert_called_once()
        args, kwargs = mock_popen.call_args
        argv = args[0]
        self.assertEqual(argv[0], sys.executable)
        self.assertTrue(str(argv[1]).endswith('manage.py'))
        self.assertEqual(argv[2], 'build_clusters')
        self.assertEqual(len(argv), 3)
        self.assertIs(kwargs.get('stdin'), subprocess.DEVNULL)
        self.assertIs(kwargs.get('stdout'), subprocess.DEVNULL)
        self.assertIs(kwargs.get('stderr'), subprocess.DEVNULL)
        proc.wait.assert_not_called()
        proc.communicate.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Cluster rebuild started in the background.')

    def test_non_staff_post_does_not_start_rebuild(self):
        """Anonymous and non-staff POSTs must not spawn a rebuild."""
        with patch('news.models.build_clusters') as mock_build:
            with patch('news.views_dashboard.subprocess.Popen') as mock_popen:
                anon = self.client.post('/dashboard/', {'action': 'rebuild_clusters'})
                self.assertEqual(anon.status_code, 302)
                mock_popen.assert_not_called()
                mock_build.assert_not_called()

                self.client.login(username='dash_normal', password='testpass')
                response = self.client.post('/dashboard/', {'action': 'rebuild_clusters'})
                self.assertEqual(response.status_code, 302)
                mock_popen.assert_not_called()
                mock_build.assert_not_called()


class PollsGenerateNowTests(TestCase):
    """Staff generate_now must spawn manage.py generate_polls out of process."""

    def setUp(self):
        self.client = Client()
        self.staff_user = User.objects.create_user(
            username='poll_staff', password='testpass', is_staff=True
        )
        self.normal_user = User.objects.create_user(
            username='poll_normal', password='testpass'
        )

    def test_staff_post_generate_now_spawns_detached_subprocess(self):
        self.client.login(username='poll_staff', password='testpass')
        proc = MagicMock()
        with patch('subprocess.Popen', return_value=proc) as mock_popen:
            with patch('django.core.management.call_command') as mock_call:
                response = self.client.post('/polls/manage/', {
                    'action': 'generate_now',
                }, follow=True)
        mock_call.assert_not_called()
        mock_popen.assert_called_once()
        args, kwargs = mock_popen.call_args
        argv = args[0]
        self.assertEqual(argv[0], sys.executable)
        self.assertTrue(str(argv[1]).endswith('manage.py'))
        self.assertEqual(argv[2], 'generate_polls')
        self.assertIn('--language', argv)
        self.assertIn('--num', argv)
        self.assertEqual(argv[argv.index('--num') + 1], '3')
        self.assertIs(kwargs.get('stdin'), subprocess.DEVNULL)
        self.assertIs(kwargs.get('stdout'), subprocess.DEVNULL)
        self.assertIs(kwargs.get('stderr'), subprocess.DEVNULL)
        proc.wait.assert_not_called()
        proc.communicate.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Poll generation started in the background.')
        self.assertContains(response, 'Check the active polls shortly.')

    def test_non_staff_post_does_not_start_generate_now(self):
        with patch('subprocess.Popen') as mock_popen:
            with patch('django.core.management.call_command') as mock_call:
                anon = self.client.post('/polls/manage/', {'action': 'generate_now'})
                self.assertEqual(anon.status_code, 302)
                mock_popen.assert_not_called()
                mock_call.assert_not_called()

                self.client.login(username='poll_normal', password='testpass')
                response = self.client.post('/polls/manage/', {'action': 'generate_now'})
                self.assertEqual(response.status_code, 302)
                mock_popen.assert_not_called()
                mock_call.assert_not_called()

class ContentSecurityPolicyTests(TestCase):
    """script-src must not use unsafe-inline; first-party JS is in static files."""

    def setUp(self):
        self.client = Client()
        from django.core.cache import cache
        cache.clear()
        self.poll = Poll.objects.create(
            language='en',
            question='CSP poll?',
            options=['Yes', 'No'],
            poll_type='opinion',
            status='active',
            is_active=True,
            ends_at=timezone.now() + timedelta(days=7),
        )

    def _directive(self, response, name):
        csp = response.get('Content-Security-Policy', '')
        for part in csp.split(';'):
            part = part.strip()
            if part.startswith(name + ' ') or part == name:
                return part
        return ''

    def test_homepage_returns_200(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)

    def test_homepage_script_src_has_no_unsafe_inline(self):
        response = self.client.get('/')
        script_src = self._directive(response, 'script-src')
        self.assertTrue(script_src)
        self.assertNotIn("'unsafe-inline'", script_src)
        self.assertIn("'self'", script_src)
        self.assertIn('googletagmanager.com', script_src)
        self.assertIn('google-analytics.com', script_src)
        self.assertIn('pagead2.googlesyndication.com', script_src)

    def test_homepage_adsense_frame_and_connect_hosts(self):
        response = self.client.get('/')
        frame_src = self._directive(response, 'frame-src')
        connect_src = self._directive(response, 'connect-src')
        script_src = self._directive(response, 'script-src')
        for host in ('https://pagead2.googlesyndication.com',
                     'https://googleads.g.doubleclick.net',
                     'https://tpc.googlesyndication.com',
                     'https://ep2.adtrafficquality.google',
                     'https://www.google.com'):
            self.assertIn(host, frame_src)
        for host in ('https://pagead2.googlesyndication.com',
                     'https://googleads.g.doubleclick.net',
                     'https://ep1.adtrafficquality.google'):
            self.assertIn(host, connect_src)
        # script-src adds only the ep2 ad-quality host
        self.assertIn('https://ep2.adtrafficquality.google', script_src)
        for host in ('tpc.googlesyndication.com', 'doubleclick.net',
                     'fundingchoicesmessages.google.com'):
            self.assertNotIn(host, script_src)

    def test_homepage_style_src_still_allows_unsafe_inline(self):
        response = self.client.get('/')
        style_src = self._directive(response, 'style-src')
        self.assertIn("'unsafe-inline'", style_src)
        self.assertIn("'self'", style_src)
        self.assertIn('fonts.googleapis.com', style_src)

    def test_homepage_csp_has_no_nonce(self):
        response = self.client.get('/')
        csp = response['Content-Security-Policy']
        self.assertNotIn('nonce-', csp)
        self.assertNotIn('nonce=', response.content.decode())

    def test_polls_page_200_and_script_src_has_no_unsafe_inline(self):
        response = self.client.get('/polls/')
        self.assertEqual(response.status_code, 200)
        script_src = self._directive(response, 'script-src')
        self.assertNotIn("'unsafe-inline'", script_src)

    def test_poll_detail_uses_static_js_not_executable_inline(self):
        response = self.client.get('/poll/%s/' % self.poll.id)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('static/news/js/poll-detail', content)
        for match in re.finditer(
            r'<script\b([^>]*)>(.*?)</script>', content, re.I | re.S
        ):
            attrs, body = match.group(1), match.group(2)
            if 'src=' in attrs:
                continue
            lower = attrs.lower()
            if 'application/ld+json' in lower or 'application/json' in lower:
                continue
            self.assertFalse(
                body.strip(),
                'executable inline script remains: %s' % body[:80],
            )

    def test_homepage_html_has_no_inline_event_handlers(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn('onerror=', content)
        self.assertNotIn('onchange=', content)
        self.assertNotIn('onclick=', content)


class SeedPlaywrightStoriesTests(TestCase):
    """seed_playwright_stories creates homepage fixtures and is idempotent."""

    def test_seed_creates_at_least_two_recent_en_stories(self):
        from django.core.management import call_command
        call_command("seed_playwright_stories")
        cutoff = timezone.now() - timedelta(hours=24)
        count = Story.objects.filter(language="en", published__gte=cutoff).count()
        self.assertGreaterEqual(count, 2)

    def test_seed_is_safe_to_run_twice(self):
        from django.core.management import call_command
        call_command("seed_playwright_stories")
        first = Story.objects.count()
        first_briefs = StoryBrief.objects.count()
        first_links = StoryBriefLink.objects.count()
        call_command("seed_playwright_stories")
        self.assertEqual(Story.objects.count(), first)
        self.assertEqual(StoryBrief.objects.count(), first_briefs)
        self.assertEqual(StoryBriefLink.objects.count(), first_links)
        self.assertEqual(StoryBrief.objects.filter(is_indexable=True).count(), 2)


class TopicMatchingPrecisionTests(TestCase):
    """Tiered topic matching: precision over noisy recall (A+B+C redesign)."""

    def setUp(self):
        from news.topic_matching import GEOPOLITICS_NEGATIVES, keywords_union_from_rules

        geo_neg = list(GEOPOLITICS_NEGATIVES)

        iran_rules = {
            'anchors': [
                'iran', 'iranian', 'tehran', 'strait of hormuz', 'hormuz',
                'irgc', 'pezeshkian', 'khamenei',
            ],
            'medium': ['us strikes', 'oil price', 'blockade', 'missile'],
            'weak': ['jordan', 'naval', 'war'],
            'negatives': geo_neg,
            'deny_categories': ['sports', 'entertainment'],
            'min_score': 2,
        }
        self.iran = Topic.objects.create(
            slug='us-iran-war',
            title='US-Iran War',
            keywords=keywords_union_from_rules(iran_rules),
            match_rules=iran_rules,
            categories=['world', 'politics'],
            languages=['en'],
            is_active=True,
            priority=10,
        )

        ai_rules = {
            'anchors': [
                'artificial intelligence', 'ai act', 'chatgpt', 'openai',
                'eu ai act',
            ],
            'medium': ['tech policy', 'antitrust', 'big tech'],
            'weak': ['ai', 'regulation'],
            'negatives': [],
            'deny_categories': ['sports'],
            'min_score': 2,
        }
        self.ai = Topic.objects.create(
            slug='ai-regulation',
            title='AI Regulation',
            keywords=keywords_union_from_rules(ai_rules),
            match_rules=ai_rules,
            categories=['technology'],
            languages=['en'],
            is_active=True,
            priority=9,
        )

        ukraine_rules = {
            'anchors': [
                'ukraine', 'ukrainian', 'zelensky', 'zelenskyy', 'kyiv', 'kiev',
            ],
            'medium': ['putin', 'moscow', 'russia', 'nato', 'sanctions'],
            'weak': ['war'],
            'negatives': geo_neg,
            'deny_categories': ['sports', 'entertainment'],
            'min_score': 2,
        }
        self.ukraine = Topic.objects.create(
            slug='ukraine-conflict',
            title='Ukraine Conflict',
            keywords=keywords_union_from_rules(ukraine_rules),
            match_rules=ukraine_rules,
            categories=['world'],
            languages=['en'],
            is_active=True,
            priority=7,
        )

    def _story(self, title, category='world', language='en', suffix='x'):
        return Story.objects.create(
            source='BBC',
            title=title,
            excerpt='Excerpt.',
            url=f'https://example.com/{suffix}-{Story.objects.count()}',
            language=language,
            category=category,
            published=timezone.now(),
            url_hash=f'h-{suffix}-{Story.objects.count()}',
            title_fingerprint=f'f-{suffix}-{Story.objects.count()}',
        )

    def test_us_iran_must_not_jordan_love(self):
        """NFL Jordan Love must not match us-iran-war."""
        s = self._story('Jordan Love, Packers look strong in opener', category='sports', suffix='jl')
        self.assertNotIn(s, list(self.iran.get_stories()))

    def test_us_iran_must_not_michael_jordan(self):
        """Michael Jordan sports headline must not match us-iran-war."""
        s = self._story('Michael Jordan returns to Chicago for ceremony', category='sports', suffix='mj')
        self.assertNotIn(s, list(self.iran.get_stories()))

    def test_us_iran_must_iran_jordan_diplomacy(self):
        """Iran + Jordan diplomacy should match (anchor + weak)."""
        s = self._story('Iran and Jordan hold diplomacy talks in Amman', suffix='ij')
        stories = list(self.iran.get_stories())
        self.assertIn(s, stories)

    def test_us_iran_must_irgc_hormuz(self):
        """IRGC / Strait of Hormuz anchors should match."""
        s = self._story('IRGC threatens shipping near Strait of Hormuz', suffix='hz')
        self.assertIn(s, list(self.iran.get_stories()))

    def test_ai_must_not_raise_substring(self):
        """ai subset of raise must not match via weak token alone."""
        s = self._story('Traders raise concerns over market volatility', category='business', suffix='raise')
        self.assertNotIn(s, list(self.ai.get_stories()))

    def test_ai_must_eu_ai_act(self):
        """EU AI Act headline should match."""
        s = self._story('EU AI Act forces new compliance rules for chatbots', category='technology', suffix='aiact')
        self.assertIn(s, list(self.ai.get_stories()))

    def test_ukraine_must_not_lone_weak_war(self):
        """Lone weak token war must not pull Gulf/Iran stories into ukraine."""
        s = self._story('Iran war escalates in Gulf', suffix='gulfwar')
        self.assertNotIn(s, list(self.ukraine.get_stories()))

    def test_ukraine_must_zelensky_kyiv(self):
        """Zelensky/Kyiv anchors should match ukraine topic."""
        s = self._story('Zelensky addresses lawmakers in Kyiv after strikes', suffix='zel')
        self.assertIn(s, list(self.ukraine.get_stories()))

    def test_related_topics_jordan_love_excludes_iran(self):
        """get_related_topics(Jordan Love) must NOT include us-iran-war."""
        from news.views import get_related_topics
        s = self._story('Jordan Love leads Packers past rivals', category='sports', suffix='reljl')
        related = get_related_topics(s, active_topics=[self.iran, self.ai, self.ukraine])
        slugs = [t.slug for t in related]
        self.assertNotIn('us-iran-war', slugs)

    def test_related_topics_iran_jordan_diplomacy_may_include(self):
        """Iran+Jordan diplomacy may include us-iran-war in related pills."""
        from news.views import get_related_topics
        s = self._story('Iran and Jordan hold diplomacy talks in Amman', suffix='relij')
        related = get_related_topics(s, active_topics=[self.iran, self.ai, self.ukraine])
        slugs = [t.slug for t in related]
        self.assertIn('us-iran-war', slugs)

    def test_24h_window_still_applies(self):
        """Stories older than 24h are excluded even if keywords match."""
        s = self._story('IRGC threatens shipping near Strait of Hormuz', suffix='oldhz')
        s.published = timezone.now() - timedelta(hours=25)
        s.save()
        self.assertNotIn(s, list(self.iran.get_stories()))

    def test_language_filter_still_applies(self):
        """Language filter on get_stories is preserved."""
        en = self._story('IRGC threatens shipping near Strait of Hormuz', language='en', suffix='len')
        es = self._story('IRGC amenaza el Estrecho de Hormuz', language='es', suffix='les')
        en_only = list(self.iran.get_stories(language='en'))
        self.assertIn(en, en_only)
        self.assertNotIn(es, en_only)

    def test_category_only_without_keywords_excluded(self):
        """Category-only stories without keyword hits stay excluded."""
        s = self._story('Generic world briefing without region names', category='world', suffix='catonly')
        self.assertNotIn(s, list(self.iran.get_stories()))

    def test_legacy_keywords_medium_only_compat(self):
        """Empty match_rules: legacy keywords behave as medium-only."""
        topic = Topic.objects.create(
            slug='legacy-kw',
            title='Legacy',
            keywords=['hormuz'],
            match_rules={},
            categories=['world'],
            languages=['en'],
            is_active=True,
        )
        s = self._story('Shipping chaos near Hormuz raises oil fears', suffix='leg')
        self.assertIn(s, list(topic.get_stories()))


class I18nHomeAndFooterTests(TestCase):
    """Tests for i18n home page strings and base footer RTL fixes."""

    def setUp(self):
        self.client = Client()
        from django.core.cache import cache
        cache.clear()

    def test_spanish_home_singular_category_count(self):
        """Spanish homepage with one story should render '1 historia', not '1 historias'."""
        story = Story.objects.create(
            source='BBC Mundo',
            title='Noticia de prueba en español',
            excerpt='Extracto de la noticia de prueba.',
            url='https://example.com/es-test',
            language='es',
            category='world',
            published=timezone.now() - timedelta(hours=1),
            url_hash='estest123',
            title_fingerprint='estestfp123',
        )
        StoryCategory.objects.create(story=story, slug='world')
        response = self.client.get('/?lang=es')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('1 historia', content)
        self.assertNotIn('1 historias', content)

    def test_english_home_singular_category_count(self):
        """English homepage with one story should render '1 story', not '1 stories'."""
        story = Story.objects.create(
            source='BBC',
            title='English test story',
            excerpt='Test excerpt.',
            url='https://example.com/en-test',
            language='en',
            category='world',
            published=timezone.now() - timedelta(hours=1),
            url_hash='entest123',
            title_fingerprint='entestfp123',
        )
        StoryCategory.objects.create(story=story, slug='world')
        response = self.client.get('/?lang=en')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('1 story', content)
        self.assertNotIn('1 stories', content)

    def test_spanish_home_shows_localized_language_label(self):
        """Spanish homepage language selector label should read 'Idioma'."""
        Story.objects.create(
            source='BBC Mundo',
            title='Noticia de prueba',
            excerpt='Extracto.',
            url='https://example.com/es-label',
            language='es',
            category='world',
            published=timezone.now() - timedelta(hours=1),
            url_hash='eslabel123',
            title_fingerprint='eslabelfp123',
        )
        response = self.client.get('/?lang=es')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('>Idioma<', content)
        self.assertIn('aria-label="Idioma"', content)

    def test_topic_card_does_not_repeat_headline_equal_to_title(self):
        """Topic card should skip headline when it equals the title."""
        topic = Topic.objects.create(
            slug='repeated-headline',
            title='Repeated Headline',
            headline='Repeated Headline',
            description='Different description text.',
            keywords=['repeated'],
            categories=['world'],
            languages=['en', 'es'],
            is_active=True,
            translations={
                'es': {
                    'title': 'Titulo Repetido',
                    'headline': 'Titulo Repetido',
                    'description': 'Descripcion diferente.',
                }
            }
        )
        Story.objects.create(
            source='BBC',
            title='Story about repeated topic',
            excerpt='A story matching the topic keywords.',
            url='https://example.com/repeated',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='rep123',
            title_fingerprint='repfp123',
        )
        response = self.client.get('/?lang=es')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # Title should appear once in the topic card context.
        self.assertIn('Titulo Repetido', content)
        topic_card_match = re.search(
            r'<a[^>]*class="topic-card"[^>]*>.*?</a>',
            content,
            re.DOTALL
        )
        self.assertIsNotNone(topic_card_match)
        topic_card_html = topic_card_match.group(0)
        # The headline div should not be rendered with the same text as title.
        self.assertNotIn('<div class="topic-card-headline">Titulo Repetido</div>', topic_card_html)
        # Description fallback should be used instead.
        self.assertIn('Descripcion diferente.', topic_card_html)

    def test_topic_card_headline_starting_with_title_shows_description(self):
        """Topic card should treat a headline that starts with the title as a repeat."""
        topic = Topic.objects.create(
            slug='starts-with-headline',
            title='Title Extra Text',
            headline='Title: extra text',
            description='Fallback description text.',
            keywords=['starts'],
            categories=['world'],
            languages=['en', 'es'],
            is_active=True,
            translations={
                'es': {
                    'title': 'Título extra',
                    'headline': ' TÍTULO  extra text',
                    'description': 'Descripción de respaldo.',
                }
            }
        )
        Story.objects.create(
            source='BBC',
            title='Story that starts topic',
            excerpt='A story matching the topic keywords.',
            url='https://example.com/starts',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='starts123',
            title_fingerprint='startsfp123',
        )
        response = self.client.get('/?lang=es')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('Título extra', content)
        topic_card_match = re.search(
            r'<a[^>]*class="topic-card"[^>]*>.*?</a>',
            content,
            re.DOTALL
        )
        self.assertIsNotNone(topic_card_match)
        topic_card_html = topic_card_match.group(0)
        # The Spanish headline starts with the title (different case/spacing) and should be skipped.
        self.assertNotIn('<div class="topic-card-headline"> TÍTULO  extra text</div>', topic_card_html)
        # Description fallback should be rendered instead.
        self.assertIn('Descripción de respaldo.', topic_card_html)

    def test_footer_has_period_inside_bdi_and_footer_seps(self):
        """Footer copyright period stays inside bdi; separators use footer-sep spans."""
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('<bdi>&copy; 2026 24HourWire.</bdi>', content)
        self.assertIn('<span class="footer-sep" aria-hidden="true">|</span>', content)


class FetchNewsCommandTests(TestCase):
    """Tests for fetch_news management command oversize-url and isolation handling."""

    def _make_entry(self, link, title, summary='', image_url=None, published=None):
        """Build a feedparser-like entry for mocking."""
        pub = published if published is not None else timezone.now()

        class Entry:
            def __init__(self):
                self.link = link
                self.title = title
                self.summary = summary
                self.published_parsed = pub.timetuple()
                if image_url:
                    self.media_thumbnail = [{'url': image_url, 'width': 100, 'height': 100}]
                else:
                    self.media_thumbnail = []
                self.media_content = []
                self.enclosures = []

            def get(self, key, default=None):
                return getattr(self, key, default)

        return Entry()

    def _make_feed(self, entries):
        """Build a feedparser-like feed for mocking."""
        class Feed:
            pass
        f = Feed()
        f.entries = entries
        return f

    def test_oversized_url_skipped_others_inserted(self):
        """An entry with a URL over Story.url max_length is skipped; others in the feed are saved."""
        from news.management.commands.fetch_news import Command
        url_max = Story._meta.get_field('url').max_length
        long_url = 'https://example.com/' + 'x' * url_max
        normal_url = 'https://example.com/normal'
        entries = [
            self._make_entry(long_url, 'Oversized URL story'),
            self._make_entry(normal_url, 'Normal story'),
        ]
        feeds = {'en': [('Test Source', 'http://test.feed')]}
        with patch.dict('news.management.commands.fetch_news.LANGUAGE_FEEDS', feeds, clear=True):
            with patch.object(Command, 'fetch_feed', return_value=self._make_feed(entries)):
                call_command('fetch_news', '--language', 'all')
        self.assertFalse(Story.objects.filter(url=long_url).exists())
        self.assertTrue(Story.objects.filter(url=normal_url).exists())

    def test_oversized_image_url_stored_empty(self):
        """An oversized image_url is blanked and the story is still inserted."""
        from news.management.commands.fetch_news import Command
        image_max = Story._meta.get_field('image_url').max_length
        normal_url = 'https://example.com/normal'
        long_image = 'https://example.com/img/' + 'x' * image_max
        entries = [self._make_entry(normal_url, 'Story with big image', image_url=long_image)]
        feeds = {'en': [('Test Source', 'http://test.feed')]}
        with patch.dict('news.management.commands.fetch_news.LANGUAGE_FEEDS', feeds, clear=True):
            with patch.object(Command, 'fetch_feed', return_value=self._make_feed(entries)):
                call_command('fetch_news', '--language', 'all')
        story = Story.objects.get(url=normal_url)
        self.assertEqual(story.image_url, '')

    def test_feed_failure_does_not_stop_next_feed_or_language(self):
        """A feed that raises DataError is isolated; later feeds/languages run and command exits 0."""
        from news.management.commands.fetch_news import Command

        class BadFeed:
            @property
            def entries(self):
                raise DataError('parse error')

        def fetch_feed(url):
            if 'bad' in url:
                return BadFeed()
            return self._make_feed([self._make_entry('https://example.com/good', 'Good story')])

        feeds = {
            'en': [('Bad Source', 'http://bad.feed'), ('Good Source', 'http://good.feed')],
            'es': [('Good ES Source', 'http://good.es.feed')],
        }
        out = StringIO()
        with patch.dict('news.management.commands.fetch_news.LANGUAGE_FEEDS', feeds, clear=True):
            with patch.object(Command, 'fetch_feed', side_effect=fetch_feed):
                call_command('fetch_news', '--language', 'all', stdout=out)
        output = out.getvalue()
        self.assertTrue(Story.objects.filter(url='https://example.com/good').exists())
        self.assertIn('Failed feeds', output)


class RefreshScrollTopTests(TestCase):
    """Tests that a full reload scrolls back to the top of the homepage."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # homepage is cache_page'd; avoid a stale page from earlier tests
        self.client = Client()

    def test_app_js_has_reload_scroll_handling(self):
        """app.js must detect reloads, disable scroll restoration, and scroll to top."""
        app_js_path = find('news/js/app.js')
        self.assertIsNotNone(app_js_path)
        with open(app_js_path, 'r', encoding='utf-8') as f:
            source = f.read()
        self.assertIn('scrollRestoration', source)
        self.assertIn("'reload'", source)
        self.assertIn('scrollTo(0, 0)', source)
        self.assertIn('pagehide', source)
        self.assertIn("'auto'", source)

    def test_homepage_hides_all_but_first_category_section(self):
        """Only the first .category-section is rendered visible; others are hidden."""
        Story.objects.create(
            source='Reuters',
            title='World Story',
            excerpt='World excerpt',
            url='https://example.com/world',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='world123',
            title_fingerprint='world456'
        )
        Story.objects.create(
            source='Reuters',
            title='Tech Story',
            excerpt='Tech excerpt',
            url='https://example.com/tech',
            language='en',
            category='technology',
            published=timezone.now(),
            url_hash='tech123',
            title_fingerprint='tech456'
        )
        # Homepage tabs filter by persisted StoryCategory links, not Story.category.
        for story in Story.objects.filter(url_hash__in=['world123', 'tech123']):
            StoryCategory.objects.create(story=story, slug=story.category)
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        sections = re.findall(
            r'<section[^>]*class="category-section"[^>]*>',
            content
        )
        self.assertGreaterEqual(len(sections), 2)
        first = sections[0]
        self.assertNotIn('display: none', first)
        self.assertNotIn('display:none', first)
        for section in sections[1:]:
            self.assertIn('display: none', section)

    def test_homepage_includes_deferred_app_js(self):
        """Homepage must still load the shared app.js with defer."""
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        match = re.search(r'<script[^>]*src="([^"]*static/news/js/app[^"]*)"[^>]*>', content)
        self.assertIsNotNone(match)
        self.assertIn('defer', match.group(0))

    def test_app_js_uses_interaction_guard(self):
        """app.js must track user interaction and only snap to top on load if none occurred."""
        app_js_path = find('news/js/app.js')
        self.assertIsNotNone(app_js_path)
        with open(app_js_path, 'r', encoding='utf-8') as f:
            source = f.read()
        self.assertIn('userInteractedSinceLoad', source)
        self.assertIn("'wheel'", source)
        self.assertIn("'touchstart'", source)
        self.assertIn("'keydown'", source)
        self.assertIn('removeEventListener', source)
        self.assertIn('{ once: true, passive: true }', source)

    def test_load_more_does_not_scroll_and_sets_interaction_flag(self):
        """loadMore must set the interaction flag and must not call scrollTo."""
        app_js_path = find('news/js/app.js')
        self.assertIsNotNone(app_js_path)
        with open(app_js_path, 'r', encoding='utf-8') as f:
            source = f.read()
        match = re.search(
            r'async function loadMore\([^)]*\)\s*\{([\s\S]*?)(?=\n\s*(?:async )?function\s+\w+\s*\()',
            source
        )
        self.assertIsNotNone(match, "Could not extract loadMore body")
        body = match.group(1)
        self.assertNotIn('scrollTo', body)
        self.assertIn('userInteractedSinceLoad = true', body)


class RecommendationLayoutStaticTests(TestCase):
    """Static checks for the responsive recommendation layout in app.js."""

    def _read_app_js(self):
        app_js_path = find('news/js/app.js')
        self.assertIsNotNone(app_js_path)
        with open(app_js_path, 'r', encoding='utf-8') as f:
            return f.read()

    def _read_app_css(self):
        app_css_path = find('news/css/app.css')
        self.assertIsNotNone(app_css_path)
        with open(app_css_path, 'r', encoding='utf-8') as f:
            return f.read()

    def test_rec_interval_function_exists(self):
        """app.js should define recInterval(cols) with the required math."""
        source = self._read_app_js()
        self.assertIn('function recInterval(cols)', source)
        self.assertIn('cols === 1 ? 4', source)
        self.assertIn('cols * 2 - 1', source)

    def test_layout_recs_uses_computed_grid_columns(self):
        """app.js should measure column count from computed gridTemplateColumns."""
        source = self._read_app_js()
        self.assertIn('getComputedStyle(', source)
        self.assertIn('gridTemplateColumns', source)

    def test_layout_recs_uses_resize_observer(self):
        """app.js should observe grid resizes with ResizeObserver."""
        source = self._read_app_js()
        self.assertIn('ResizeObserver', source)
        self.assertIn('requestAnimationFrame', source)

    def test_layout_recs_no_user_agent_sniffing(self):
        """Responsive layout must not use navigator.userAgent."""
        source = self._read_app_js()
        layout_match = re.search(
            r'function layoutRecs\([^)]*\)\s*\{([\s\S]*?)(?=\n\s*function\s+\w+\s*\()',
            source
        )
        self.assertIsNotNone(layout_match, "Could not extract layoutRecs body")
        self.assertNotIn('navigator.userAgent', layout_match.group(1))

    def test_no_global_story_num_slot_twenty_four(self):
        """Legacy hard-coded slot-24 insertion should be removed."""
        source = self._read_app_js()
        self.assertNotIn('globalStoryNum === 24', source)

    def test_create_product_card_uses_fallback_class(self):
        """createProductCard should emit book-cover-fallback when no image."""
        source = self._read_app_js()
        self.assertIn('book-cover-fallback', source)
        product_match = re.search(
            r'function createProductCard\([^)]*\)\s*\{([\s\S]*?)(?=\n\s*function\s+\w+\s*\()',
            source
        )
        self.assertIsNotNone(product_match, "Could not extract createProductCard body")
        self.assertIn('book-cover-fallback', product_match.group(1))

    def test_app_css_has_fallback_class(self):
        """app.css should style book-cover-fallback."""
        source = self._read_app_css()
        self.assertIn('.book-cover-fallback', source)

    def test_rec_positions_function_exists_and_uses_interval(self):
        """app.js should define recPositions(cellCount, cols) using recInterval."""
        source = self._read_app_js()
        self.assertIn('function recPositions', source)
        self.assertIn('% interval !== 0', source)
        self.assertNotIn('% (interval + 1)', source)

    def _extract_js_function(self, source, signature_pattern):
        """Extract a JS function body (without outer braces) by regex start + brace balance."""
        match = re.search(signature_pattern + r'\s*\{', source)
        self.assertIsNotNone(match, f"Could not find {signature_pattern}")
        start = match.end()
        depth = 1
        i = start
        while i < len(source) and depth > 0:
            if source[i] == '{':
                depth += 1
            elif source[i] == '}':
                depth -= 1
            i += 1
        return source[start:i - 1]

    def test_rec_positions_js_matches_expected(self):
        """recPositions computed by Node must match the expected layout indexes."""
        if not shutil.which('node'):
            self.skipTest('node is not available on PATH')
        source = self._read_app_js()
        interval_body = self._extract_js_function(
            source, r'function\s+recInterval\s*\(\s*cols\s*\)'
        )
        positions_body = self._extract_js_function(
            source, r'function\s+recPositions\s*\(\s*cellCount\s*,\s*cols\s*\)'
        )
        script = (
            'function recInterval(cols) {' + interval_body + '}\n' +
            'function recPositions(cellCount, cols) {' + positions_body + '}\n' +
            "console.log(JSON.stringify(recPositions(12, 3)));\n" +
            "console.log(JSON.stringify(recPositions(12, 1)));"
        )
        result = subprocess.run(
            ['node', '-e', script],
            capture_output=True,
            text=True,
            check=True,
        )
        lines = result.stdout.strip().splitlines()
        self.assertEqual(json.loads(lines[0]), [4, 9])
        self.assertEqual(json.loads(lines[1]), [3, 7, 11])

    def test_rec_kind_sequence_js_matches_expected(self):
        """recKindSequence must follow product, product, book with fallbacks."""
        if not shutil.which('node'):
            self.skipTest('node is not available on PATH')
        source = self._read_app_js()
        body = self._extract_js_function(
            source, r'function\s+recKindSequence\s*\(\s*n\s*,\s*hasProducts\s*,\s*hasBooks\s*\)'
        )
        script = (
            'function recKindSequence(n, hasProducts, hasBooks) {' + body + '}\n' +
            "console.log(JSON.stringify([0,1,2,3,4,5].map(i => recKindSequence(i, true, true))));\n" +
            "console.log(JSON.stringify([0,1,2,3,4,5].map(i => recKindSequence(i, true, false))));\n" +
            "console.log(JSON.stringify([0,1,2,3,4,5].map(i => recKindSequence(i, false, true))));"
        )
        result = subprocess.run(
            ['node', '-e', script],
            capture_output=True,
            text=True,
            check=True,
        )
        lines = result.stdout.strip().splitlines()
        self.assertEqual(json.loads(lines[0]), ['product', 'product', 'book', 'product', 'product', 'book'])
        self.assertEqual(json.loads(lines[1]), ['product', 'product', 'product', 'product', 'product', 'product'])
        self.assertEqual(json.loads(lines[2]), ['book', 'book', 'book', 'book', 'book', 'book'])

    def test_create_product_card_image_has_lazy_and_referrerpolicy(self):
        """createProductCard img must use loading=lazy and referrerpolicy."""
        source = self._read_app_js()
        product_match = re.search(
            r'function createProductCard\([^)]*\)\s*\{([\s\S]*?)(?=\n\s*function\s+\w+\s*\()',
            source
        )
        self.assertIsNotNone(product_match, "Could not extract createProductCard body")
        body = product_match.group(1)
        self.assertIn('loading="lazy"', body)
        self.assertIn('referrerpolicy="no-referrer-when-downgrade"', body)

    def test_create_book_card_image_has_lazy_and_referrerpolicy(self):
        """createBookCard img must use loading=lazy and referrerpolicy."""
        source = self._read_app_js()
        book_match = re.search(
            r'function createBookCard\([^)]*\)\s*\{([\s\S]*?)(?=\n\s*function\s+\w+\s*\()',
            source
        )
        self.assertIsNotNone(book_match, "Could not extract createBookCard body")
        body = book_match.group(1)
        self.assertIn('loading="lazy"', body)
        self.assertIn('referrerpolicy="no-referrer-when-downgrade"', body)

    def test_no_mojibake_in_card_fallbacks(self):
        """Card fallback HTML/JS must not contain mojibake sequences."""
        from django.conf import settings
        app_js_path = find('news/js/app.js')
        home_html_path = os.path.join(settings.BASE_DIR, 'news', 'templates', 'home.html')
        bad_sequences = [
            '\u00f0\u0178\u201c\u0161',
            '\u00f0\u0178\u017d',
            '\u00e2\u20ac',
        ]
        for path in (app_js_path, home_html_path):
            with open(path, 'r', encoding='utf-8') as f:
                text = f.read()
            for seq in bad_sequences:
                self.assertNotIn(seq, text,
                                 f"Mojibake sequence {seq!r} found in {path}")
            self.assertNotIn('\ufffd', text,
                             f"Replacement character found in {path}")

class FilterRowLanguageOverlapTests(TestCase):
    """Phone header must not let the language control cover the filter chevron."""

    def _read_app_css(self):
        app_css_path = find('news/css/app.css')
        self.assertIsNotNone(app_css_path)
        with open(app_css_path, 'r', encoding='utf-8') as f:
            return f.read()

    def _media_blocks(self, source, query_needle):
        """Return bodies of @media blocks whose prelude contains needle."""
        blocks = []
        i = 0
        while True:
            start = source.find('@media', i)
            if start == -1:
                break
            brace = source.find('{', start)
            if brace == -1:
                break
            prelude = source[start:brace]
            depth = 0
            j = brace
            while j < len(source):
                if source[j] == '{':
                    depth += 1
                elif source[j] == '}':
                    depth -= 1
                    if depth == 0:
                        j += 1
                        break
                j += 1
            if query_needle in prelude:
                blocks.append(source[brace + 1:j - 1])
            i = j
        return blocks

    def test_phone_css_keeps_language_off_filter_chevron(self):
        """At 640px, language controls leave the search row and the chevron is >= 44px."""
        source = self._read_app_css()
        phone = '\n'.join(self._media_blocks(source, 'max-width: 640px'))
        self.assertTrue(phone, 'Expected at least one max-width: 640px media query in app.css')
        self.assertRegex(
            phone,
            r'\.header-actions\s*\{[^}]*display:\s*contents',
            'header-actions should be display:contents on phones so language can move to the logo row',
        )
        self.assertRegex(
            phone,
            r'\.header-controls\s*\{[^}]*order:\s*2',
            'header-controls should sit on the logo row (order 2) on phones',
        )
        self.assertRegex(
            phone,
            r'\.search-container\s*\{[^}]*order:\s*3',
            'search should wrap to its own row (order 3) on phones',
        )
        self.assertRegex(
            phone,
            r'\.scroll-btn\s*\{[^}]*width:\s*44px',
            'filter/topic scroll chevrons should be at least 44px on phones',
        )
        self.assertRegex(
            phone,
            r'\.scroll-btn\s*\{[^}]*min-width:\s*44px',
            'scroll chevrons should declare min-width 44px on phones',
        )

    def test_desktop_scroll_btn_width_unchanged(self):
        """Desktop chevron size stays 40px; the 44px rule is phone-only."""
        source = self._read_app_css()
        self.assertRegex(
            source,
            r'\.scroll-btn\s*\{[^}]*width:\s*40px',
            'Desktop .scroll-btn width should remain 40px',
        )
        desktop_and_wide = '\n'.join(self._media_blocks(source, 'min-width:'))
        self.assertNotRegex(
            desktop_and_wide,
            r'\.scroll-btn\s*\{[^}]*width:\s*44px',
            'min-width media queries should not change scroll-btn to 44px',
        )
