'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useEffect, useState, type ReactElement } from 'react';

import { AuthForm } from '@/components/ui/auth-form';
import { useAuth } from '@/components/providers/auth-provider';

export default function LoginPage(): ReactElement {
  const router = useRouter();
  const { isAuthenticated, login } = useAuth();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (isAuthenticated) {
      router.replace('/chat');
    }
  }, [isAuthenticated, router]);

  const handleSubmit = async (values: { username: string; password: string }) => {
    setLoading(true);
    setError(null);

    try {
      await login(values);
      router.push('/chat');
    } catch (caughtError) {
      const message = caughtError instanceof Error ? caughtError.message : 'Unable to sign in.';
      setError(message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="auth-screen">
      <div className="auth-container">
        <AuthForm mode="login" loading={loading} error={error} onSubmit={handleSubmit} />

        <p className="auth-footer">
          Need an account?{' '}
          <Link href="/register" className="text-link">
            Create one
          </Link>
        </p>
      </div>
    </main>
  );
}
