from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from news.languages import LANGUAGE_MODULES
from news.models import Story, Topic


class LegalPageTests(TestCase):
    PAGE_EXPECTATIONS = {
        '/about/': ('About 24HourWire', 'About 24HourWire'),
        '/contact/': ('Contact 24HourWire', 'Contact us'),
        '/privacy/': ('Privacy Policy', 'Privacy Policy'),
        '/terms/': ('Terms of Use', 'Terms of Use'),
    }

    def setUp(self):
        cache.clear()

    def test_legal_pages_return_200_with_title_and_h1(self):
        for path, (title, heading) in self.PAGE_EXPECTATIONS.items():
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f'<title>{title}</title>')
                self.assertContains(response, f'>{heading}</h1>')

    def test_about_and_contact_meta_descriptions_match_approved_copy(self):
        expectations = {
            '/about/': '24HourWire shows how news outlets across the political spectrum cover the same story, with automated multi-source briefs, bias labels and direct links to the original reporting.',
            '/contact/': 'How to reach 24HourWire for corrections, publisher requests, privacy questions and general feedback.',
        }
        for path, description in expectations.items():
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertContains(response, f'<meta name="description" content="{description}">')

    def test_privacy_contains_required_disclosures(self):
        response = self.client.get('/privacy/')
        for text in (
            'Google Analytics',
            'AdSense',
            'non-personalized',
            'OpenAI',
            '2 months',
            '14 months',
        ):
            with self.subTest(text=text):
                self.assertContains(response, text)

    def test_contact_and_privacy_are_email_only(self):
        for path in ('/contact/', '/privacy/'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertContains(response, 'admin@24hourwire.news')
                self.assertNotContains(response, 'Blue Earth')
                self.assertNotContains(response, 'Prior Lake')

    def test_legal_pages_remove_stale_claims_and_cmp_scripts(self):
        for path in self.PAGE_EXPECTATIONS:
            with self.subTest(path=path):
                response = self.client.get(path)
                content = response.content.decode().lower()
                self.assertNotIn('no tracking cookies', content)
                self.assertNotIn('non-personalized ads (no tracking cookies)', content)
                self.assertNotIn('every 15 minutes', content)
                self.assertNotIn('60% overlap', content)
                self.assertNotIn('fundingchoices', content)
                self.assertLessEqual(content.count('adsbygoogle'), 1)

    def test_spanish_legal_pages_serve_english_copy(self):
        expectations = {
            '/about/?lang=es': '24HourWire is an independent news comparison site.',
            '/privacy/?lang=es': 'This policy explains what information 24HourWire',
            '/terms/?lang=es': 'These Terms govern your use of 24HourWire',
        }
        for path, sentence in expectations.items():
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, sentence)
                self.assertNotContains(response, 'Acerca de 24HourWire')

    def test_contact_appears_in_sitemap(self):
        response = self.client.get('/sitemap.xml')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<loc>https://24hourwire.news/contact/</loc>')
        self.assertContains(response, '<changefreq>monthly</changefreq>')
        self.assertContains(response, '<priority>0.4</priority>')

    def test_copyright_is_email_only(self):
        response = self.client.get('/copyright/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'admin@24hourwire.news')
        self.assertNotContains(response, 'Blue Earth')
        self.assertNotContains(response, 'Blue Earth Holdings LLC')
        self.assertNotContains(response, 'Prior Lake')
        self.assertNotContains(response, '14782 Cove Ave')


class FooterAndLanguageTests(TestCase):
    def setUp(self):
        cache.clear()

    def assert_footer_links(self, response):
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        footer = content.split('<footer>', 1)[1].split('</footer>', 1)[0]
        markers = (
            'href="/about/?lang=',
            '#how-briefs-work"',
            'href="/contact/?lang=',
            'href="/privacy/?lang=',
            'href="/terms/?lang=',
            'href="/copyright/?lang=',
            'href="/feeds/?lang=',
        )
        positions = []
        for marker in markers:
            with self.subTest(marker=marker):
                self.assertIn(marker, footer)
                positions.append(footer.index(marker))
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn('fundingchoices', content.lower())
        self.assertLessEqual(content.lower().count('adsbygoogle'), 1)

    def test_footer_links_on_pages_extending_base(self):
        topic = Topic.objects.create(
            title='Legal Footer Topic',
            slug='legal-footer-topic',
            description='Legal footer test topic',
            keywords=['legalfooterkeyword'],
            categories=['world'],
            is_active=True,
        )
        story = Story.objects.create(
            source='BBC',
            title='Legal footer story',
            excerpt='Legal footer test story.',
            url='https://example.com/legal-footer-story',
            language='en',
            category='world',
            published=timezone.now(),
            url_hash='legalfooterstory',
            title_fingerprint='legalfooterstoryfp',
        )

        responses = (
            self.client.get('/?lang=es'),
            self.client.get(f'{topic.get_absolute_url()}?lang=es'),
            self.client.get(f'/different-angle/{story.id}/?lang=es'),
        )
        for response in responses:
            self.assert_footer_links(response)

    def test_every_language_has_nonempty_footer_strings(self):
        self.assertEqual(len(LANGUAGE_MODULES), 13)
        required_keys = ('footer_about', 'footer_how_briefs_work', 'footer_contact')
        for code, module in LANGUAGE_MODULES.items():
            for key in required_keys:
                with self.subTest(language=code, key=key):
                    self.assertIn(key, module.UI_STRINGS)
                    self.assertIsInstance(module.UI_STRINGS[key], str)
                    self.assertTrue(module.UI_STRINGS[key].strip())
