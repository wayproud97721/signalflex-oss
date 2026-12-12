"""Synthetic signals exercise the parser, gateway, safety checks and final text transport."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from PIL import Image, ImageDraw
import pytest

from signalflex import ai_connections, ai_engine, restricted_posts
from signalflex.ai_extract import numbers_in, rule_parse


CAPTION = "XAUUSD 15m. Wait for a candle close inside the zone before entry"
LABELS = "BUY ZONE 4192.00 - 4196.00, TP1 4204.00, TP2 4212.00, TP3 4222.00, SL 4185.00"
SELL = """GOLD SELL LIMIT
Entry 1: 4240
Entry 2: 4245
SL 4252
TP1 4230
TP2 4218
Wait for rejection from the zone then enter"""
CHART = dict(kind="analysis", symbol="XAUUSD", timeframe="M15", direction=None,
             entry_zone_low=None, entry_zone_high=None, stop_loss=None,
             take_profits=["4204.00", "4212.00", "4222.00"], visible_text=LABELS)
TEXT = dict(kind="signal", symbol="XAUUSD", direction="SELL", order_type="limit",
            entry_price=None, uncertain_fields=["entry_price"], stop_loss="4252",
            take_profits=["4230", "4218"])
GOLDEN = Path(__file__).parent / "golden" / "owner_signals"
FOOTER = "📡 Sample channel · 4 Jan, 3:04 AM"


def chart(labels):
    picture = Image.new("RGB", (780, 300), "white")
    ImageDraw.Draw(picture).text((20, 20), labels, fill="black")
    stream = BytesIO()
    picture.save(stream, "PNG")
    return stream.getvalue()


def posted(monkeypatch, source, answer, *, second=None, models=("sample/vision:free",), standardized=True):
    """No network. Only provider, persistence and destination are mocked."""
    image = chart(answer["visible_text"]) if second is not None else None
    rows = [dict(id=i, provider="openrouter", model=model) for i, model in enumerate(models)]
    rows.append(dict(id=99, provider="openrouter", model="paid/vision"))
    monkeypatch.setattr(ai_connections, "chain", AsyncMock(return_value=(rows, rows)))
    calls = []

    async def attempt(pool, row, prompt, schema, data, mime, **options):
        assert row["id"] != 99
        assert bool(data) == bool(image)
        calls.append(row["model"])
        return deepcopy(second if second and len(calls) > 1 else answer), {"model": row["model"]}

    monkeypatch.setattr(ai_connections, "attempt_once", attempt)
    pool = SimpleNamespace(execute=AsyncMock())
    job = dict(id=1, revision=1, input_text=source, image=image, image_mime="image/png" if image else None,
               origin="restricted_source", source_id=17, telegram_message_id=42, sender_trusted=True,
               source_label="Sample channel", standardized_output=standardized,
               posted_at=datetime(2026, 1, 3, 21, 4, tzinfo=timezone.utc))
    config = dict(ai_engine.DEFAULTS, analysis_max_age_minutes=0, analysis_hold_uncertain=False)

    async def run():
        status = await ai_engine.process(pool, job, config, restricted_posts.FreeRouter(pool))
        assert status == "approved"
        args = pool.execute.await_args.args
        job["output_text"] = args[6]
        sender = SimpleNamespace(verify=AsyncMock(), send_message=AsyncMock(return_value=SimpleNamespace(id=51)))
        assert await ai_engine.send_job(job, {}, -100, None, sender_factory=lambda _: sender) == [51]
        sender.send_message.assert_awaited_once()
        assert calls and (not image or len(calls) >= 2)
        output = sender.send_message.await_args.args[1]
        assert output.endswith(FOOTER)
        return output, json.loads(args[7]) if standardized else {}, calls

    return asyncio.run(run())


@pytest.mark.parametrize("standardized", [True, False])
def test_caption_and_two_free_chart_reads_to_post(monkeypatch, standardized):
    output, facts, calls = posted(monkeypatch, CAPTION, CHART, second=CHART, standardized=standardized)
    assert calls == ["sample/vision:free"] * 2
    for field in ["XAUUSD | BUY SIGNAL", "Timeframe: 15M", "Entry Zone: 4192.00 – 4196.00",
                  "Stop Loss: 4185.00", "TP1: 4204.00", "TP2: 4212.00", "TP3: 4222.00",
                  "Wait: candle close inside the zone before entry", "🔎 চার্ট থেকে পড়া"]:
        assert field in output, output
    assert output == (GOLDEN / "captioned_zone.txt").read_text("utf8").rstrip()
    if standardized:
        assert facts["classification"] == "NEW BUY SIGNAL" and facts["validation_status"] == "VALIDATED"
        assert facts["direction"] == "BUY" and facts["stop_loss"] == "4185.00"
        assert (facts["entry_minimum"], facts["entry_maximum"]) == ("4192.00", "4196.00")


@pytest.mark.parametrize("standardized", [True, False])
def test_numbered_entries_to_post(monkeypatch, standardized):
    output, facts, _ = posted(monkeypatch, SELL, TEXT, standardized=standardized)
    for field in ["XAUUSD | SELL LIMIT SIGNAL", "Entry 1: 4240", "Entry 2: 4245",
                  "Stop Loss: 4252", "TP1: 4230", "TP2: 4218", "Wait: rejection from the zone, then enter"]:
        assert field in output, output
    assert output == (GOLDEN / "numbered_entries.txt").read_text("utf8").rstrip()
    if standardized:
        assert facts["classification"] == "NEW SELL SIGNAL"
        assert facts["entry_prices"] == ["4240", "4245"] and facts["entry_numbers"] == [1, 2]
        assert facts["stop_loss"] == "4252" and facts["take_profits"] == ["4230", "4218"]
        assert facts["validation_status"] == "VALIDATED"


def test_duplicate_ordinals_only_suppress_the_disputed_slots():
    source = "E1: 4240 E1: 4241 E2: 4245 TP1: 4220 TP1: 4221 TP2: 4210"
    item, complete = rule_parse(source)
    assert not complete and not numbers_in(source).intersection({1, 2})
    assert item["conflicting_levels"] == {"entry_prices": [1], "take_profits": [1]}
    assert item["entry_price"] == "4245" and item["entry_numbers"] == [2]
    assert item["take_profits"] == ["4210"] and item["take_profit_numbers"] == [2]


def test_second_free_family_preferred(monkeypatch):
    models = ("google/a:free", "google/b:free", "qwen/c:free")
    _, _, calls = posted(monkeypatch, CAPTION, CHART, second=CHART, models=models)
    assert calls[:2] == [models[0], models[2]]


def test_chart_disagreement_preserves_target_ordinals(monkeypatch):
    other = dict(CHART, visible_text=LABELS.replace("4212.00", "4211.00"),
                 take_profits=["4204.00", "4211.00", "4222.00"])
    output, facts, _ = posted(monkeypatch, CAPTION, CHART, second=other)
    assert "4211.00" not in output and "4212.00" not in output and "TP2:" not in output
    assert "TP1: 4204.00" in output and "TP3: 4222.00" in output and "Stop Loss: 4185.00" in output
    assert facts["take_profits"] == ["4204.00", "4222.00"] and facts["take_profit_numbers"] == [1, 3]
    assert output.count("Check:") == 1


def test_chart_uses_explicit_labels_over_misassigned_model_roles(monkeypatch):
    raw = dict(CHART, stop_loss="4189.00", entry_zone_low="4181.00", entry_zone_high="4182.00",
               visible_text=LABELS + "\nCurrent price 4189.00\nAxis 4181.00 4182.00")
    output, _, _ = posted(monkeypatch, CAPTION, raw, second=raw)
    assert "Stop Loss: 4185.00" in output and "Entry Zone: 4192.00 – 4196.00" in output
    assert all(bare not in output for bare in ["4189.00", "4181.00", "4182.00"])


@pytest.mark.parametrize("label", ["SL 4200.00", "Current 4185.00", "Axis 4185.00", "4185.00"])
def test_unjustified_stop_is_not_published(monkeypatch, label):
    raw = dict(CHART, visible_text=LABELS.replace("SL 4185.00", label), stop_loss=label.split()[-1])
    output, facts, _ = posted(monkeypatch, CAPTION, raw, second=raw)
    assert "Stop Loss:" not in output and label.split()[-1] not in output and not facts["stop_loss"]
    assert "TP1: 4204.00" in output and "TP3: 4222.00" in output


def test_current_quote_cannot_double_as_a_stop(monkeypatch):
    raw = dict(CHART, chart_labels=[dict(role="current", price="4185.00", evidence="Live ticker")])
    output, facts, _ = posted(monkeypatch, CAPTION, raw, second=raw)
    assert "4185.00" not in output and not facts["stop_loss"]
    assert "TP1: 4204.00" in output


def test_text_conflict_is_local(monkeypatch):
    raw = dict(TEXT, stop_loss="4258")
    output, facts, _ = posted(monkeypatch, SELL, raw)
    assert "4258" not in output and "4252" not in output and not facts["stop_loss"]
    assert "Entry 1: 4240" in output and "Entry 2: 4245" in output and "TP2: 4218" in output
    assert output.count("Check:") == 1


def test_no_stop_or_targets_remains_market_view(monkeypatch):
    raw = dict(CHART, visible_text="BUY ZONE 4192.00 - 4196.00", take_profits=[])
    output, _, _ = posted(monkeypatch, CAPTION, raw, second=raw)
    assert "MARKET VIEW" in output and "SIGNAL" not in output
    assert "4192.00 – 4196.00" in output and "Wait:" in output


@pytest.mark.parametrize("text,expected", [
    ("GOLD SELL LIMIT\nEntry 1: 4240\nEntry 2: 4245", dict(entry_prices=["4240", "4245"])),
    ("E1: 4240\nE2: 4245", dict(entry_prices=["4240", "4245"], entry_numbers=[1, 2])),
    ("1st entry: 4240\n2nd entry: 4245", dict(entry_prices=["4240", "4245"])),
    ("Entry 1/2: 4240 / 4245", dict(entry_prices=["4240", "4245"])),
    ("Entry 2: 4245", dict(entry_price="4245", entry_numbers=[2])),
    ("BUY ZONE 4192 - 4196", dict(direction="BUY", entry_zone_low="4192", entry_zone_high="4196")),
    ("XAUUSD BUY ZONE 4192.00 – 4196.00 SL 4185.00",
     dict(entry_zone_low="4192.00", entry_zone_high="4196.00", stop_loss="4185.00")),
    ("SELL ZONE 4245-4240 TP 4230", dict(direction="SELL", entry_zone_low="4240", entry_zone_high="4245")),
    ("EUR/USD BUY LIMIT 1.08250 SL 1.08000 TP 1.08500", dict(entry_price="1.08250", symbol="EURUSD")),
    ("Sell gold @ 2,355 - 2,358", dict(entry_zone_low="2,355", entry_zone_high="2,358")),
    ("🟢 XAUUSD BUY NOW 2350.50\n🛑 SL 2340\n🎯 TP1: 2360", dict(entry_price="2350.50", take_profits=["2360"])),
    ("GOLD SELL STOP 4211 SL 4221", dict(order_type="stop", entry_price="4211")),
    ("TP: 4204, 4212, 4222", dict(take_profits=["4204", "4212", "4222"])),
    ("TP 4230 / 4218", dict(take_profits=["4230", "4218"])),
    ("TP1: 4204.00 TP2: 4212.0 TP3: OPEN", dict(take_profits=["4204.00", "4212.0"])),
    ("TP1 OPEN\nTP2: 4212\nTP3: 4222", dict(take_profits=["4212", "4222"], take_profit_numbers=[2, 3])),
    ("TP3: OPEN", dict(take_profits=[])),
    ("TP open", dict(take_profits=[])),
    ("Entry 1:\nEntry 2:\nSL 4252", dict(entry_price=None, stop_loss="4252")),
    ("TP1:\nTP2:\nTP3:", dict(take_profits=[])),
    ("গোল্ড বাই ৪১৯০ এসএল ৪১৮০ টিপি ৪২০০", dict(direction="BUY", entry_price="4190", stop_loss="4180", take_profits=["4200"])),
    ("সোনা সেল লিমিট\nএন্ট্রি ৪২৪০\nস্টপ লস ৪২৫২", dict(direction="SELL", entry_price="4240", stop_loss="4252")),
    ("XAUUSD SELL\nএন্ট্রি ১: ৪২৪০\nএন্ট্রি ২: ৪২৪৫", dict(entry_prices=["4240", "4245"])),
    ("GOLD BUY\nএন্ট্রি জোন ৪১৯২ - ৪১৯৬\nSL 4185", dict(entry_zone_low="4192", entry_zone_high="4196")),
    ("🎯 টিপি ১: ৪২০৪\n🎯 টিপি ২: ৪২১২", dict(take_profits=["4204", "4212"])),
    ("এন্ট্রি: 1.08100\nস্টপলস: 1.07800\nTP 1.08800", dict(entry_price="1.08100", stop_loss="1.07800")),
    ("টেক প্রফিট ৪২০৪", dict(take_profits=["4204"])),
    ("TP1 hit, TP2 next", dict(take_profits=[])),
    ("TP2 হিট", dict(take_profits=[])),
    ("TP1 ✅ TP2 ✅", dict(take_profits=[])),
    ("XAUUSD 15m. Wait for a candle close inside the zone before entry", dict(entry_price=None, take_profits=[])),
    ("Axis: 4245 4250 4255\nCurrent price 4247", dict(entry_price=None, stop_loss=None, take_profits=[])),
])
def test_written_formats_preserve_values_and_roles(text, expected):
    parsed, _ = rule_parse(text)
    assert {key: parsed.get(key) for key in expected} == expected


@pytest.mark.parametrize("text", [
    "Good morning everyone", "আমি কি গোল্ড কিনব?", "Should I buy gold?", "TP1 hit. Move SL to entry",
    "EURUSD BUY 1.0850 SL 1.0830 TP 1.0900\nGBPUSD SELL 1.2500 SL 1.2600 TP 1.2400",
    "XAUUSD BUY ZONE 4192 - 4196", "Entry 1:\nTP3: OPEN", "BUY ZONE 4192 - 4196",
])
def test_non_signals_and_ambiguous_posts_are_not_complete_signals(text):
    assert not rule_parse(text)[1]


def test_explicit_secondary_areas_only(monkeypatch):
    output, _, _ = posted(monkeypatch, SELL + "\nSupply 4255-4260\nKey levels: 4262, 4264", TEXT)
    assert "Supply: 4255 – 4260" in output and "Levels: 4262, 4264" in output
    labels = LABELS + "\nSupport 4182.00\nResistance 4226\nCurrent price: 4185.00"
    first = dict(CHART, visible_text=labels, key_levels=["4185", "4212"])
    second = dict(first, visible_text=labels.replace("4226", "4227").replace("4212", "4213"))
    output, _, _ = posted(monkeypatch, CAPTION, first, second=second)
    assert "Support: 4182.00" in output and "TP3: 4222.00" in output
    assert all(v not in output for v in ("4226", "4227", "4185", "4212", "4213"))


def test_sparse_levels_survive_saved_replay():
    from signalflex.ai_api import saved_reading
    from signalflex.ai_levels import resolve_levels
    from signalflex import ai_analysis
    source = SELL.replace("TP1 4230", "TP1 OPEN")
    raw = dict(TEXT, take_profits=["4218"], _verified_levels=True)
    cleaned = ai_analysis.clean(raw, source_text=source)
    assert not cleaned.get("_verified_levels")
    result, _ = resolve_levels(cleaned, [], source)
    saved = saved_reading(json.loads(json.dumps(result)), source)
    assert saved["entry_prices"] == ["4240", "4245"]
    assert saved["take_profit_numbers"] == [2]
