"""Deterministic guardrails for generated briefs."""

import re

from news.languages import LANGUAGE_STOP_WORDS


SUMMARY_MIN_WORDS = 100
SUMMARY_MAX_WORDS = 220
WORD_SHINGLE_SIZE = 8
CHAR_SHINGLE_SIZE = 12
TOKEN_OVERLAP_MAX = 0.60
MAX_FLAGS = 10

WORD_RE = re.compile(r"[^\W_]+(?:['’][^\W_]+)?", re.UNICODE)
NUMBER_RE = re.compile(r'(?<![\w.])-?\d[\d,]*(?:\.\d+)?(?!\w)')
NAME_WORD_RE = re.compile(r"[^\W\d_][\w'’-]*", re.UNICODE)
SENTENCE_SPLIT_RE = re.compile(r'[.!?]+(?=\s|$)|[\r\n]+')
DOTTED_ACRONYM_RE = re.compile(r'(?<!\w)(?:[A-Z]\.){2,}')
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
    'today', 'yesterday', 'tomorrow', 'am', 'pm',
    # Generic groups and reporting terms are not standalone entities.
    'company', 'companies', 'government', 'governments', 'team', 'teams',
    'official', 'officials', 'police', 'ministry', 'ministries',
    'outlet', 'outlets', 'newsroom', 'newsrooms', 'media', 'press',
    'reporter', 'reporters', 'resident', 'residents', 'reader', 'readers',
    'coverage', 'report', 'reports', 'reporting', 'account', 'accounts',
    'detail', 'details', 'question', 'questions', 'update', 'updates', 'talks',
    # Common determiners/adjectives that begin generated summary sentences.
    'one', 'each', 'several', 'specific', 'term', 'known', 'scale',
    # Ordinary sentence-opening words are not standalone entities.
    'according', 'based', 'taken', 'unlike', 'beyond', 'among', 'across',
    'afterward', 'together', 'importantly', 'two', 'three', 'four', 'five',
    'six', 'seven', 'eight', 'nine', 'ten', 'here', 'there', 'what', 'whether',
    'given', 'alongside', 'amid', 'besides',
    # Discourse terms and sentence-opening verbs.
    'separately', 'previously', 'recently', 'currently', 'finally', 'ultimately',
    'notably', 'additionally', 'furthermore', 'instead', 'otherwise', 'consequently',
    'subsequently', 'initially', 'eventually', 'already', 'still', 'next', 'first',
    'last', 'early', 'late', 'soon', 'again', 'following', 'during', 'despite',
    'although', 'though', 'while', 'when', 'where', 'since', 'until', 'once',
    'because', 'both', 'some', 'many', 'most', 'few', 'other', 'another', 'such',
    'local', 'national', 'federal', 'public', 'private', 'further', 'additional',
    'senior', 'former', 'current', 'major', 'key', 'top', 'final', 'initial',
    'separate', 'similar', 'different', 'related', 'available', 'overall',
    'asked', 'told', 'added', 'noted', 'reported', 'expected', 'remain', 'remains',
    'remained', 'include', 'includes', 'included', 'saying', 'facing', 'calling',
    'warning', 'citing',
    # Generic roles, institutions, and reporting nouns.
    'lawmaker', 'voter', 'citizen', 'person', 'people', 'authority', 'investigator',
    'prosecutor', 'judge', 'minister', 'senator', 'legislator', 'diplomat', 'ally',
    'rival', 'critic', 'observer', 'analyst', 'supporter', 'opponent', 'protester',
    'witness', 'family', 'parent', 'student', 'worker', 'employee', 'driver',
    'patient', 'doctor', 'teacher', 'soldier', 'troop', 'force', 'leader', 'member',
    'group', 'party', 'court', 'agency', 'department', 'committee', 'union', 'bank',
    'market', 'source', 'statement', 'comment', 'decision', 'plan', 'measure',
    'proposal', 'bill', 'election', 'vote', 'city', 'state', 'country', 'world',
    'region', 'area', 'house', 'senate', 'congress', 'parliament', 'president',
    'spokesperson', 'neighbor', 'man', 'woman',
    # Titles.
    'mr', 'mrs', 'ms', 'dr', 'prof', 'sen', 'rep', 'gov', 'gen',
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


