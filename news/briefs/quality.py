"""Deterministic guardrails for generated briefs."""

import re

from news.languages import LANGUAGE_STOP_WORDS


WORD_RE = re.compile(r"[^\W_]+(?:['’][^\W_]+)?", re.UNICODE)
NUMBER_RE = re.compile(r'(?<![\w.])-?\d[\d,]*(?:\.\d+)?(?!\w)')
NAME_WORD_RE = re.compile(r"[^\W\d_][\w'’-]*", re.UNICODE)
SENTENCE_SPLIT_RE = re.compile(r'[.!?]+(?=\s|$)|[\r\n]+')
URL_RE = re.compile(r'https?://|www\.', re.IGNORECASE)
MARKDOWN_HEADER_RE = re.compile(r'^\s{0,3}#{1,6}\s+', re.MULTILINE)
CJK_LANGUAGES = {'ja', 'zh', 'ko'}
ENTITY_LEADING_STOP_WORDS = LANGUAGE_STOP_WORDS['en'] | {
    'however', 'moreover', 'meanwhile', 'therefore', 'thus', 'then',
    'later', 'afterwards', 'nevertheless', 'nonetheless',
}
ENTITY_NON_NAME_WORDS = ENTITY_LEADING_STOP_WORDS | {
    # Calendar terms are capitalized at sentence start without being names.
    'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday',
    'january', 'february', 'march', 'april', 'may', 'june', 'july', 'august',
    'september', 'october', 'november', 'december',
    'today', 'yesterday', 'tomorrow',
    # Generic groups and reporting terms are not standalone entities.
    'company', 'companies', 'government', 'governments', 'team', 'teams',
    'official', 'officials', 'police', 'ministry', 'ministries',
    'outlet', 'outlets', 'newsroom', 'newsrooms', 'media', 'press',
    'reporter', 'reporters', 'resident', 'residents', 'reader', 'readers',
    'coverage', 'report', 'reports', 'reporting', 'account', 'accounts',
    'detail', 'details', 'question', 'questions', 'update', 'updates',
    # Common determiners/adjectives that begin generated summary sentences.
    'one', 'each', 'several', 'specific',
}

BANNED_PHRASES = {
    'as_an_ai': re.compile(r'\bas\s+an\s+ai\b', re.IGNORECASE),
    'i_cannot': re.compile(r'\bi\s+cannot\b', re.IGNORECASE),
    'in_conclusion': re.compile(r'\bin\s+conclusion\b', re.IGNORECASE),
    'delve': re.compile(r'\bdelve(?:s|d|ing)?\b', re.IGNORECASE),
    'it_is_important_to_note': re.compile(r'\bit\s+is\s+important\s+to\s+note\b', re.IGNORECASE),
    'stay_tuned': re.compile(r'\bstay\s+tuned\b', re.IGNORECASE),
    'according_to_reports': re.compile(r'\baccording\s+to\s+reports\b', re.IGNORECASE),
    'breaking_label': re.compile(r'\bbreaking\s*:', re.IGNORECASE),
}


def _get(source, name, default=''):
    if isinstance(source, dict):
        return source.get(name, default) or default
    return getattr(source, name, default) or default


def _words(text):
    return [word.casefold() for word in WORD_RE.findall(text or '')]


def _normalized_headline(text):
    return ' '.join(_words(text))


def _content_tokens(text, language):
    stop_words = LANGUAGE_STOP_WORDS.get(language, LANGUAGE_STOP_WORDS['en'])
    return {word for word in _words(text) if word not in stop_words and len(word) > 1}


def _word_shingles(text, size=6):
    words = _words(text)
    return {' '.join(words[i:i + size]) for i in range(len(words) - size + 1)}


def _compact_chars(text):
    return ''.join(char.casefold() for char in (text or '') if char.isalnum())


def _char_shingles(text, size=12):
    chars = _compact_chars(text)
    return {chars[i:i + size] for i in range(len(chars) - size + 1)}


