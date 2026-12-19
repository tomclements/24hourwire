"""Tests for persisted briefs; every provider interaction is mocked."""

import copy
import json
import os
from datetime import timedelta
from io import BytesIO, StringIO
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from django.core.cache import cache
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from news.briefs.generate import apply_retention, generate_briefs
from news.briefs.prompts import PROMPT_VERSION, SCHEMA_HINT, SYSTEM_PROMPT, build_user_prompt
from news.briefs.quality import MAX_FLAGS, TOKEN_OVERLAP_MAX, check_quality
from news.llm import LLMError, generate_json, provider_enabled, redact_text, reset_circuit_breakers
from news.models import BriefUsage, Story, StoryBrief, StoryBriefLink, StoryCluster


SOURCE_INPUTS = [
    {
        'source': 'Reuters',
        'title': 'City council approves housing plan after lengthy public debate',
        'excerpt': (
            'Reuters says the council approved a housing plan on Monday. The measure allows '
            'new apartments near transit and includes funding for affordable homes. '
            'Mayor Anna Smith supported the decision.'
        ),
    },
    {
        'source': 'BBC',
        'title': 'Housing measure wins approval as residents raise transport concerns',
        'excerpt': (
            'BBC reports that residents raised concerns about buses and parking. The city '
            'will review transport impacts next year. Anna Smith said implementation '
            'would begin gradually.'
        ),
    },
    {
        'source': 'AP',
        'title': 'Affordable housing funding details remain uncertain after council vote',
        'excerpt': (
            'AP notes that the final cost is not yet settled. Officials expect further '
            'meetings about the budget and timing.'
        ),
    },
]

VALID_OUTPUT = {
    'headline': 'Outlets weigh different aspects of a developing decision',
    'summary': (
        'Reuters discusses the decision while BBC highlights community reaction and AP '
        'focuses on unresolved details. One account gives greater attention to domestic '
        'priorities, another considers practical effects, and the third examines questions '
        'still facing officials. The coverage collectively presents a developing situation '
        'with several perspectives rather than a single complete picture. Readers can see '
        'agreement around the central event alongside different choices about emphasis, '
        'context and timing. Each newsroom supplies its own framing, so the available '
        'accounts complement one another. Specific details remain under review, and later '
        'updates may clarify how the process unfolds. Several accounts also note that '
        'further explanation is still needed before the next stage begins. For now, the clearest conclusion is '
        'that the event has prompted broad interest, active scrutiny and continuing '
        'questions from people affected by the outcome.'
    ),
    'differences': [
        'Reuters gives more attention to the central decision and domestic priorities.',
        'BBC highlights community reaction and practical effects.',
        'AP focuses on unresolved details and questions facing officials.',
    ],
    'unclear': '',
}


def valid_output():
    return copy.deepcopy(VALID_OUTPUT)


