"""AI provider adapters.

Every provider exposes the same two calls, `list_models()` and
`generate_json(model, prompt, schema, image=None, mime=None) -> (dict, usage)`,
so the engine never cares which service answers. Supported formats:

- Google Gemini (AI Studio key)
- OpenAI chat completions: OpenAI itself, OpenRouter, and any OpenAI-compatible
  reseller or gateway (custom base URL)
- Anthropic Messages: Anthropic itself and any Anthropic-compatible gateway

Errors are raised as ProviderError subclasses whose text says, in plain words,
what the provider answered and why, with the API key removed. Which saved
connection is used, and fallback between connections, live in ai_connections.
"""
import asyncio
import base64
import ipaddress
import json
import re
import socket
from contextlib import asynccontextmanager
from weakref import WeakKeyDictionary
from urllib.parse import urlsplit
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import httpx

GEMINI_BASE = 'https://generativelanguage.googleapis.com/v1beta'
DEFAULT_MODEL = 'gemini-3.5-flash-lite'
# Only opt in OpenRouter models that accept this switch. Keep other providers'
# defaults and the engine's independent image checks.
NO_REASONING_MODELS = frozenset({'nvidia/nemotron-3.5-super-vl:free'})
MODEL_PATTERN = r'[a-z0-9][a-z0-9.\-]{1,80}'
TIMEOUT = httpx.Timeout(90, connect=10)
# One transport pool per running event loop; request-specific headers keep keys
# isolated while reusing TLS connections. Tests can still inject their own client.
_shared_clients = WeakKeyDictionary()


@asynccontextmanager
async def shared_http_client():
    loop = asyncio.get_running_loop()
    client = _shared_clients.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10))
        _shared_clients[loop] = client
    yield client


async def close_shared_http_client():
    client = _shared_clients.pop(asyncio.get_running_loop(), None)
    if client is not None:
        await client.aclose()


try:
    PACIFIC = ZoneInfo('America/Los_Angeles')
except ZoneInfoNotFoundError:  # slim images without tzdata: PST is the later of the two resets
    PACIFIC = timezone(timedelta(hours=-8))


class ProviderError(Exception):
    """Sanitized provider failure; never contains the API key.

    http_status / provider_message carry the provider's own answer (shortened,
    key removed) so the dashboard can show exactly what went wrong."""
    retryable = False
    kind = 'rejected'
    http_status = None
    provider_message = None


class QuotaExhausted(ProviderError):
    kind = 'quota'

    def __init__(self, resume_at, scope, tier=None):
        super().__init__(f'Provider quota exhausted ({scope})')
        self.resume_at, self.scope, self.tier = resume_at, scope, tier


class KeyRejected(ProviderError):
    kind = 'auth'


class OutOfCredit(KeyRejected):
    """The account has no balance left; it will not recover until topped up."""
    kind = 'credit'


class ProviderUnavailable(ProviderError):
    retryable = True
    kind = 'unavailable'


class ProviderRejected(ProviderError):
    kind = 'rejected'


def next_pacific_midnight(now=None):
    """Gemini daily free quotas reset at midnight Pacific time."""
    now = (now or datetime.now(timezone.utc)).astimezone(PACIFIC)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return tomorrow.astimezone(timezone.utc)


def parse_quota(body, now=None):
    """Read RESOURCE_EXHAUSTED details: per-day quota waits for the Pacific reset,
    a per-minute quota waits for the advertised retry delay."""
    now = now or datetime.now(timezone.utc)
    details = (body.get('error') or {}).get('details') or []
    delay, quota_ids = None, []
    for item in details:
        kind = str(item.get('@type', ''))
        if kind.endswith('RetryInfo'):
            match = re.fullmatch(r'(\d+(?:\.\d+)?)s', str(item.get('retryDelay', '')))
            if match:
                delay = float(match.group(1))
        if kind.endswith('QuotaFailure'):
            quota_ids += [str(v.get('quotaId', '')) for v in item.get('violations') or []]
    tier = 'free' if any('FreeTier' in q for q in quota_ids) else ('paid' if quota_ids else None)
    if any('PerDay' in q for q in quota_ids):
        return QuotaExhausted(next_pacific_midnight(now), 'daily', tier)
    return QuotaExhausted(now + timedelta(seconds=max(10, min(delay or 60, 3600))), 'per-minute', tier)


