import re
from datetime import date, datetime, timezone
from html import unescape
from unittest.mock import patch
from urllib.parse import parse_qs, quote_plus, urlparse

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from news.gift_reads import get_gift_reads_context


BOOKS = (
    ('London Falling', 'Patrick Radden Keefe'),
    ('This Cursed Beautiful Land', 'Evan Gershkovich'),
    ('The Vanishing Family', 'Robert Kolker'),
    ('American Hagwon', 'Min Jin Lee'),
    ('Kin', 'Tayari Jones'),
)
GIFT_COPY = (
    "Still gift-shopping? These were among Amazon Books editors' Best Books of 2026 — "
    'the Kindle editions can be gifted instantly, even on Christmas morning.'
)
BEST_BOOKS_COPY = "These were among Amazon Books editors' picks for 2026."
DISCLOSURE = 'As an Amazon Associate I earn from qualifying purchases.'


def _strip_markup(response):
    match = re.search(
        r'<section\b[^>]*\bid="editors-books"[^>]*>.*?</section>',
        response.content.decode(),
        flags=re.DOTALL,
    )
    if match is None:
        raise AssertionError('Homepage did not render the editors book strip')
    return match.group(0)


def _visible_text(markup):
    return ' '.join(unescape(re.sub(r'<[^>]+>', ' ', markup)).split())


def _links(markup):
    links = []
    for attributes in re.findall(r'<a\b([^>]*)>', markup):
        link = {}
        for name in ('href', 'target', 'rel'):
            match = re.search(rf'\b{name}="([^"]*)"', attributes)
            link[name] = unescape(match.group(1)) if match else None
        links.append(link)
    return links


class GiftReadsContextTests(SimpleTestCase):
    def test_gift_mode_before_and_on_cutoff(self):
        for today in (date(2026, 12, 1), date(2026, 12, 25), date(2026, 12, 26)):
            with self.subTest(today=today):
                context = get_gift_reads_context(today)
                self.assertTrue(context['gift_mode'])
                self.assertEqual(context['heading'], 'Last-minute gift reads')
                self.assertEqual(context['body'], GIFT_COPY)
                self.assertEqual(len(context['books']), 5)

    def test_best_books_mode_after_cutoff_and_through_2027(self):
        dates = (
            date(2026, 12, 27),
            date(2026, 12, 31),
            date(2027, 1, 1),
            date(2027, 6, 30),
            date(2027, 12, 31),
        )
        for today in dates:
            with self.subTest(today=today):
                context = get_gift_reads_context(today)
                self.assertFalse(context['gift_mode'])
                self.assertEqual(context['heading'], 'Best Books of 2026')
                self.assertEqual(context['body'], BEST_BOOKS_COPY)
                self.assertEqual(len(context['books']), 5)
                wording = f"{context['heading']} {context['body']}".casefold()
                self.assertNotIn('gift', wording)
                self.assertNotIn('christmas', wording)
                self.assertNotIn('last-minute', wording)

    def test_aware_datetimes_switch_at_midnight_central(self):
        before_midnight = datetime(2026, 12, 27, 5, 59, tzinfo=timezone.utc)
        at_midnight = datetime(2026, 12, 27, 6, 0, tzinfo=timezone.utc)

        self.assertTrue(get_gift_reads_context(before_midnight)['gift_mode'])
        self.assertFalse(get_gift_reads_context(at_midnight)['gift_mode'])

    def test_naive_datetimes_are_interpreted_as_central(self):
        self.assertTrue(
            get_gift_reads_context(datetime(2026, 12, 26, 23, 59))['gift_mode']
        )
        self.assertFalse(
            get_gift_reads_context(datetime(2026, 12, 27, 0, 0))['gift_mode']
        )

    def test_each_book_has_a_tagged_amazon_search_url(self):
        books = get_gift_reads_context(date(2026, 12, 26))['books']
        self.assertEqual(
            [(book['title'], book['author']) for book in books],
            list(BOOKS),
        )

        for book, (title, author) in zip(books, BOOKS):
            with self.subTest(title=title):
                url = book['amazon_url']
                parsed = urlparse(url)
                query = parse_qs(parsed.query)
                self.assertEqual(parsed.scheme, 'https')
                self.assertEqual(parsed.netloc, 'www.amazon.com')
                self.assertEqual(parsed.path, '/s')
                self.assertEqual(query['k'], [f'{title} {author}'])
                self.assertEqual(query['tag'], [settings.AMAZON_ASSOCIATE_TAG])
                self.assertIn(f'k={quote_plus(title + " " + author)}', url)
                self.assertNotIn('/dp/', url)

    @override_settings(AMAZON_ASSOCIATE_TAG='gift-reads-test-20')
    def test_url_uses_configured_associate_tag(self):
        books = get_gift_reads_context(date(2026, 12, 26))['books']
        for book in books:
            self.assertEqual(
                parse_qs(urlparse(book['amazon_url']).query)['tag'],
                [settings.AMAZON_ASSOCIATE_TAG],
            )


@override_settings(CACHES={
    'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'},
})
class GiftReadsHomepageTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _render_strip(self, today):
        cache.clear()
        context = get_gift_reads_context(today)
        with patch('news.views.get_gift_reads_context', return_value=context) as helper:
            response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        helper.assert_called_once_with()
        markup = _strip_markup(response)
        return response, markup, _visible_text(markup)

    def test_gift_mode_homepage_renders_complete_strip(self):
        _response, markup, text = self._render_strip(date(2026, 12, 26))

        self.assertIn('Last-minute gift reads', text)
        self.assertIn(GIFT_COPY, text)
        self.assertIn(DISCLOSURE, text)

        links = _links(markup)
        self.assertEqual(len(links), 5)
        for link, (title, author) in zip(links, BOOKS):
            with self.subTest(title=title):
                self.assertIn(title, text)
                self.assertIn(f'by {author}', text)
                expected_url = (
                    f'https://www.amazon.com/s?k={quote_plus(title + " " + author)}'
                    f'&tag={settings.AMAZON_ASSOCIATE_TAG}'
                )
                self.assertEqual(link['href'], expected_url)
                self.assertEqual(link['target'], '_blank')
                self.assertEqual(link['rel'], 'nofollow sponsored noopener')
                self.assertIn(f'tag={settings.AMAZON_ASSOCIATE_TAG}', link['href'])
                self.assertNotIn('/dp/', link['href'])

        self.assertNotIn('$', text)
        self.assertNotIn('support us', text.casefold())

    def test_best_books_homepage_stays_visible_without_gift_wording(self):
        _response, markup, text = self._render_strip(date(2026, 12, 27))

        self.assertIn('Best Books of 2026', text)
        self.assertIn(BEST_BOOKS_COPY, text)
        self.assertIn(DISCLOSURE, text)
        self.assertEqual(len(_links(markup)), 5)
        for title, author in BOOKS:
            self.assertIn(title, text)
            self.assertIn(f'by {author}', text)

        strip_wording = markup.casefold()
        self.assertNotIn('gift', strip_wording)
        self.assertNotIn('christmas', strip_wording)
        self.assertNotIn('last-minute', strip_wording)
        self.assertNotIn('$', text)
        self.assertNotIn('support us', text.casefold())

    def test_gift_copy_is_not_rendered_after_year_end(self):
        _response, markup, text = self._render_strip(date(2027, 1, 1))

        self.assertIn('Best Books of 2026', text)
        self.assertNotIn('gift', markup.casefold())
        self.assertNotIn('christmas', markup.casefold())
        self.assertNotIn('Last-minute', text)
        self.assertEqual(len(_links(markup)), 5)
