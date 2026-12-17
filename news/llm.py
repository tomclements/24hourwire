"""Small provider-neutral JSON client used by the brief generator."""

import json
import logging
import os
import re
import threading
import time
from urllib.parse import quote
from urllib.request import Request, urlopen


DEFAULT_OPENAI_MODEL = 'gpt-6-luna'
DEFAULT_GEMINI_MODEL = 'gemini-3.1-flash-lite'
DEFAULT_OPENAI_REASONING_EFFORT = 'none'
OPENAI_MIN_COMPLETION_TOKENS = 1500
TRANSIENT_ERROR_THRESHOLD = 3
PROVIDERS = ('openai', 'gemini')

logger = logging.getLogger(__name__)
_CIRCUIT_LOCK = threading.Lock()
_CIRCUIT_STATE = {
    provider: {'disabled': False, 'consecutive_errors': 0}
    for provider in PROVIDERS
}
KEY_PATTERNS = (
    re.compile(r'\bsk-[A-Za-z0-9][A-Za-z0-9_-]{2,}'),
    re.compile(r'\bAIza[A-Za-z0-9_-]{3,}'),
)


class LLMError(RuntimeError):
    """Raised when neither provider returns a valid JSON object."""

    def __init__(self, message, calls=1, providers_disabled=False, usage=None):
        super().__init__(message)
        self.calls = calls
        self.providers_disabled = providers_disabled
        self.usage = usage or {
            'tokens_in': 0,
            'tokens_out': 0,
            'prompt_tokens': 0,
            'completion_tokens': 0,
            'estimated': False,
            'calls': calls,
        }


def reset_circuit_breakers():
    """Reset provider health at the start of each generator run."""
    with _CIRCUIT_LOCK:
        for state in _CIRCUIT_STATE.values():
            state['disabled'] = False
            state['consecutive_errors'] = 0


def provider_enabled(provider):
    with _CIRCUIT_LOCK:
        return not _CIRCUIT_STATE[provider]['disabled']


def providers_disabled():
    """Return whether every configured provider is disabled for this run."""
    configured = []
    if os.environ.get('OPENAI_API_KEY'):
        configured.append('openai')
    if os.environ.get('GEMINI_API_KEY') or os.environ.get('GOOGLE_API_KEY'):
        configured.append('gemini')
    with _CIRCUIT_LOCK:
        if not configured:
            return all(_CIRCUIT_STATE[provider]['disabled'] for provider in PROVIDERS)
        return all(_CIRCUIT_STATE[provider]['disabled'] for provider in configured)


def _status_code(exc):
    for obj in (exc, getattr(exc, 'response', None)):
        if obj is None:
            continue
        for name in ('status_code', 'status', 'code'):
            value = getattr(obj, name, None)
            if value is not None:
                try:
                    return int(value)
                except (TypeError, ValueError):
                    pass
    return None


def _is_timeout(exc):
    if isinstance(exc, TimeoutError) or 'timeout' in exc.__class__.__name__.lower():
        return True
    reason = getattr(exc, 'reason', None)
    return bool(reason and (isinstance(reason, TimeoutError) or 'timeout' in reason.__class__.__name__.lower()))


def _record_success(provider):
    with _CIRCUIT_LOCK:
        _CIRCUIT_STATE[provider]['consecutive_errors'] = 0


def _error_body(exc):
    body = getattr(exc, 'body', None)
    response = getattr(exc, 'response', None)
    if body is None and response is not None:
        try:
            body = response.text
        except Exception:
            pass
    if body is None:
        read_error = getattr(exc, 'read', None)
        if callable(read_error):
            try:
                body = read_error()
            except Exception:
                pass
    if body is None:
        body = str(exc) or exc.__class__.__name__
    if isinstance(body, bytes):
        return body.decode('utf-8', errors='replace')
    if not isinstance(body, str):
        try:
            return json.dumps(body)
        except (TypeError, ValueError):
            return str(body)
    return body


def _record_error(provider, exc, body):
    status = _status_code(exc)
    message = f'{exc} {body}'.lower()
    permanent = (
        status in {400, 401, 403, 404}
        or (status == 429 and 'insufficient_quota' in message)
    )
    transient = _is_timeout(exc) or status == 429 or (status is not None and 500 <= status <= 599)
    with _CIRCUIT_LOCK:
        state = _CIRCUIT_STATE[provider]
        if permanent:
            state['disabled'] = True
            state['consecutive_errors'] = 0
        elif transient:
            state['consecutive_errors'] += 1
            if state['consecutive_errors'] >= TRANSIENT_ERROR_THRESHOLD:
                state['disabled'] = True
        else:
            state['consecutive_errors'] = 0


