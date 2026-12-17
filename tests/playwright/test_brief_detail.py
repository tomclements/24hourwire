"""Mobile rendering checks for public story briefs."""

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.parametrize(
    "brief_id,slug,language,heading",
    [
        (987001, "playwright-seed-story-brief", "en", "How coverage differs"),
        (987002, "playwright-resumen-de-prueba", "es", "Cómo difiere la cobertura"),
    ],
)
def test_brief_has_no_horizontal_overflow_at_390px(
    page: Page,
    base_url: str,
    brief_id: int,
    slug: str,
    language: str,
    heading: str,
):
    page.set_viewport_size({"width": 390, "height": 844})
    response = page.goto(
        f"{base_url}/brief/{brief_id}/{slug}/",
        wait_until="domcontentloaded",
    )

    assert response is not None and response.status == 200
    expect(page.locator("html")).to_have_attribute("lang", language)
    expect(page.locator(".brief-detail")).to_be_visible()
    expect(page.locator("#brief-differences-heading")).to_have_text(heading)
    expect(page.locator(".brief-sources .brief-source")).to_have_count(3)
    expect(page.locator("#cookie-banner")).to_have_count(0)

    dimensions = page.evaluate(
        """() => ({
            scrollWidth: document.documentElement.scrollWidth,
            clientWidth: document.documentElement.clientWidth,
            articleScrollWidth: document.querySelector('.brief-detail').scrollWidth,
            articleClientWidth: document.querySelector('.brief-detail').clientWidth,
        })"""
    )
    assert dimensions["scrollWidth"] <= dimensions["clientWidth"], dimensions
    assert dimensions["articleScrollWidth"] <= dimensions["articleClientWidth"], dimensions
