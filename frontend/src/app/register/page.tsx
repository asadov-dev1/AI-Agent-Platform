'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useEffect, useState, type ReactElement } from 'react';

import { AuthForm } from '@/components/ui/auth-form';
import { useAuth } from '@/components/providers/auth-provider';

export default function RegisterPage(): ReactElement {
  const router = useRouter();
  const { isAuthenticated, register, login } = useAuth();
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
      await register(values);
      await login(values);
      router.push('/chat');
    } catch (caughtError) {
      const message = caughtError instanceof Error ? caughtError.message : 'Unable to create an account.';
      setError(message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="auth-screen">
      <div className="auth-container">
        <AuthForm mode="register" loading={loading} error={error} onSubmit={handleSubmit} />

        <p className="auth-footer">
          Already have an account?{' '}
          <Link href="/login" className="text-link">
            Sign in
          </Link>
        </p>
      </div>
    </main>
  );
}
