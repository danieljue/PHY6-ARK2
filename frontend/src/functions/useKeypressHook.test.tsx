import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { useKeyPress } from './useKeypressHook';

const Harness = ({ onKeyDown }: { onKeyDown: () => void }) => {
  useKeyPress('m', onKeyDown);

  return (
    <div>
      <input aria-label="find in this transcript" />
      <textarea aria-label="notes" />
      <div aria-label="rich text" contentEditable suppressContentEditableWarning>
        editable
      </div>
    </div>
  );
};

/**
 * The player binds bare letters on `window`.
 *
 * A `m` typed into the transcript search box must not mute the video, and a `t` must not
 * jump it: a key press belongs to the field that has focus. Outside a field the shortcut
 * still has to fire, or the fix would simply have disabled the player.
 */
describe('useKeyPress', () => {
  it('ignores keys typed into an input', async () => {
    const onKeyDown = vi.fn();
    render(<Harness onKeyDown={onKeyDown} />);

    await userEvent.type(screen.getByLabelText('find in this transcript'), 'm');

    expect(onKeyDown).not.toHaveBeenCalled();
  });

  it('ignores keys typed into a textarea', async () => {
    const onKeyDown = vi.fn();
    render(<Harness onKeyDown={onKeyDown} />);

    await userEvent.type(screen.getByLabelText('notes'), 'm');

    expect(onKeyDown).not.toHaveBeenCalled();
  });

  it('ignores keys typed into a contenteditable element', () => {
    const onKeyDown = vi.fn();
    render(<Harness onKeyDown={onKeyDown} />);

    fireEvent.keyDown(screen.getByLabelText('rich text'), { key: 'm' });

    expect(onKeyDown).not.toHaveBeenCalled();
  });

  it('still fires the shortcut when nothing is being typed into', () => {
    const onKeyDown = vi.fn();
    render(<Harness onKeyDown={onKeyDown} />);

    fireEvent.keyDown(document.body, { key: 'm' });

    expect(onKeyDown).toHaveBeenCalledTimes(1);
  });
});
