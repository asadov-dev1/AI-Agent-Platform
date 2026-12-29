'use client';
/* eslint-disable react/no-unescaped-entities */

import { Fragment, useState, type ReactElement } from 'react';

import { AccountAdjustments, PlanEditor } from '@/components/platform/billing-admin';
import { useAuth } from '@/components/providers/auth-provider';
import type { ConfirmRequest } from '@/components/super-admin/confirm';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  adminAccounts, adminBillingAudit, adminCancel, adminEvents, adminGrant, adminPlans, adminReconcile,
  adminRequeue, type AdminAccount, type Interval, type Plan,
} from '@/lib/api/billing';
import { money } from '@/lib/billing-format';
import { useLoader } from '@/lib/use-loader';

function GrantForm({ plans, onGranted }: { plans: Plan[]; onGranted: () => Promise<void> }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [scope, setScope] = useState<'user' | 'organization'>('user');
  const [targetId, setTargetId] = useState('');
  const [planKey, setPlanKey] = useState('');
  const [interval, setInterval] = useState<Interval>('month');
  const [seats, setSeats] = useState('');
  const [periodEnd, setPeriodEnd] = useState('');
  const [reason, setReason] = useState('');
  const grantable = plans.filter((p) => p.key !== 'free' && (p.is_active ?? true));

  const submit = async () => {
    setError(null); setNotice(null);
    const id = Number(targetId);
    if (!Number.isInteger(id) || id < 1) { setError(scope === 'user' ? "Foydalanuvchi ID si musbat butun son bo'lishi kerak." : "Tashkilot ID si musbat butun son bo'lishi kerak."); return; }
    if (!planKey) { setError('Tarif tanlang.'); return; }
    if (reason.trim().length < 3) { setError('Sabab kamida 3 belgidan iborat bo\'lishi kerak.'); return; }
    let seatCount: number | undefined;
    if (seats.trim() !== '') {
      seatCount = Number(seats);
      if (!Number.isInteger(seatCount) || seatCount < 1 || seatCount > 100_000) { setError("Joylar soni 1 dan 100 000 gacha butun son bo'lishi kerak."); return; }
    }
    let endIso: string | undefined;
    if (periodEnd.trim() !== '') {
      const d = new Date(periodEnd);
      if (Number.isNaN(d.getTime())) { setError("Muddat sanasi noto'g'ri."); return; }
      endIso = d.toISOString();
    }
    setBusy(true);
    try {
      await adminGrant(r, {
        ...(scope === 'user' ? { user_id: id } : { organization_id: id }),
        plan_key: planKey,
        interval,
        ...(seatCount !== undefined ? { seats: seatCount } : {}),
        ...(endIso ? { period_end: endIso } : {}),
        reason: reason.trim(),
      });
      setNotice("Obuna qo'lda tayinlandi.");
      setTargetId(''); setSeats(''); setPeriodEnd(''); setReason('');
      await onGranted();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Obuna tayinlanmadi.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Obunani qo'lda tayinlash">
      <p className="panel-muted">Shartnoma yoki kompensatsiya asosida provayderdan tashqari obuna beradi. To\u2019lov provayderi ishtirok etmaydi.</p>
      <ErrorNote message={error} />
      {notice ? <div className="sa-notice" role="status">{notice}</div> : null}
      <div className="panel-row" style={{ gap: '0.75rem', flexWrap: 'wrap', alignItems: 'flex-end' }}>
        <label className="panel-stack"><span className="sa-field-label">Egasi</span>
          <select className="sa-field-control" value={scope} onChange={(e) => setScope(e.target.value as 'user' | 'organization')}>
            <option value="user">Foydalanuvchi</option>
            <option value="organization">Tashkilot</option>
          </select>
        </label>
        <label className="panel-stack"><span className="sa-field-label">{scope === 'user' ? 'Foydalanuvchi ID' : 'Tashkilot ID'}</span>
          <input className="sa-field-control" style={{ width: '8rem' }} inputMode="numeric" value={targetId} onChange={(e) => setTargetId(e.target.value)} />
        </label>
        <label className="panel-stack"><span className="sa-field-label">Tarif</span>
          <select className="sa-field-control" value={planKey} onChange={(e) => setPlanKey(e.target.value)}>
            <option value="">Tanlang…</option>
            {grantable.map((p) => <option key={p.key} value={p.key}>{p.name} ({p.scope === 'organization' ? 'tashkilot' : 'individual'})</option>)}
          </select>
        </label>
        <label className="panel-stack"><span className="sa-field-label">Davr</span>
          <select className="sa-field-control" value={interval} onChange={(e) => setInterval(e.target.value as Interval)}>
            <option value="month">Oylik</option>
            <option value="year">Yillik</option>
          </select>
        </label>
        <label className="panel-stack"><span className="sa-field-label">Joylar (ixtiyoriy)</span>
          <input className="sa-field-control" style={{ width: '7rem' }} inputMode="numeric" placeholder="Standart" value={seats} onChange={(e) => setSeats(e.target.value)} />
        </label>
        <label className="panel-stack"><span className="sa-field-label">Tugash sanasi (ixtiyoriy)</span>
          <input className="sa-field-control" type="datetime-local" value={periodEnd} onChange={(e) => setPeriodEnd(e.target.value)} />
        </label>
      </div>
      <label className="sa-field-label" htmlFor="sa-grant-reason">Sabab (kamida 3 belgi, auditoriya jurnaliga yoziladi)</label>
      <textarea id="sa-grant-reason" className="sa-field-control" rows={2} maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} />
      <div className="panel-row" style={{ marginTop: '0.5rem' }}>
        <button type="button" className="button-primary" disabled={busy || !grantable.length} onClick={() => void submit()}>
          {busy ? 'Tayinlanmoqda...' : 'Obunani tayinlash'}
        </button>
      </div>
    </Card>
  );
}

