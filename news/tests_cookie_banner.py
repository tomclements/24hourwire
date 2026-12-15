"""Regression tests for removing the legacy cookie consent banner."""

from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase

from news.languages import LANGUAGE_MODULES


class CookieBannerRemovalTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_banner_markup_removed_and_footer_privacy_link_kept(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="cookie-banner"')
        self.assertNotContains(response, 'data-action="accept-cookies"')
        self.assertContains(response, '/privacy/?lang=en')

    def test_javascript_removes_consent_logic_but_preserves_other_cookies(self):
        javascript = (
            Path(settings.BASE_DIR) / 'news/static/news/js/app.js'
        ).read_text(encoding='utf-8')
        for removed in (
            'cookie_consent',
            'acceptCookies',
            'accept-cookies',
            'updateCookieBannerHeight',
        ):
            self.assertNotIn(removed, javascript)
        for preserved in (
            "getCookie('csrftoken')",
            'EXCLUDED_SOURCES_COOKIE',
            'setPreferredLangCookie',
            'saveSourcesCookie',
        ):
            self.assertIn(preserved, javascript)

    def test_banner_css_removed_without_shrinking_source_picker(self):
        css = (
            Path(settings.BASE_DIR) / 'news/static/news/css/app.css'
        ).read_text(encoding='utf-8')
        for removed in ('#cookie-banner', 'cookie-banner-visible', '--cookie-banner-height'):
            self.assertNotIn(removed, css)
        self.assertIn('max-height: calc(100vh - 200px);', css)
        self.assertIn('max-height: calc(100dvh - 200px);', css)

    def test_banner_only_translation_keys_are_removed(self):
        for code, module in LANGUAGE_MODULES.items():
            with self.subTest(language=code):
                for key in ('privacy_text', 'privacy_link', 'got_it'):
                    self.assertNotIn(key, module.UI_STRINGS)
