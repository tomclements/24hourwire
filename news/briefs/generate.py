"""Match live clusters to persistent briefs and generate within hard limits."""

import hashlib
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.db.models import F
from django.utils import timezone
from django.utils.text import slugify

from news.languages import LANGUAGE_SOURCE_INFO
from news.llm import generate_json, providers_disabled, redact_text, reset_circuit_breakers
from news.models import BriefUsage, StoryBrief, StoryBriefLink, StoryCluster, normalize_url
from news.briefs.prompts import PROMPT_VERSION, SCHEMA_HINT, SYSTEM_PROMPT, build_user_prompt
from news.briefs.quality import check_quality


logger = logging.getLogger(__name__)

DEFAULT_MAX_CALLS_PER_RUN = 150
DEFAULT_TIME_BOX_SECONDS = 480
DEFAULT_MAX_CALLS_PER_DAY = 1500
DEFAULT_MIN_SOURCES = 3
WORKER_THREADS = 4
MAX_ATTEMPTS = 2  # Initial attempt plus one scheduled retry per 24-hour window.
MIN_INPUT_CHARACTERS = 250


@dataclass
class BriefStory:
    story_id: int
    source: str
    bias_label: str
    title: str
    excerpt: str
    url: str
    published: datetime
    url_hash: str
    category: str

    def snapshot(self):
        return {
            'source': self.source,
            'bias_label': self.bias_label,
            'title': self.title,
            'url': self.url,
            'published': self.published.isoformat(),
            'url_hash': self.url_hash,
        }


@dataclass
class BriefTask:
    brief: StoryBrief | None
    cluster_id: int
    language: str
    stories: list[BriefStory]
    cluster_source_count: int
    is_regen: bool = False
    reset_attempts: bool = False
    estimated_input_tokens: int = 0


def _config(name, default):
    if hasattr(settings, name):
        return getattr(settings, name)
    return os.environ.get(name, default)


def _as_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {'1', 'true', 'yes', 'on'}


def _as_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _languages(language=None):
    configured = _config('BRIEFS_LANGUAGES', 'en')
    if isinstance(configured, str):
        languages = [item.strip() for item in configured.split(',') if item.strip()]
    else:
        languages = list(configured or ['en'])
    if language:
        languages = [item for item in languages if item == language]
    return languages


def _story_hash(story):
    if story.url_hash:
        return story.url_hash
    return hashlib.sha256(normalize_url(story.url).encode('utf-8')).hexdigest()


def _prepare_stories(cluster):
    source_info = LANGUAGE_SOURCE_INFO.get(cluster.language, LANGUAGE_SOURCE_INFO.get('en', {}))
    stories = []
    for story in cluster.stories.all():
        bias = source_info.get(story.source, ('Unknown', '', ''))[0]
        stories.append(BriefStory(
            story_id=story.id,
            source=story.source,
            bias_label=bias,
            title=story.title,
            excerpt=story.excerpt or '',
            url=story.url,
            published=story.published,
            url_hash=_story_hash(story),
            category=story.category,
        ))
    stories.sort(key=lambda item: (item.story_id != cluster.representative_story_id, item.published, item.story_id))
    return stories


def _jaccard(left, right):
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _brief_hashes(brief):
    if brief.pk is None:
        return {
            item.get('url_hash') for item in (brief.sources or [])
            if isinstance(item, dict) and item.get('url_hash')
        }
    hashes = {link.url_hash for link in brief.story_links.all() if link.url_hash}
    if not hashes:
        hashes = {
            item.get('url_hash') for item in (brief.sources or [])
            if isinstance(item, dict) and item.get('url_hash')
        }
    return hashes


def _find_match(candidates, representative_hash, story_hashes):
    representative_matches = [
        brief for brief in candidates
        if representative_hash in _brief_hashes(brief)
    ]
    if representative_matches:
        return max(
            representative_matches,
            key=lambda brief: (brief.updated_at or brief.first_seen, brief.id or 0),
        )

    scored = []
    for brief in candidates:
        score = _jaccard(story_hashes, _brief_hashes(brief))
        if score >= 0.5:
            scored.append((score, brief.updated_at or brief.first_seen, brief.id or 0, brief))
    if not scored:
        return None
    return max(scored, key=lambda item: item[:3])[3]