def _number_key(number):
    return number.replace(',', '').lstrip('+').rstrip('%')


def _contains_name(inputs, name):
    normalized_inputs = re.sub(r'\s+', ' ', inputs).casefold()
    normalized_name = re.sub(r'\s+', ' ', name).casefold()
    return bool(re.search(
        rf'(?<!\w){re.escape(normalized_name)}(?!\w)',
        normalized_inputs,
    ))


def _capitalized_names(text):
    """Extract grounded name candidates without crossing sentence boundaries."""
    names = []
    for sentence in SENTENCE_SPLIT_RE.split(text):
        matches = list(NAME_WORD_RE.finditer(sentence))
        current = []
        previous_end = None

        def flush():
            if len(current) >= 2:
                names.append(' '.join(word for word, _index, _end in current))
            elif len(current) == 1:
                names.append(current[0][0])

        for index, match in enumerate(matches):
            word = match.group(0).strip("-'’")
            if not word:
                continue
            if word.casefold() in ENTITY_NON_NAME_WORDS:
                flush()
                current = []
                previous_end = match.end()
                continue
            adjacent = bool(
                current
                and previous_end is not None
                and re.fullmatch(r'[ \t]+', sentence[previous_end:match.start()])
            )
            if word[0].isupper() and (not current or adjacent):
                current.append((word, index, match.end()))
            else:
                flush()
                current = [(word, index, match.end())] if word[0].isupper() else []
            previous_end = match.end()
        flush()
    return names


def _script_ratio(text, language):
    ranges = {
        'ar': ((0x0600, 0x06ff),),
        'ru': ((0x0400, 0x04ff),),
        'hi': ((0x0900, 0x097f),),
        'ko': ((0xac00, 0xd7af), (0x1100, 0x11ff)),
        'ja': ((0x3040, 0x30ff), (0x4e00, 0x9fff)),
        'zh': ((0x4e00, 0x9fff),),
    }.get(language)
    if not ranges:
        return None
    letters = [char for char in text if char.isalpha()]
    if not letters:
        return 0.0
    matching = sum(any(start <= ord(char) <= end for start, end in ranges) for char in letters)
    return matching / len(letters)