class GeminiProvider:
    name = 'gemini'

    def __init__(self, api_key, *, client_factory=None):
        if not api_key:
            raise KeyRejected('No API key saved')
        self._key = api_key
        self._client_factory = client_factory or shared_http_client

    async def _call(self, method, path, payload=None):
        try:
            async with self._client_factory() as http:
                response = await http.request(method, GEMINI_BASE + path, json=payload,
                    headers={'x-goog-api-key': self._key})
        except httpx.HTTPError:
            raise ProviderUnavailable('Could not reach the Gemini API') from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code == 429:
            raise parse_quota(body)
        error = body.get('error') or {}
        status = str(error.get('status', ''))
        reasons = [str(d.get('reason')) for d in error.get('details') or [] if isinstance(d, dict) and d.get('reason')]
        # Google's own explanation, shortened and with the key removed, so the owner can see the real cause.
        detail = f"HTTP {response.status_code} {status} {' '.join(reasons)}: {error.get('message', '')}".replace(self._key, '[key]')
        detail = ' '.join(detail.split())[:300]
        if response.status_code in (401, 403) or 'API_KEY_INVALID' in json.dumps(body) or 'API key not valid' in detail:
            raise KeyRejected('Google refused this key or this model for the key. Google says: ' + detail)
        if response.status_code == 404:
            raise ProviderRejected('This model is not available to this key (it may be retired). Google says: ' + detail)
        if response.status_code >= 500:
            raise ProviderUnavailable('Gemini is temporarily unavailable. Google says: ' + detail)
        if response.status_code >= 400:
            raise ProviderRejected('Gemini rejected the request. Google says: ' + detail)
        return body

    async def list_models(self):
        body = await self._call('GET', '/models?pageSize=200')
        result = []
        for model in body.get('models') or []:
            name = str(model.get('name', '')).removeprefix('models/')
            if 'generateContent' in (model.get('supportedGenerationMethods') or []) and re.fullmatch(MODEL_PATTERN, name) \
                    and name.startswith('gemini') and not any(x in name for x in ('tts', 'embedding', 'image-generation', 'live')):
                result.append({'id': name, 'name': model.get('displayName') or name,
                    'input_token_limit': model.get('inputTokenLimit')})
        return sorted(result, key=lambda m: m['id'])

    async def generate_json(self, model, prompt, schema, image=None, mime=None):
        if not re.fullmatch(MODEL_PATTERN, model or ''):
            raise ProviderRejected('Invalid model name')
        parts = [{'text': prompt}]
        if image is not None:
            parts.append({'inline_data': {'mime_type': mime, 'data': base64.b64encode(image).decode()}})
        body = await self._call('POST', f'/models/{model}:generateContent', {
            'contents': [{'role': 'user', 'parts': parts}],
            'generationConfig': {'temperature': 0, 'responseMimeType': 'application/json', 'responseSchema': schema}})
        usage = body.get('usageMetadata') or {}
        usage = {'input_tokens': int(usage.get('promptTokenCount') or 0),
            'output_tokens': int(usage.get('candidatesTokenCount') or 0) + int(usage.get('thoughtsTokenCount') or 0)}
        candidates = body.get('candidates') or []
        if not candidates:
            raise ProviderRejected('Gemini returned no answer (the input may have been blocked)')
        text = ''.join(p.get('text', '') for p in (candidates[0].get('content') or {}).get('parts') or [])
        try:
            data = json.loads(text)
        except ValueError:
            raise ProviderRejected('Gemini returned an unreadable answer') from None
        if not isinstance(data, dict):
            raise ProviderRejected('Gemini returned an unexpected answer')
        return data, usage