def _clean_snapshot(item):
    """Whitelist persisted source fields, including for legacy JSON rows."""
    return {
        field: item.get(field, '')
        for field in ('source', 'bias_label', 'title', 'url', 'published', 'url_hash')
    }


def _sync_snapshot(brief, stories, save=True):
    """Merge current stories without ever copying excerpt text to the brief."""
    merged = {
        item.get('url_hash'): _clean_snapshot(item)
        for item in (brief.sources or [])
        if isinstance(item, dict) and item.get('url_hash')
    }
    for story in stories:
        merged[story.url_hash] = story.snapshot()
    snapshots = sorted(merged.values(), key=lambda item: (item['published'], item['url_hash']))
    source_count = len({item['source'] for item in snapshots})
    category = stories[0].category if stories else brief.category
    is_indexable = (
        brief.status == 'ok'
        and bool((brief.quality or {}).get('ok'))
        and source_count >= _as_int(_config('BRIEFS_MIN_SOURCES_INDEX', DEFAULT_MIN_SOURCES), DEFAULT_MIN_SOURCES)
    )
    changed = (
        snapshots != (brief.sources or [])
        or source_count != brief.source_count
        or category != brief.category
        or is_indexable != brief.is_indexable
    )
    if changed:
        brief.sources = snapshots
        brief.source_count = source_count
        brief.category = category
        brief.is_indexable = is_indexable
        if save:
            brief.save(update_fields=['sources', 'source_count', 'category', 'is_indexable', 'updated_at'])

    if save and brief.pk:
        existing = {link.url_hash: link for link in brief.story_links.all()}
        links = []
        for story in stories:
            link = existing.get(story.url_hash)
            if link is None:
                links.append(StoryBriefLink(
                    brief=brief,
                    url_hash=story.url_hash,
                    story_id=story.story_id,
                ))
            elif link.story_id != story.story_id:
                link.story_id = story.story_id
                link.save(update_fields=['story_id'])
        if links:
            StoryBriefLink.objects.bulk_create(links, ignore_conflicts=True)
        if links and hasattr(brief, '_prefetched_objects_cache'):
            brief._prefetched_objects_cache.pop('story_links', None)
    return changed


def _backoff(attempts, now):
    if attempts >= MAX_ATTEMPTS:
        return None
    return now + timedelta(minutes=15 * (2 ** max(attempts - 1, 0)))


def _retry_state(brief, now):
    """Return whether a call is due and whether this is a new 24-hour window."""
    reset_attempts = bool(
        brief.generated_at
        and brief.generated_at < now - timedelta(hours=24)
    )
    attempts = 0 if reset_attempts else brief.attempts
    if attempts >= MAX_ATTEMPTS:
        return False, reset_attempts

    if brief.status == 'pending':
        return True, reset_attempts
    if brief.status in {'failed', 'rejected'}:
        due = brief.next_attempt_at is None or brief.next_attempt_at <= now
        return due, reset_attempts
    return False, reset_attempts


def _daily_calls(now):
    return BriefUsage.objects.filter(day=now.date()).values_list('calls', flat=True).first() or 0


def _safe_error(exc):
    return redact_text(str(exc) or exc.__class__.__name__)


def _record_usage(result, stats, day):
    """Atomically add actual provider requests and reported token usage."""
    usage = result.get('usage') or {}
    calls = _as_int(result.get('calls', usage.get('calls', 0)), 0)
    tokens_in = _as_int(usage.get('tokens_in', usage.get('prompt_tokens', 0)), 0)
    tokens_out = _as_int(usage.get('tokens_out', usage.get('completion_tokens', 0)), 0)
    stats['calls'] += calls
    stats['tokens_in'] += tokens_in
    stats['tokens_out'] += tokens_out
    if not (calls or tokens_in or tokens_out):
        return
    row, _created = BriefUsage.objects.get_or_create(day=day)
    BriefUsage.objects.filter(pk=row.pk).update(
        calls=F('calls') + calls,
        tokens_in=F('tokens_in') + tokens_in,
        tokens_out=F('tokens_out') + tokens_out,
    )


