import { useState } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import SettingsField from './SettingsField';

describe('SettingsField', () => {
  it('labels a number field and shows its draft value', () => {
    render(
      <SettingsField
        label="Videos page size"
        name="subscriptions.channel_size"
        type="number"
        value={50}
        oldValue={50}
        setValue={vi.fn()}
        onUpdate={vi.fn()}
      />,
    );

    expect(screen.getByText('Videos page size')).toBeInTheDocument();
    expect(screen.getByRole('spinbutton')).toHaveValue(50);
  });

  it('edits a number through the real setter and saves it under its dotted name', async () => {
    const onUpdate = vi.fn();
    const Harness = () => {
      const [value, setValue] = useState<number | null>(0);
      return (
        <SettingsField
          label="Shorts page size"
          name="subscriptions.shorts_channel_size"
          type="number"
          value={value}
          oldValue={0}
          setValue={setValue}
          onUpdate={onUpdate}
        />
      );
    };
    render(<Harness />);

    const input = screen.getByRole('spinbutton');
    await userEvent.clear(input);
    expect(input).toHaveValue(null);

    await userEvent.type(input, '25');
    await userEvent.click(screen.getByRole('button', { name: 'Update' }));

    expect(onUpdate).toHaveBeenCalledWith('subscriptions.shorts_channel_size', 25);
  });

  it('only offers Update once the draft differs from the stored value', () => {
    const props = {
      label: 'Videos page size',
      name: 'subscriptions.channel_size',
      type: 'number' as const,
      oldValue: 50,
      setValue: vi.fn(),
      onUpdate: vi.fn(),
    };

    const { rerender } = render(<SettingsField {...props} value={50} />);
    expect(screen.queryByRole('button', { name: 'Update' })).not.toBeInTheDocument();

    rerender(<SettingsField {...props} value={75} />);
    expect(screen.getByRole('button', { name: 'Update' })).toBeInTheDocument();
  });

  it('offers reset for a setting that has a stored value', () => {
    render(
      <SettingsField
        label="Videos page size"
        name="subscriptions.channel_size"
        type="number"
        value={50}
        oldValue={50}
        setValue={vi.fn()}
        onUpdate={vi.fn()}
      />,
    );

    expect(screen.getByRole('button', { name: 'reset' })).toBeInTheDocument();
  });

  it('renders a toggle for a boolean setting and reports the checkbox state', async () => {
    const onUpdate = vi.fn();
    render(
      <SettingsField
        label="Fast add"
        name="subscriptions.extract_flat"
        type="toggle"
        value={false}
        onUpdate={onUpdate}
      />,
    );

    const toggle = screen.getByRole('checkbox');
    expect(toggle).not.toBeChecked();

    await userEvent.click(toggle);

    expect(onUpdate).toHaveBeenCalledWith('subscriptions.extract_flat', true);
  });
});