def suggest_model(models):
    """Newest stable Flash model the key can use (Flash models carry the free tier)."""
    def version(model_id):
        found = re.search(r'(\d+(?:\.\d+)?)', model_id)
        return float(found.group(1)) if found else 0.0
    ids = [m['id'] for m in models]
    for allow_preview in (False, True):
        flash = [i for i in ids if 'flash' in i and 'pro' not in i and 'image' not in i and 'audio' not in i
            and (allow_preview or not any(x in i for x in ('preview', 'exp', 'latest')))]
        if flash:
            return sorted(flash, key=lambda i: (version(i), 'lite' not in i, -len(i)))[-1]
    return None




# ---------------------------------------------------------------------------
# OpenAI-compatible and Anthropic-compatible providers
# ---------------------------------------------------------------------------

FORMATS = ('openai', 'anthropic', 'gemini')
ANTHROPIC_VERSION = '2023-06-01'
GENERIC_MODEL_PATTERN = r'[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,150}'
FORBIDDEN_HEADERS = {'host', 'content-length', 'content-type', 'connection', 'transfer-encoding', 'authorization', 'x-api-key',
    'x-goog-api-key', 'anthropic-version', 'cookie'}
# Remember which JSON mode a model accepted, so later calls skip the attempts it refused.
_json_mode_cache = {}


def _short(text, secret=None, limit=300):
    text = str(text or '')
    if secret:
        text = text.replace(secret, '[key]')
    return ' '.join(text.split())[:limit]


def _error(cls, message, *, status=None, provider_message=None, **kwargs):
    error = cls(message, **kwargs) if kwargs else cls(message)
    error.http_status, error.provider_message = status, provider_message
    return error


def validate_base_url(url):
    """https only, no credentials in the URL, and never an internal address:
    a gateway URL must not let the dashboard reach services on the server itself."""
    url = (url or '').strip().rstrip('/')
    parts = urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname:
        raise ValueError('The base URL must start with https://')
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError('Put the key in the API key field, not in the URL')
    host = parts.hostname.lower()
    if host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')):
        raise ValueError('Internal addresses are not allowed as a base URL')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return url
    if not address.is_global:
        raise ValueError('Internal addresses are not allowed as a base URL')
    return url


async def _check_public_host(url):
    host = urlsplit(url).hostname
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise _error(ProviderUnavailable, f'Could not find the server {host} (DNS lookup failed). Check the base URL.') from None
    for info in infos:
        if not ipaddress.ip_address(info[4][0].split('%')[0]).is_global:
            raise _error(ProviderRejected, f'{host} points to an internal address, which is blocked for safety.')


def to_json_schema(schema):
    """Convert the Gemini-style schema (OBJECT/STRING, nullable) to JSON Schema."""
    if not isinstance(schema, dict):
        return schema
    out = {}
    kind = str(schema.get('type', '')).lower() or None
    if kind:
        out['type'] = [kind, 'null'] if schema.get('nullable') else kind
    for key in ('description', 'enum', 'required'):
        if key in schema:
            out[key] = list(schema[key]) + ([None] if key == 'enum' and schema.get('nullable') else []) \
                if isinstance(schema[key], list) else schema[key]
    if 'properties' in schema:
        out['properties'] = {k: to_json_schema(v) for k, v in schema['properties'].items()}
        out['additionalProperties'] = False
    if 'items' in schema:
        out['items'] = to_json_schema(schema['items'])
    return out


def parse_json_text(text, *, redact=None):
    """Read a JSON object from model text, tolerating ```json fences and prose around it."""
    text = (text or '').strip()
    fenced = re.search(r'```(?:json)?\s*(\{.*\})\s*```', text, re.S)
    if fenced:
        text = fenced.group(1)
    try:
        data = json.loads(text)
    except ValueError:
        start, end = text.find('{'), text.rfind('}')
        if start < 0 or end <= start:
            raise ProviderRejected('The AI answered with text instead of JSON: ' + _short(redact(text) if redact else text, limit=160)) from None
        try:
            data = json.loads(text[start:end + 1])
        except ValueError:
            raise ProviderRejected('The AI answered with unreadable JSON: ' + _short(redact(text) if redact else text, limit=160)) from None
    if not isinstance(data, dict):
        raise ProviderRejected('The AI answered with JSON that is not an object')
    return data


