"""Brief Bangla descriptions of already verified chart facts, never new levels.

Callers must remove unverified fields first. This module neither interprets
pixels nor promotes chart zones or the current quote into order prices.
"""
import re

from signalflex.ai_extract import number


_UPDATES = {
    'SIGNAL UPDATE': 'আগের সেটআপের আপডেট; এটি নতুন এন্ট্রির নির্দেশ নয়।',
    'STOP LOSS UPDATE': 'আগের ট্রেডের SL পরিবর্তনের আপডেট; এটি নতুন এন্ট্রির নির্দেশ নয়।',
    'TAKE PROFIT UPDATE': 'আগের ট্রেডের TP সংক্রান্ত আপডেট; এটি নতুন এন্ট্রির নির্দেশ নয়।',
    'BREAK EVEN UPDATE': 'আগের ট্রেডের SL ব্রেক-ইভেনে নেওয়ার আপডেট; নতুন এন্ট্রি নয়।',
    'SIGNAL CANCELLED': 'সিগনাল বা অর্ডার বাতিলের আপডেট; নতুন এন্ট্রি নয়।',
    'TRADE CLOSED': 'আগের ট্রেড বন্ধ সংক্রান্ত আপডেট; নতুন অর্ডার নয়।',
}


def _update(item):
    return str(item.get('classification') or '').upper() in _UPDATES or item.get('kind') == 'update'


def headline(item):
    """Content-specific heading; ordinary content keeps its existing heading."""
    if not isinstance(item, dict) or item.get('kind') == 'other':
        return ''
    if _update(item):
        return 'ট্রেড আপডেট'
    visual = set(item.get('visual_zones') or []) if item.get('_verified_partial') else set()
    if visual == {'demand'}:
        return 'ডিমান্ড জোনে BUY সম্ভাবনা'
    if visual == {'supply'}:
        return 'সাপ্লাই জোনে SELL সম্ভাবনা'
    if visual == {'demand', 'supply'}:
        return 'ডিমান্ড ও সাপ্লাই জোন'
    direction = str(item.get('direction') or '').upper()
    if item.get('kind') == 'signal' and direction in ('BUY', 'SELL'):
        return f'{direction} সেটআপ'
    return 'চার্ট বিশ্লেষণ'


def _zone_summary(item):
    visual = set(item.get('visual_zones') or []) if item.get('_verified_partial') else set()
    if visual == {'demand'}:
        return 'ডিমান্ড জোন চিহ্নিত আছে—এখানে BUY প্রতিক্রিয়া পর্যবেক্ষণের জায়গা। নির্দিষ্ট Entry, SL বা TP দেওয়া নেই।'
    if visual == {'supply'}:
        return 'সাপ্লাই জোন চিহ্নিত আছে—এখানে SELL প্রতিক্রিয়া পর্যবেক্ষণের জায়গা। নির্দিষ্ট Entry, SL বা TP দেওয়া নেই।'
    if visual == {'demand', 'supply'}:
        return 'ডিমান্ড ও সাপ্লাই জোন চিহ্নিত আছে। নির্দিষ্ট Entry, SL বা TP দেওয়া নেই।'
    zones = item.get('zones') or []
    if not isinstance(zones, list):
        return ''
    labels = []
    for zone in zones:
        if not isinstance(zone, dict):
            continue
        low, high = number(zone.get('low')), number(zone.get('high'))
        if low is not None and high is not None and low <= high:
            labels.append(str(zone.get('label') or '').lower())
    if not labels:
        return ''
    support = any(re.search(r'\b(support|demand)\b|সাপোর্ট|ডিমান্ড', label) for label in labels)
    resistance = any(re.search(r'\b(resistance|supply)\b|রেজিস্ট্যান্স|সাপ্লাই', label) for label in labels)
    if support and resistance:
        return 'সাপোর্ট ও রেজিস্ট্যান্স জোন চিহ্নিত আছে; এগুলো নিজে থেকে নিশ্চিত এন্ট্রি বা SL নয়।'
    if support:
        return 'চিহ্নিত সাপোর্ট/ডিমান্ড জোনে BUY সম্ভাবনা বিবেচ্য; জোনটি নিজে থেকে নিশ্চিত Entry বা SL নয়।'
    if resistance:
        return 'চিহ্নিত রেজিস্ট্যান্স/সাপ্লাই জোনে SELL সম্ভাবনা বিবেচ্য; জোনটি নিজে থেকে নিশ্চিত Entry বা SL নয়।'
    return 'চার্টে গুরুত্বপূর্ণ জোন চিহ্নিত আছে; শুধু জোন থেকে Entry, SL বা TP নির্ধারণ করা যায় না।'


def summarize(item):
    """Describe verified structure without repeating prices or inventing intent."""
    if not isinstance(item, dict) or item.get('kind') == 'other':
        return ''
    if _update(item):
        classification = str(item.get('classification') or '').upper()
        summary = _UPDATES.get(classification, _UPDATES['SIGNAL UPDATE'])
        if item.get('_verified_partial') and item.get('visual_zones'):
            zone = 'ডিমান্ড' if item['visual_zones'] == ['demand'] else 'সাপ্লাই' if item['visual_zones'] == ['supply'] else 'ডিমান্ড ও সাপ্লাই'
            summary = f'{zone} জোনের আপডেট; এটি নতুন এন্ট্রির নির্দেশ নয়।'
        return summary
    entry = number(item.get('entry_price'))
    low, high = number(item.get('entry_zone_low')), number(item.get('entry_zone_high'))
    if low is None or high is None:
        low = high = entry
    stop = number(item.get('stop_loss'))
    raw_targets = item.get('take_profits') or []
    targets = [number(value) for value in raw_targets] if isinstance(raw_targets, list) else []
    targets = [value for value in targets if value is not None]
    direction = str(item.get('direction') or '').upper()
    if low is None or high is None:
        if stop is not None or targets:
            available = 'SL ও লক্ষ্য' if stop is not None and targets else 'SL' if stop is not None else 'লক্ষ্য'
            return f'{available} চিহ্নিত আছে, কিন্তু Entry স্পষ্ট নয়; পূর্ণ সেটআপ নিশ্চিত করা যাচ্ছে না।'
        return _zone_summary(item)
    if low > high:
        return 'Entry জোনের সীমানা মিলছে না; সেটআপ নিশ্চিত করা যাচ্ছে না।'
    if direction not in ('BUY', 'SELL'):
        return 'Entry চিহ্নিত আছে, তবে BUY না SELL তা স্পষ্ট নয়।'
    stop_ok = stop is None or (stop < low if direction == 'BUY' else stop > high)
    targets_ok = not targets or all(value > high if direction == 'BUY' else value < low for value in targets)
    if not stop_ok or not targets_ok:
        return 'Entry, SL ও লক্ষ্যের অবস্থান একে অপরের সঙ্গে মিলছে না; সেটআপ নিশ্চিত করা যাচ্ছে না।'
    below, above = ('নিচে', 'ওপরে') if direction == 'BUY' else ('ওপরে', 'নিচে')
    if stop is not None and targets:
        return f'চিহ্নিত {direction} সেটআপে Entry-এর {below} SL এবং {above} লক্ষ্য রাখা হয়েছে।'
    if stop is not None:
        return f'{direction} সেটআপে Entry-এর {below} SL চিহ্নিত আছে; TP স্পষ্ট নয়।'
    if targets:
        return f'{direction} সেটআপে Entry-এর {above} লক্ষ্য চিহ্নিত আছে; SL স্পষ্ট নয়।'
    return f'{direction} Entry চিহ্নিত আছে; SL ও TP স্পষ্ট নয়।'
