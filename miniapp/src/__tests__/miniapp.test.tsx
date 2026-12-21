import { describe, expect, it } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import App from '../app/App';
import { OmnitrixLogo } from '../components/OmnitrixLogo';
import { computeTopUpDelta } from '../screens/EcSubViews';

describe('Plumber Satellite Mini App', () => {
  it('renders the exact user-provided Omnitrix SVG verbatim', () => {
    const { container } = render(<OmnitrixLogo size={28} />);
    const svg = container.querySelector('svg');
    expect(svg).toHaveAttribute('viewBox', '0 0 736 736');
    expect(svg?.getAttribute('aria-label')).toBe('Original Omnitrix symbol');
    const circle = svg?.querySelector('circle');
    expect(circle).toHaveAttribute('fill', '#000000');
    const path = svg?.querySelector('path');
    expect(path).toHaveAttribute('fill', '#9AFC42');
    expect(path?.getAttribute('d')).toContain('M 358,42');
  });

  it('uses confession-first access for unregistered users and hides Funds/EC/Owner tabs', () => {
    render(<App initialRolePreview="unregistered" initialDemoMode />);
    expect(screen.getByRole('button', { name: 'Feed' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Campus' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Profile' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Funds' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Plumber' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Master Control' })).not.toBeInTheDocument();

    // Campus triggers registration gate
    fireEvent.click(screen.getByRole('button', { name: 'Campus' }));
    expect(screen.getByText('Major Registration Required')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Register' })).toBeInTheDocument();
  });

  it('shows Funds for integrated student without EC/Owner tabs', () => {
    render(<App initialRolePreview="student" initialDemoMode />);
    expect(screen.getByRole('button', { name: 'Funds' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Plumber' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Master Control' })).not.toBeInTheDocument();
  });

  it('shows Plumber tab for active EC and enforces partial top-up cap math', () => {
    expect(computeTopUpDelta(25000, 10000, 30000)).toBe(5000);
    expect(computeTopUpDelta(30000, 5000, 30000)).toBe(0);
    expect(computeTopUpDelta(0, 12000, 30000)).toBe(12000);

    render(<App initialRolePreview="ec" initialDemoMode />);
    expect(screen.getByRole('button', { name: 'Plumber' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Master Control' })).not.toBeInTheDocument();
  });

  it('shows Master Control tab with 7-major switcher for Owner', () => {
    render(<App initialRolePreview="owner" initialDemoMode />);
    const ownerTab = screen.getByRole('button', { name: 'Master Control' });
    expect(ownerTab).toBeInTheDocument();
    fireEvent.click(ownerTab);
    expect(screen.getByRole('button', { name: 'CEIT' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'CIVIL' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'ARCHI' })).toBeInTheDocument();
  });

  it('toggles single-vote ❤️ / 🔥 / 💀 reactions and opens 3-mode composer', () => {
    render(<App initialRolePreview="student" initialDemoMode />);
    const loveButtons = screen.getAllByRole('button', { name: 'Love reaction' });
    const initialText = loveButtons[0].textContent || '0';
    fireEvent.click(loveButtons[0]);
    expect(loveButtons[0]).toHaveAttribute('aria-pressed', 'true');
    expect(loveButtons[0].textContent).not.toBe(initialText);

    fireEvent.click(screen.getByRole('button', { name: 'New Post' }));
    expect(screen.getByRole('button', { name: 'Post' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Named' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Anonymous' })).toBeInTheDocument();
  });

  it('in Live mode never falls back to demo posts on API failure and shows Retry', async () => {
    const originalFetch = globalThis.fetch;
    globalThis.fetch = async () =>
      new Response(JSON.stringify({ detail: 'Database offline' }), {
        status: 503,
        headers: { 'Content-Type': 'application/json' },
      });
    try {
      render(<App initialRolePreview="unregistered" initialDemoMode={false} />);
      expect(await screen.findByText('Could not load feed')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
      expect(screen.queryByText(/Lab 304 မှာ အနက်ရောင် ထီး/)).not.toBeInTheDocument();
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});