def schema_instruction(schema):
    return ('\n\nAnswer with only one JSON object, no other text, that matches this JSON Schema:\n'
        + json.dumps(to_json_schema(schema), separators=(',', ':')))


class HTTPProvider:
    """Shared HTTP handling and plain-words error mapping."""
    label = 'The AI provider'

    def __init__(self, api_key, base_url, *, extra_headers=None, auth_style=None, client_factory=None, check_host=True, cache_key=None):
        if not api_key:
            raise KeyRejected('No API key saved for this connection')
        self._key = api_key
        self.base_url = base_url.rstrip('/')
        self.extra_headers = {k: v for k, v in (extra_headers or {}).items() if k.lower() not in FORBIDDEN_HEADERS}
        self.auth_style = auth_style
        self._client_factory = client_factory or shared_http_client
        self._check_host = check_host and client_factory is None
        self.cache_key = cache_key or base_url

    def auth_headers(self):
        raise NotImplementedError

    def redact_response(self, value):
        """Remove echoed credentials before truncation, parsing errors or history writes."""
        secrets = sorted({str(v) for v in (self._key, *self.extra_headers.values(),
            *self.auth_headers().values()) if v}, key=len, reverse=True)

        def redact(item):
            if isinstance(item, str):
                for secret in secrets:
                    item = item.replace(secret, '[key]')
                return item
            if isinstance(item, dict):
                return {redact(k): redact(v) for k, v in item.items()}
            if isinstance(item, list):
                return [redact(v) for v in item]
            return item

        return redact(value)

    def message_from(self, body, text):
        if isinstance(body, dict):
            error = body.get('error')
            if isinstance(error, dict):
                parts = [str(error.get(k)) for k in ('type', 'code') if error.get(k)]
                message = error.get('message') or json.dumps(error)[:200]
                metadata = error.get('metadata') or {}
                if isinstance(metadata, dict) and metadata.get('raw'):
                    message = f"{message} ({_short(metadata.get('raw'), limit=200)})"
                return (' '.join(parts) + ': ' if parts else '') + str(message)
            if isinstance(error, str):
                return error
            for key in ('message', 'detail', 'msg'):
                if body.get(key):
                    return str(body[key])
        return text[:200]

    async def request(self, method, path, payload=None):
        url = self.base_url + path
        if self._check_host:
            await _check_public_host(url)
        host = urlsplit(url).hostname
        try:
            async with self._client_factory() as http:
                response = await http.request(method, url, json=payload, headers={**self.extra_headers, **self.auth_headers()})
        except httpx.TimeoutException:
            raise _error(ProviderUnavailable, f'{self.label} at {host} did not answer in time (timeout).') from None
        except httpx.HTTPError as error:
            raise _error(ProviderUnavailable, f'Could not connect to {host}: {type(error).__name__}. Check the base URL and that the service is up.') from None
        text = response.text or ''
        try:
            body = response.json()
        except ValueError:
            body = None
        status = response.status_code
        if 300 <= status < 400:
            raise _error(ProviderRejected, f'{host} redirected the request (HTTP {status}). The base URL is probably incomplete or wrong.', status=status)
        if status < 400 and isinstance(body, dict) and body.get('error') and not body.get('choices') and not body.get('content'):
            status = int((body['error'] or {}).get('code') or 502) if isinstance(body['error'], dict) and str((body['error'] or {}).get('code', '')).isdigit() else 502
        if status < 400:
            if body is None:
                raise _error(ProviderRejected, f'{host} answered with a web page, not an API response. Check the base URL '
                    '(OpenAI-compatible gateways usually end with /v1).', status=status, provider_message=_short(self.redact_response(text), limit=160))
            return body, response.headers
        detail = _short(self.message_from(self.redact_response(body), self.redact_response(text)))
        said = f'{self.label} says (HTTP {status}): {detail}'
        low = detail.lower()
        if status == 401:
            raise _error(KeyRejected, 'The API key was rejected: it is wrong, revoked or for another service. ' + said, status=status, provider_message=detail)
        if status == 402 or 'credit balance' in low or 'insufficient_quota' in low or 'insufficient credits' in low or 'insufficient balance' in low:
            raise _error(OutOfCredit, 'The account has no credit or balance left. Top it up, then test again. ' + said, status=status, provider_message=detail)
        if status == 403:
            raise _error(KeyRejected, 'Access denied: this key may not use this model or region. ' + said, status=status, provider_message=detail)
        if status == 404:
            raise _error(ProviderRejected, 'Not found: the model name or the base URL is wrong, or this model is not offered to the key. ' + said,
                status=status, provider_message=detail)
        if status == 429:
            try:
                delay = float(response.headers.get('retry-after') or 60)
            except ValueError:
                delay = 60
            error = QuotaExhausted(datetime.now(timezone.utc) + timedelta(seconds=max(5, min(delay, 3600))), 'rate limit')
            error.args = ('Rate limit reached: too many requests for now. It resumes on its own. ' + said,)
            error.http_status, error.provider_message = status, detail
            raise error
        if status in (408, 409, 425) or status >= 500:
            raise _error(ProviderUnavailable, 'The service is busy or down right now; it will be retried. ' + said, status=status, provider_message=detail)
        raise _error(ProviderRejected, 'The request was refused. ' + said, status=status, provider_message=detail)

    async def generate_with_modes(self, model, modes, attempt):
        """Try JSON modes in order; a mode the model refuses (HTTP 400 about the
        format) moves on to the next, and the working one is remembered."""
        if not re.fullmatch(GENERIC_MODEL_PATTERN, model or ''):
            raise ProviderRejected('Invalid model name')
        key = (self.cache_key, model)
        start = modes.index(_json_mode_cache[key]) if _json_mode_cache.get(key) in modes else 0
        last = None
        for mode in modes[start:]:
            try:
                result = await attempt(mode)
            except ProviderRejected as error:
                low = str(error).lower()
                # Resellers word a refused JSON mode in many ways (or not at all): any 400/422
                # moves on to the next, plainer mode; the last mode's error is the real one.
                if error.http_status in (400, 422) or any(word in low for word in ('response_format', 'json', 'schema', 'output_config',
                        'format', 'tool', 'extra inputs', 'not supported', 'unsupported', 'unknown parameter', 'temperature')):
                    last = error
                    continue
                raise
            _json_mode_cache[key] = mode
            return result
        raise last