class BriefQualityTests(SimpleTestCase):
    def test_valid_output_passes(self):
        result = check_quality(valid_output(), SOURCE_INPUTS)
        self.assertTrue(result['ok'], result['reasons'])
        self.assertEqual(result['reasons'], [])
        self.assertIn('summary_words', result['scores'])
        self.assertEqual(
            result['flags'],
            {
                'ungrounded_names': [],
                'copied_shingles': [],
                'ungrounded_numbers': [],
                'banned_phrases': [],
            },
        )

    def test_summary_length_bounds(self):
        for count in (99, 221):
            with self.subTest(count=count):
                data = valid_output()
                data['summary'] = ' '.join(['ordinary'] * count)
                result = check_quality(data, SOURCE_INPUTS)
                self.assertIn('summary_length', result['reasons'])
        for count in (100, 119):
            with self.subTest(count=count):
                data = valid_output()
                data['summary'] = ' '.join(['ordinary'] * count)
                result = check_quality(data, SOURCE_INPUTS)
                self.assertNotIn('summary_length', result['reasons'])

    def test_difference_count_and_headline_bounds(self):
        data = valid_output()
        data['differences'] = data['differences'][:1]
        data['headline'] = 'x' * 111
        result = check_quality(data, SOURCE_INPUTS)
        self.assertIn('difference_count', result['reasons'])
        self.assertIn('headline_length', result['reasons'])

        data = valid_output()
        data['differences'] = data['differences'] + ['Reuters adds context.', 'BBC adds detail.']
        self.assertIn('difference_count', check_quality(data, SOURCE_INPUTS)['reasons'])

    def test_copied_word_shingle_requires_eight_words(self):
        data = valid_output()
        data['summary'] += ' City council approves housing plan after.'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertNotIn('copied_shingle', result['reasons'])

        data = valid_output()
        copied_phrase = 'City council approves housing plan after lengthy public'
        data['summary'] += f' {copied_phrase}.'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertFalse(result['ok'])
        self.assertIn('copied_shingle', result['reasons'])
        self.assertIn(copied_phrase.casefold(), result['flags']['copied_shingles'])

    def test_overlap_above_60_percent_is_rejected(self):
        data = valid_output()
        data['summary'] = 'council housing transit apartments affordable funding ' * 20
        data['headline'] = 'council housing'
        data['differences'] = ['Reuters council housing', 'BBC transit funding']
        result = check_quality(data, SOURCE_INPUTS)
        self.assertIn('token_overlap', result['reasons'])
        self.assertGreater(result['scores']['token_overlap'], TOKEN_OVERLAP_MAX)

    def test_mid_overlap_at_most_60_percent_is_allowed(self):
        data = valid_output()
        unit = (
            'the city council and housing with transit for apartments and affordable '
            'funding measure budget alongside calm thoughtful'
        )
        data['summary'] = ' '.join([unit] * 6)
        result = check_quality(data, SOURCE_INPUTS)
        self.assertGreater(result['scores']['token_overlap'], 0.35)
        self.assertLessEqual(result['scores']['token_overlap'], TOKEN_OVERLAP_MAX)
        self.assertNotIn('token_overlap', result['reasons'])
        self.assertNotIn('summary_length', result['reasons'])
        self.assertNotIn('language', result['reasons'])
        self.assertNotIn('outlet_attribution', result['reasons'])

    def test_number_not_in_input_is_rejected(self):
        data = valid_output()
        data['summary'] += ' A figure of 999.'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertIn('ungrounded_numbers', result['reasons'])
        self.assertIn('999', result['flags']['ungrounded_numbers'])

    def test_capitalized_multiword_name_not_in_input_is_rejected(self):
        data = valid_output()
        data['summary'] += ' José Exampleshire remains unconfirmed.'
        self.assertIn('ungrounded_names', check_quality(data, SOURCE_INPUTS)['reasons'])

    def test_grounded_name_is_allowed(self):
        data = valid_output()
        data['unclear'] = 'Anna Smith has not supplied a final timetable.'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertTrue(result['ok'], result['reasons'])

    def test_discourse_words_and_plural_roles_are_not_names(self):
        for text in (
            'Separately lawmakers reviewed the plan.',
            'Lawmakers reviewed the plan.',
            'Authorities reviewed the plan.',
            'Witnesses reviewed the plan.',
            'Houses remained available.',
        ):
            with self.subTest(text=text):
                data = valid_output()
                data['unclear'] = text
                result = check_quality(data, SOURCE_INPUTS)
                self.assertNotIn('ungrounded_names', result['reasons'])

        data = valid_output()
        data['unclear'] = 'Zelensky reviewed the plan.'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertIn('ungrounded_names', result['reasons'])
        self.assertIn('Zelensky', result['flags']['ungrounded_names'])

    def test_common_sentence_opening_words_are_not_names(self):
        for text in (
            'According to Reuters, the vote passed.',
            'Based on the accounts, details differ.',
            'Unlike Reuters, BBC stressed transport.',
            'Three outlets covered the vote.',
        ):
            with self.subTest(text=text):
                data = valid_output()
                data['unclear'] = text
                result = check_quality(data, SOURCE_INPUTS)
                self.assertNotIn('ungrounded_names', result['reasons'])
                self.assertEqual(result['flags']['ungrounded_names'], [])

    def test_possessive_names_are_normalized_before_grounding(self):
        data = valid_output()
        data['unclear'] = "Anna Smith's timetable remains available."
        result = check_quality(data, SOURCE_INPUTS)
        self.assertNotIn('ungrounded_names', result['reasons'])

        for possessive in ("Zelensky's", 'Zelensky’s'):
            with self.subTest(possessive=possessive):
                data = valid_output()
                data['unclear'] = f'{possessive} aide responded.'
                result = check_quality(data, SOURCE_INPUTS)
                self.assertIn('ungrounded_names', result['reasons'])
                self.assertIn('Zelensky', result['flags']['ungrounded_names'])

    def test_quoted_names_use_the_same_grounding_rules(self):
        data = valid_output()
        data['unclear'] = '"Anna Smith" responded.'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertNotIn('ungrounded_names', result['reasons'])

        data = valid_output()
        data['unclear'] = '"Zelensky" responded.'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertIn('ungrounded_names', result['reasons'])
        self.assertIn('Zelensky', result['flags']['ungrounded_names'])

    def test_dotted_acronyms_match_plain_and_dotted_source_forms(self):
        sources = copy.deepcopy(SOURCE_INPUTS)
        sources[0]['excerpt'] += ' U.S. officials met after the vote.'
        data = valid_output()
        data['unclear'] = 'U.S. officials met.'
        result = check_quality(data, sources)
        self.assertNotIn('ungrounded_names', result['reasons'])

        sources = copy.deepcopy(SOURCE_INPUTS)
        sources[0]['excerpt'] += ' US officials met after the vote.'
        data = valid_output()
        data['unclear'] = 'U.S.'
        result = check_quality(data, sources)
        self.assertNotIn('ungrounded_names', result['reasons'])

        data = valid_output()
        data['unclear'] = 'N.A.T.O.'
        result = check_quality(data, sources)
        self.assertIn('ungrounded_names', result['reasons'])
        self.assertIn('NATO', result['flags']['ungrounded_names'])

    def test_lowercase_ordinary_words_do_not_ground_acronyms(self):
        cases = (
            ('us', ('U.S.', 'US')),
            ('or', ('OR',)),
        )
        for source_word, acronyms in cases:
            for acronym in acronyms:
                with self.subTest(source_word=source_word, acronym=acronym):
                    sources = copy.deepcopy(SOURCE_INPUTS)
                    sources[0]['excerpt'] += f' Officials used only {source_word} here.'
                    data = valid_output()
                    data['unclear'] = acronym
                    result = check_quality(data, sources)
                    self.assertIn('ungrounded_names', result['reasons'])
                    expected = 'US' if acronym == 'U.S.' else acronym
                    self.assertIn(expected, result['flags']['ungrounded_names'])

        sources = copy.deepcopy(SOURCE_INPUTS)
        sources[0]['excerpt'] += ' Someone told us officials met.'
        data = valid_output()
        data['unclear'] = 'U.S. officials met.'
        result = check_quality(data, sources)
        self.assertIn('ungrounded_names', result['reasons'])
        self.assertIn('US', result['flags']['ungrounded_names'])

    def test_uppercase_and_dotted_source_forms_ground_acronyms(self):
        for source_form in ('US', 'U.S.', 'U.S'):
            with self.subTest(source_form=source_form):
                sources = copy.deepcopy(SOURCE_INPUTS)
                sources[0]['excerpt'] += f' {source_form} officials met.'
                data = valid_output()
                data['unclear'] = 'US'
                result = check_quality(data, sources)
                self.assertNotIn('ungrounded_names', result['reasons'])

        sources = copy.deepcopy(SOURCE_INPUTS)
        sources[0]['excerpt'] += ' N.A.T.O. officials met.'
        data = valid_output()
        data['unclear'] = 'NATO'
        self.assertNotIn('ungrounded_names', check_quality(data, sources)['reasons'])

    def test_hyphenated_name_checks_each_part(self):
        data = valid_output()
        data['unclear'] = 'Officials thanked Smith-Zelensky yesterday.'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertIn('ungrounded_names', result['reasons'])
        self.assertIn('Zelensky', result['flags']['ungrounded_names'])
        self.assertNotIn('Smith', result['flags']['ungrounded_names'])

        data = valid_output()
        data['unclear'] = 'Former-lawmakers reviewed the plan.'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertNotIn('ungrounded_names', result['reasons'])

        data = valid_output()
        data['unclear'] = 'Smith-Zelensky responded.'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertIn('Zelensky', result['flags']['ungrounded_names'])

        for text in (
            'Long-term planning continued.',
            'Short-term planning continued.',
            'Well-known planning continued.',
            'Full-scale planning continued.',
        ):
            with self.subTest(text=text):
                data = valid_output()
                data['unclear'] = text
                result = check_quality(data, SOURCE_INPUTS)
                self.assertNotIn('ungrounded_names', result['reasons'])

    def test_multiword_names_can_be_grounded_across_source_sentences(self):
        sources = copy.deepcopy(SOURCE_INPUTS)
        sources[0]['excerpt'] = sources[0]['excerpt'].replace(
            'Mayor Anna Smith supported the decision.',
            'Mayor Anna supported the decision. Smith reviewed the plan.',
        )
        sources[1]['excerpt'] = sources[1]['excerpt'].replace('Anna Smith said', 'Anna said')
        data = valid_output()
        data['unclear'] = 'Anna Smith responded.'
        result = check_quality(data, sources)
        self.assertNotIn('ungrounded_names', result['reasons'])

        data = valid_output()
        data['unclear'] = 'Anna Macron responded.'
        result = check_quality(data, sources)
        self.assertIn('ungrounded_names', result['reasons'])
        self.assertIn('Anna Macron', result['flags']['ungrounded_names'])

    def test_sentence_initial_words_and_grounded_single_names_pass(self):
        sources = copy.deepcopy(SOURCE_INPUTS)
        sources[0]['excerpt'] += (
            ' Grounding notes mention White House, Washington, Trump, Zelensky, Macron and Paris.'
        )
        data = valid_output()
        data['unclear'] = (
            'The White House responded. In Washington, officials met. '
            'Tuesday. However Trump responded. Officials thanked Zelensky, Macron and Paris.'
        )
        result = check_quality(data, sources)
        self.assertTrue(result['ok'], result['reasons'])

    def test_ungrounded_single_word_names_are_rejected(self):
        for name in ('Zelensky', 'Macron', 'Paris'):
            with self.subTest(name=name):
                data = valid_output()
                data['unclear'] = f'Officials thanked {name} yesterday.'
                self.assertIn('ungrounded_names', check_quality(data, SOURCE_INPUTS)['reasons'])

    def test_ungrounded_single_name_at_sentence_start_is_rejected(self):
        for name in ('Zelensky', 'Macron', 'Paris'):
            with self.subTest(name=name):
                data = valid_output()
                data['unclear'] = f'{name} responded.'
                self.assertIn('ungrounded_names', check_quality(data, SOURCE_INPUTS)['reasons'])

    def test_sentence_initial_calendar_and_group_words_are_not_names(self):
        words = (
            'Tuesday', 'Company', 'Government', 'Team', 'Officials', 'Police', 'Ministry', 'Talks',
        )
        for word in words:
            for text in (f'{word} responded.', f'The {word} responded.'):
                with self.subTest(text=text):
                    data = valid_output()
                    data['unclear'] = text
                    result = check_quality(data, SOURCE_INPUTS)
                    self.assertNotIn('ungrounded_names', result['reasons'])

        data = valid_output()
        data['unclear'] = 'He said Government Officials responded.'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertNotIn('ungrounded_names', result['reasons'])

    def test_time_abbreviations_are_not_names(self):
        for text in ('A.M. briefings continued.', 'P.M. briefings continued.'):
            with self.subTest(text=text):
                data = valid_output()
                data['unclear'] = text
                result = check_quality(data, SOURCE_INPUTS)
                self.assertNotIn('ungrounded_names', result['reasons'])

    def test_group_word_suppression_still_checks_real_names(self):
        data = valid_output()
        data['unclear'] = 'Officials thanked Zelensky yesterday.'
        self.assertIn('ungrounded_names', check_quality(data, SOURCE_INPUTS)['reasons'])

    def test_single_names_must_match_complete_input_words(self):
        sources = copy.deepcopy(SOURCE_INPUTS)
        sources[0]['excerpt'] += ' A comparison mentioned a trumpet.'
        for name in ('Paris', 'Trump'):
            with self.subTest(name=name):
                data = valid_output()
                data['unclear'] = f'Officials mentioned {name} yesterday.'
                self.assertIn('ungrounded_names', check_quality(data, sources)['reasons'])

    def test_banned_phrases_and_placeholders(self):
        cases = {
            'As an AI': 'banned_phrase',
            'I cannot': 'banned_phrase',
            'In conclusion': 'banned_phrase',
            'delve': 'banned_phrase',
            'it is important to note': 'banned_phrase',
            'stay tuned': 'banned_phrase',
            'according to reports': 'banned_phrase',
            'Breaking:': 'banned_phrase',
            'Lorem': 'placeholder',
            'TBD': 'placeholder',
            '[': 'placeholder',
            '{': 'placeholder',
            '# Heading': 'markdown_header',
            'https://example.com': 'url',
        }
        for text, reason in cases.items():
            with self.subTest(text=text):
                data = valid_output()
                data['unclear'] = text
                self.assertIn(reason, check_quality(data, SOURCE_INPUTS)['reasons'])

    def test_banned_phrase_flag_contains_matched_text(self):
        data = valid_output()
        data['unclear'] = 'according to reports'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertIn('banned_phrase', result['reasons'])
        self.assertIn('according to reports', result['flags']['banned_phrases'])
        self.assertIn('according_to_reports', result['scores']['banned_phrases'])

    def test_flags_are_first_seen_deduped_and_capped(self):
        names = ['Zelensky', 'Zelensky'] + [f'Examplename{index}' for index in range(11)]
        data = valid_output()
        data['unclear'] = 'Officials thanked ' + ', '.join(names) + '.'
        result = check_quality(data, SOURCE_INPUTS)
        self.assertEqual(result['scores']['ungrounded_name_count'], len(names))
        self.assertEqual(len(result['flags']['ungrounded_names']), MAX_FLAGS)
        self.assertEqual(result['flags']['ungrounded_names'][0], 'Zelensky')
        self.assertEqual(result['flags']['ungrounded_names'].count('Zelensky'), 1)

    def test_non_english_output_is_rejected(self):
        data = valid_output()
        data['summary'] = 'casa ' * 120
        self.assertIn('language', check_quality(data, SOURCE_INPUTS)['reasons'])

    def test_difference_bullet_must_name_real_outlet(self):
        data = valid_output()
        data['differences'] = ['Coverage varies in emphasis.', 'Details remain uncertain.']
        self.assertIn('outlet_attribution', check_quality(data, SOURCE_INPUTS)['reasons'])

    def test_duplicate_source_headline_is_rejected(self):
        data = valid_output()
        data['headline'] = SOURCE_INPUTS[0]['title']
        self.assertIn('duplicate_headline', check_quality(data, SOURCE_INPUTS)['reasons'])


