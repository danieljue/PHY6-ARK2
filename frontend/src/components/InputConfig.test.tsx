import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import InputConfig from './InputConfig';

const deferred = () => {
  let resolve!: () => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<void>((resolveFn, rejectFn) => {
    resolve = resolveFn;
    reject = rejectFn;
  });

  return { promise, resolve, reject };
};

const renderField = (updateCallback: () => void | Promise<void>) =>
  render(
    <InputConfig
      type="number"
      name="subscriptions.channel_size"
      value={75}
      setValue={vi.fn()}
      oldValue={50}
      updateCallback={updateCallback}
    />,
  );

/**
 * A tick means the archive took the change.
 *
 * The old control painted ✅ immediately after calling the callback, before the request
 * had been sent, and had no failure state at all -- so a refused write looked saved.
 */
describe('InputConfig save feedback', () => {
  it('shows no tick while the write is still in flight', async () => {
    const inFlight = deferred();
    renderField(() => inFlight.promise);

    await userEvent.click(screen.getByRole('button', { name: 'Update' }));

    expect(screen.queryByText('✅')).not.toBeInTheDocument();

    inFlight.resolve();

    expect(await screen.findByText('✅')).toBeInTheDocument();
  });

  it('shows the reason when the write is refused, and no tick', async () => {
    renderField(() =>
      Promise.reject({ status: 403, message: 'You do not have permission to do that.' }),
    );

    await userEvent.click(screen.getByRole('button', { name: 'Update' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Not saved: You do not have permission to do that.',
    );
    expect(screen.queryByText('✅')).not.toBeInTheDocument();
  });

  it('leaves the control usable after a failure', async () => {
    const updateCallback = vi.fn().mockRejectedValueOnce(new Error('the archive answered 500'));

    renderField(updateCallback);

    await userEvent.click(screen.getByRole('button', { name: 'Update' }));
    expect(await screen.findByRole('alert')).toBeInTheDocument();

    updateCallback.mockResolvedValueOnce(undefined);
    await userEvent.click(screen.getByRole('button', { name: 'Update' }));

    expect(await screen.findByText('✅')).toBeInTheDocument();
  });
});
