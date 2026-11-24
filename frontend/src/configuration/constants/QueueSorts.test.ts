import { describe, expect, it } from 'vitest';

import { QUEUE_SORT_HELP, QUEUE_SORT_LABELS, QUEUE_SORTS } from './QueueSorts';

describe('queue sort table', () => {
  it('offers a help line for every order it offers', () => {
    for (const sort of QUEUE_SORTS) {
      expect(QUEUE_SORT_HELP[sort.value], `no help for "${sort.value}"`).toBeDefined();
    }
  });

  it('does not describe an order it does not offer', () => {
    const offered = new Set(QUEUE_SORTS.map(sort => sort.value));
    for (const key of Object.keys(QUEUE_SORT_HELP)) {
      expect(offered.has(key), `help for unknown order "${key}"`).toBe(true);
    }
  });

  it('only queue and priority change what the downloader does', () => {
    const live = QUEUE_SORTS.filter(sort => QUEUE_SORT_HELP[sort.value].live).map(
      sort => sort.value,
    );
    expect(live).toEqual(['queue', 'priority']);
  });

  it('has a unique label per order and matches the backend whitelist', () => {
    const labels = QUEUE_SORTS.map(sort => sort.label);
    expect(new Set(labels).size).toBe(labels.length);
    expect(QUEUE_SORTS.map(sort => sort.value).sort()).toEqual(
      [
        'added-newest',
        'added-oldest',
        'channel',
        'length-longest',
        'length-shortest',
        'priority',
        'published-newest',
        'published-oldest',
        'queue',
        'title',
      ].sort(),
    );
  });

  it('maps every value to its label', () => {
    for (const sort of QUEUE_SORTS) {
      expect(QUEUE_SORT_LABELS[sort.value]).toBe(sort.label);
    }
  });
});