class OpenAICompatibleProvider(HTTPProvider):
    """OpenAI chat completions: OpenAI, OpenRouter and compatible resellers."""
    label = 'OpenAI-compatible API'

    def __init__(self, api_key, base_url='https://api.openai.com/v1', *, label=None, openrouter=False, **kwargs):
        base_url = base_url.rstrip('/').removesuffix('/chat/completions')
        super().__init__(api_key, base_url, **kwargs)
        self.label = label or self.label
        self.openrouter = openrouter

    def auth_headers(self):
        if self.auth_style == 'x-api-key':
            return {'x-api-key': self._key}
        if self.auth_style == 'api-key':
            return {'api-key': self._key}
        return {'Authorization': 'Bearer ' + self._key}

    async def list_models(self):
        body, _ = await self.request('GET', '/models')
        result = []
        for model in (body.get('data') if isinstance(body, dict) else body) or []:
            if not isinstance(model, dict) or not model.get('id'):
                continue
            item = {'id': str(model['id'])[:150], 'name': str(model.get('name') or model['id'])[:150]}
            pricing = model.get('pricing') or {}
            try:
                if pricing.get('prompt') is not None:
                    item['price_input_per_mtok'] = round(float(pricing['prompt']) * 1_000_000, 6)
                    item['price_output_per_mtok'] = round(float(pricing.get('completion') or 0) * 1_000_000, 6)
            except (TypeError, ValueError):
                pass
            if model.get('context_length'):
                item['input_token_limit'] = model.get('context_length')
            result.append(item)
        return sorted(result, key=lambda m: m['id'])

    async def generate_json(self, model, prompt, schema, image=None, mime=None):
        json_schema = to_json_schema(schema)

        async def attempt(mode):
            text = prompt if mode == 'json_schema' else prompt + schema_instruction(schema)
            content = text if image is None else [{'type': 'text', 'text': text}, {'type': 'image_url', 'image_url': {
                'url': f'data:{mime};base64,' + base64.b64encode(image).decode()}}]
            payload = {'model': model, 'messages': [{'role': 'user', 'content': content}]}
            if 'claude' in model.lower():
                # Claude behind an OpenAI-compatible reseller needs an explicit answer budget.
                payload['max_tokens'] = 8000
            if mode in ('json_schema', 'json_object'):
                payload['temperature'] = 0
            if mode == 'json_schema':
                payload['response_format'] = {'type': 'json_schema', 'json_schema': {'name': 'answer', 'schema': json_schema}}
            elif mode == 'json_object':
                payload['response_format'] = {'type': 'json_object'}
            if self.openrouter:
                payload['usage'] = {'include': True}
                # Leave room for the structured answer in the short failover window.
                # Independent image verification still runs in the engine.
                if model in NO_REASONING_MODELS:
                    payload['reasoning'] = {'enabled': False}
            return await self.request('POST', '/chat/completions', payload)

        body, _ = await self.generate_with_modes(model, ['json_schema', 'json_object', 'plain'], attempt)
        usage = body.get('usage') or {}
        result_usage = {'input_tokens': int(usage.get('prompt_tokens') or usage.get('input_tokens') or 0),
            'output_tokens': int(usage.get('completion_tokens') or usage.get('output_tokens') or 0),
            'model': body.get('model') or model}
        if usage.get('cost') is not None:
            try:
                result_usage['cost_usd'] = float(usage['cost'])
            except (TypeError, ValueError):
                pass
        choices = body.get('choices') or []
        if not choices:
            raise ProviderRejected('The AI returned no answer (empty response).')
        message = choices[0].get('message') or {}
        if message.get('refusal'):
            raise ProviderRejected('The AI refused to answer: ' + _short(self.redact_response(message['refusal']), limit=200))
        if choices[0].get('finish_reason') == 'content_filter':
            raise ProviderRejected('The provider\'s content filter blocked this input or answer.')
        content = message.get('content')
        if isinstance(content, list):
            content = ''.join(p.get('text', '') for p in content if isinstance(p, dict))
        if choices[0].get('finish_reason') == 'length' and content and not content.rstrip().endswith('}'):
            raise ProviderRejected('The AI answer was cut off (token limit reached).')
        return parse_json_text(content, redact=self.redact_response), result_usage