class BriefPromptTests(SimpleTestCase):
    def test_v2_prompt_uses_quality_limits(self):
        self.assertEqual(PROMPT_VERSION, 'v2')
        self.assertIn('8 or more consecutive words', SYSTEM_PROMPT)
        self.assertIn('100–220', SYSTEM_PROMPT)
        self.assertIn('Aim near 160', SYSTEM_PROMPT)
        self.assertNotIn('write less, never pad', SYSTEM_PROMPT)
        self.assertIn('string, 100-220 words', SCHEMA_HINT)

    def test_prior_quality_adds_only_structured_rejection_feedback(self):
        prior_quality = {
            'ok': False,
            'reasons': ['ungrounded_names', 'copied_shingle'],
            'flags': {
                'ungrounded_names': ['Zelensky'],
                'copied_shingles': ['city council approves housing plan after lengthy public'],
                'ungrounded_numbers': [],
                'banned_phrases': ['according to reports'],
            },
            'rejected_draft': {
                'headline': 'Previous rejected headline',
                'summary': 'Previous rejected summary',
                'differences': ['Previous rejected difference'],
                'unclear': 'Previous rejected unclear text',
            },
        }
        prompt = build_user_prompt([], prior_quality=prior_quality)
        self.assertIn('Previous attempt was rejected by automatic checks.', prompt)
        self.assertIn('Rejection reasons: ungrounded_names, copied_shingle', prompt)
        self.assertIn('Flagged names: Zelensky', prompt)
        self.assertIn('Flagged copied phrases: city council approves housing plan', prompt)
        self.assertIn('Flagged banned phrases: according to reports', prompt)
        self.assertNotIn('Flagged numbers:', prompt)
        self.assertNotIn('rejected_draft', prompt)
        self.assertNotIn('Previous rejected', prompt)

        for value in (
            None,
            {'ok': True, 'reasons': []},
            {'ok': False, 'reasons': []},
            {'ok': False, 'reasons': ['llm_error']},
        ):
            with self.subTest(prior_quality=value):
                self.assertNotIn(
                    'Previous attempt',
                    build_user_prompt([], prior_quality=value),
                )