def _value(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _estimate(text):
    return (len(text or '') + 3) // 4


def _usage(prompt_text, completion_text, reported=None, gemini=False):
    if gemini:
        prompt_tokens = _value(reported, 'promptTokenCount')
        completion_tokens = _value(reported, 'candidatesTokenCount')
        thinking_tokens = _value(reported, 'thoughtsTokenCount')
        if completion_tokens is not None and thinking_tokens:
            completion_tokens += thinking_tokens
    else:
        prompt_tokens = _value(reported, 'prompt_tokens')
        completion_tokens = _value(reported, 'completion_tokens')

    estimated = prompt_tokens is None or completion_tokens is None
    if prompt_tokens is None:
        prompt_tokens = _estimate(prompt_text)
    if completion_tokens is None:
        completion_tokens = _estimate(completion_text)

    prompt_tokens = int(prompt_tokens)
    completion_tokens = int(completion_tokens)
    return {
        'tokens_in': prompt_tokens,
        'tokens_out': completion_tokens,
        'prompt_tokens': prompt_tokens,
        'completion_tokens': completion_tokens,
        'estimated': estimated,
    }


def _decode_json(raw):
    if isinstance(raw, bytes):
        raw = raw.decode('utf-8')
    if not isinstance(raw, str):
        raise ValueError('Provider returned no JSON text')
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('Provider JSON must be an object')
    return data


def _log_openai_response(model, choice, raw, reported_usage, api_key):
    details = _value(reported_usage, 'completion_tokens_details')
    preview = ' '.join(redact_text(raw, [api_key])[:200].splitlines()) if raw else ''
    logger.warning(
        'OpenAI response diagnostic provider=openai model=%s finish_reason=%s '
        'content_len=%s prompt_tokens=%s completion_tokens=%s reasoning_tokens=%s '
        'content_preview=%s',
        model,
        _value(choice, 'finish_reason'),
        len(raw) if isinstance(raw, (str, bytes)) else 0,
        _value(reported_usage, 'prompt_tokens'),
        _value(reported_usage, 'completion_tokens'),
        _value(details, 'reasoning_tokens'),
        preview,
    )


def _openai_generate(api_key, system, user, max_tokens, timeout, model):
    from openai import OpenAI

    client = OpenAI(api_key=api_key, timeout=timeout, max_retries=0)
    response = client.chat.completions.create(
        model=model,
        messages=[
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': user},
        ],
        max_completion_tokens=max(max_tokens, OPENAI_MIN_COMPLETION_TOKENS),
        reasoning_effort=os.environ.get(
            'BRIEFS_OPENAI_REASONING_EFFORT', DEFAULT_OPENAI_REASONING_EFFORT,
        ),
        response_format={'type': 'json_object'},
        timeout=timeout,
    )
    choice = response.choices[0]
    raw = choice.message.content
    try:
        data = _decode_json(raw)
    except (TypeError, ValueError):
        _log_openai_response(model, choice, raw, response.usage, api_key)
        raise
    usage = _usage(system + user, raw or '', response.usage)
    if _value(choice, 'finish_reason') != 'stop':
        _log_openai_response(model, choice, raw, response.usage, api_key)
    return data, usage


def _gemini_generate(api_key, system, user, max_tokens, timeout, model):
    endpoint = (
        'https://generativelanguage.googleapis.com/v1beta/models/'
        f'{quote(model, safe="")}:generateContent'
    )
    payload = {
        'systemInstruction': {'parts': [{'text': system}]},
        'contents': [{'role': 'user', 'parts': [{'text': user}]}],
        'generationConfig': {
            'temperature': 0.3,
            'maxOutputTokens': max_tokens,
            'responseMimeType': 'application/json',
            'thinkingConfig': {'thinkingLevel': 'minimal'},
        },
    }
    request = Request(
        endpoint,
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Content-Type': 'application/json',
            'x-goog-api-key': api_key,
        },
        method='POST',
    )
    with urlopen(request, timeout=timeout) as response:
        result = json.loads(response.read().decode('utf-8'))

    try:
        parts = result['candidates'][0]['content']['parts']
        raw = ''.join(part.get('text', '') for part in parts)
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError('Gemini returned no candidate content') from exc
    data = _decode_json(raw)
    usage = _usage(
        system + user,
        raw,
        result.get('usageMetadata'),
        gemini=True,
    )
    return data, usage


