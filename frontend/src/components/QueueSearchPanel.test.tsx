import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { QUEUE_SORTS } from '../configuration/constants/QueueSorts';
import QueueSearchPanel from './QueueSearchPanel';

const aggs = [
  { key: ['Welding', 'chan-1'], key_as_string: 'chan-1', doc_count: 42 },
  { key: ['Machining', 'chan-2'], key_as_string: 'chan-2', doc_count: 7 },
];

const setup = (overrides: Partial<Parameters<typeof QueueSearchPanel>[0]> = {}) => {
  const onParamChange = vi.fn();
  const onSearchInputChange = vi.fn();
  render(
    <QueueSearchPanel
      vidType={null}
      channel={null}
      error={null}
      sort="queue"
      searchInput=""
      channelAggs={aggs}
      onParamChange={onParamChange}
      onSearchInputChange={onSearchInputChange}
      {...overrides}
    />,
  );
  return { onParamChange, onSearchInputChange };
};

describe('QueueSearchPanel', () => {
  it('reports a chosen filter as its value', async () => {
    const { onParamChange } = setup();

    await userEvent.selectOptions(screen.getByDisplayValue('all types'), 'videos');

    expect(onParamChange).toHaveBeenCalledWith('vid-type', 'videos');
  });

  it('drops the param when a filter returns to "all"', async () => {
    const { onParamChange } = setup({ vidType: 'shorts' });

    const select = screen.getByDisplayValue('Shorts');
    await userEvent.selectOptions(select, 'all');

    expect(onParamChange).toHaveBeenCalledWith('vid-type', null);
  });

  it('lists channels with their queue counts', () => {
    setup();
    expect(screen.getByRole('option', { name: 'Welding (42)' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Machining (7)' })).toBeInTheDocument();
  });

  it('hides the channel filter when there is nothing to choose between', () => {
    setup({ channelAggs: [aggs[0]] });
    expect(screen.queryByRole('option', { name: /all channels/ })).not.toBeInTheDocument();
  });

  it('offers every sort order, and omits the param for the default order', async () => {
    const { onParamChange } = setup();

    const sort = screen.getByDisplayValue(QUEUE_SORTS[0].label);
    for (const option of QUEUE_SORTS) {
      expect(screen.getByRole('option', { name: option.label })).toBeInTheDocument();
    }

    await userEvent.selectOptions(sort, 'priority');
    expect(onParamChange).toHaveBeenCalledWith('sort', 'priority');

    await userEvent.selectOptions(sort, 'queue');
    expect(onParamChange).toHaveBeenLastCalledWith('sort', null);
  });

  it('only offers Clear once there is text to clear', async () => {
    const { onSearchInputChange } = setup({ searchInput: 'lathe' });

    await userEvent.click(screen.getByRole('button', { name: 'Clear' }));

    expect(onSearchInputChange).toHaveBeenCalledWith('');
  });

  it('has no Clear button on an empty search', () => {
    setup();
    expect(screen.queryByRole('button', { name: 'Clear' })).not.toBeInTheDocument();
  });

  it('reports typed text without owning it', async () => {
    const { onSearchInputChange } = setup();

    await userEvent.type(screen.getByRole('textbox'), 'channel:welding');

    expect(onSearchInputChange).toHaveBeenCalled();
  });
});