class LLMClientTests(SimpleTestCase):
    def setUp(self):
        reset_circuit_breakers()

    def tearDown(self):
        reset_circuit_breakers()

    def test_openai_success_uses_json_mode_and_records_usage(self):
        response = MagicMock()
        response.choices[0].message.content = json.dumps(valid_output())
        response.choices[0].finish_reason = 'stop'
        response.usage.prompt_tokens = 123
        response.usage.completion_tokens = 45
        client = MagicMock()
        client.chat.completions.create.return_value = response
        env = {
            'OPENAI_API_KEY': 'test-key',
            'BRIEFS_OPENAI_MODEL': 'gpt-6-luna',
            'BRIEFS_OPENAI_REASONING_EFFORT': 'none',
        }
        with patch.dict(os.environ, env, clear=False), \
                patch('openai.OpenAI', return_value=client) as openai_class:
            data, usage, provider, model = generate_json('system', 'user', '{}')

        self.assertEqual(data['headline'], VALID_OUTPUT['headline'])
        self.assertEqual((provider, model), ('openai', 'gpt-6-luna'))
        self.assertEqual((usage['tokens_in'], usage['tokens_out']), (123, 45))
        self.assertFalse(usage['estimated'])
        self.assertEqual(usage['calls'], 1)
        kwargs = client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs['response_format'], {'type': 'json_object'})
        self.assertEqual(kwargs['reasoning_effort'], 'none')
        self.assertNotIn('temperature', kwargs)
        self.assertNotIn('top_p', kwargs)
        self.assertNotIn('top_logprobs', kwargs)
        self.assertEqual(kwargs['max_completion_tokens'], 1500)
        self.assertNotIn('max_tokens', kwargs)
        self.assertEqual(openai_class.call_args.kwargs['max_retries'], 0)

    def test_openai_empty_content_logs_diagnostic(self):
        response = MagicMock()
        response.choices[0].message.content = ''
        response.choices[0].finish_reason = 'stop'
        response.usage.prompt_tokens = 123
        response.usage.completion_tokens = 1500
        response.usage.completion_tokens_details.reasoning_tokens = 1500
        client = MagicMock()
        client.chat.completions.create.return_value = response
        env = {
            'OPENAI_API_KEY': 'sk-openaitest123',
            'GEMINI_API_KEY': '',
            'GOOGLE_API_KEY': '',
            'BRIEFS_OPENAI_MODEL': 'gpt-6-luna',
        }
        with patch.dict(os.environ, env, clear=False), \
                patch('openai.OpenAI', return_value=client):
            with self.assertLogs('news.llm', level='WARNING') as logs:
                with self.assertRaises(LLMError):
                    generate_json('system', 'user', '{}')

        self.assertEqual(len(logs.output), 1)
        logged = logs.output[0]
        self.assertIn('provider=openai', logged)
        self.assertIn('model=gpt-6-luna', logged)
        self.assertIn('finish_reason=stop', logged)
        self.assertIn('content_len=0', logged)
        self.assertIn('prompt_tokens=123', logged)
        self.assertIn('completion_tokens=1500', logged)
        self.assertIn('reasoning_tokens=1500', logged)
        self.assertNotIn('sk-openaitest123', logged)

    def test_openai_length_and_non_json_content_logs_redacted_diagnostic(self):
        response = MagicMock()
        response.choices[0].message.content = 'not JSON; key=sk-openaitest123'
        response.choices[0].finish_reason = 'length'
        response.usage.prompt_tokens = 123
        response.usage.completion_tokens = 1500
        response.usage.completion_tokens_details.reasoning_tokens = 1400
        client = MagicMock()
        client.chat.completions.create.return_value = response
        env = {
            'OPENAI_API_KEY': 'sk-openaitest123',
            'GEMINI_API_KEY': '',
            'GOOGLE_API_KEY': '',
            'BRIEFS_OPENAI_MODEL': 'gpt-6-luna',
        }
        with patch.dict(os.environ, env, clear=False), \
                patch('openai.OpenAI', return_value=client):
            with self.assertLogs('news.llm', level='WARNING') as logs:
                with self.assertRaises(LLMError):
                    generate_json('system', 'user', '{}')

        self.assertEqual(len(logs.output), 1)
        logged = logs.output[0]
        self.assertIn('provider=openai', logged)
        self.assertIn('model=gpt-6-luna', logged)
        self.assertIn('finish_reason=length', logged)
        self.assertIn(f"content_len={len(response.choices[0].message.content)}", logged)
        self.assertIn('prompt_tokens=123', logged)
        self.assertIn('completion_tokens=1500', logged)
        self.assertIn('reasoning_tokens=1400', logged)
        self.assertIn('content_preview=not JSON; key=[redacted]', logged)
        self.assertNotIn('sk-openaitest123', logged)

    def test_openai_http_error_logs_redacted_status_model_and_body(self):
        error = RuntimeError('Bad Request')
        error.status_code = 400
        error.body = {
            'message': 'Unsupported parameter temperature; do not echo sk-bodysecret456',
        }
        env = {
            'OPENAI_API_KEY': 'sk-openaitest123',
            'GEMINI_API_KEY': '',
            'GOOGLE_API_KEY': '',
            'BRIEFS_OPENAI_MODEL': 'gpt-6-luna',
        }
        client = MagicMock()
        client.chat.completions.create.side_effect = error
        with patch.dict(os.environ, env, clear=False), \
                patch('openai.OpenAI', return_value=client):
            with self.assertLogs('news.llm', level='WARNING') as logs:
                with self.assertRaises(LLMError):
                    generate_json('system', 'user', '{}')

        client.chat.completions.create.assert_called_once()
        self.assertEqual(len(logs.output), 1)
        logged = logs.output[0]
        self.assertIn('provider=openai', logged)
        self.assertIn('status=400', logged)
        self.assertIn('model=gpt-6-luna', logged)
        self.assertIn('Unsupported parameter temperature', logged)
        self.assertIn('[redacted]', logged)
        self.assertNotIn('sk-bodysecret456', logged)
        self.assertNotIn('sk-openaitest123', logged)

    def test_openai_error_uses_gemini_once_when_key_exists(self):
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'openai-test', 'GEMINI_API_KEY': 'gemini-test'}, clear=False), \
                patch('news.llm._openai_generate', side_effect=RuntimeError('rate limited')) as primary, \
                patch('news.llm._gemini_generate', return_value=(
                    valid_output(), {'tokens_in': 10, 'tokens_out': 5, 'estimated': False},
                )) as fallback:
            data, usage, provider, model = generate_json('system', 'user', '{}')
        self.assertEqual(provider, 'gemini')
        self.assertEqual(model, 'gemini-3.1-flash-lite')
        self.assertEqual(data, VALID_OUTPUT)
        self.assertEqual(usage['calls'], 2)
        primary.assert_called_once()
        fallback.assert_called_once()

    def test_gemini_rest_uses_json_mime_minimal_thinking_and_usage(self):
        http_response = MagicMock()
        http_response.__enter__.return_value.read.return_value = json.dumps({
            'candidates': [{'content': {'parts': [{'text': json.dumps(valid_output())}]}}],
            'usageMetadata': {'promptTokenCount': 11, 'candidatesTokenCount': 7, 'thoughtsTokenCount': 2},
        }).encode('utf-8')
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'openai-test', 'GEMINI_API_KEY': 'gemini-test'}, clear=False), \
                patch('news.llm._openai_generate', side_effect=RuntimeError('failure')), \
                patch('news.llm.urlopen', return_value=http_response) as mocked_urlopen:
            _data, usage, provider, _model = generate_json('system', 'user', '{}')
        self.assertEqual(provider, 'gemini')
        self.assertEqual((usage['tokens_in'], usage['tokens_out']), (11, 9))
        self.assertFalse(usage['estimated'])
        request = mocked_urlopen.call_args.args[0]
        self.assertEqual(request.get_header('X-goog-api-key'), 'gemini-test')
        payload = json.loads(request.data.decode('utf-8'))
        self.assertEqual(payload['generationConfig']['responseMimeType'], 'application/json')
        self.assertEqual(payload['generationConfig']['thinkingConfig'], {'thinkingLevel': 'minimal'})
        self.assertEqual(payload['generationConfig']['maxOutputTokens'], 600)

    def test_openai_error_without_fallback_key_raises(self):
        env = {'OPENAI_API_KEY': 'openai-test', 'GEMINI_API_KEY': '', 'GOOGLE_API_KEY': ''}
        with patch.dict(os.environ, env, clear=False), \
                patch('news.llm._openai_generate', side_effect=RuntimeError('invalid JSON')):
            with self.assertRaises(LLMError):
                generate_json('system', 'user', '{}')

    def test_usage_is_estimated_when_provider_omits_it(self):
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'openai-test'}, clear=False), \
                patch('news.llm._openai_generate', return_value=(
                    valid_output(), {'tokens_in': 25, 'tokens_out': 8, 'estimated': True},
                )):
            _data, usage, _provider, _model = generate_json('system', 'user', '{}')
        self.assertTrue(usage['estimated'])

    def test_permanent_provider_errors_open_circuit_immediately(self):
        for status, message in ((400, 'bad request'), (401, 'unauthorized'), (403, 'forbidden'),
                                (404, 'missing'), (429, 'insufficient_quota')):
            with self.subTest(status=status):
                reset_circuit_breakers()
                error = RuntimeError(message)
                error.status_code = status
                env = {'OPENAI_API_KEY': 'openai-test', 'GEMINI_API_KEY': '', 'GOOGLE_API_KEY': ''}
                with patch.dict(os.environ, env, clear=False), \
                        patch('news.llm._openai_generate', side_effect=error) as primary:
                    with self.assertRaises(LLMError) as first:
                        generate_json('system', 'user', '{}')
                    with self.assertRaises(LLMError) as second:
                        generate_json('system', 'user', '{}')
                self.assertEqual(primary.call_count, 1)
                self.assertEqual(first.exception.calls, 1)
                self.assertEqual(second.exception.calls, 0)
                self.assertTrue(second.exception.providers_disabled)
                self.assertFalse(provider_enabled('openai'))

    def test_double_circuit_breaker_makes_only_one_attempt_per_provider(self):
        openai_error = RuntimeError('unauthorized')
        openai_error.status_code = 401
        gemini_error = RuntimeError('invalid request')
        gemini_error.status_code = 400
        env = {'OPENAI_API_KEY': 'openai-test', 'GEMINI_API_KEY': 'gemini-test'}
        with patch.dict(os.environ, env, clear=False), \
                patch('news.llm._openai_generate', side_effect=openai_error) as primary, \
                patch('news.llm._gemini_generate', side_effect=gemini_error) as fallback:
            with self.assertRaises(LLMError) as first:
                generate_json('system', 'user', '{}')
            with self.assertRaises(LLMError) as second:
                generate_json('system', 'user', '{}')
        self.assertEqual(first.exception.calls, 2)
        self.assertTrue(first.exception.providers_disabled)
        self.assertEqual(second.exception.calls, 0)
        self.assertTrue(second.exception.providers_disabled)
        primary.assert_called_once()
        fallback.assert_called_once()

    def test_three_transient_errors_open_circuit(self):
        errors = []
        for status in (500, 503, 429):
            error = RuntimeError(f'status {status}')
            error.status_code = status
            errors.append(error)
        errors.append(TimeoutError('timeout'))
        for error in errors:
            with self.subTest(error=error):
                reset_circuit_breakers()
                env = {'OPENAI_API_KEY': 'openai-test', 'GEMINI_API_KEY': '', 'GOOGLE_API_KEY': ''}
                with patch.dict(os.environ, env, clear=False), \
                        patch('news.llm._openai_generate', side_effect=error) as primary:
                    for attempt in (1, 2, 3):
                        with self.assertRaises(LLMError) as raised:
                            generate_json('system', 'user', '{}')
                        self.assertEqual(raised.exception.calls, 1)
                        self.assertEqual(raised.exception.providers_disabled, attempt == 3)
                    with self.assertRaises(LLMError) as blocked:
                        generate_json('system', 'user', '{}')
                self.assertEqual(primary.call_count, 3)
                self.assertEqual(blocked.exception.calls, 0)
                self.assertTrue(blocked.exception.providers_disabled)

    def test_non_transient_error_breaks_transient_streak(self):
        server_error = RuntimeError('server error')
        server_error.status_code = 500
        rate_limit = RuntimeError('rate limited')
        rate_limit.status_code = 429
        env = {'OPENAI_API_KEY': 'openai-test', 'GEMINI_API_KEY': '', 'GOOGLE_API_KEY': ''}
        with patch.dict(os.environ, env, clear=False), \
                patch('news.llm._openai_generate', side_effect=[
                    server_error, ValueError('invalid JSON'), server_error, rate_limit,
                ]) as primary:
            for _attempt in range(4):
                with self.assertRaises(LLMError) as raised:
                    generate_json('system', 'user', '{}')
                self.assertFalse(raised.exception.providers_disabled)
        self.assertEqual(primary.call_count, 4)
        self.assertTrue(provider_enabled('openai'))

    def test_gemini_quota_error_body_opens_circuit_immediately(self):
        error = HTTPError(
            'https://example.invalid/generate', 429, 'Too Many Requests', None,
            BytesIO(b'{"error":{"message":"insufficient_quota"}}'),
        )
        env = {'OPENAI_API_KEY': '', 'GEMINI_API_KEY': 'gemini-test', 'GOOGLE_API_KEY': ''}
        with patch.dict(os.environ, env, clear=False), \
                patch('news.llm._gemini_generate', side_effect=error) as fallback:
            with self.assertRaises(LLMError) as first:
                generate_json('system', 'user', '{}')
            with self.assertRaises(LLMError) as second:
                generate_json('system', 'user', '{}')
        self.assertEqual(first.exception.calls, 1)
        self.assertTrue(first.exception.providers_disabled)
        self.assertEqual(second.exception.calls, 0)
        self.assertEqual(fallback.call_count, 1)

    def test_open_circuit_does_not_block_healthy_fallback(self):
        error = RuntimeError('unauthorized')
        error.status_code = 401
        env = {'OPENAI_API_KEY': 'openai-test', 'GEMINI_API_KEY': 'gemini-test'}
        with patch.dict(os.environ, env, clear=False), \
                patch('news.llm._openai_generate', side_effect=error) as primary, \
                patch('news.llm._gemini_generate', side_effect=lambda *args: (
                    valid_output(), {'tokens_in': 10, 'tokens_out': 5, 'estimated': False},
                )) as fallback:
            _data, first_usage, _provider, _model = generate_json('system', 'user', '{}')
            first_calls = first_usage['calls']
            _data, second_usage, _provider, _model = generate_json('system', 'user', '{}')
            second_calls = second_usage['calls']
        self.assertEqual((first_calls, second_calls), (2, 1))
        self.assertEqual(primary.call_count, 1)
        self.assertEqual(fallback.call_count, 2)

    def test_key_values_and_key_like_fragments_are_redacted(self):
        env = {'OPENAI_API_KEY': 'sk-live-secret123', 'GEMINI_API_KEY': 'AIzaSecret123'}
        with patch.dict(os.environ, env, clear=False):
            cleaned = redact_text(
                'keys sk-live-secret123 AIzaSecret123 sk-other456 AIzaOther789'
            )
        self.assertNotIn('sk-live-secret123', cleaned)
        self.assertNotIn('AIzaSecret123', cleaned)
        self.assertNotIn('sk-other456', cleaned)
        self.assertNotIn('AIzaOther789', cleaned)
        self.assertNotRegex(cleaned, r'sk-[A-Za-z0-9]')
        self.assertNotRegex(cleaned, r'AIza[A-Za-z0-9]')