def redact_text(text, keys=()):
    """Remove configured secrets and common provider-key fragments from text."""
    message = str(text or '')
    env_keys = [os.environ.get(name) for name in ('OPENAI_API_KEY', 'GEMINI_API_KEY', 'GOOGLE_API_KEY')]
    for key in sorted((key for key in [*keys, *env_keys] if key), key=len, reverse=True):
        message = message.replace(key, '[redacted]')
    for pattern in KEY_PATTERNS:
        message = pattern.sub('[redacted]', message)
    return message[:2000]


def _error_message(exc, keys):
    return redact_text(str(exc) or exc.__class__.__name__, keys)


def _log_http_error(provider, model, exc, body, keys):
    status = _status_code(exc)
    if status is None or 200 <= status <= 299:
        return
    safe_body = ' '.join(redact_text(body, keys)[:500].splitlines())
    logger.warning(
        'LLM provider HTTP error provider=%s status=%s model=%s body=%s',
        provider, status, model, safe_body,
    )


def generate_json(system, user, schema_hint, max_tokens=600, timeout=30):
    """Return ``(data, usage, provider, model)`` using OpenAI then Gemini.

    ``usage['calls']`` and ``LLMError.calls`` count actual provider requests.
    The fallback runs once after any OpenAI failure, including invalid JSON.
    """
    if schema_hint:
        hint = schema_hint if isinstance(schema_hint, str) else json.dumps(schema_hint)
        user = f'{user}\n\nReturn ONLY a JSON object matching this schema:\n{hint}'

    deadline = time.monotonic() + max(0, timeout)
    openai_key = os.environ.get('OPENAI_API_KEY', '')
    gemini_key = os.environ.get('GEMINI_API_KEY') or os.environ.get('GOOGLE_API_KEY', '')
    openai_model = os.environ.get('BRIEFS_OPENAI_MODEL', DEFAULT_OPENAI_MODEL)
    gemini_model = os.environ.get('BRIEFS_GEMINI_MODEL', DEFAULT_GEMINI_MODEL)
    errors = []
    calls = 0

    if providers_disabled():
        raise LLMError('All configured providers are disabled for this run', calls=0, providers_disabled=True)

    if openai_key and timeout > 0 and provider_enabled('openai'):
        calls += 1
        try:
            data, usage = _openai_generate(
                openai_key, system, user, max_tokens, timeout, openai_model,
            )
            _record_success('openai')
            usage['calls'] = calls
            return data, usage, 'openai', openai_model
        except Exception as exc:
            body = _error_body(exc)
            _log_http_error('openai', openai_model, exc, body, [openai_key, gemini_key])
            _record_error('openai', exc, body)
            errors.append(f'OpenAI: {_error_message(exc, [openai_key, gemini_key])}')
    elif openai_key and not provider_enabled('openai'):
        errors.append('OpenAI: circuit breaker is open')
    elif openai_key:
        errors.append('OpenAI: provider time budget expired')
    else:
        errors.append('OpenAI: OPENAI_API_KEY is not set')

    remaining = deadline - time.monotonic()
    if gemini_key and remaining > 0 and provider_enabled('gemini'):
        calls += 1
        try:
            data, usage = _gemini_generate(
                gemini_key, system, user, max_tokens, remaining, gemini_model,
            )
            _record_success('gemini')
            usage['calls'] = calls
            return data, usage, 'gemini', gemini_model
        except Exception as exc:
            body = _error_body(exc)
            _log_http_error('gemini', gemini_model, exc, body, [openai_key, gemini_key])
            _record_error('gemini', exc, body)
            errors.append(f'Gemini: {_error_message(exc, [openai_key, gemini_key])}')
    elif gemini_key and not provider_enabled('gemini'):
        errors.append('Gemini fallback skipped: circuit breaker is open')
    elif gemini_key:
        errors.append('Gemini fallback skipped: provider time budget expired')
    else:
        errors.append('Gemini fallback skipped: no fallback key is set')

    disabled = providers_disabled()
    raise LLMError(
        '; '.join(errors),
        calls=calls,
        providers_disabled=disabled,
    )