class AnthropicCompatibleProvider(HTTPProvider):
    """Anthropic Messages API: Anthropic itself and compatible gateways."""
    label = 'Anthropic-compatible API'

    def __init__(self, api_key, base_url='https://api.anthropic.com', *, label=None, **kwargs):
        base_url = base_url.rstrip('/').removesuffix('/messages').removesuffix('/v1')
        super().__init__(api_key, base_url, **kwargs)
        self.label = label or self.label

    def auth_headers(self):
        headers = {'anthropic-version': ANTHROPIC_VERSION}
        if self.auth_style in ('bearer', 'both'):
            headers['Authorization'] = 'Bearer ' + self._key
        if self.auth_style != 'bearer':
            headers['x-api-key'] = self._key
        return headers

    async def list_models(self):
        body, _ = await self.request('GET', '/v1/models?limit=1000')
        result = [{'id': str(m['id'])[:150], 'name': str(m.get('display_name') or m['id'])[:150],
            **({'input_token_limit': m['max_input_tokens']} if m.get('max_input_tokens') else {})}
            for m in (body.get('data') or []) if isinstance(m, dict) and m.get('id')]
        return sorted(result, key=lambda m: m['id'])

    async def generate_json(self, model, prompt, schema, image=None, mime=None):
        json_schema = to_json_schema(schema)

        async def attempt(mode):
            text = prompt if mode == 'structured' else prompt + (
                '\n\nGive your answer by calling the "answer" tool.' if mode == 'tool' else schema_instruction(schema))
            content = [{'type': 'text', 'text': text}]
            if image is not None:
                content.insert(0, {'type': 'image', 'source': {'type': 'base64', 'media_type': mime,
                    'data': base64.b64encode(image).decode()}})
            payload = {'model': model, 'max_tokens': 8000, 'messages': [{'role': 'user', 'content': content}]}
            if mode == 'structured':
                payload['output_config'] = {'format': {'type': 'json_schema', 'schema': json_schema}}
            elif mode == 'tool':
                payload['tools'] = [{'name': 'answer', 'description': 'Return the answer', 'input_schema': json_schema}]
                payload['tool_choice'] = {'type': 'auto'}
            return await self.request('POST', '/v1/messages', payload)

        body, _ = await self.generate_with_modes(model, ['structured', 'tool', 'plain'], attempt)
        usage = body.get('usage') or {}
        result_usage = {'input_tokens': int(usage.get('input_tokens') or 0) + int(usage.get('cache_creation_input_tokens') or 0)
            + int(usage.get('cache_read_input_tokens') or 0), 'output_tokens': int(usage.get('output_tokens') or 0),
            'model': body.get('model') or model}
        stop = body.get('stop_reason')
        if stop == 'refusal':
            details = self.redact_response(body.get('stop_details') or {})
            raise ProviderRejected('Claude declined this request' + (f" ({details.get('category')})" if details.get('category') else '')
                + (': ' + _short(details.get('explanation'), limit=200) if details.get('explanation') else '.'))
        blocks = body.get('content') or []
        for block in blocks:
            if block.get('type') == 'tool_use' and isinstance(block.get('input'), dict):
                return block['input'], result_usage
        text = ''.join(b.get('text', '') for b in blocks if b.get('type') == 'text')
        if stop == 'max_tokens' and not text.rstrip().endswith('}'):
            raise ProviderRejected('The AI answer was cut off (token limit reached).')
        if not text:
            raise ProviderRejected('The AI returned no answer (empty response).')
        return parse_json_text(text, redact=self.redact_response), result_usage


