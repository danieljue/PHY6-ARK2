// jest-dom's matchers (toBeInTheDocument, toHaveTextContent, ...) for vitest's expect.
import '@testing-library/jest-dom/vitest';

// jsdom has no layout engine, so scroll APIs a component may call are stubbed.
// Tests assert on state and rendered output, never on scroll geometry.
if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = () => {};
}
