import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import QueueBulkActions, { type QueueBulkActionsProps } from './QueueBulkActions';

const setup = (overrides: Partial<QueueBulkActionsProps> = {}) => {
  const props: QueueBulkActionsProps = {
    statusFilter: 'pending',
    vidType: null,
    channelName: null,
    error: null,
    page: 1,
    pageSize: 50,
    movePending: false,
    moveNotice: null,
    onBulkStatusUpdate: vi.fn(),
    onMovePageToTop: vi.fn(),
    onForget: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  };
  render(<QueueBulkActions {...props} />);
  return props;
};

describe('QueueBulkActions', () => {
  it('states the filter every action will be applied to', () => {
    setup({ vidType: 'shorts', channelName: 'Welding', error: 'true' });

    expect(screen.getByText(/'pending'/)).toBeInTheDocument();
    expect(screen.getByText(/'shorts'/)).toBeInTheDocument();
    expect(screen.getByText(/'Welding'/)).toBeInTheDocument();
    expect(screen.getByText(/'true'/)).toBeInTheDocument();
  });

  it('offers the pending-side actions on the pending filter', () => {
    setup();

    expect(screen.getByRole('button', { name: 'Ignore' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Download Now' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Clear Errors' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add to Queue' })).not.toBeInTheDocument();
  });

  it('offers only Add to Queue on the ignored filter', () => {
    setup({ statusFilter: 'ignore' });

    expect(screen.getByRole('button', { name: 'Add to Queue' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Download Now' })).not.toBeInTheDocument();
  });

  it('names the page the move acts on', async () => {
    const { onMovePageToTop } = setup({ page: 4, pageSize: 50 });

    await userEvent.click(screen.getByRole('button', { name: 'Move page 4 to top' }));

    expect(onMovePageToTop).toHaveBeenCalledTimes(1);
  });

  it('shows that a move is in flight and blocks a second one', async () => {
    setup({ movePending: true, page: 2 });

    const button = screen.getByRole('button', { name: /Moving/ });
    expect(button).toBeDisabled();
  });

  it('reports the move notice as a status message', () => {
    setup({ moveNotice: 'Moved 50 rows to the top of priority order.' });

    expect(screen.getByRole('status')).toHaveTextContent('Moved 50 rows');
  });

  it('asks for confirmation before forgetting, and only then calls out', async () => {
    const { onForget } = setup();

    await userEvent.click(screen.getByRole('button', { name: 'Forget' }));
    expect(onForget).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(onForget).toHaveBeenCalledTimes(1);

    expect(screen.queryByRole('button', { name: 'Confirm' })).not.toBeInTheDocument();
  });

  it('cancels without forgetting', async () => {
    const { onForget } = setup();

    await userEvent.click(screen.getByRole('button', { name: 'Forget' }));
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));

    expect(onForget).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Forget' })).toBeInTheDocument();
  });

  it('sends the status the button stands for', async () => {
    const { onBulkStatusUpdate } = setup();

    await userEvent.click(screen.getByRole('button', { name: 'Download Now' }));
    await userEvent.click(screen.getByRole('button', { name: 'Clear Errors' }));

    expect(onBulkStatusUpdate).toHaveBeenNthCalledWith(1, 'priority');
    expect(onBulkStatusUpdate).toHaveBeenNthCalledWith(2, 'clear_error');
  });
});
