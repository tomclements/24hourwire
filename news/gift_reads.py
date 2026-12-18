from datetime import date, datetime
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

from django.conf import settings


CENTRAL_TIME = ZoneInfo('America/Chicago')
GIFT_MODE_CUTOFF = date(2026, 12, 26)

GIFT_READS = (
    {'title': 'London Falling', 'author': 'Patrick Radden Keefe'},
    {'title': 'This Cursed Beautiful Land', 'author': 'Evan Gershkovich'},
    {'title': 'The Vanishing Family', 'author': 'Robert Kolker'},
    {'title': 'American Hagwon', 'author': 'Min Jin Lee'},
    {'title': 'Kin', 'author': 'Tayari Jones'},
)


def get_gift_reads_context(today=None):
    """Build the homepage book strip, switching copy after the Central-time cutoff."""
    if today is None:
        current_date = datetime.now(CENTRAL_TIME).date()
    elif isinstance(today, datetime):
        # Naive datetimes are treated as Central; aware ones are converted.
        current_date = (
            today.astimezone(CENTRAL_TIME).date()
            if today.tzinfo is not None else today.date()
        )
    else:
        current_date = today

    gift_mode = current_date <= GIFT_MODE_CUTOFF
    books = [
        {
            **book,
            'amazon_url': (
                'https://www.amazon.com/s?k='
                f"{quote_plus(book['title'] + ' ' + book['author'])}"
                f'&tag={settings.AMAZON_ASSOCIATE_TAG}'
            ),
        }
        for book in GIFT_READS
    ]
    return {
        'gift_mode': gift_mode,
        'heading': 'Last-minute gift reads' if gift_mode else 'Best Books of 2026',
        'body': (
            "Still gift-shopping? These were among Amazon Books editors' Best Books of 2026 — "
            'the Kindle editions can be gifted instantly, even on Christmas morning.'
            if gift_mode else
            "These were among Amazon Books editors' picks for 2026."
        ),
        'books': books,
    }