def check_quality(data, sources, language='en'):
    """Return ``{ok, reasons, scores}``; every deterministic check must pass."""
    sources = list(sources)
    reasons = []
    if not isinstance(data, dict):
        return {
            'ok': False,
            'reasons': ['invalid_output_object'],
            'scores': {},
        }

    headline = data.get('headline') if isinstance(data.get('headline'), str) else ''
    summary = data.get('summary') if isinstance(data.get('summary'), str) else ''
    unclear = data.get('unclear') if isinstance(data.get('unclear'), str) else ''
    raw_differences = data.get('differences')
    differences = raw_differences if isinstance(raw_differences, list) else []
    differences = [item if isinstance(item, str) else '' for item in differences]
    output = '\n'.join([headline, summary, *differences, unclear])

    source_texts = [
        f"{_get(source, 'title')}\n{_get(source, 'excerpt')}"
        for source in sources
    ]
    grounding_inputs = '\n'.join(
        source_texts + [_get(source, 'source') for source in sources]
    )

    summary_words = _words(summary)
    if language in CJK_LANGUAGES:
        summary_length = len(_compact_chars(summary))
        length_ok = 200 <= summary_length <= 450
        scores_summary_key = 'summary_characters'
    else:
        summary_length = len(summary_words)
        length_ok = 120 <= summary_length <= 220
        scores_summary_key = 'summary_words'
    if not length_ok:
        reasons.append('summary_length')
    if not 2 <= len(differences) <= 4 or any(not item.strip() for item in differences):
        reasons.append('difference_count')
    if not headline or len(headline) > 110:
        reasons.append('headline_length')
    if not isinstance(raw_differences, list):
        reasons.append('differences_not_list')
    if data.get('unclear') is not None and not isinstance(data.get('unclear'), str):
        reasons.append('unclear_not_string')

    if language in CJK_LANGUAGES:
        output_shingles = _char_shingles(output)
        source_shingles = set().union(*(_char_shingles(text) for text in source_texts)) if source_texts else set()
    else:
        output_shingles = _word_shingles(output)
        source_shingles = set().union(*(_word_shingles(text) for text in source_texts)) if source_texts else set()
    copied_shingles = output_shingles & source_shingles
    if copied_shingles:
        reasons.append('copied_shingle')

    output_tokens = _content_tokens(output, language)
    source_tokens = set().union(*(_content_tokens(text, language) for text in source_texts)) if source_texts else set()
    overlap = len(output_tokens & source_tokens) / len(output_tokens) if output_tokens else 0.0
    if overlap > 0.35:
        reasons.append('token_overlap')

    normalized_output_headline = _normalized_headline(headline)
    if normalized_output_headline and any(
        normalized_output_headline == _normalized_headline(_get(source, 'title'))
        for source in sources
    ):
        reasons.append('duplicate_headline')

    input_numbers = {_number_key(number) for number in NUMBER_RE.findall(grounding_inputs)}
    output_numbers = NUMBER_RE.findall(output)
    missing_numbers = [number for number in output_numbers if _number_key(number) not in input_numbers]
    if missing_numbers:
        reasons.append('ungrounded_numbers')

    output_names = _capitalized_names(output)
    missing_names = [name for name in output_names if not _contains_name(grounding_inputs, name)]
    if missing_names:
        reasons.append('ungrounded_names')

    banned_matches = [name for name, pattern in BANNED_PHRASES.items() if pattern.search(output)]
    if banned_matches:
        reasons.append('banned_phrase')
    placeholder_matches = []
    if '[' in output or '{' in output:
        placeholder_matches.append('bracket')
    if re.search(r'\blorem\b', output, re.IGNORECASE):
        placeholder_matches.append('lorem')
    if re.search(r'\btbd\b', output, re.IGNORECASE):
        placeholder_matches.append('tbd')
    if placeholder_matches:
        reasons.append('placeholder')
    if MARKDOWN_HEADER_RE.search(output):
        reasons.append('markdown_header')
    if URL_RE.search(output):
        reasons.append('url')

    all_output_words = _words(output)
    stop_words = LANGUAGE_STOP_WORDS.get(language, LANGUAGE_STOP_WORDS['en'])
    stopword_hits = sum(word in stop_words for word in all_output_words)
    stopword_ratio = stopword_hits / len(all_output_words) if all_output_words else 0.0
    script_ratio = _script_ratio(output, language)
    if script_ratio is not None:
        if script_ratio < 0.30:
            reasons.append('language')
    elif stopword_ratio < (0.15 if language == 'en' else 0.08):
        reasons.append('language')

    outlet_names = [str(_get(source, 'source')).strip() for source in sources if _get(source, 'source')]
    unattributed_bullets = 0
    for bullet in differences:
        if not any(re.search(rf'(?<!\w){re.escape(name)}(?!\w)', bullet, re.IGNORECASE) for name in outlet_names):
            unattributed_bullets += 1
    if unattributed_bullets:
        reasons.append('outlet_attribution')

    scores = {
        scores_summary_key: summary_length,
        'difference_count': len(differences),
        'headline_characters': len(headline),
        'copied_shingle_count': len(copied_shingles),
        'token_overlap': round(overlap, 4),
        'ungrounded_number_count': len(missing_numbers),
        'ungrounded_name_count': len(missing_names),
        'banned_phrases': banned_matches,
        'placeholders': placeholder_matches,
        'stopword_ratio': round(stopword_ratio, 4),
        'unattributed_bullet_count': unattributed_bullets,
    }
    if script_ratio is not None:
        scores['script_ratio'] = round(script_ratio, 4)

    # Preserve check order while avoiding duplicate reason codes.
    reasons = list(dict.fromkeys(reasons))
    return {'ok': not reasons, 'reasons': reasons, 'scores': scores}


run_quality_checks = check_quality
