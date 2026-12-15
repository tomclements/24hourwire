"""Shared eligibility rules for publicly visible story briefs."""

from django.conf import settings

from news.models import StoryBrief


def briefs_enabled():
    value = getattr(settings, 'BRIEFS_ENABLED', True)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {'1', 'true', 'yes', 'on'}


def public_briefs():
    """Return only complete, quality-passed briefs approved for indexing."""
    queryset = StoryBrief.objects.filter(
        status='ok',
        quality__ok=True,
        is_indexable=True,
    ).exclude(slug='').exclude(headline='').exclude(summary='')
    if not briefs_enabled():
        return queryset.none()
    return queryset