def _word_shingle_sequence(text, size=WORD_SHINGLE_SIZE):
    words = _words(text)
    return [' '.join(words[i:i + size]) for i in range(len(words) - size + 1)]


def _word_shingles(text, size=WORD_SHINGLE_SIZE):
    return set(_word_shingle_sequence(text, size=size))


def _compact_chars(text):
    return ''.join(char.casefold() for char in (text or '') if char.isalnum())


def _char_shingle_sequence(text, size=CHAR_SHINGLE_SIZE):
    chars = _compact_chars(text)
    return [chars[i:i + size] for i in range(len(chars) - size + 1)]


def _char_shingles(text, size=CHAR_SHINGLE_SIZE):
    return set(_char_shingle_sequence(text, size=size))


def _number_key(number):
    return number.replace(',', '').lstrip('+').rstrip('%')


def _normalize_name_token(word):
    word = word.strip("\"'“”‘’«»()[]{}.,;:!?")
    word = word.replace('’', "'").replace('‘', "'")
    word = re.sub(r"'s$", '', word, flags=re.IGNORECASE)
    return word.rstrip("'")


def _singular(word):
    word = word.casefold()
    if len(word) < 6 or word.endswith('ss'):
        return None
    if word.endswith('ies'):
        stem = word[:-3] + 'y'
    elif re.search(r'(?:s|x|z|ch|sh)es$', word):
        # Single-s plurals such as "houses" lose only the final s.
        stem = word[:-1] if word.endswith('ses') and not word.endswith('sses') else word[:-2]
    elif word.endswith('s'):
        stem = word[:-1]
    else:
        return None
    return stem or None


def _is_short_acronym(word):
    return 2 <= len(word) <= 6 and word.isalpha() and word.isupper()


def _is_ordinary(word):
    word = _normalize_name_token(word)
    # Stop words spelled in all caps can still be acronym candidates.
    if _is_short_acronym(word) and word not in {'AM', 'PM'}:
        return False
    word = word.casefold()
    singular = _singular(word)
    return word in ENTITY_NON_NAME_WORDS or singular in ENTITY_NON_NAME_WORDS


def _acronym_forms(name):
    if _is_short_acronym(name):
        dotted = '.'.join(name)
        return [name, dotted, dotted + '.']
    return [name]


def _contains_name(inputs, name):
    is_acronym = _is_short_acronym(name)
    normalized_inputs = re.sub(r'\s+', ' ', inputs or '')
    if not is_acronym:
        normalized_inputs = normalized_inputs.casefold()
    for form in _acronym_forms(name):
        normalized_name = re.sub(r'\s+', ' ', form)
        if not is_acronym:
            normalized_name = normalized_name.casefold()
        if normalized_name and re.search(
            rf'(?<!\w){re.escape(normalized_name)}(?!\w)',
            normalized_inputs,
        ):
            return True
    return False


def _name_is_grounded(inputs, name):
    parts = [
        normalized
        for normalized in (_normalize_name_token(part) for part in name.split())
        if normalized
    ]
    normalized_name = ' '.join(parts)
    if (
        not any(_is_short_acronym(part) for part in parts)
        and _contains_name(inputs, normalized_name)
    ):
        return True
    if not parts:
        return False
    for part in parts:
        if _is_ordinary(part) or _contains_name(inputs, part):
            continue
        singular = _singular(part)
        if singular is None or not _contains_name(inputs, singular):
            return False
    return True


def _ungrounded_name_parts(inputs, name):
    if '-' not in name:
        return [] if _name_is_grounded(inputs, name) else [name]

    missing = []
    for token in name.split():
        parts = [part for part in token.split('-') if part]
        if not parts or all(_is_ordinary(part) for part in parts):
            continue
        for part in parts:
            if not _is_ordinary(part) and not _name_is_grounded(inputs, part):
                missing.append(part)
    return missing


