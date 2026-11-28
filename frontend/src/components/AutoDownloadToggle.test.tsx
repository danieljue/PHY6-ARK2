import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import APIClient from '../functions/APIClient';
import AutoDownloadToggle from './AutoDownloadToggle';

vi.mock('../functions/APIClient', () => ({ default: vi.fn() }));

const mockedClient = vi.mocked(APIClient);

const ok = (body: Record<string, unknown>) => ({ status: 200, data: body }) as never;

/**
 * The switch has to be right about two different things: what it says, and what it
 * does when the request does not land. A knob that stays where it was dragged after a
 * failure tells the operator their archive is downloading when it is not -- the same
 * class of lie as a button that reports "queued" forever.
 */
describe('AutoDownloadToggle', () => {
  beforeEach(() => {
    mockedClient.mockReset();
  });

  it('reports the state the archive is actually in', async () => {
    mockedClient.mockResolvedValue(ok({ enabled: false }));

    render(<AutoDownloadToggle />);

    expect(await screen.findByText('OFF')).toBeTruthy();
    expect(screen.getByRole('switch').getAttribute('aria-checked')).toBe('false');
    expect(mockedClient).toHaveBeenCalledWith('/api/download/auto/');
  });

  it('moves the knob on click and sends the value the operator chose', async () => {
    mockedClient.mockResolvedValueOnce(ok({ enabled: false }));
    mockedClient.mockResolvedValueOnce(ok({ enabled: true, started_task: 'task-1' }));

    render(<AutoDownloadToggle />);
    await screen.findByText('OFF');

    await userEvent.click(screen.getByRole('switch'));

    expect(await screen.findByText('ON')).toBeTruthy();
    expect(mockedClient).toHaveBeenLastCalledWith('/api/download/auto/', {
      method: 'PUT',
      body: { enabled: true },
    });
    expect(await screen.findByText(/Run dispatched/i)).toBeTruthy();
  });

  it('puts the knob back when the write fails, and says so', async () => {
    mockedClient.mockResolvedValueOnce(ok({ enabled: true }));
    mockedClient.mockResolvedValueOnce({ status: 400, data: {} } as never);

    render(<AutoDownloadToggle />);
    await screen.findByText('ON');

    await userEvent.click(screen.getByRole('switch'));

    await waitFor(() => {
      expect(screen.getByRole('switch').getAttribute('aria-checked')).toBe('true');
    });
    expect(screen.getByText(/did not take that change/i)).toBeTruthy();
  });

  it('does not claim a state it could not read', async () => {
    mockedClient.mockRejectedValue(new Error('offline'));

    render(<AutoDownloadToggle />);

    expect(await screen.findByText('unknown')).toBeTruthy();
    expect(screen.getByRole('switch')).toBeDisabled();
  });
});
