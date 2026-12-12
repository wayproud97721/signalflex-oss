"""Reconstructed level charts, drawn only from verified values.

No candles, prices or shapes are invented: the image shows the verified entry,
stop loss, take profit and support/resistance levels as labelled horizontal
lines on a price scale, and it is permanently marked as a reconstruction with a
SignalFlex watermark so it can never pass as the original chart.
"""
import io
from PIL import Image, ImageDraw, ImageFont
from signalflex.ai_extract import number

WIDTH, HEIGHT = 1280, 720
LABEL = 'RECONSTRUCTED FROM VERIFIED LEVELS · NOT THE ORIGINAL CHART'


def font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow without FreeType
        return ImageFont.load_default()


def levels(signal):
    rows = []
    if signal.get('entry_zone_low') and signal.get('entry_zone_high'):
        rows += [('Entry zone', signal['entry_zone_low'], (59, 130, 246)), ('Entry zone', signal['entry_zone_high'], (59, 130, 246))]
    elif signal.get('entry_price'):
        rows.append(('Entry', signal['entry_price'], (59, 130, 246)))
    if signal.get('stop_loss'):
        rows.append(('SL', signal['stop_loss'], (220, 38, 38)))
    rows += [(f'TP{i}', v, (22, 163, 74)) for i, v in enumerate(signal.get('take_profits') or [], 1)]
    rows += [('Support', v, (148, 163, 184)) for v in signal.get('support_levels') or []]
    rows += [('Resistance', v, (245, 158, 11)) for v in signal.get('resistance_levels') or []]
    for zone in signal.get('zones') or []:  # restricted-channel analysis
        rows += [(str(zone.get('label') or 'Zone')[:22], zone[k], (168, 85, 247)) for k in ('low', 'high') if zone.get(k)]
    rows += [('Level', v, (148, 163, 184)) for v in signal.get('key_levels') or []]
    return [(name, text, colour, number(text)) for name, text, colour in rows if number(text) is not None]


def render_levels_chart(signal):
    rows = levels(signal)
    if not rows:
        raise ValueError('No verified levels to draw')
    image = Image.new('RGB', (WIDTH, HEIGHT), (15, 23, 42))
    draw = ImageDraw.Draw(image)
    title = '  ·  '.join(x for x in (signal.get('symbol'), signal.get('direction'), signal.get('timeframe')) if x)
    draw.text((40, 28), title, fill=(241, 245, 249), font=font(40))
    draw.rectangle((0, HEIGHT - 56, WIDTH, HEIGHT), fill=(30, 41, 59))
    draw.text((40, HEIGHT - 42), LABEL, fill=(250, 204, 21), font=font(24))
    top, bottom, left, right = 110, HEIGHT - 90, 60, WIDTH - 260
    values = [float(r[3]) for r in rows]
    high, low = max(values), min(values)
    span = (high - low) or max(abs(high) * 0.01, 1.0)
    pad = span * 0.08
    high, low = high + pad, low - pad
    draw.rectangle((left, top, right, bottom), outline=(51, 65, 85), width=2)
    if signal.get('entry_zone_low') and signal.get('entry_zone_high'):
        a, b = float(number(signal['entry_zone_low'])), float(number(signal['entry_zone_high']))
        y1, y2 = sorted(int(top + (high - v) / (high - low) * (bottom - top)) for v in (a, b))
        draw.rectangle((left, y1, right, y2), fill=(30, 58, 138))
    label_y = top - 40
    for name, text, colour, value in sorted(rows, key=lambda r: r[3], reverse=True):
        y = int(top + (high - float(value)) / (high - low) * (bottom - top))
        for x in range(left, right, 18):
            draw.line((x, y, min(x + 10, right), y), fill=colour, width=3)
        label_y = max(y - 15, label_y + 30)  # never let two labels overlap
        draw.text((right + 16, label_y), f'{name}  {text}', fill=colour, font=font(26))
    watermark = Image.new('RGBA', image.size, (0, 0, 0, 0))
    mark = ImageDraw.Draw(watermark)
    mark.text((WIDTH // 2 - 260, HEIGHT // 2 - 60), 'SignalFlex', fill=(255, 255, 255, 38), font=font(110))
    image = Image.alpha_composite(image.convert('RGBA'), watermark.rotate(18, center=(WIDTH // 2, HEIGHT // 2))).convert('RGB')
    out = io.BytesIO()
    image.save(out, 'PNG', optimize=True)
    return out.getvalue()
