'use client';

import { useState, type ReactElement } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';

import { useAuth } from '@/components/providers/auth-provider';
import { Card, ErrorNote, PanelPage } from '@/components/ui/panel';
import { completeTestCheckout } from '@/lib/api/billing';
import { useAction } from '@/lib/use-loader';

/** Test-mode stand-in for the provider's hosted checkout (BILLING_PROVIDER=test). No money moves. */
export function TestCheckout(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const session = useSearchParams().get('session') ?? '';
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const { busy, act } = useAction(setError);
  return (
    <PanelPage title="Test checkout" description="This deployment is in billing test mode. Completing this checkout simulates a successful payment; no real charge is made.">
      <ErrorNote message={error} />
      <Card>
        {done ? (
          <p role="status">Payment confirmed. <Link href="/billing">Back to billing</Link></p>
        ) : (
          <button type="button" className="button-primary panel-button-sm" disabled={busy || !session}
            onClick={() => void act(async () => { await completeTestCheckout(r, session); setDone(true); })}>Complete test payment</button>
        )}
      </Card>
    </PanelPage>
  );
}