export function SaBilling({ confirm }: { confirm: (r: ConfirmRequest) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [editingPlanId, setEditingPlanId] = useState<number | null>(null);
  const [adjustmentsFor, setAdjustmentsFor] = useState<number | null>(null);
  const plans = useLoader((req) => adminPlans(req), []);
  const accounts = useLoader((req) => adminAccounts(req), []);
  const events = useLoader((req) => adminEvents(req), []);
  const audit = useLoader((req) => adminBillingAudit(req), []);

  const refreshAll = async () => {
    await Promise.all([plans.reload(), accounts.reload(), events.reload(), audit.reload()]);
  };

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setError(null); setNotice(null);
    try { await fn(); setNotice(ok); await refreshAll(); } catch (e) { setError(e instanceof Error ? e.message : 'Bajarilmadi'); }
  };

  const editingPlan = plans.data?.find((p) => p.id === editingPlanId) ?? null;

  const cancelAccount = (account: AdminAccount, immediately: boolean) => confirm({
    title: `Obunani bekor qilish: ${account.plan_key ?? '—'}`,
    body: `Hisob #${account.id} (${account.billing_email ?? 'email yo\'q'}). ${immediately ? 'Kirish darhol to\'xtaydi.' : 'Joriy davr oxirigacha davom etadi.'}`,
    confirmLabel: immediately ? 'Darhol bekor qilish' : 'Davr oxirida bekor qilish',
    danger: immediately,
    withReason: true,
    reasonMinLength: 3,
    onConfirm: (reason) => run(async () => {
      await adminCancel(r, account.id, reason, immediately);
    }, 'Obuna bekor qilindi.'),
  });

  const reconcileAccount = (account: AdminAccount) => confirm({
    title: `Hisobni muvofiqlashtirish: ${account.id}`,
    body: "To'lovlar va obunalarning holatini tekshirib, to'g'rilaydi.",
    confirmLabel: 'Muvofiqlashtirish',
    onConfirm: () => run(async () => {
      await adminReconcile(r, account.id);
    }, 'Hisob muvofiqlashtirildi.'),
  });

  const requeueEvent = (id: number) => confirm({
    title: `Hodisani qayta yuborish: ${id}`,
    body: 'Hodisa qayta ishlash urinishlari qayta tiklansin.',
    confirmLabel: 'Qayta yuborish',
    onConfirm: () => run(async () => {
      await adminRequeue(r, id);
    }, 'Hodisa qayta yuborildi.'),
  });

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? plans.error ?? accounts.error ?? events.error ?? audit.error} />
      {notice ? <div className="sa-notice" role="status">{notice}</div> : null}

      <Card title="Tariflar">
        {!plans.data ? <Loading what="Tariflar yuklanmoqda..." /> : plans.data.length === 0 ? <Empty>Tariflar yo'q.</Empty> : (
          <div className="sa-table-wrap">
            <table className="sa-table">
              <thead><tr><th>Nomi</th><th>Kalit</th><th>Oylik narx</th><th>Yillik narx</th><th>Joylar</th><th>Sinov</th><th>Faol</th><th>O'z-o'zidan sotiladi</th><th /></tr></thead>
              <tbody>
                {plans.data.map((p) => (
                  <tr key={p.id}>
                    <td className="sa-table-cell-main">{p.name}</td>
                    <td className="sa-table-cell-mono panel-muted">{p.key}</td>
                    <td>{money(p.price_cents_month, p.currency)}</td>
                    <td>{money(p.price_cents_year, p.currency)}</td>
                    <td>{p.min_seats}{p.max_seats !== null ? `–${p.max_seats}` : '+'}</td>
                    <td>{p.trial_days} kun</td>
                    <td>{(p.is_active ?? true) ? <span className="sa-badge ok">faol</span> : <span className="sa-badge neutral">o'chirilgan</span>}</td>
                    <td>{p.self_serve ? <span className="sa-badge info">ha</span> : <span className="sa-badge neutral">yo'q</span>}</td>
                    <td className="sa-table-actions">
                      <button
                        type="button"
                        className="button-quiet panel-button-sm"
                        aria-expanded={editingPlanId === p.id}
                        onClick={() => setEditingPlanId(editingPlanId === p.id ? null : p.id)}
                      >
                        {editingPlanId === p.id ? 'Yopish' : 'Tahrirlash'}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {editingPlan ? (
        <PlanEditor
          key={editingPlan.id}
          plan={editingPlan}
          onCancel={() => setEditingPlanId(null)}
          onSaved={() => {
            setEditingPlanId(null);
            void run(async () => undefined, 'Tarif yangilandi.').catch(() => undefined);
          }}
        />
      ) : null}

      {plans.data ? (
        <GrantForm plans={plans.data} onGranted={async () => {
          await refreshAll();
          setNotice("Obuna tayinlandi va ro'yxatlar yangilandi.");
        }} />
      ) : null}

      <Card title="Hisoblar">
        {!accounts.data ? <Loading what="Hisoblar yuklanmoqda..." /> : accounts.data.length === 0 ? <Empty>Hisoblar yo'q.</Empty> : (
          <div className="sa-table-wrap">
            <table className="sa-table">
              <thead><tr><th>ID</th><th>Email</th><th>Tarif</th><th>Holat</th><th>Joylar</th><th>Davr yakuni</th><th /></tr></thead>
              <tbody>
                {accounts.data.map((a) => (
                  <Fragment key={a.id}>
                    <tr>
                      <td className="sa-table-cell-mono">{a.id}</td>
                      <td>{a.billing_email ?? '—'}</td>
                      <td className="sa-table-cell-mono">{a.plan_key ?? '—'}</td>
                      <td><Badge value={a.status ?? '—'} /></td>
                      <td>{a.seats ?? '—'}</td>
                      <td className="sa-table-cell-mono">{formatDate(a.current_period_end)}</td>
                      <td className="sa-table-actions">
                        <button type="button" className="button-quiet panel-button-sm" aria-expanded={adjustmentsFor === a.id} onClick={() => setAdjustmentsFor(adjustmentsFor === a.id ? null : a.id)}>
                          {adjustmentsFor === a.id ? 'Yopish' : 'Tuzatishlar'}
                        </button>
                        <button type="button" className="button-quiet panel-button-sm" onClick={() => void cancelAccount(a, false)}>Davr oxirida bekor qilish</button>
                        <button type="button" className="button-quiet panel-button-sm sa-danger" onClick={() => void cancelAccount(a, true)}>Darhol bekor qilish</button>
                        <button type="button" className="button-quiet panel-button-sm" onClick={() => void reconcileAccount(a)}>Muvofiqlashtirish</button>
                      </td>
                    </tr>
                    {adjustmentsFor === a.id ? (
                      <tr>
                        <td colSpan={7}><AccountAdjustments accountId={a.id} canWrite /></td>
                      </tr>
                    ) : null}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card title="To'lov hodisalari">
        {!events.data ? <Loading what="Hodisalar yuklanmoqda..." /> : events.data.length === 0 ? <Empty>Hodisalar yo'q.</Empty> : (
          <div className="sa-table-wrap">
            <table className="sa-table">
              <thead><tr><th>ID</th><th>Provayder</th><th>Turi</th><th>Holat</th><th>Urinishlar</th><th>Qabul qilindi</th><th /></tr></thead>
              <tbody>
                {events.data.map((e) => (
                  <tr key={e.id}>
                    <td className="sa-table-cell-mono">{e.id}</td>
                    <td className="sa-table-cell-mono">{e.provider}</td>
                    <td className="sa-table-cell-mono">{e.event_type}</td>
                    <td><Badge value={e.status} /></td>
                    <td>{e.attempts}</td>
                    <td className="sa-table-cell-mono">{formatDate(e.received_at)}</td>
                    <td className="sa-table-actions">
                      {['failed', 'dead'].includes(e.status) ? <button type="button" className="button-quiet panel-button-sm" onClick={() => void requeueEvent(e.id)}>Qayta yuborish</button> : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card title="To'lov auditoriyasi">
        {!audit.data ? <Loading what="Auditoriya yuklanmoqda..." /> : audit.data.length === 0 ? <Empty>Kirishlar yo'q.</Empty> : (
          <div className="sa-table-wrap">
            <table className="sa-table">
              <thead><tr><th>ID</th><th>Amal</th><th>Natija</th><th>Actor</th><th>Vaqt</th></tr></thead>
              <tbody>
                {audit.data.map((e) => (
                  <tr key={e.id}>
                    <td className="sa-table-cell-mono">{e.id}</td>
                    <td className="sa-table-cell-mono">{e.action}</td>
                    <td><Badge value={e.outcome} /></td>
                    <td className="sa-table-cell-mono">{e.actor_user_id ?? 'sistem'}</td>
                    <td className="sa-table-cell-mono">{formatDate(e.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