@override_settings(
    BRIEFS_ENABLED=True,
    BRIEFS_LANGUAGES='en',
    BRIEFS_MAX_CALLS_PER_DAY=1500,
    BRIEFS_TIME_BOX_SECONDS=480,
)
class BriefGeneratorTests(TestCase):
    def setUp(self):
        self.counter = 0
        self.now = timezone.now()

    def _cluster(self, count=3, language='en', thin=False):
        stories = []
        source_names = ['Reuters', 'BBC', 'AP', 'CNN', 'NPR']
        for index in range(count):
            self.counter += 1
            source = source_names[index]
            fixture = SOURCE_INPUTS[index % len(SOURCE_INPUTS)]
            title = fixture['title'] if not thin else f'Vote {self.counter}'
            excerpt = fixture['excerpt'] if not thin else ''
            story = Story.objects.create(
                source=source,
                title=title,
                excerpt=excerpt,
                url=f'https://example.com/briefs/{language}/{self.counter}',
                language=language,
                category='world',
                published=self.now,
                url_hash=f'hash-{self.counter}',
                title_fingerprint=f'fingerprint-{self.counter}',
            )
            stories.append(story)
        cluster = StoryCluster.objects.create(
            language=language,
            representative_story=stories[0],
            source_count=count,
            sources=[story.source for story in stories],
        )
        cluster.stories.set(stories)
        return cluster, stories

    def _response(self, provider='openai'):
        return (
            valid_output(),
            {'tokens_in': 100, 'tokens_out': 50, 'estimated': False, 'calls': 1},
            provider,
            'gpt-6-luna' if provider == 'openai' else 'gemini-3.1-flash-lite',
        )

    def _generate(self, **kwargs):
        with patch('news.briefs.generate.generate_json', return_value=self._response()) as mocked:
            stats = generate_briefs(**kwargs)
        return stats, mocked

    def _add_story(self, cluster, source='CNN'):
        self.counter += 1
        story = Story.objects.create(
            source=source,
            title='Officials consider implementation questions following the latest council decision',
            excerpt=(
                'The outlet examines practical questions about neighborhood transport, affordable '
                'housing and the timetable while officials prepare for another meeting.'
            ),
            url=f'https://example.com/briefs/en/{self.counter}',
            language='en',
            category='world',
            published=self.now,
            url_hash=f'hash-{self.counter}',
            title_fingerprint=f'fingerprint-{self.counter}',
        )
        cluster.stories.add(story)
        cluster.source_count = cluster.stories.values('source').distinct().count()
        cluster.sources = list(cluster.stories.values_list('source', flat=True))
        cluster.save(update_fields=['source_count', 'sources'])
        return story

    def test_source_gate_and_successful_generation(self):
        self._cluster(1)
        self._cluster(2)
        self._cluster(3)
        stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(stats['ok'], 1)
        brief = StoryBrief.objects.get()
        self.assertEqual(brief.status, 'ok')
        self.assertEqual(brief.source_count, 3)
        self.assertEqual(brief.generated_source_count, 3)
        self.assertEqual(brief.story_links.count(), 3)
        self.assertTrue(brief.is_indexable)
        self.assertEqual((brief.tokens_in, brief.tokens_out), (100, 50))
        self.assertEqual((brief.provider, brief.model), ('openai', 'gpt-6-luna'))
        self.assertEqual(brief.prompt_version, 'v2')

    def test_language_gate(self):
        self._cluster(3, language='es')
        stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 0)
        self.assertEqual(StoryBrief.objects.count(), 0)
        self.assertEqual(stats['calls'], 0)

    def test_same_representative_hash_reuses_brief(self):
        cluster, stories = self._cluster(3)
        _stats, first = self._generate()
        brief_id = StoryBrief.objects.get().pk
        cluster.delete()
        replacement = StoryCluster.objects.create(
            language='en', representative_story=stories[0], source_count=3,
            sources=[story.source for story in stories],
        )
        replacement.stories.set(stories)
        _stats, second = self._generate()
        self.assertEqual(second.call_count, 0)
        self.assertEqual(StoryBrief.objects.get().pk, brief_id)
        self.assertEqual(first.call_count, 1)

    def test_jaccard_at_least_half_reuses_brief(self):
        cluster, stories = self._cluster(3)
        self._generate()
        brief_id = StoryBrief.objects.get().pk
        cluster.delete()
        new_story = Story.objects.create(
            source='CNN', title='A separate account examines the same developing situation',
            excerpt='Additional reporting considers implementation, community reaction and unresolved questions.',
            url='https://example.com/briefs/en/jaccard-new', language='en', category='world',
            published=self.now, url_hash='jaccard-new', title_fingerprint='jaccard-new',
        )
        replacement = StoryCluster.objects.create(
            language='en', representative_story=new_story, source_count=3,
            sources=['Reuters', 'BBC', 'CNN'],
        )
        replacement.stories.set([stories[0], stories[1], new_story])
        _stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 0)
        self.assertEqual(StoryBrief.objects.count(), 1)
        self.assertEqual(StoryBrief.objects.get().pk, brief_id)

    def test_growth_of_two_regenerates(self):
        cluster, _stories = self._cluster(3)
        self._generate()
        brief = StoryBrief.objects.get()
        self._add_story(cluster, 'CNN')
        self._add_story(cluster, 'NPR')
        stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 1)
        self.assertNotIn('Previous attempt', mocked.call_args.args[1])
        brief.refresh_from_db()
        self.assertEqual(brief.regen_count, 1)
        self.assertEqual(brief.generated_source_count, 5)
        self.assertEqual(brief.source_count, 5)
        self.assertEqual(stats['ok'], 1)

    def test_failed_regen_preserves_good_brief(self):
        cluster, _stories = self._cluster(3)
        self._generate()
        brief = StoryBrief.objects.get()
        preserved = {
            field: getattr(brief, field)
            for field in (
                'status', 'headline', 'summary', 'differences', 'unclear', 'slug',
                'quality', 'is_indexable', 'provider', 'model', 'tokens_in',
                'tokens_out', 'generated_at', 'generated_source_count', 'next_attempt_at',
            )
        }
        self._add_story(cluster, 'CNN')
        self._add_story(cluster, 'NPR')
        with patch('news.briefs.generate.generate_json', side_effect=LLMError(
            'regen failed with sk-secret456', calls=2,
        )):
            stats = generate_briefs()
        brief.refresh_from_db()
        self.assertEqual(stats['failed'], 1)
        self.assertEqual(stats['calls'], 2)
        for field, value in preserved.items():
            self.assertEqual(getattr(brief, field), value, field)
        self.assertEqual(brief.attempts, 2)
        self.assertEqual(brief.regen_count, 1)
        self.assertEqual(brief.source_count, 5)
        self.assertNotIn('sk-secret456', brief.last_error)
        self.assertEqual(BriefUsage.objects.get(day=timezone.now().date()).calls, 3)

    def test_rejected_regen_preserves_good_brief(self):
        cluster, _stories = self._cluster(3)
        self._generate()
        brief = StoryBrief.objects.get()
        old_summary = brief.summary
        old_quality = brief.quality
        old_headline = brief.headline
        self._add_story(cluster, 'CNN')
        self._add_story(cluster, 'NPR')
        data = valid_output()
        data['summary'] += ' City council approves housing plan after lengthy public.'
        with self.assertLogs('news.briefs.generate', level='WARNING') as logs:
            with patch('news.briefs.generate.generate_json', return_value=(
                data, {'tokens_in': 10, 'tokens_out': 5, 'calls': 2}, 'gemini', 'gemini-3.1-flash-lite',
            )):
                stats = generate_briefs()
        brief.refresh_from_db()
        self.assertEqual(len(logs.output), 1)
        self.assertIn('brief_rejected ', logs.output[0])
        self.assertEqual(stats['rejected'], 1)
        self.assertEqual(stats['calls'], 2)
        self.assertEqual(brief.status, 'ok')
        self.assertEqual(brief.summary, old_summary)
        self.assertEqual(brief.quality, old_quality)
        self.assertEqual(brief.headline, old_headline)
        self.assertNotIn('rejected_draft', brief.quality)
        self.assertTrue(brief.is_indexable)
        self.assertEqual(brief.generated_source_count, 3)
        self.assertEqual(brief.regen_count, 1)
        self.assertIn('copied_shingle', brief.last_error)

    def test_regen_cap_is_respected(self):
        cluster, _stories = self._cluster(3)
        self._generate()
        brief = StoryBrief.objects.get()
        brief.regen_count = 2
        brief.save(update_fields=['regen_count'])
        self._add_story(cluster, 'CNN')
        self._add_story(cluster, 'NPR')
        _stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 0)
        brief.refresh_from_db()
        self.assertEqual(brief.regen_count, 2)
        self.assertEqual(brief.source_count, 5)

    def test_merge_adds_sources_without_ai_call(self):
        cluster, _stories = self._cluster(3)
        self._generate()
        brief = StoryBrief.objects.get()
        self._add_story(cluster, 'CNN')
        _stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 0)
        brief.refresh_from_db()
        self.assertEqual(brief.source_count, 4)
        self.assertEqual(len(brief.sources), 4)
        self.assertEqual(brief.story_links.count(), 4)
        self.assertEqual(brief.generated_source_count, 3)

    def test_thin_input_is_skipped(self):
        self._cluster(3, thin=True)
        _stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 0)
        self.assertFalse(StoryBrief.objects.exists())

    def test_invalid_json_marks_failed_and_schedules_retry(self):
        self._cluster(3)
        env = {'OPENAI_API_KEY': 'openai-test', 'GEMINI_API_KEY': '', 'GOOGLE_API_KEY': ''}
        with patch.dict(os.environ, env, clear=False), \
                patch('news.llm._openai_generate', side_effect=json.JSONDecodeError('invalid', 'x', 0)):
            with self.assertLogs('news.briefs.generate', level='ERROR') as logs:
                generate_briefs()
        self.assertIn('OpenAI: invalid', '\n'.join(logs.output))
        brief = StoryBrief.objects.get()
        self.assertEqual(brief.status, 'failed')
        self.assertEqual(brief.attempts, 1)
        self.assertIsNotNone(brief.next_attempt_at)
        self.assertGreater(brief.next_attempt_at, timezone.now())

    def test_gemini_provider_is_recorded(self):
        self._cluster(3)
        with patch('news.briefs.generate.generate_json', return_value=self._response('gemini')):
            stats = generate_briefs()
        brief = StoryBrief.objects.get()
        self.assertEqual(brief.provider, 'gemini')
        self.assertEqual(brief.model, 'gemini-3.1-flash-lite')
        self.assertEqual(stats['provider_fallback'], 1)

    @override_settings(BRIEFS_MAX_CALLS_PER_RUN=12, BRIEFS_MAX_CALLS_PER_DAY=12)
    def test_fallback_requests_count_toward_run_and_daily_caps(self):
        for _index in range(6):
            self._cluster(3)
        env = {'OPENAI_API_KEY': 'openai-test', 'GEMINI_API_KEY': 'gemini-test'}
        with patch.dict(os.environ, env, clear=False), \
                patch('news.llm._openai_generate', side_effect=RuntimeError('invalid JSON')) as primary, \
                patch('news.llm._gemini_generate', side_effect=lambda *args: (
                    valid_output(), {'tokens_in': 10, 'tokens_out': 5, 'estimated': False},
                )) as fallback:
            stats = generate_briefs()
        self.assertEqual(primary.call_count, 6)
        self.assertEqual(fallback.call_count, 6)
        self.assertEqual(stats['calls'], 12)
        self.assertEqual(stats['ok'], 6)
        self.assertEqual((stats['tokens_in'], stats['tokens_out']), (60, 30))
        usage = BriefUsage.objects.get(day=timezone.now().date())
        self.assertEqual(usage.calls, 12)
        self.assertEqual((usage.tokens_in, usage.tokens_out), (60, 30))
        self.assertEqual(StoryBrief.objects.filter(status='ok', attempts=1).count(), 6)

    @override_settings(BRIEFS_MAX_CALLS_PER_RUN=1)
    def test_less_than_two_request_budget_leaves_pending_without_attempt(self):
        self._cluster(3)
        stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 0)
        self.assertEqual(stats['calls'], 0)
        brief = StoryBrief.objects.get()
        self.assertEqual(brief.status, 'pending')
        self.assertEqual(brief.attempts, 0)
        self.assertFalse(BriefUsage.objects.exists())

    def test_openai_failure_without_fallback_is_retried_later(self):
        self._cluster(3)
        env = {'OPENAI_API_KEY': 'openai-test', 'GEMINI_API_KEY': '', 'GOOGLE_API_KEY': ''}
        with patch.dict(os.environ, env, clear=False), \
                patch('news.llm._openai_generate', side_effect=RuntimeError('temporary failure')) as primary:
            generate_briefs()
            brief = StoryBrief.objects.get()
            self.assertEqual(brief.status, 'failed')
            self.assertEqual(brief.attempts, 1)
            StoryBrief.objects.filter(pk=brief.pk).update(next_attempt_at=timezone.now() - timedelta(minutes=1))
            generate_briefs()
            generate_briefs()
        self.assertEqual(primary.call_count, 2)
        brief.refresh_from_db()
        self.assertEqual(brief.attempts, 2)
        self.assertIsNone(brief.next_attempt_at)

    @override_settings(BRIEFS_MAX_CALLS_PER_RUN=4)
    def test_open_circuits_leave_later_briefs_pending_without_attempts(self):
        for _index in range(3):
            self._cluster(3)
        error = RuntimeError('unauthorized')
        error.status_code = 401
        env = {'OPENAI_API_KEY': 'openai-test', 'GEMINI_API_KEY': '', 'GOOGLE_API_KEY': ''}
        with patch.dict(os.environ, env, clear=False), \
                patch('news.llm._openai_generate', side_effect=error) as primary:
            stats = generate_briefs()
        self.assertGreaterEqual(primary.call_count, 1)
        self.assertLessEqual(primary.call_count, 2)
        self.assertEqual(stats['calls'], primary.call_count)
        untouched = StoryBrief.objects.order_by('id').last()
        self.assertEqual(untouched.status, 'pending')
        self.assertEqual(untouched.attempts, 0)
        self.assertEqual(BriefUsage.objects.get(day=timezone.now().date()).calls, primary.call_count)

    def test_initial_attempt_plus_one_retry_stops_retries(self):
        self._cluster(3)
        with patch('news.briefs.generate.generate_json', side_effect=LLMError('failure')):
            generate_briefs()
        brief = StoryBrief.objects.get()
        StoryBrief.objects.filter(pk=brief.pk).update(attempts=2, next_attempt_at=timezone.now() - timedelta(minutes=1))
        with patch('news.briefs.generate.generate_json') as mocked:
            generate_briefs()
        self.assertEqual(mocked.call_count, 0)
        brief.refresh_from_db()
        self.assertEqual(brief.attempts, 2)

    @override_settings(BRIEFS_MAX_CALLS_PER_RUN=2)
    def test_per_run_cap_leaves_leftovers_pending(self):
        self._cluster(3)
        self._cluster(3)
        stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(stats['calls'], 1)
        self.assertEqual(StoryBrief.objects.filter(status='ok').count(), 1)
        self.assertEqual(StoryBrief.objects.filter(status='pending').count(), 1)

    @override_settings(BRIEFS_MAX_CALLS_PER_DAY=1)
    def test_daily_cap_leaves_leftovers_pending(self):
        BriefUsage.objects.create(day=timezone.now().date(), calls=1)
        self._cluster(3)
        _stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 0)
        self.assertEqual(StoryBrief.objects.filter(status='pending').count(), 1)

    def test_time_box_stops_calls_and_leaves_pending(self):
        self._cluster(3)
        self._cluster(3)
        stats, mocked = self._generate(time_box=0)
        self.assertEqual(mocked.call_count, 0)
        self.assertEqual(stats['calls'], 0)
        self.assertEqual(StoryBrief.objects.filter(status='pending').count(), 2)

    @override_settings(BRIEFS_ENABLED=False)
    def test_disabled_generator_makes_no_ai_calls(self):
        self._cluster(3)
        _stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 0)
        self.assertFalse(StoryBrief.objects.exists())

    def test_sources_snapshot_never_contains_excerpt(self):
        self._cluster(3)
        self._generate()
        brief = StoryBrief.objects.get()
        serialized = json.dumps(brief.sources)
        for source in SOURCE_INPUTS:
            self.assertNotIn(source['excerpt'], serialized)
        for snapshot in brief.sources:
            self.assertEqual(
                set(snapshot),
                {'source', 'bias_label', 'title', 'url', 'published', 'url_hash'},
            )

    def test_dry_run_prints_estimates_and_makes_no_network_or_writes(self):
        self._cluster(3)
        output = StringIO()
        with patch('news.briefs.generate.generate_json') as mocked:
            call_command('generate_briefs', '--dry-run', stdout=output)
        self.assertEqual(mocked.call_count, 0)
        self.assertFalse(StoryBrief.objects.exists())
        text = output.getvalue()
        self.assertIn('planned_calls=1', text)
        self.assertIn('estimated_input_tokens=', text)
        self.assertIn('briefs: ok=0', text)

    def test_dry_run_with_two_new_clusters_plans_both(self):
        self._cluster(3)
        self._cluster(3)
        output = StringIO()
        with patch('news.briefs.generate.generate_json') as mocked:
            call_command('generate_briefs', '--dry-run', stdout=output)
        self.assertEqual(mocked.call_count, 0)
        self.assertIn('planned_calls=2', output.getvalue())
        self.assertFalse(StoryBrief.objects.exists())
        self.assertFalse(BriefUsage.objects.exists())

    def test_dry_run_with_existing_and_new_cluster(self):
        self._cluster(3)
        self._generate()
        self._cluster(3)
        output = StringIO()
        with patch('news.briefs.generate.generate_json') as mocked:
            call_command('generate_briefs', '--dry-run', stdout=output)
        self.assertEqual(mocked.call_count, 0)
        self.assertIn('planned_calls=1', output.getvalue())
        self.assertEqual(StoryBrief.objects.count(), 1)
        self.assertEqual(StoryBrief.objects.get().status, 'ok')

    def test_command_exception_does_not_escape_or_log_keys(self):
        output = StringIO()
        with self.assertLogs('news.management.commands.generate_briefs', level='ERROR') as logs:
            with patch(
                'news.management.commands.generate_briefs.generate_briefs',
                side_effect=RuntimeError('boom sk-secret456 AIzaSecret789'),
            ):
                call_command('generate_briefs', stdout=output)
        self.assertIn('briefs: ok=0 failed=0 rejected=0', output.getvalue())
        logged = '\n'.join(logs.output)
        self.assertNotIn('sk-secret456', logged)
        self.assertNotIn('AIzaSecret789', logged)

    def test_dry_run_does_not_merge_sources_or_links_for_existing_brief(self):
        cluster, _stories = self._cluster(3)
        self._generate()
        brief = StoryBrief.objects.get()
        original_updated_at = brief.updated_at
        self._add_story(cluster, 'CNN')
        output = StringIO()
        with patch('news.briefs.generate.generate_json') as mocked:
            call_command('generate_briefs', '--dry-run', stdout=output)
        self.assertEqual(mocked.call_count, 0)
        brief.refresh_from_db()
        self.assertEqual(brief.source_count, 3)
        self.assertEqual(len(brief.sources), 3)
        self.assertEqual(brief.story_links.count(), 3)
        self.assertEqual(brief.updated_at, original_updated_at)

    def test_rejected_copied_output_is_not_stored_on_brief(self):
        self._cluster(3)
        data = valid_output()
        copied_phrase = 'City council approves housing plan after lengthy public'
        data['summary'] += f'\n\n{copied_phrase}.\nsk-secret456'
        with self.assertLogs('news.briefs.generate', level='WARNING') as logs:
            with patch('news.briefs.generate.generate_json', return_value=(
                data, {'tokens_in': 10, 'tokens_out': 5, 'estimated': False}, 'openai', 'gpt-6-luna',
            )):
                stats = generate_briefs()
        brief = StoryBrief.objects.get()
        self.assertEqual(stats['rejected'], 1)
        self.assertEqual(brief.status, 'rejected')
        self.assertEqual(brief.headline, '')
        self.assertEqual(brief.summary, '')
        self.assertEqual(brief.differences, [])
        self.assertEqual(brief.unclear, '')
        self.assertIn('copied_shingle', brief.quality['reasons'])
        self.assertTrue(brief.quality['flags']['copied_shingles'])
        self.assertIn(copied_phrase, brief.quality['rejected_draft']['summary'])
        self.assertEqual(brief.quality['rejected_draft']['headline'], data['headline'])
        self.assertEqual(brief.quality['rejected_draft']['differences'], data['differences'])

        self.assertEqual(len(logs.output), 1)
        logged = logs.output[0]
        self.assertIn('brief_rejected ', logged)
        self.assertIn(data['headline'], logged)
        self.assertIn(copied_phrase.casefold(), logged)
        self.assertNotIn('sk-secret456', logged)
        self.assertIn('[redacted]', logged)
        payload = json.loads(logged.split('brief_rejected ', 1)[1])
        self.assertEqual(payload['headline'], data['headline'])
        self.assertNotIn('\n', payload['summary'])
        self.assertNotIn('sk-secret456', payload['summary'])
        self.assertIn('[redacted]', payload['summary'])
        self.assertIn(
            copied_phrase.casefold(),
            payload['flags']['copied_shingles'],
        )

    def test_rejected_retry_prompt_contains_stored_quality_feedback(self):
        self._cluster(3)
        rejected = valid_output()
        rejected['unclear'] = 'Zelensky responded.'
        rejected_response = (
            rejected,
            {'tokens_in': 10, 'tokens_out': 5, 'estimated': False, 'calls': 1},
            'openai',
            'gpt-6-luna',
        )
        with self.assertLogs('news.briefs.generate', level='WARNING'):
            with patch('news.briefs.generate.generate_json', return_value=rejected_response) as first:
                generate_briefs()
        first_prompt = first.call_args.args[1]
        self.assertNotIn('Previous attempt', first_prompt)

        brief = StoryBrief.objects.get()
        self.assertEqual(brief.status, 'rejected')
        self.assertIn('Zelensky', brief.quality['flags']['ungrounded_names'])
        StoryBrief.objects.filter(pk=brief.pk).update(
            next_attempt_at=timezone.now() - timedelta(minutes=1),
        )
        with patch('news.briefs.generate.generate_json', return_value=self._response()) as second:
            generate_briefs()
        second_prompt = second.call_args.args[1]
        self.assertIn('Previous attempt was rejected by automatic checks.', second_prompt)
        self.assertIn('Rejection reasons: ungrounded_names', second_prompt)
        self.assertIn('Flagged names: Zelensky', second_prompt)
        self.assertNotIn('rejected_draft', second_prompt)
        self.assertNotIn(rejected['headline'], second_prompt)
        self.assertNotIn(rejected['summary'], second_prompt)
        brief.refresh_from_db()
        self.assertEqual(brief.status, 'ok')

    def test_llm_error_retry_prompt_has_no_rejection_feedback(self):
        self._cluster(3)
        with self.assertLogs('news.briefs.generate', level='ERROR'):
            with patch('news.briefs.generate.generate_json', side_effect=LLMError('failure')):
                generate_briefs()
        brief = StoryBrief.objects.get()
        self.assertEqual(brief.quality['reasons'], ['llm_error'])
        self.assertNotIn('rejected_draft', brief.quality)
        StoryBrief.objects.filter(pk=brief.pk).update(
            next_attempt_at=timezone.now() - timedelta(minutes=1),
        )
        with patch('news.briefs.generate.generate_json', return_value=self._response()) as retry:
            generate_briefs()
        self.assertEqual(retry.call_count, 1)
        self.assertNotIn('Previous attempt', retry.call_args.args[1])

    def test_retry_window_rollover_resets_sparse_attempt_count(self):
        self._cluster(3)
        with patch('news.briefs.generate.generate_json', side_effect=LLMError('failure')):
            generate_briefs()
        brief = StoryBrief.objects.get()
        StoryBrief.objects.filter(pk=brief.pk).update(
            generated_at=timezone.now() - timedelta(hours=25),
            next_attempt_at=timezone.now() - timedelta(minutes=1),
        )
        _stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 1)
        brief.refresh_from_db()
        self.assertEqual(brief.status, 'ok')
        self.assertEqual(brief.attempts, 1)

    @override_settings(BRIEFS_MAX_CALLS_PER_DAY=3)
    def test_daily_cap_leaves_new_brief_pending_when_retry_uses_budget(self):
        self._cluster(3)
        with patch('news.briefs.generate.generate_json', side_effect=LLMError('failure')):
            generate_briefs()
        retry = StoryBrief.objects.get()
        StoryBrief.objects.filter(pk=retry.pk).update(
            attempts=0,
            generated_at=timezone.now() - timedelta(days=1),
            next_attempt_at=timezone.now() - timedelta(minutes=1),
        )
        BriefUsage.objects.all().update(day=(timezone.now() - timedelta(days=1)).date())
        BriefUsage.objects.create(day=timezone.now().date(), calls=1)
        self._cluster(3)
        stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(stats['calls'], 1)
        retry.refresh_from_db()
        self.assertEqual(retry.attempts, 1)
        self.assertEqual(retry.status, 'ok')
        self.assertEqual(StoryBrief.objects.filter(status='pending').count(), 1)

    def test_cross_midnight_does_not_reset_rolling_attempt_cap(self):
        self._cluster(3)
        fixed_now = timezone.now().replace(hour=0, minute=30, second=0, microsecond=0)
        previous_day = fixed_now.replace(hour=0, minute=0) - timedelta(minutes=5)
        with patch('news.briefs.generate.timezone.now', return_value=fixed_now):
            with patch('news.briefs.generate.generate_json', side_effect=LLMError('failure')):
                generate_briefs()
            brief = StoryBrief.objects.get()
            StoryBrief.objects.filter(pk=brief.pk).update(
                attempts=1,
                generated_at=previous_day,
                next_attempt_at=fixed_now - timedelta(minutes=1),
            )
            with patch('news.briefs.generate.generate_json', side_effect=LLMError('failure')) as retry_attempt:
                generate_briefs()
            self.assertEqual(retry_attempt.call_count, 1)
            StoryBrief.objects.filter(pk=brief.pk).update(next_attempt_at=fixed_now - timedelta(minutes=1))
            with patch('news.briefs.generate.generate_json') as blocked_attempt:
                generate_briefs()
            self.assertEqual(blocked_attempt.call_count, 0)
        brief.refresh_from_db()
        self.assertEqual(brief.attempts, 2)

    def test_time_box_stops_later_batches(self):
        for _index in range(5):
            self._cluster(3)
        ticks = iter([0.0, 0.0, 0.05, 0.06, 0.07, 0.08, 1.0])
        with patch('news.briefs.generate.time.monotonic', side_effect=lambda: next(ticks)):
            stats, mocked = self._generate(time_box=0.5)
        self.assertEqual(mocked.call_count, 4)
        self.assertEqual(stats['calls'], 4)
        self.assertEqual(StoryBrief.objects.filter(status='pending').count(), 1)

    def test_overlapping_clusters_are_coalesced_before_regeneration(self):
        original, stories = self._cluster(3)
        self._generate()
        new_stories = []
        for source in ('CNN', 'NPR'):
            self.counter += 1
            story = Story.objects.create(
                source=source,
                title=f'{source} examines another aspect of the developing council decision',
                excerpt='Additional reporting considers implementation, transport and unresolved funding questions.',
                url=f'https://example.com/briefs/en/{self.counter}', language='en', category='world',
                published=self.now, url_hash=f'hash-{self.counter}',
                title_fingerprint=f'fingerprint-{self.counter}',
            )
            new_stories.append(story)
        first = StoryCluster.objects.create(
            language='en', representative_story=stories[0], source_count=4,
            sources=['Reuters', 'BBC', 'AP', 'CNN'],
        )
        first.stories.set([*stories, new_stories[0]])
        second = StoryCluster.objects.create(
            language='en', representative_story=stories[0], source_count=5,
            sources=['Reuters', 'BBC', 'AP', 'CNN', 'NPR'],
        )
        second.stories.set([*stories, *new_stories])
        self.assertEqual(StoryCluster.objects.count(), 3)
        _stats, mocked = self._generate()
        self.assertEqual(mocked.call_count, 1)
        prompt = mocked.call_args.args[1]
        self.assertIn(new_stories[0].title, prompt)
        self.assertIn(new_stories[1].title, prompt)
        brief = StoryBrief.objects.get()
        self.assertEqual(brief.regen_count, 1)
        self.assertEqual(brief.generated_source_count, 5)
        self.assertEqual(brief.source_count, 5)
        self.assertEqual(original.stories.count(), 3)

    def test_quality_exception_marks_only_that_brief_failed(self):
        self._cluster(3)
        with patch('news.briefs.generate.generate_json', return_value=self._response()), \
                patch('news.briefs.generate.check_quality', side_effect=RuntimeError('bad quality input')):
            stats = generate_briefs()
        brief = StoryBrief.objects.get()
        self.assertEqual(stats['failed'], 1)
        self.assertEqual(brief.status, 'failed')
        self.assertEqual(brief.attempts, 1)

    def test_retention_deletes_only_expired_rows(self):
        now = timezone.now()
        old_ok = StoryBrief.objects.create(language='en', status='ok', first_seen=now - timedelta(days=181))
        recent_ok = StoryBrief.objects.create(language='en', status='ok', first_seen=now - timedelta(days=20))
        old_failed = StoryBrief.objects.create(language='en', status='failed', first_seen=now - timedelta(days=8))
        old_pending = StoryBrief.objects.create(language='en', status='pending', first_seen=now - timedelta(days=8))
        recent_rejected = StoryBrief.objects.create(language='en', status='rejected', first_seen=now - timedelta(days=2))
        apply_retention(now)
        remaining = set(StoryBrief.objects.values_list('pk', flat=True))
        self.assertEqual(remaining, {recent_ok.pk, recent_rejected.pk})
        self.assertNotIn(old_ok.pk, remaining)
        self.assertNotIn(old_failed.pk, remaining)
        self.assertNotIn(old_pending.pk, remaining)


class BriefPublicPageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.brief = self._make_brief()

    def tearDown(self):
        cache.clear()

    def _make_brief(self, **overrides):
        now = timezone.now()
        values = {
            'language': 'en',
            'slug': 'outlets-compare-housing-coverage',
            'headline': 'Outlets compare housing coverage',
            'summary': 'The first paragraph explains the decision.\n\nThe second paragraph adds context.',
            'differences': [
                'Reuters focuses on the decision.',
                'BBC highlights community reaction.',
                'AP examines unresolved details.',
            ],
            'unclear': 'The final timetable remains unclear.',
            'category': 'world',
            'sources': [
                {
                    'source': source,
                    'bias_label': 'Center',
                    'title': f'{source} housing report',
                    'url': f'https://example.com/{source.lower()}/housing',
                    'published': now.isoformat(),
                    'url_hash': f'{source.lower()}-hash',
                }
                for source in ('Reuters', 'BBC', 'AP')
            ],
            'source_count': 3,
            'first_seen': now,
            'generated_at': now,
            'status': 'ok',
            'quality': {'ok': True, 'reasons': [], 'scores': {}},
            'is_indexable': True,
        }
        values.update(overrides)
        return StoryBrief.objects.create(**values)

    def _link_brief_to_cluster(self):
        stories = []
        for index, source in enumerate(('Reuters', 'BBC', 'AP')):
            story = Story.objects.create(
                source=source,
                title=f'{source} covers the housing decision',
                excerpt='Reporting about the housing decision and its effects.',
                url=f'https://example.com/public-brief/{self.brief.pk}/{index}',
                language='en',
                category='world',
                published=timezone.now(),
                url_hash=f'public-{self.brief.pk}-{index}',
                title_fingerprint=f'public-fp-{self.brief.pk}-{index}',
            )
            stories.append(story)
        cluster = StoryCluster.objects.create(
            language='en',
            representative_story=stories[0],
            source_count=3,
            sources=['Reuters', 'BBC', 'AP'],
        )
        cluster.stories.set(stories)
        StoryBriefLink.objects.create(
            brief=self.brief,
            url_hash=stories[0].url_hash,
            story_id=stories[0].id,
        )

    def test_url_and_public_brief_content(self):
        url = reverse('brief_detail', kwargs={
            'brief_id': self.brief.pk,
            'slug': self.brief.slug,
        })
        self.assertEqual(url, self.brief.get_absolute_url())
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'brief_detail.html')
        self.assertContains(response, self.brief.headline)
        self.assertContains(response, 'The first paragraph explains the decision.')
        self.assertContains(response, 'How coverage differs')
        self.assertContains(response, 'The final timetable remains unclear.')
        self.assertContains(response, 'Reuters housing report')
        self.assertContains(response, 'https://example.com/reuters/housing')
        self.assertContains(
            response,
            f'<link rel="canonical" href="https://24hourwire.news{url}">',
            html=True,
        )
        self.assertContains(response, '<meta name="robots" content="index, follow">', html=True)
        self.assertEqual(response['Cache-Control'], 'private, no-cache')

    def test_brief_language_controls_english_and_spanish_chrome(self):
        response = self.client.get(self.brief.get_absolute_url() + '?lang=es')
        self.assertContains(response, '<html lang="en"', html=False)
        self.assertContains(response, 'How coverage differs')

        spanish = self._make_brief(
            language='es',
            slug='resumen-de-vivienda',
            headline='Las fuentes comparan la cobertura',
        )
        response = self.client.get(spanish.get_absolute_url() + '?lang=en')
        self.assertContains(response, '<html lang="es"', html=False)
        self.assertContains(response, 'Cómo difiere la cobertura')
        self.assertContains(response, 'Fuentes')
        self.assertContains(response, 'Volver a las últimas noticias')
        self.assertContains(response, 'Compartir Historia')

    def test_wrong_slug_redirects_to_canonical_url(self):
        response = self.client.get(f'/brief/{self.brief.pk}/outdated-slug/')
        self.assertRedirects(
            response,
            self.brief.get_absolute_url(),
            status_code=301,
            target_status_code=200,
        )

    def test_unpublished_or_low_quality_briefs_return_404(self):
        cases = (
            {'status': 'pending'},
            {'status': 'failed'},
            {'status': 'rejected'},
            {'quality': {'ok': False}},
            {'quality': {}},
            {'is_indexable': False},
            {'slug': ''},
            {'headline': ''},
            {'summary': ''},
        )
        for index, overrides in enumerate(cases):
            with self.subTest(overrides=overrides):
                values = {'slug': f'hidden-{index}', **overrides}
                brief = self._make_brief(**values)
                response = self.client.get(f'/brief/{brief.pk}/hidden-{index}/')
                self.assertEqual(response.status_code, 404)

    @override_settings(BRIEFS_ENABLED=False)
    def test_feature_flag_disables_detail_and_sitemap(self):
        response = self.client.get(self.brief.get_absolute_url())
        self.assertEqual(response.status_code, 404)
        response = self.client.get(reverse('sitemap'))
        self.assertNotContains(
            response,
            f'https://24hourwire.news{self.brief.get_absolute_url()}',
        )

    def test_sitemap_contains_only_public_briefs(self):
        hidden = self._make_brief(
            slug='rejected-brief',
            status='rejected',
            quality={'ok': False},
            is_indexable=False,
        )
        response = self.client.get(reverse('sitemap'))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(f'https://24hourwire.news{self.brief.get_absolute_url()}', content)
        self.assertNotIn(f'https://24hourwire.news{hidden.get_absolute_url()}', content)
        self.assertIn(self.brief.updated_at.strftime('%Y-%m-%d'), content)

    def test_most_covered_links_only_to_public_briefs(self):
        self._link_brief_to_cluster()
        response = self.client.get('/?lang=en&sources=all')
        self.assertContains(response, self.brief.get_absolute_url())
        self.assertContains(response, 'Read the brief')

        self.brief.is_indexable = False
        self.brief.save(update_fields=['is_indexable'])
        cache.clear()
        response = self.client.get('/?lang=en&sources=all')
        self.assertNotContains(response, self.brief.get_absolute_url())

    @override_settings(BRIEFS_ENABLED=False)
    def test_feature_flag_removes_most_covered_link(self):
        self._link_brief_to_cluster()
        response = self.client.get('/?lang=en&sources=all')
        self.assertNotContains(response, self.brief.get_absolute_url())

    def test_generated_and_source_html_is_escaped(self):
        self.brief.summary = '<script>alert("summary")</script>'
        sources = self.brief.sources
        sources[0]['title'] = '<img src=x onerror=alert("source")>'
        self.brief.sources = sources
        self.brief.save(update_fields=['summary', 'sources'])
        response = self.client.get(self.brief.get_absolute_url())
        self.assertNotContains(response, '<script>alert("summary")</script>')
        self.assertNotContains(response, '<img src=x onerror=alert("source")>')
        self.assertContains(response, '&lt;script&gt;')
        self.assertContains(response, '&lt;img src=x')

    def test_logged_in_account_details_are_not_cached_for_anonymous_users(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_user(
            username='brief-cache-user',
            password='test-password',
        )
        self.client.force_login(user)
        response = self.client.get(self.brief.get_absolute_url())
        self.assertContains(response, user.username)
        self.client.logout()
        response = self.client.get(self.brief.get_absolute_url())
        self.assertNotContains(response, user.username)
