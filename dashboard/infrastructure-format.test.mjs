import test from 'node:test';
import assert from 'node:assert/strict';
import {fmtPct, fmtMem, fmtRate} from './infrastructure-format.mjs';

test('history and live charts use the same precision and decimal unit boundaries', () => {
  assert.equal(fmtPct(23.75), '23.8%');
  assert.equal(fmtMem(950e6), '950 MB');
  assert.equal(fmtMem(1e9), '1.00 GB');
  assert.equal(fmtRate(125e3), '1000 kbit/s');
  assert.equal(fmtRate(1e6), '8.0 Mbit/s');
  for (const format of [fmtPct, fmtMem, fmtRate]) {
    assert.equal(format(null), '\u2014');
    assert.equal(format(Infinity), '\u2014');
  }
});
