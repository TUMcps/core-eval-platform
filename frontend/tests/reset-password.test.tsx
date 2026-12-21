import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const authApi = vi.hoisted(() => ({ confirmPasswordReset: vi.fn() }));

vi.mock('../src/api', () => ({
  authApi,
  apiErrorMessage: (_error: unknown, fallback: string) => fallback,
}));

import ResetPasswordPage from '../src/pages/ResetPasswordPage';

function renderPage() {
  render(
    <MemoryRouter initialEntries={['/reset-password/abc/def-123']}>
      <Routes>
        <Route path="/reset-password/:uid/:token" element={<ResetPasswordPage />} />
        <Route path="/login" element={<div>Login page</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

function fill(password: string, confirm: string) {
  fireEvent.change(screen.getByLabelText(/^New password/), { target: { value: password } });
  fireEvent.change(screen.getByLabelText(/^Repeat the new password/), { target: { value: confirm } });
  fireEvent.click(screen.getByRole('button', { name: 'Set password' }));
}

describe('ResetPasswordPage', () => {
  beforeEach(() => vi.clearAllMocks());

  it('sends the link parts and the new password, then offers the login', async () => {
    authApi.confirmPasswordReset.mockResolvedValue(undefined);
    renderPage();
    fill('a-new-password', 'a-new-password');
    await screen.findByText(/Your password is set/);
    expect(authApi.confirmPasswordReset).toHaveBeenCalledWith('abc', 'def-123', 'a-new-password');
    expect(screen.getByRole('link', { name: 'Log in' })).toHaveAttribute('href', '/login');
  });

  it('does not call the API when the two passwords differ', () => {
    renderPage();
    fill('a-new-password', 'another-password');
    expect(screen.getByText('The two passwords are not the same.')).toBeInTheDocument();
    expect(authApi.confirmPasswordReset).not.toHaveBeenCalled();
  });

  it('does not call the API for a short password', () => {
    renderPage();
    fill('short', 'short');
    expect(screen.getByText(/at least 8 characters/)).toBeInTheDocument();
    expect(authApi.confirmPasswordReset).not.toHaveBeenCalled();
  });

  it('shows an error and keeps the form when the link is refused', async () => {
    authApi.confirmPasswordReset.mockRejectedValue(new Error('400'));
    renderPage();
    fill('a-new-password', 'a-new-password');
    await waitFor(() => expect(screen.getByText('Could not set the password. Please try again.')).toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'Set password' })).toBeInTheDocument();
  });
});
