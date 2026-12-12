"""Bounded interpretation retries; uncertain readings never become trade facts."""
import json
from signalflex import ai_analysis, ai_connections, restricted_posts
from signalflex.ai_provider import ProviderError
from signalflex.ai_levels import resolve_levels

IMAGE_READING_NOTE = 'Image-only prices rely on AI reading; verify them against the original image.'
TRADE_FACTS = ('kind', 'symbol', 'direction', 'order_type', 'timeframe', 'entry_price',
    'entry_prices', 'entry_zone_low', 'entry_zone_high', 'stop_loss', 'take_profits')


def entry_attempt_diagnostic(response, accepted):
    """Bounded chart-only response fields; never serialize provider envelopes."""
    allowed = {}
    if isinstance(response, dict):
        for key in ('entry_price', 'current_price', 'entry_legible', 'distinct_from_current', 'evidence'):
            if key not in response:
                continue
            value = response[key]
            if isinstance(value, str):
                value = value[:500 if key == 'evidence' else 80]
            elif value is not None and not isinstance(value, bool):
                value = None
            allowed[key] = value
    return {'status': 'accepted' if accepted else 'rejected', 'response': allowed}


def label_detail(image):
    """Magnify the right-hand chart labels without generating or changing digits."""
    import io
    from PIL import Image
    try:
        picture = Image.open(io.BytesIO(image)).convert('RGB')
        # Keep the full vertical scale and right-hand position boundaries.
        picture = picture.crop((picture.width // 2, 0, picture.width, picture.height))
        scale = min(3, 2400 / max(picture.size))
        picture = picture.resize((max(1, round(picture.width * scale)),
            max(1, round(picture.height * scale))), Image.Resampling.NEAREST)
        out = io.BytesIO()
        picture.save(out, 'PNG')
        return out.getvalue()
    except Exception:
        return None


def agreement_facts(item):
    facts = ai_analysis.comparable(item)
    if item.get('kind') == 'signal':
        return {**{key: facts[key] for key in TRADE_FACTS}, 'classification': item.get('classification')}
    return facts


def agreed_signal(first, second):
    """Keep only corroborated trade facts; do not publish disputed optional annotations."""
    result = dict(second)
    wait = ai_analysis.waiting_instruction(first.get('visible_text'))
    if wait and wait == ai_analysis.waiting_instruction(second.get('visible_text')):
        result['_chart_wait'] = wait
    if result.get('kind') == 'signal':
        a, b = ai_analysis.comparable(first), ai_analysis.comparable(second)
        # Keep only the matching optional marks, independent of their order.
        result['zones'] = [z for z in second.get('zones') or []
            if ai_analysis.comparable({'zones': [z]})['zones'][0] in a['zones']]
        result['key_levels'] = [v for v in second.get('key_levels') or []
            if ai_analysis.number(v) in a['key_levels']]
        for field in ('bias', 'market'):
            if a[field] != b[field]:
                result[field] = None
        from signalflex.ai_chart_summary import summarize
        result['analysis'] = summarize(result)
        result['risk'] = None
    return result


def label_issues(item, text):
    """Require role evidence, not just an OCR number appearing somewhere in a chart."""
    from signalflex.ai_extract import number, numbers_in
    labels = item.get('chart_labels') or []
    supplied = numbers_in(text)
    issues = []
    fields = [('entry', item.get(k)) for k in ('entry_price', 'entry_zone_low', 'entry_zone_high')]
    fields += [('entry', v) for v in item.get('entry_prices') or []]
    fields += [('stop', item.get('stop_loss'))]
    fields += [('target', v) for v in item.get('take_profits') or []]
    for role, value in fields:
        if value is None or number(value) in supplied:
            continue
        matches = [v for v in labels if v['role'] == role and number(v['price']) == number(value)
            and v.get('evidence', '').strip()]
        if not matches:
            issues.append(f'Chart {role} label is not independently identified.')
    return list(dict.fromkeys(issues))


def corroborated(first, second, first_issues, second_issues):
    """Agreement is AI corroboration, never proof of a profitable trade.

    Require both independent extractions to pass every other check, including
    literal visible labels, text conflicts and deterministic price arithmetic.
    """
    return (IMAGE_READING_NOTE in first_issues and IMAGE_READING_NOTE in second_issues
        and not [i for i in first_issues + second_issues if i != IMAGE_READING_NOTE]
        and agreement_facts(first) == agreement_facts(second))


def route(rows):
    # Keep the saved order and respect the caller's eligibility filters. Preserve
    # the bounded Gemini reread, which does not count as independent evidence.
    plan = list(rows[:3])
    if plan and len(plan) < 3 and plan[0]['provider'] == 'gemini':
        plan.append(plan[0])
    return plan


def free_image_route(usable):
    """Prefer another free family. Keep a bounded retry if it cannot read images."""
    rows = [r for r in usable if restricted_posts.free_openrouter(r)
            and r.get('supports_vision') is not False]
    if not rows:
        return []
    first = rows[0]
    family = first['model'].lower().split('/')[0]
    second = next((r for r in rows[1:] if r['model'].lower().split('/')[0] != family),
                  rows[1] if len(rows) > 1 else first)
    return [first, second] + ([first] if second != first else [])


def safe_reading(item, issues):
    """Do not leak disputed numeric fields into Telegram or machine-readable data."""
    if not issues:
        return item
    if item.get('_verified_partial') is True or item.get('_verified_levels') is True:
        # This marker is created only by our independent field-level validator;
        # ai_analysis.clean never copies it from a provider response.
        return dict(item)
    result = dict(item)
    for key in ('direction', 'order_type', 'entry_price', 'entry_zone_low',
                'entry_zone_high', 'stop_loss', 'bias'):
        result[key] = None
    for key in ('entry_prices', 'entry_numbers', 'take_profit_numbers', 'take_profits', 'zones', 'key_levels', 'support_levels', 'resistance_levels'):
        result[key] = []
    result['analysis'] = ''
    result['risk'] = None
    if result.get('kind') == 'signal':
        result['classification'] = 'UNVERIFIED SIGNAL'
    return result


async def interpret(pool, provider, text, image, mime, original_image):
    free = isinstance(provider, restricted_posts.FreeRouter)

    async def eligible():
        if free:
            return await provider.eligible()
        return await ai_connections.chain(pool, free_only=provider.free_only,
                                          connection_id=getattr(provider, 'connection_id', None))

    usable, configured = await eligible()
    plan = free_image_route(usable) if free and original_image is not None else route(configured)
    best, best_issues, best_info = None, None, None
    readings = []
    detail_used = False
    for index, row in enumerate(plan):
        # Recheck provider cooldown after each attempt; never bypass a quota pause.
        usable, _ = await eligible()
        available = {r['id'] for r in usable}
        if row['id'] not in available:
            continue
        # Only a different, untried connection can justify a fast timeout.
        tried = {r['id'] for r in plan[:index + 1]}
        fallback_waiting = any(r['id'] in available - tried for r in plan[index + 1:])
        timeout = ai_connections.FAST_FALLBACK_SECONDS if fallback_waiting else (30 if original_image is not None else 12)
        prompt = ai_analysis.prompt(text)
        if index:
            prompt += '\nRe-read the original input independently. Do not guess obscured prices. Report missing or ambiguous values explicitly.'
        try:
            with restricted_posts.measure('read' if not index else 'reread'):
                raw, info = await ai_connections.attempt_once(pool, row, prompt,
                    ai_analysis.SCHEMA, image, mime, purpose='extraction',
                    fallback=index > 0, provider_factory=provider.provider_factory,
                    timeout=timeout)
            item = ai_analysis.clean(raw, source_text=text)
            issues = ai_analysis.verify(item, source_text=text,
                image=original_image is not None, standardized=True)
            if original_image is not None:
                issues += label_issues(item, text)
        except (ProviderError, ValueError, TypeError):
            continue
        if original_image is None:
            item, issues = resolve_levels(item, issues, text)
            if item.get('_verified_levels'):
                provider.last_info = info
                return item, issues
        # Repeated OCR is usable only with explicit literal labels.
        family = 'claude' if 'claude' in row['model'].lower() or row['provider'] == 'anthropic' else row['provider']
        if free:
            # Distinct model families may share the same OpenRouter gateway.
            family = 'openrouter/' + row['model'].split('/')[0].lower()
        if original_image is not None and readings:
            pair = [*readings, (family, item, issues)]
            resolved, doubts = resolve_levels(item, issues, text, pair)
            if resolved is not item or doubts != issues:
                resolved = dict(resolved)
                resolved['verification_readings'] = json.loads(json.dumps([
                    {'provider': name, 'facts': agreement_facts(peer), 'issues': reasons,
                     'chart_labels': peer.get('chart_labels') or [],
                     'uncertain_fields': peer.get('uncertain_fields') or []}
                    for name, peer, reasons in pair], default=str))
                provider.last_info = info
                return resolved, doubts
        # A legible label can coexist with a model's generic uncertainty flag.
        # Resolve that flag with one blind, narrowly scoped image reread, not by
        # deleting it merely because two numerical outputs happen to match.
        from signalflex import ai_entry_recheck
        from signalflex.ai_extract import number
        if (original_image is not None and not detail_used and index > 0
                and ai_entry_recheck.eligible(item)
                and any(previous_family != family and any(
                    a.get('role') == b.get('role') == 'entry'
                    and number(a.get('price')) is not None
                    and number(a.get('price')) == number(b.get('price'))
                    and a.get('evidence') and b.get('evidence')
                    for a in previous.get('chart_labels') or []
                    for b in item.get('chart_labels') or [])
                    for previous_family, previous, _ in readings)):
            detail_used = True
            usable, _ = await eligible()
            if row['id'] in {r['id'] for r in usable}:
                try:
                    reread, reread_info = await ai_connections.attempt_once(pool, row,
                        ai_entry_recheck.PROMPT, ai_entry_recheck.SCHEMA, image, mime,
                        purpose='extraction', fallback=True,
                        provider_factory=provider.provider_factory, timeout=30)
                    resolved = ai_entry_recheck.apply(item, reread)
                    diagnostic = entry_attempt_diagnostic(reread, resolved is not None)
                    if resolved is not None:
                        item, info = resolved, reread_info
                        issues = ai_analysis.verify(item, source_text=text, image=True, standardized=True)
                        issues += label_issues(item, text)
                    item['entry_recheck_attempt'] = diagnostic
                except (ProviderError, ValueError, TypeError) as error:
                    item['entry_recheck_attempt'] = {'status': 'error', 'error_class': type(error).__name__[:80]}
        from signalflex import ai_target_recheck
        peers = [p for pf, p, _ in readings if pf != family and all(
            ai_analysis.comparable(p)[k] == ai_analysis.comparable(item)[k]
            for k in ('kind', 'symbol', 'direction', 'timeframe', 'order_type'))
            and p.get('classification') == item.get('classification')]
        if (original_image is not None and not detail_used and peers
                and ai_target_recheck.eligible(item, issues)
                and any(ai_target_recheck.supported(p, f) for p in peers
                        for f in ('stop_loss', 'take_profits'))):
            detail_used = True
            usable, _ = await eligible()
            if row['id'] in {r['id'] for r in usable}:
                try:
                    reread, reread_info = await ai_connections.attempt_once(pool, row,
                        ai_target_recheck.PROMPT, ai_target_recheck.SCHEMA, image, mime,
                        purpose='extraction', fallback=True,
                        provider_factory=provider.provider_factory, timeout=30)
                    resolved = ai_target_recheck.apply(item, reread, peers)
                    if resolved is not None:
                        item, info = resolved, reread_info
                        issues = ai_analysis.verify(item, source_text=text, image=True, standardized=True)
                        issues += label_issues(item, text)
                    item['target_recheck_attempt'] = {'status': 'accepted' if resolved else 'rejected'}
                except (ProviderError, ValueError, TypeError) as error:
                    item['target_recheck_attempt'] = {'status': 'error', 'error_class': type(error).__name__[:80]}
        for previous_family, previous, previous_issues in readings:
            if previous_family != family and corroborated(previous, item, previous_issues, issues):
                provider.last_info = info
                result = agreed_signal(previous, item)
                result['verification_readings'] = [
                    {'provider': previous_family, 'facts': agreement_facts(previous), 'issues': previous_issues,
                     'entry_recheck': previous.get('entry_recheck'),
                     'entry_recheck_attempt': previous.get('entry_recheck_attempt'),
                                 'target_recheck': previous.get('target_recheck'),
                                 'target_recheck_attempt': previous.get('target_recheck_attempt')},
                    {'provider': family, 'facts': agreement_facts(item), 'issues': issues,
                     'chart_labels': item.get('chart_labels') or [], 'uncertain_fields': item.get('uncertain_fields') or [],
                     'entry_recheck': item.get('entry_recheck'),
                     'entry_recheck_attempt': item.get('entry_recheck_attempt'),
                     'target_recheck': item.get('target_recheck'),
                     'target_recheck_attempt': item.get('target_recheck_attempt')}]
                # Comparable contains Decimals; extraction is stored as JSON.
                result['verification_readings'] = json.loads(json.dumps(result['verification_readings'], default=str))
                return result, []
        readings.append((family, item, issues))
        # A missing entry is not a conflicting price. Give that independent
        # verifier one bounded magnified-label reading, never the other AI's prices.
        if (original_image is not None and not detail_used and index > 0
                and 'No entry could be read.' in issues
                and not [i for i in issues if i not in ('No entry could be read.', IMAGE_READING_NOTE)
                    and not i.startswith('Chart ') and not i.startswith('Unclear:')]):
            detail_used = True
            detail = label_detail(original_image)
            usable, _ = await eligible()
            if detail and row['id'] in {r['id'] for r in usable}:
                try:
                    raw, detail_info = await ai_connections.attempt_once(pool, row,
                        ai_analysis.prompt(text) + '\nThis is a magnified RIGHT HALF of the same original chart. '
                        'The full vertical scale is preserved. Read the small grey entry boundary tag separately '
                        'from the live quote/countdown. Return chart_labels for every visible entry/stop/target/current tag '
                        'with its exact price and evidence. Do not infer missing left-hand context or guess any digit.',
                        ai_analysis.SCHEMA, detail, 'image/png', purpose='extraction', fallback=True,
                        provider_factory=provider.provider_factory, timeout=30)
                    detail_item = ai_analysis.clean(raw, source_text=text)
                    detail_issues = ai_analysis.verify(detail_item, source_text=text, image=True, standardized=True)
                    detail_issues += label_issues(detail_item, text)
                    for previous_family, previous, previous_issues in readings:
                        if previous_family != family and corroborated(previous, detail_item, previous_issues, detail_issues):
                            result = agreed_signal(previous, detail_item)
                            result['verification_readings'] = json.loads(json.dumps([
                                {'provider': previous_family, 'facts': agreement_facts(previous), 'issues': previous_issues,
                                 'entry_recheck': previous.get('entry_recheck'),
                                 'entry_recheck_attempt': previous.get('entry_recheck_attempt'),
                     'target_recheck': previous.get('target_recheck'),
                     'target_recheck_attempt': previous.get('target_recheck_attempt')},
                                {'provider': family, 'view': 'magnified right-half labels',
                                 'facts': agreement_facts(detail_item), 'issues': detail_issues}], default=str))
                            provider.last_info = detail_info
                            return result, []
                    readings.append((family, detail_item, detail_issues))
                except (ProviderError, ValueError, TypeError):
                    pass
        if best is None or len(issues) < len(best_issues):
            best, best_issues, best_info = item, issues, info
        if free and original_image is not None and len(readings) >= 2:
            break
        if not issues and (original_image is None or len(readings) >= 2):
            break
    provider.last_info = best_info
    if free and (best is None or (original_image is not None and len(readings) < 2)):
        from signalflex.ai_provider import ProviderUnavailable
        raise ProviderUnavailable('Free OpenRouter reading unavailable. Retry later.')
    if best is None:
        best = ai_analysis.clean({'kind': 'other', 'classification': 'UNVERIFIED SIGNAL'}, source_text=text)
        best_issues = ['AI interpretation unavailable; original content preserved.']
    best['verification_readings'] = json.loads(json.dumps([
        {'provider': family, 'facts': agreement_facts(item), 'issues': issues,
         'zone_context': item.get('zone_context') or [],
         'chart_labels': item.get('chart_labels') or [], 'uncertain_fields': item.get('uncertain_fields') or [],
         'entry_recheck': item.get('entry_recheck'),
         'entry_recheck_attempt': item.get('entry_recheck_attempt'),
         'target_recheck': item.get('target_recheck'),
         'target_recheck_attempt': item.get('target_recheck_attempt')}
        for family, item, issues in readings], default=str))
    if original_image is not None and not best_issues:
        wait = ai_analysis.waiting_instruction(best.get('visible_text'))
        if wait and len({family for family, item, doubts in readings if not doubts
                         and ai_analysis.waiting_instruction(item.get('visible_text')) == wait}) > 1:
            best['_chart_wait'] = wait
    if original_image is not None and best_issues:
        from signalflex.ai_partial_facts import corroborated_subset
        partial = corroborated_subset(readings, source_text=text)
        if partial:
            partial['_verified_partial'] = True
            partial['verification_readings'] = best['verification_readings']
            return partial, ['Only independently corroborated chart facts are shown; incomplete trade setup.']
    return best, best_issues