def provider_for(config, **kwargs):
    """Legacy single Gemini key config (kept for old settings data)."""
    if config.get('provider', 'gemini') != 'gemini':
        raise ProviderRejected('Unsupported AI provider')
    return GeminiProvider(config.get('api_key'), **kwargs)


def provider_for_connection(connection, **kwargs):
    """Build a provider for one saved connection (dict with secret fields decrypted)."""
    kind, fmt = connection['provider'], connection.get('api_format')
    key, headers, auth = connection.get('api_key'), connection.get('extra_headers') or {}, connection.get('auth_style')
    cache_key = f"{connection.get('id')}:{connection.get('base_url')}"
    if kind == 'gemini' or fmt == 'gemini':
        return GeminiProvider(key, **kwargs)
    base = connection.get('base_url')
    if kind == 'openai':
        return OpenAICompatibleProvider(key, base or 'https://api.openai.com/v1', label='OpenAI', extra_headers=headers,
            cache_key=cache_key, **kwargs)
    if kind == 'openrouter':
        return OpenAICompatibleProvider(key, base or 'https://openrouter.ai/api/v1', label='OpenRouter', openrouter=True,
            extra_headers={'X-Title': 'SignalFlex', **headers}, cache_key=cache_key, **kwargs)
    if kind == 'anthropic':
        return AnthropicCompatibleProvider(key, base or 'https://api.anthropic.com', label='Anthropic', extra_headers=headers,
            cache_key=cache_key, **kwargs)
    if kind == 'custom':
        label = 'Your gateway (' + (urlsplit(base or '').hostname or '?') + ')'
        if fmt == 'anthropic':
            return AnthropicCompatibleProvider(key, base, label=label, extra_headers=headers, auth_style=auth, cache_key=cache_key, **kwargs)
        return OpenAICompatibleProvider(key, base, label=label, extra_headers=headers, auth_style=auth, cache_key=cache_key, **kwargs)
    raise ProviderRejected('Unsupported AI provider')
