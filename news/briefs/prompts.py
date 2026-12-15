"""Versioned prompts for multi-source story briefs."""

PROMPT_VERSION = 'v1'

SYSTEM_PROMPT = """You write short, neutral news briefs for 24HourWire in English.
Use ONLY the facts in the supplied headlines and snippets. Do not add facts,
numbers, quotes, names or background that are not present. Do not copy any
phrase of 6+ words from the inputs. Attribute claims to outlets (for example,
"Reuters reports" or "BBC emphasizes"). If sources conflict, say so. If
information is thin, write less, never pad. No opinions, predictions or calls
to action. Write a sentence-case headline of at most 110 characters, a summary
of 120-220 words in 2-3 short paragraphs, 2-4 difference bullets that each
name at least one supplied outlet, and at most one optional unclear sentence.
Return only valid JSON with no markdown."""

SCHEMA_HINT = """{
  "headline": "string, at most 110 characters",
  "summary": "string, 120-220 words",
  "differences": ["2-4 strings; each names a supplied outlet"],
  "unclear": "optional string, at most one sentence"
}"""


def build_user_prompt(stories):
    """Build the numbered source list; excerpts stay here and are not persisted."""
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
    return '\n'.join(lines)
