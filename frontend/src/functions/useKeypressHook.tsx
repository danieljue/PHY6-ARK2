import { useEffect, useEffectEvent, useRef, useState } from 'react';

/**
 * True when a key press is going into something the reader is typing in.
 *
 * The player binds bare letters -- m, p, f, c, t -- on `window`, so without this a `c`
 * in the transcript search box toggles subtitles and a `t` jumps the video instead of
 * typing a letter. Typing must belong to the field that has focus.
 */
const isTypingTarget = (target: EventTarget | null): boolean => {
  if (!(target instanceof HTMLElement)) {
    return false;
  }

  if (target.isContentEditable) {
    return true;
  }

  // In a rich-text editor the key event lands on a child of the editable box, and some
  // environments (jsdom included) do not implement `isContentEditable` at all, so the
  // attribute on the nearest editable ancestor is the dependable check.
  if (target.closest('[contenteditable]:not([contenteditable="false"])') !== null) {
    return true;
  }

  const tag = target.tagName;

  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
};

// source: https://thibault.sh/react-hooks/use-key-press
export function useKeyPress(targetKey: string, onKeyDown?: () => void, onKeyUp?: () => void) {
  const [isKeyPressed, setIsKeyPressed] = useState(false);
  const isKeyPressedRef = useRef(false);
  const handleKeyDownEvent = useEffectEvent(() => {
    onKeyDown?.();
  });
  const handleKeyUpEvent = useEffectEvent(() => {
    onKeyUp?.();
  });

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (isTypingTarget(event.target)) {
        return;
      }

      if (
        event.key === targetKey &&
        !event.ctrlKey &&
        !event.metaKey &&
        !event.altKey &&
        !event.altKey
      ) {
        if (isKeyPressedRef.current) {
          return;
        }

        isKeyPressedRef.current = true;
        setIsKeyPressed(true);
        handleKeyDownEvent();
      }
    };

    const handleKeyUp = (event: KeyboardEvent) => {
      // Also ignored while typing: a keyup in a field must not report a release for a
      // press that was never ours, and must not run the key-up action either.
      if (isTypingTarget(event.target)) {
        return;
      }

      if (event.key === targetKey) {
        isKeyPressedRef.current = false;
        setIsKeyPressed(false);
        handleKeyUpEvent();
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    window.addEventListener('keyup', handleKeyUp);

    return () => {
      window.removeEventListener('keydown', handleKeyDown);
      window.removeEventListener('keyup', handleKeyUp);
    };
  }, [targetKey]);

  return isKeyPressed;
}