def _is_sentence_initial_hyphenated_modifier(sentence, match, word):
    parts = word.split('-')
    return bool(
        not sentence[:match.start()].strip()
        and len(parts) > 1
        and parts[0][:1].isupper()
        and all(part[:1].islower() and _is_ordinary(part) for part in parts[1:])
    )


def _capitalized_names(text):
    """Extract grounded name candidates without crossing sentence boundaries."""
    working_text = DOTTED_ACRONYM_RE.sub(
        lambda match: match.group(0).replace('.', ''),
        text or '',
    )
    names = []
    for sentence in SENTENCE_SPLIT_RE.split(working_text):
        matches = list(NAME_WORD_RE.finditer(sentence))
        current = []
        previous_end = None

        def flush():
            if len(current) >= 2:
                names.append(' '.join(word for word, _index, _end in current))
            elif len(current) == 1:
                names.append(current[0][0])

        for index, match in enumerate(matches):
            word = _normalize_name_token(match.group(0)).strip('-')
            if not word:
                continue
            if _is_ordinary(word) or _is_sentence_initial_hyphenated_modifier(
                sentence, match, word,
            ):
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


def _capped_flags(values):
    return list(dict.fromkeys(values))[:MAX_FLAGS]


def _empty_flags():
    return {
        'ungrounded_names': [],
        'copied_shingles': [],
        'ungrounded_numbers': [],
        'banned_phrases': [],
    }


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
    """Return ``{ok, reasons, scores, flags}``; every check must pass."""
    sources = list(sources)
    reasons = []
    if not isinstance(data, dict):
        return {
            'ok': False,
            'reasons': ['invalid_output_object'],
            'scores': {},
            'flags': _empty_flags(),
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
        length_ok = SUMMARY_MIN_WORDS <= summary_length <= SUMMARY_MAX_WORDS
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
        output_shingle_sequence = _char_shingle_sequence(output)
        output_shingles = _char_shingles(output)
        source_shingles = set().union(*(_char_shingles(text) for text in source_texts)) if source_texts else set()
    else:
        output_shingle_sequence = _word_shingle_sequence(output)
        output_shingles = _word_shingles(output)
        source_shingles = set().union(*(_word_shingles(text) for text in source_texts)) if source_texts else set()
    copied_shingles = output_shingles & source_shingles
    copied_shingle_flags = _capped_flags(
        shingle for shingle in output_shingle_sequence if shingle in copied_shingles
    )
    if copied_shingles:
        reasons.append('copied_shingle')

    output_tokens = _content_tokens(output, language)
    source_tokens = set().union(*(_content_tokens(text, language) for text in source_texts)) if source_texts else set()
    overlap = len(output_tokens & source_tokens) / len(output_tokens) if output_tokens else 0.0
    if overlap > TOKEN_OVERLAP_MAX:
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
    missing_names = []
    for name in output_names:
        missing_names.extend(_ungrounded_name_parts(grounding_inputs, name))
    if missing_names:
        reasons.append('ungrounded_names')

    banned_matches = []
    banned_phrase_flags = []
    for rule_id, pattern in BANNED_PHRASES.items():
        match = pattern.search(output)
        if match:
            banned_matches.append(rule_id)
            banned_phrase_flags.append(match.group(0))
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

    flags = {
        'ungrounded_names': _capped_flags(missing_names),
        'copied_shingles': copied_shingle_flags,
        'ungrounded_numbers': _capped_flags(missing_numbers),
        'banned_phrases': _capped_flags(banned_phrase_flags),
    }

    # Preserve check order while avoiding duplicate reason codes.
    reasons = list(dict.fromkeys(reasons))
    return {'ok': not reasons, 'reasons': reasons, 'scores': scores, 'flags': flags}


run_quality_checks = check_quality
