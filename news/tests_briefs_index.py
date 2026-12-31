import json
import re
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from news.models import StoryBrief


class BriefDiscoveryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.now = timezone.now()
        self.counter = 0

    def tearDown(self):
        cache.clear()

    def make_brief(self, **overrides):
        self.counter += 1
        timestamp = self.now - timedelta(minutes=self.counter)
        values = {
            'language': 'en',
            'slug': f'public-brief-{self.counter}',
            'headline': f'Public brief {self.counter}',
            'summary': f'A concise summary for public brief {self.counter}.',
            'category': 'world',
            'source_count': 3,
            'first_seen': timestamp,
            'generated_at': timestamp,
            'status': 'ok',
            'quality': {'ok': True},
            'is_indexable': True,
        }
        values.update(overrides)
        return StoryBrief.objects.create(**values)

    def test_index_lists_newest_first_with_seo_metadata(self):
        oldest = self.make_brief(
            headline='Oldest brief',
            generated_at=self.now - timedelta(days=3),
        )
        generated = self.make_brief(
            headline='Recently generated brief',
            first_seen=self.now - timedelta(days=5),
            generated_at=self.now - timedelta(hours=2),
        )
        fallback = self.make_brief(
            headline='First seen fallback brief',
            first_seen=self.now - timedelta(hours=1),
            generated_at=None,
        )

        response = self.client.get(reverse('briefs_index'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'briefs_index.html')
        self.assertEqual(
            list(response.context['page_obj'].object_list),
            [fallback, generated, oldest],
        )
        self.assertContains(response, '<title>Story Briefs | 24HourWire</title>', html=True)
        self.assertContains(response, '<meta name="description"', html=False)
        self.assertContains(response, '<meta name="robots" content="index, follow">', html=True)
        self.assertContains(
            response,
            '<link rel="canonical" href="https://24hourwire.news/briefs/">',
            html=True,
        )
        self.assertContains(response, fallback.get_absolute_url())
        self.assertContains(response, 'A concise summary for public brief')
        self.assertContains(response, '3 sources')
        self.assertContains(response, '<time datetime=')

    def test_index_pagination_and_out_of_range_page(self):
        for index in range(21):
            self.make_brief(headline=f'Paginated brief {index}')

        first = self.client.get('/briefs/')
        self.assertEqual(first.status_code, 200)
        self.assertEqual(len(first.context['page_obj'].object_list), 20)
        self.assertContains(first, 'href="/briefs/?page=2"')
        self.assertContains(first, 'Next')

        second = self.client.get('/briefs/?page=2')
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(second.context['page_obj'].object_list), 1)
        self.assertContains(second, 'href="/briefs/?page=1"')
        self.assertContains(second, 'Previous')
        self.assertContains(
            second,
            '<link rel="canonical" href="https://24hourwire.news/briefs/?page=2">',
            html=True,
        )

        last = self.client.get('/briefs/?page=999')
        self.assertEqual(last.status_code, 200)
        self.assertEqual(last.context['page_obj'].number, 2)
        negative = self.client.get('/briefs/?page=-1')
        self.assertEqual(negative.status_code, 200)
        self.assertEqual(negative.context['page_obj'].number, 2)

    def test_index_empty_state(self):
        response = self.client.get('/briefs/?lang=es')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['page_obj'].object_list), 0)
        self.assertContains(response, 'Aún no hay resúmenes disponibles.')
        self.assertContains(response, '<meta name="robots" content="index, follow">', html=True)

    def test_index_falls_back_to_english_until_selected_language_has_briefs(self):
        english = self.make_brief(headline='English fallback headline')

        fallback = self.client.get('/briefs/?lang=es')
        self.assertEqual(fallback.status_code, 200)
        self.assertTrue(fallback.context['language_fallback'])
        self.assertEqual(fallback.context['briefs_language'], 'en')
        self.assertContains(fallback, english.headline)
        self.assertContains(fallback, '<h2 lang="en">', html=False)
        self.assertContains(
            fallback,
            '<link rel="canonical" href="https://24hourwire.news/briefs/">',
            html=True,
        )
        self.assertNotContains(fallback, 'No briefs are available yet.')

        spanish = self.make_brief(
            language='es',
            headline='Titular del resumen español',
            generated_at=self.now + timedelta(minutes=1),
        )
        selected = self.client.get('/briefs/?lang=es')
        self.assertEqual(selected.status_code, 200)
        self.assertFalse(selected.context['language_fallback'])
        self.assertEqual(list(selected.context['page_obj'].object_list), [spanish])
        self.assertContains(selected, spanish.headline)
        self.assertNotContains(selected, english.headline)
        self.assertContains(selected, 'Resúmenes de noticias')
        self.assertContains(
            selected,
            '<link rel="canonical" href="https://24hourwire.news/briefs/?lang=es">',
            html=True,
        )

    def test_non_public_briefs_are_excluded_from_every_listing(self):
        current = self.make_brief(headline='Current public brief')
        related = self.make_brief(headline='Related public brief')
        hidden = []
        cases = (
            ('pending', {'status': 'pending'}),
            ('failed', {'status': 'failed'}),
            ('rejected', {'status': 'rejected'}),
            ('quality', {'quality': {'ok': False}}),
            ('non-indexable', {'is_indexable': False}),
            ('empty-slug', {'slug': ''}),
            ('empty-headline', {'headline': ''}),
            ('empty-summary', {'summary': ''}),
        )
        for index, (name, overrides) in enumerate(cases):
            values = {
                'slug': f'hidden-{name}',
                'headline': f'Hidden {name} brief',
                'generated_at': self.now + timedelta(minutes=index + 1),
                **overrides,
            }
            hidden.append(self.make_brief(**values))

        index = self.client.get('/briefs/')
        home = self.client.get('/?lang=en')
        detail = self.client.get(current.get_absolute_url())
        sitemap = self.client.get(reverse('sitemap'))

        for response in (index, home, detail, sitemap):
            self.assertEqual(response.status_code, 200)
            content = response.content.decode()
            for brief in hidden:
                self.assertNotIn(f'/brief/{brief.pk}/', content)

        self.assertContains(index, current.get_absolute_url())
        self.assertContains(index, related.get_absolute_url())
        self.assertContains(home, 'id="latest-briefs"')
        self.assertContains(home, current.get_absolute_url())
        self.assertContains(detail, related.get_absolute_url())
        self.assertContains(sitemap, '<loc>https://24hourwire.news/briefs/</loc>', html=False)
        self.assertContains(
            sitemap,
            f'https://24hourwire.news{current.get_absolute_url()}',
        )
        self.assertContains(
            sitemap,
            f'https://24hourwire.news{related.get_absolute_url()}',
        )

    def test_detail_json_ld_is_complete_and_script_safe(self):
        current = self.make_brief(
            headline='Quoted "brief" </script><script>alert("x")</script> & more',
            summary='Summary with "quotes" & </script> markers.',
            sources=[{
                'source': 'Reuters',
                'title': 'Original source report',
                'url': 'https://example.com/original-report',
            }],
        )
        same_category_old = self.make_brief(
            headline='Same category older',
            generated_at=self.now - timedelta(hours=3),
        )
        same_category_new = self.make_brief(
            headline='Same category newer',
            generated_at=self.now - timedelta(hours=1),
        )
        other_category = self.make_brief(
            headline='Other category fallback',
            category='business',
            generated_at=self.now - timedelta(minutes=30),
        )
        self.make_brief(language='es', headline='Resumen en otro idioma')
        self.make_brief(headline='Hidden related', status='rejected')

        response = self.client.get(current.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['related_briefs'],
            [same_category_new, same_category_old, other_category],
        )
        self.assertContains(response, 'Related briefs')
        self.assertContains(response, same_category_new.get_absolute_url())
        self.assertContains(response, other_category.get_absolute_url())
        self.assertContains(response, '/briefs/?lang=en')
        self.assertContains(response, '/?lang=en')
        self.assertContains(response, 'itemscope itemtype="https://schema.org/NewsArticle"')
        self.assertContains(response, 'https://example.com/original-report')

        content = response.content.decode()
        self.assertNotIn('</script><script>alert("x")</script>', content)
        match = re.search(
            r'<script type="application/ld\+json">(.*?)</script>',
            content,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        self.assertIn('\\u003c/script\\u003e', match.group(1))
        data = json.loads(match.group(1))
        canonical = f'https://24hourwire.news{current.get_absolute_url()}'
        self.assertEqual(data['@type'], 'NewsArticle')
        self.assertEqual(data['headline'], current.headline)
        self.assertEqual(data['description'], current.summary)
        self.assertEqual(data['datePublished'], current.generated_at.isoformat())
        self.assertEqual(data['dateModified'], current.updated_at.isoformat())
        self.assertEqual(data['mainEntityOfPage'], {'@type': 'WebPage', '@id': canonical})
        self.assertEqual(data['url'], canonical)
        self.assertEqual(data['inLanguage'], 'en')
        self.assertEqual(data['publisher']['name'], '24HourWire')
        self.assertEqual(data['publisher']['logo']['@type'], 'ImageObject')
        self.assertEqual(data['author'], {'@type': 'Organization', 'name': '24HourWire'})

    def test_related_briefs_section_is_hidden_without_public_related_briefs(self):
        current = self.make_brief()
        response = self.client.get(current.get_absolute_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['related_briefs'], [])
        self.assertNotContains(response, 'class="brief-section related-briefs"')

    def test_homepage_teaser_shows_three_latest_public_briefs(self):
        briefs = [
            self.make_brief(
                headline=f'Homepage brief {index}',
                summary=f'Homepage excerpt {index}',
                generated_at=self.now - timedelta(hours=index),
            )
            for index in range(5)
        ]
        self.make_brief(language='es', headline='Spanish only homepage brief')
        self.make_brief(headline='Hidden homepage brief', is_indexable=False)

        response = self.client.get('/?lang=en')
        self.assertEqual(response.status_code, 200)
        match = re.search(
            r'<section class="latest-briefs".*?</section>',
            response.content.decode(),
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        section = match.group(0)
        self.assertIn('Latest briefs', section)
        self.assertIn('See all briefs', section)
        self.assertIn('/briefs/?lang=en', section)
        self.assertEqual(section.count('class="brief-list-item"'), 3)
        for brief in briefs[:3]:
            self.assertIn(brief.headline, section)
            self.assertIn(brief.get_absolute_url(), section)
            self.assertIn(brief.summary, section)
        for brief in briefs[3:]:
            self.assertNotIn(brief.headline, section)
        self.assertNotIn('Spanish only homepage brief', section)
        self.assertNotIn('Hidden homepage brief', section)
        self.assertIn('<time datetime=', section)

        no_teaser = self.client.get('/?lang=fr')
        self.assertEqual(no_teaser.status_code, 200)
        self.assertNotContains(no_teaser, 'id="latest-briefs"')

    def test_header_and_footer_link_to_briefs_index(self):
        response = self.client.get('/?lang=es')

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<a class="header-briefs-link" href="/briefs/?lang=es">Resúmenes</a>',
            html=True,
        )
        self.assertContains(
            response,
            '<a class="footer-briefs-link" href="/briefs/?lang=es">Resúmenes</a>',
            html=True,
        )

    @override_settings(BRIEFS_ENABLED=False)
    def test_feature_flag_disables_index_and_removes_new_links(self):
        brief = self.make_brief()

        self.assertEqual(self.client.get('/briefs/').status_code, 404)
        self.assertEqual(self.client.get(brief.get_absolute_url()).status_code, 404)
        home = self.client.get('/?lang=en')
        self.assertEqual(home.status_code, 200)
        self.assertNotContains(home, '/briefs/')
        self.assertNotContains(home, 'id="latest-briefs"')
        sitemap = self.client.get(reverse('sitemap'))
        self.assertNotContains(sitemap, '<loc>https://24hourwire.news/briefs/</loc>')
        self.assertNotContains(sitemap, f'/brief/{brief.pk}/')
