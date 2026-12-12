import pytest
from scripts.replay_restricted import samples, score


def test_offline_replay_scores_checked_fields_and_holds_chart_without_second_reading():
    fixtures = list(samples())
    result = score(fixtures)
    assert result['kind']['correct'] == 7
    assert result['stop_loss'] == {'correct': 4, 'held': 1, 'wrong': 0}
    assert not any(row['wrong'] for row in result.values())
    chart = next(f for f in fixtures if f['image'])
    chart['readings'].pop()
    assert score([chart])['entry_price']['held'] == 1


def test_offline_replay_detects_mismatches_and_never_uses_paid_recordings():
    case = next(samples())
    case['expected']['symbol'] = 'XAGUSD'
    assert score([case])['symbol']['wrong'] == 1
    case['readings'][0]['model'] = 'paid/model'
    with pytest.raises(ValueError):
        score([case])
