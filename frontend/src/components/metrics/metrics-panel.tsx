'use client';

import { useEffect, useState, type ReactElement } from 'react';
import { useRouter } from 'next/navigation';

import { useAuth } from '@/components/providers/auth-provider';
import { getMetricsSummary } from '@/lib/api/metrics';
import type { MetricsSummary } from '@/types/api';

function formatNumber(value: number | null): string {
  if (value === null || Number.isNaN(value)) {
    return '—';
  }

  return new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 }).format(value);
}

function formatPercent(value: number | null): string {
  if (value === null || Number.isNaN(value)) {
    return '—';
  }

  return `${(value * 100).toFixed(1)}%`;
}

export function MetricsPanel(): ReactElement {
  const router = useRouter();
  const { isAuthenticated, status, requestAuthenticated } = useAuth();
  const [sinceHours, setSinceHours] = useState(24);
  const [summary, setSummary] = useState<MetricsSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (status === 'loading') {
      return;
    }

    if (!isAuthenticated) {
      router.replace('/login');
      return;
    }

    const load = async () => {
      setLoading(true);
      setError(null);

      try {
        const nextSummary = await getMetricsSummary(requestAuthenticated, sinceHours);
        setSummary(nextSummary);
      } catch (caughtError) {
        setError(caughtError instanceof Error ? caughtError.message : 'Could not load metrics.');
      } finally {
        setLoading(false);
      }
    };

    void load();
  }, [isAuthenticated, requestAuthenticated, router, status, sinceHours]);

  return (
    <div className="metrics-page">
      <div className="metrics-container">
        <div className="metrics-heading-row">
          <div>
            <p className="eyebrow">Analytics</p>
            <h1 className="metrics-title">Execution metrics</h1>
          </div>

          <label className="metrics-range-label">
            <span>Since</span>
            <select
              value={sinceHours}
              onChange={(event) => setSinceHours(Number(event.target.value))}
              className="field-control metrics-range"
              aria-label="Metric time range"
            >
              <option value={1}>1 hour</option>
              <option value={6}>6 hours</option>
              <option value={24}>24 hours</option>
              <option value={168}>7 days</option>
              <option value={720}>30 days</option>
            </select>
          </label>
        </div>

        {loading ? (
          <div className="loading-state metrics-loading">Loading metrics…</div>
        ) : error ? (
          <div className="state-error metrics-loading">{error}</div>
        ) : !summary ? (
          <div className="empty-state metrics-loading">
            No metrics available for the selected window.
          </div>
        ) : (
          <>
            <div className="metrics-grid">
              <MetricCard label="Total runs" value={formatNumber(summary.total_count)} />
              <MetricCard label="Completed" value={formatNumber(summary.completed_count)} />
              <MetricCard label="Failed" value={formatNumber(summary.failed_count)} />
              <MetricCard label="Success rate" value={formatPercent(summary.success_rate)} />
              <MetricCard label="Avg latency" value={summary.avg_latency_ms !== null ? `${formatNumber(summary.avg_latency_ms)} ms` : '—'} />
              <MetricCard label="Avg retries" value={summary.avg_retry_count !== null ? formatNumber(summary.avg_retry_count) : '—'} />
            </div>

            <div className="metrics-breakdowns">
              <BreakdownCard title="By model" entries={summary.by_model} />
              <BreakdownCard title="By agent" entries={summary.by_agent} />
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function MetricCard({ label, value }: { label: string; value: string }): ReactElement {
  return (
    <div className="metric-cell">
      <p className="metric-label">{label}</p>
      <p className="metric-value">{value}</p>
    </div>
  );
}

function BreakdownCard({ title, entries }: { title: string; entries: Record<string, number> }): ReactElement {
  const entriesList = Object.entries(entries).sort((left, right) => right[1] - left[1]);

  return (
    <div className="metrics-breakdown">
      <h2 className="metrics-breakdown-title">{title}</h2>

      {entriesList.length === 0 ? (
        <p className="metrics-no-data">No data in this window.</p>
      ) : (
        <ul className="metrics-list">
          {entriesList.map(([name, value]) => (
            <li key={name} className="metrics-row">
              <span>{name}</span>
              <span>{value}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
