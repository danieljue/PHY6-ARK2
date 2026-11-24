import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import Button from './Button';

describe('Button', () => {
  it('renders its label and forwards a click', async () => {
    const onClick = vi.fn();
    render(<Button label="Download now" onClick={onClick} />);

    await userEvent.click(screen.getByRole('button', { name: 'Download now' }));

    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it('keeps the accessible name when the label is an element', () => {
    render(
      <Button>
        <span>Grid</span>
      </Button>,
    );

    expect(screen.getByRole('button', { name: 'Grid' })).toBeInTheDocument();
  });

  it('does not fire while disabled', async () => {
    const onClick = vi.fn();
    render(<Button label="Delete" onClick={onClick} disabled />);

    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));

    expect(onClick).not.toHaveBeenCalled();
  });
});
