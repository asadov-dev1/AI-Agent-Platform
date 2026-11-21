'use client';

import { useState, type ReactElement } from 'react';

import { Card, Empty, ErrorNote, Loading } from '@/components/ui/panel';
import { getPerformance } from '@/lib/api/autonomy';
import { percent } from '@/lib/autonomy';
import { useLoader } from '@/lib/use-loader';
import type { PerformanceBucket } from '@/types/autonomy';

export function BucketTable({ title, rows }: { title: string; rows: Record<string, PerformanceBucket> }): ReactElement {
  const entries = Object.entries(rows);
  if (entries.length === 0) return <Empty>No {title.toLowerCase()} data in this window.</Empty>;
  return (
    <div className="table-scroll">
    <table className="data-table" aria-label={title}>
      <thead>
        <tr><th scope="col">{title}</th><th scope="col">Steps</th><th scope="col">Completion</th><th scope="col">Review pass</th><th scope="col">Reliability</th><th scope="col">Avg latency</th><th scope="col">Avg tokens</th></tr>
      </thead>
      <tbody>
        {entries.map(([name, b]) => (
          <tr key={name}>
            <th scope="row">{name}</th><td>{b.steps}</td><td>{percent(b.completion_rate)}</td><td>{percent(b.review_pass_rate)}</td>
            <td>{percent(b.reliability)}</td><td>{b.avg_latency_ms === null ? '—' : `${b.avg_latency_ms} ms`}</td><td>{b.avg_tokens ?? '—'}</td>
          </tr>
        ))}
      </tbody>
    </table>
    </div>
  );
}

export function PerformanceSection(): ReactElement {
  const [days, setDays] = useState(30);
  const perf = useLoader((req) => getPerformance(req, days), [days]);
  const data = perf.data;
  return (
    <Card title="Agent performance (measured from your goal runs)">
      <div className="panel-stack">
        <label className="field-label" htmlFor="perf-days">Window</label>
        <select id="perf-days" className="field-control" value={days} onChange={(e) => setDays(Number(e.target.value))}>
          {[7, 30, 90].map((d) => <option key={d} value={d}>Last {d} days</option>)}
        </select>
        <ErrorNote message={perf.error} />
        {perf.loading && !data ? <Loading /> : null}
        {data && data.runs === 0 ? <Empty>No goal runs in this window yet.</Empty> : null}
        {data && data.runs > 0 ? (
          <>
            <dl className="panel-row" aria-label="Run summary">
              <div><dt>Runs</dt><dd>{data.runs}</dd></div>
              <div><dt>Completion</dt><dd>{percent(data.run_completion_rate)}</dd></div>
              <div><dt>Verified first try</dt><dd>{percent(data.verification_first_pass_rate)}</dd></div>
              <div><dt>Avg cost</dt><dd>{data.avg_cost_usd === null ? '—' : `$${data.avg_cost_usd}`}</dd></div>
              <div><dt>Avg duration</dt><dd>{data.avg_duration_seconds === null ? '—' : `${data.avg_duration_seconds} s`}</dd></div>
              <div><dt>Model fallbacks</dt><dd>{data.model_fallbacks}</dd></div>
            </dl>
            {Object.keys(data.failure_causes).length ? (
              <span className="panel-muted">Failure causes: {Object.entries(data.failure_causes).map(([k, v]) => `${k} ×${v}`).join(', ')}</span>
            ) : null}
            <BucketTable title="Agents" rows={data.agents} />
            <BucketTable title="Models" rows={data.models} />
          </>
        ) : null}
      </div>
    </Card>
  );
}