def _retry_feedback(task):
    """Return stored quality feedback only for a scheduled rejected-brief retry."""
    if task.is_regen or task.brief is None or task.brief.status != 'rejected':
        return None
    quality = task.brief.quality
    if not isinstance(quality, dict) or quality.get('ok') is not False:
        return None
    reasons = quality.get('reasons')
    if not isinstance(reasons, list) or not reasons or reasons == ['llm_error']:
        return None
    return quality


def _run_task(task, timeout=30):
    user = build_user_prompt(task.stories, prior_quality=_retry_feedback(task))
    usage = {}
    calls = 0
    try:
        data, usage, provider, model = generate_json(
            SYSTEM_PROMPT,
            user,
            SCHEMA_HINT,
            max_tokens=600,
            timeout=max(0.001, timeout),
        )
        usage = usage or {}
        calls = _as_int(usage.get('calls', 1), 1)
        quality = check_quality(data, task.stories, language=task.language)
    except Exception as exc:
        calls = getattr(exc, 'calls', calls or 1)
        error = _safe_error(exc)
        logger.error('Brief generation failed for cluster=%s: %s', task.cluster_id, error)
        return {
            'task': task,
            'error': error,
            'usage': getattr(exc, 'usage', usage) or {},
            'calls': calls,
            'circuit_open': getattr(exc, 'providers_disabled', False),
        }

    return {
        'task': task,
        'data': data,
        'usage': usage,
        'calls': calls,
        'provider': provider,
        'model': model,
        'quality': quality,
    }


def _log_rejected_draft(task, data, quality):
    """Log one bounded, redacted JSON record without exposing provider secrets."""
    def clean_text(value):
        value = value if isinstance(value, str) else ''
        return ' '.join(redact_text(value).split())

    data = data if isinstance(data, dict) else {}
    raw_differences = data.get('differences')
    differences = raw_differences if isinstance(raw_differences, list) else []
    record = {
        'cluster': task.cluster_id,
        'brief': task.brief.pk if task.brief else None,
        'reasons': quality.get('reasons', []),
        'flags': quality.get('flags', {}),
        'headline': clean_text(data.get('headline')),
        'summary': clean_text(data.get('summary')),
        'differences': [clean_text(item) for item in differences],
        'unclear': clean_text(data.get('unclear')),
    }
    logger.warning('brief_rejected ' + json.dumps(record, ensure_ascii=False))


def _store_result(result, stats, now):
    task = result['task']
    brief = task.brief
    _record_usage(result, stats, now.date())

    if result.get('error') and not result.get('calls'):
        stats['skipped'] += 1
        return

    quality = result.get('quality')
    if quality is not None and not quality.get('ok') and not result.get('error'):
        _log_rejected_draft(task, result.get('data'), quality)
    failed_regen = task.is_regen and (
        bool(result.get('error')) or (quality is not None and not quality['ok'])
    )
    if failed_regen:
        if task.reset_attempts:
            brief.attempts = 0
        brief.attempts += 1
        brief.regen_count += 1
        if result.get('error'):
            brief.last_error = result['error']
            stats['failed'] += 1
        else:
            brief.last_error = '; '.join(quality['reasons'])[:2000]
            stats['rejected'] += 1
        brief.save(update_fields=['attempts', 'regen_count', 'last_error', 'updated_at'])
        return

    if task.reset_attempts:
        brief.attempts = 0
    brief.attempts += 1
    brief.generated_at = now
    brief.prompt_version = PROMPT_VERSION
    if task.is_regen:
        brief.regen_count += 1

    usage = result.get('usage') or {}
    brief.tokens_in += _as_int(usage.get('tokens_in', usage.get('prompt_tokens', 0)), 0)
    brief.tokens_out += _as_int(usage.get('tokens_out', usage.get('completion_tokens', 0)), 0)

    if result.get('error'):
        brief.status = 'failed'
        brief.last_error = result['error']
        brief.quality = {'ok': False, 'reasons': ['llm_error'], 'scores': {}}
        brief.next_attempt_at = _backoff(brief.attempts, now)
        brief.is_indexable = False
        stats['failed'] += 1
    else:
        data = result['data'] if isinstance(result.get('data'), dict) else {}
        quality = dict(result['quality'])
        brief.provider = result['provider'] or ''
        brief.model = result['model'] or ''
        if result['provider'] == 'gemini':
            stats['provider_fallback'] += 1

        headline = data.get('headline') if isinstance(data.get('headline'), str) else ''
        summary = data.get('summary') if isinstance(data.get('summary'), str) else ''
        differences = data.get('differences') if isinstance(data.get('differences'), list) else []
        unclear = data.get('unclear') if isinstance(data.get('unclear'), str) else ''
        brief.generated_source_count = task.cluster_source_count
        brief.quality = quality
        if quality['ok']:
            brief.headline = headline[:110]
            brief.slug = slugify(headline)[:160]
            brief.summary = summary
            brief.differences = differences
            brief.unclear = unclear
            brief.status = 'ok'
            brief.last_error = ''
            brief.next_attempt_at = None
            stats['ok'] += 1
        else:
            quality['rejected_draft'] = {
                'headline': headline,
                'summary': summary[:4000],
                'differences': differences,
                'unclear': unclear,
            }
            brief.status = 'rejected'
            brief.last_error = '; '.join(quality['reasons'])[:2000]
            brief.next_attempt_at = _backoff(brief.attempts, now)
            stats['rejected'] += 1

    min_index_sources = _as_int(_config('BRIEFS_MIN_SOURCES_INDEX', DEFAULT_MIN_SOURCES), DEFAULT_MIN_SOURCES)
    brief.is_indexable = (
        brief.status == 'ok'
        and bool((brief.quality or {}).get('ok'))
        and brief.source_count >= min_index_sources
    )
    brief.save()


