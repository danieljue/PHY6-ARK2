import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import SortHelpLine from './SortHelpLine';

describe('SortHelpLine', () => {
  it('says out loud that a live order is what gets downloaded', () => {
    render(<SortHelpLine sortKey="priority" />);
    expect(screen.getByText('Live order')).toBeInTheDocument();
    expect(screen.queryByText(/download order unchanged/)).not.toBeInTheDocument();
  });

  it('marks a view-only order as not changing the download order', () => {
    render(<SortHelpLine sortKey="published-newest" />);
    expect(screen.getByText('View only')).toBeInTheDocument();
    expect(screen.getByText(/download order unchanged/)).toBeInTheDocument();
  });

  it('renders nothing for an order it has no help for', () => {
    const { container } = render(<SortHelpLine sortKey="not-a-sort" />);
    expect(container).toBeEmptyDOMElement();
  });
});
