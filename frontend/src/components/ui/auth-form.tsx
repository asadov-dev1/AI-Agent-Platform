'use client';

import Link from 'next/link';
import { useState, type FormEvent, type ReactElement } from 'react';

interface AuthFormProps {
  mode: 'login' | 'register';
  loading: boolean;
  error: string | null;
  onSubmit: (values: { username: string; password: string; mfaCode?: string }) => Promise<void>;
  /** Set after the server asks for a second factor on login. */
  mfaRequired?: boolean;
}

export function AuthForm({ mode, loading, error, onSubmit, mfaRequired = false }: AuthFormProps): ReactElement {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [mfaCode, setMfaCode] = useState('');

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    await onSubmit({ username: username.trim(), password, ...(mfaRequired ? { mfaCode: mfaCode.trim() } : {}) });
  };

  const isRegister = mode === 'register';

  return (
    <form
      className="auth-panel"
      onSubmit={handleSubmit}
    >
      <Link className="brand-lockup" href="/" aria-label="AI Agent Platform home">
        <span className="brand-mark" aria-hidden="true">AI</span>
        <span>
          <span className="brand-name">AI Agent Platform</span>
          <span className="brand-caption">Private workspace</span>
        </span>
      </Link>

      <div>
        <h1 className="auth-title">{isRegister ? 'Create account' : 'Welcome back'}</h1>
        <p className="auth-description">
          {isRegister ? 'Set up your account to continue.' : 'Sign in to continue your workspace.'}
        </p>
      </div>

      <div className="auth-fields">
        <div>
          <label className="auth-label" htmlFor="username">
            Username
          </label>
          <input
            id="username"
            name="username"
            autoComplete="username"
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            minLength={3}
            maxLength={64}
            className="field-control"
            placeholder="your-username"
            required
          />
        </div>

        <div>
          <label className="auth-label" htmlFor="password">
            Password
          </label>
          <input
            id="password"
            name="password"
            type="password"
            autoComplete={isRegister ? 'new-password' : 'current-password'}
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            minLength={8}
            maxLength={128}
            className="field-control"
            placeholder="Enter a secure password"
            required
          />
        </div>
        {mfaRequired ? (
          <div>
            <label className="auth-label" htmlFor="mfa-code">
              Verification code
            </label>
            <input
              id="mfa-code"
              name="mfa-code"
              autoComplete="one-time-code"
              inputMode="numeric"
              value={mfaCode}
              onChange={(event) => setMfaCode(event.target.value)}
              maxLength={32}
              className="field-control"
              placeholder="6-digit code or recovery code"
              required
              autoFocus
            />
          </div>
        ) : null}
      </div>

      {error ? (
        <div className="auth-error" role="alert">
          {error}
        </div>
      ) : null}

      <button
        type="submit"
        disabled={loading}
        className="button-primary auth-submit"
      >
        {loading ? (isRegister ? 'Creating account...' : 'Signing in...') : isRegister ? 'Create account' : 'Continue'}
      </button>
    </form>
  );
}