def apply_retention(now=None):
    """Delete stale non-ok briefs after 7 days and ok briefs after 180 days."""
    now = now or timezone.now()
    non_ok_deleted, _ = StoryBrief.objects.filter(
        first_seen__lt=now - timedelta(days=7),
    ).exclude(status='ok').delete()
    ok_deleted, _ = StoryBrief.objects.filter(
        status='ok',
        first_seen__lt=now - timedelta(days=180),
    ).delete()
    return non_ok_deleted + ok_deleted


def generate_briefs(language=None, max_calls=None, dry_run=False, time_box=None):
    started = time.monotonic()
    reset_circuit_breakers()
    now = timezone.now()
    stats = {
        'ok': 0,
        'failed': 0,
        'rejected': 0,
        'skipped': 0,
        'calls': 0,
        'tokens_in': 0,
        'tokens_out': 0,
        'provider_fallback': 0,
        'planned_calls': 0,
        'estimated_tokens_in': 0,
        'planned': [],
    }
    if not dry_run and not _as_bool(_config('BRIEFS_ENABLED', True)):
        return stats

    languages = _languages(language)
    min_sources = _as_int(_config('BRIEFS_MIN_SOURCES', DEFAULT_MIN_SOURCES), DEFAULT_MIN_SOURCES)
    run_limit = max(0, _as_int(
        max_calls if max_calls is not None else _config('BRIEFS_MAX_CALLS_PER_RUN', DEFAULT_MAX_CALLS_PER_RUN),
        DEFAULT_MAX_CALLS_PER_RUN,
    ))
    daily_limit = max(0, _as_int(_config('BRIEFS_MAX_CALLS_PER_DAY', DEFAULT_MAX_CALLS_PER_DAY), DEFAULT_MAX_CALLS_PER_DAY))
    time_limit = max(0.0, _as_float(
        time_box if time_box is not None else _config('BRIEFS_TIME_BOX_SECONDS', DEFAULT_TIME_BOX_SECONDS),
        DEFAULT_TIME_BOX_SECONDS,
    ))
    initial_remaining = min(run_limit, max(0, daily_limit - _daily_calls(now)))

    if not dry_run:
        apply_retention(now)
    if not languages:
        return stats

    recent = {
        lang: list(StoryBrief.objects.filter(
            language=lang,
            first_seen__gte=now - timedelta(hours=48),
        ).prefetch_related('story_links'))
        for lang in languages
    }
    clusters = StoryCluster.objects.filter(
        language__in=languages,
        source_count__gte=min_sources,
    ).select_related('representative_story').prefetch_related('stories').order_by('id')

    tasks = []
    prepared = {}
    for cluster in clusters:
        stories = _prepare_stories(cluster)
        distinct_sources = len({story.source for story in stories})
        if distinct_sources < min_sources:
            stats['skipped'] += 1
            continue
        if sum(len(story.title) + len(story.excerpt) for story in stories) < MIN_INPUT_CHARACTERS:
            stats['skipped'] += 1
            continue

        story_hashes = {story.url_hash for story in stories if story.url_hash}
        representative_hash = next(
            (story.url_hash for story in stories if story.story_id == cluster.representative_story_id),
            '',
        )
        brief = _find_match(recent[cluster.language], representative_hash, story_hashes)
        is_new = brief is None
        if is_new:
            brief = StoryBrief(
                language=cluster.language,
                category=stories[0].category,
                sources=[],
                source_count=0,
                first_seen=now,
                prompt_version=PROMPT_VERSION,
            )
            if not dry_run:
                brief.save()
            recent[cluster.language].append(brief)

        key = brief.pk if brief.pk is not None else id(brief)
        entry = prepared.get(key)
        if entry is None:
            entry = {
                'brief': brief,
                'stories': {},
                'task': None,
                'reported_skipped': False,
            }
            prepared[key] = entry
        for story in stories:
            entry['stories'][story.url_hash] = story
        combined_stories = list(entry['stories'].values())
        combined_source_count = len({story.source for story in combined_stories})

        retry_due, reset_window = _retry_state(brief, now)
        growth_regen = (
            not is_new
            and brief.status == 'ok'
            and combined_source_count - brief.generated_source_count >= 2
            and brief.regen_count < 2
            and brief.first_seen >= now - timedelta(hours=24)
            and (0 if reset_window else brief.attempts) < MAX_ATTEMPTS
        )
        should_generate = retry_due or growth_regen
        _sync_snapshot(brief, combined_stories, save=not dry_run)

        task = entry['task']
        if task is None and should_generate:
            task = BriefTask(
                brief=brief,
                cluster_id=cluster.id,
                language=cluster.language,
                stories=combined_stories,
                cluster_source_count=combined_source_count,
                is_regen=growth_regen,
                reset_attempts=reset_window,
            )
            entry['task'] = task
            tasks.append(task)
            if entry['reported_skipped']:
                stats['skipped'] -= 1
                entry['reported_skipped'] = False
        elif task is not None:
            task.stories = combined_stories
            task.cluster_source_count = combined_source_count
            task.is_regen = task.is_regen or growth_regen
            task.reset_attempts = task.reset_attempts or reset_window
        else:
            stats['skipped'] += 1
            entry['reported_skipped'] = True

        if task is not None:
            user = build_user_prompt(task.stories, prior_quality=_retry_feedback(task))
            task.estimated_input_tokens = (len(SYSTEM_PROMPT) + len(user) + len(SCHEMA_HINT) + 3) // 4

    planned = tasks[:max(0, initial_remaining // 2)] if dry_run else tasks
    stats['planned_calls'] = len(planned)
    stats['estimated_tokens_in'] = sum(task.estimated_input_tokens for task in planned)
    stats['planned'] = [
        {
            'cluster_id': task.cluster_id,
            'brief_id': task.brief.pk if task.brief else None,
            'regenerate': task.is_regen,
            'estimated_tokens_in': task.estimated_input_tokens,
        }
        for task in planned
    ]

    if dry_run:
        stats['skipped'] += len(tasks) - len(planned)
        return stats

    offset = 0
    with ThreadPoolExecutor(max_workers=WORKER_THREADS) as executor:
        while offset < len(planned):
            remaining = min(
                run_limit - stats['calls'],
                daily_limit - _daily_calls(timezone.now()),
            )
            if (
                remaining < 2
                or time.monotonic() - started >= time_limit
                or providers_disabled()
            ):
                stats['skipped'] += len(planned) - offset
                break
            batch_size = min(WORKER_THREADS, remaining // 2, len(planned) - offset)
            batch = planned[offset:offset + batch_size]
            timeouts = [
                min(30, max(0.001, time_limit - (time.monotonic() - started)))
                for _task in batch
            ]
            results = list(executor.map(_run_task, batch, timeouts))
            for result in results:
                _store_result(result, stats, timezone.now())
            offset += len(batch)

    return stats


generate = generate_briefs
