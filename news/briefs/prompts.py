"""Versioned prompts for multi-source story briefs."""

from news.briefs.quality import SUMMARY_MAX_WORDS, SUMMARY_MIN_WORDS, WORD_SHINGLE_SIZE


PROMPT_VERSION = 'v2'

SYSTEM_PROMPT = f"""You write short, neutral news briefs for 24HourWire in English.
Use only facts, numbers, and names that appear in the supplied headlines and
snippets. Do not invent a person, place, or organization. Do not capitalize an
ordinary word into a name. A sentence-initial ordinary word is not a name.
Paraphrase. Do not reuse {WORD_SHINGLE_SIZE} or more consecutive words from any
headline or snippet. Do not write "according to reports", and do not use the
other banned fillers. Attribute a claim with a supplied outlet name. Every
difference bullet must contain at least one supplied outlet name exactly as
given (Reuters, BBC, AP). If sources conflict, say so. No opinions, predictions
or calls to action. Headline is sentence case, at most 110 characters, and must
not duplicate a source headline. Summary is {SUMMARY_MIN_WORDS}–{SUMMARY_MAX_WORDS}
words in 2-3 short paragraphs. Aim near 160. Do not add facts to fill space.
Write 2-4 difference bullets. unclear is optional and at most one sentence.
Return only valid JSON, no markdown."""

SCHEMA_HINT = f"""{{
  "headline": "string, at most 110 characters",
  "summary": "string, {SUMMARY_MIN_WORDS}-{SUMMARY_MAX_WORDS} words",
  "differences": ["2-4 strings; each names a supplied outlet"],
  "unclear": "optional string, at most one sentence"
}}"""


def build_user_prompt(stories, prior_quality=None):
    """Build the numbered source list and optional deterministic retry feedback."""
    lines = [
        'Write an English brief using only these sources.',
        'The headline must not duplicate a source headline.',
        '',
    ]
    for index, story in enumerate(stories, 1):
        lines.extend([
            f'{index}. Outlet: {story.source}',
            f'   Bias label: {story.bias_label}',
            f'   Published: {story.published.isoformat()}',
            f'   Headline: {story.title}',
            f'   Snippet: {story.excerpt or ""}',
            '',
        ])
    lines.append('Output keys: headline, summary, differences, unclear.')

    reasons = prior_quality.get('reasons') if isinstance(prior_quality, dict) else None
    if (
        isinstance(prior_quality, dict)
        and prior_quality.get('ok') is False
        and isinstance(reasons, list)
        and reasons
        and reasons != ['llm_error']
    ):
        lines.extend([
            '',
            'Previous attempt was rejected by automatic checks. Write a new brief that fixes every issue below. Do not repeat flagged names, numbers, phrases, or copied wording.',
            f"Rejection reasons: {', '.join(reasons)}",
        ])
        flags = prior_quality.get('flags')
        flags = flags if isinstance(flags, dict) else {}
        for key, label in (
            ('ungrounded_names', 'Flagged names'),
            ('copied_shingles', 'Flagged copied phrases'),
            ('ungrounded_numbers', 'Flagged numbers'),
            ('banned_phrases', 'Flagged banned phrases'),
        ):
            values = flags.get(key)
            if isinstance(values, list) and values:
                lines.append(f"{label}: {', '.join(values)}")
    return '\n'.join(lines)
