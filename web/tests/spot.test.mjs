import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { spotFresh, spotFeed, quoteFresh, snapshotFresh } from '../app/spotView.ts';

test('spot valuation expires and rejects future clocks', () => {
  const q = {event_ms: 1000, fx_event_ms: 1000, bid_cents: 100, ask_cents: null};
  const data = {as_of_ms: 1000, positions: {BTC: {}}, quotes: {BTC: q}};
  assert.equal(spotFresh(data, 6000), true);
  assert.equal(spotFresh(data, 6001), false);
  assert.equal(spotFresh(data, 999), false);
  assert.equal(spotFresh({...data, quotes: {}}, 1000), false);
  assert.equal(snapshotFresh({...data, quotes: {}}, 1000), true);
  assert.equal(snapshotFresh(data, 6001), false);
  assert.equal(snapshotFresh(data, 999), false);
  assert.equal(spotFresh(undefined, 1000), false);
  assert.equal(quoteFresh({...q, fx_event_ms: 999}, 6000), false);
  assert.equal(spotFeed(data, 1000), 'Fresh quotes');
  assert.equal(spotFeed({...data, positions: {BTC: {}, ETH: {}}}, 1000), 'Partial');
  assert.equal(spotFeed({...data, positions: {}, quotes: {}}, 1000), 'No fresh quotes');
  assert.equal(spotFeed(data, 6001), 'Unknown');
  assert.equal(spotFeed(undefined, 1000), 'Unavailable');
});
