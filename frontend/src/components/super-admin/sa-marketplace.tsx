'use client';
/* eslint-disable react/no-unescaped-entities */

import { Fragment, useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import type { ConfirmRequest } from '@/components/super-admin/confirm';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  listingModerationHistory, listPublishers, moderateListing, moderationQueue, reportedReviews, removeReview,
  restorePublisher, restoreReview, reviewVersion, suspendPublisher, unverifyPublisher, verifyPublisher,
  type Publisher, type QueueItem,
} from '@/lib/api/marketplace';
import { useLoader } from '@/lib/use-loader';

function ListingHistory({ listingId }: { listingId: number }): ReactElement {
  const history = useLoader((req) => listingModerationHistory(req, listingId), [listingId]);
  if (history.loading && !history.data) return <Loading what="Tarix yuklanmoqda..." />;
  if (history.error) return <ErrorNote message={history.error} />;
  if (!history.data || history.data.length === 0) return <Empty>Tarix yozuvlari yo'q.</Empty>;
  return (
    <ul className="panel-stack" style={{ listStyle: 'none', padding: 0, margin: 0 }}>
      {history.data.map((e) => (
        <li key={e.id}>
          <span className="panel-muted">{formatDate(e.created_at)}</span> — <strong>{e.action}</strong>
          {e.note ? `: ${e.note}` : ''}
        </li>
      ))}
    </ul>
  );
}

export function SaMarketplace({ confirm }: { confirm: (r: ConfirmRequest) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [historyId, setHistoryId] = useState<number | null>(null);
  const queue = useLoader((req) => moderationQueue(req), []);
  const reports = useLoader((req) => reportedReviews(req), []);
  const publishers = useLoader((req) => listPublishers(req), []);

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setError(null); setNotice(null);
    try {
      await fn();
      setNotice(ok);
      await Promise.all([queue.reload(), reports.reload(), publishers.reload()]);
    } catch (e) { setError(e instanceof Error ? e.message : 'Bajarilmadi'); }
  };

  const review = (item: QueueItem, approve: boolean) => confirm({
    title: approve ? `Versiyani tasdiqlash: ${item.listing.name}` : `Versiyani rad etish: ${item.listing.name}`,
    body: `Nashriyotchi: ${item.publisher.display_name}. Versiya ${item.version.version ?? '—'}.${approve ? '' : ' Rad etish uchun sabab majburiy.'}`,
    confirmLabel: approve ? 'Tasdiqlash' : 'Rad etish',
    withReason: true,
    reasonMinLength: approve ? 0 : 1,
    danger: !approve,
    onConfirm: (reason) => run(async () => {
      await reviewVersion(r, item.version.id, approve, reason);
    }, approve ? 'Versiya tasdiqlandi.' : 'Versiya rad etildi.'),
  });

  const moderateListingAction = (item: QueueItem, action: 'suspend' | 'restore' | 'remove') => confirm({
    title: `${action === 'suspend' ? 'E\'lonni bloklash' : action === 'restore' ? 'E\'lonni qayta tiklash' : 'E\'lonni o\'chirish'}: ${item.listing.name}`,
    body: action === 'remove'
      ? 'E\'lon doimiy ravishda olib tashlanadi va barcha o\'rnatishlar to\'xtatiladi. Sabab kamida 3 belgidan iborat bo\'lishi kerak.'
      : action === 'restore'
        ? 'Bloklangan e\'lon qayta tiklanadi va to\'xtatilgan o\'rnatishlar qaytariladi. Sabab kamida 3 belgidan iborat bo\'lishi kerak.'
        : 'E\'lon va uning o\'rnatishlari to\'xtatiladi. Sabab kamida 3 belgidan iborat bo\'lishi kerak.',
    confirmLabel: action === 'suspend' ? 'Bloklash' : action === 'restore' ? 'Qayta tiklash' : 'O\'chirish',
    danger: action === 'remove' || action === 'suspend',
    withReason: true,
    reasonMinLength: 3,
    onConfirm: (reason) => run(async () => {
      await moderateListing(r, item.listing.id, action, reason);
    }, 'E\'lon yangilandi.'),
  });

  const moderatePublisher = (pub: Publisher, action: 'verify' | 'unverify' | 'suspend' | 'restore') => confirm({
    title: `${action === 'verify' ? 'Nashriyotchini tasdiqlash' : action === 'unverify' ? 'Tasdiqni olib tashlash' : action === 'suspend' ? 'Nashriyotchini bloklash' : 'Nashriyotchini qayta tiklash'}: ${pub.display_name}`,
    body: action === 'verify'
      ? 'Tasdiqlangan nashriyotchi belgisi beriladi va ommaviy profilida ko\u2019rinadi.'
      : action === 'unverify'
        ? 'Tasdiqlangan nashriyotchi belgisi olib tashlanadi.'
        : action === 'suspend'
          ? 'Nashriyotchining barcha e\'lonlari va o\'rnatishlari to\'xtatiladi. Sabab kamida 3 belgidan iborat bo\'lishi kerak.'
          : 'Nashriyotchi blokdan chiqariladi va to\'xtatilgan o\'rnatishlar tiklanadi. Sabab kamida 3 belgidan iborat bo\'lishi kerak.',
    confirmLabel: action === 'verify' ? 'Tasdiqlash' : action === 'unverify' ? 'Tasdiqni olib tashlash' : action === 'suspend' ? 'Bloklash' : 'Qayta tiklash',
    danger: action === 'unverify' || action === 'suspend',
    withReason: true,
    reasonMinLength: 3,
    onConfirm: (reason) => run(async () => {
      if (action === 'verify') await verifyPublisher(r, pub.id, reason);
      else if (action === 'unverify') await unverifyPublisher(r, pub.id, reason);
      else if (action === 'suspend') await suspendPublisher(r, pub.id, reason);
      else await restorePublisher(r, pub.id, reason);
    }, 'Nashriyotchi yangilandi.'),
  });

  const restoreReport = (id: number) => confirm({
    title: 'Shikoyatni qayta tiklash?',
    body: 'Shikoyat qilingan sharh qayta ko\u2019rinishga qo\u2019yiladi.',
    confirmLabel: 'Qayta tiklash',
    onConfirm: () => run(async () => {
      await restoreReview(r, id);
    }, 'Sharh qayta tiklandi.'),
  });

  const deleteReport = (id: number) => confirm({
    title: 'Shikoyatni o\'chirish?',
    body: 'Sharh doimiy o\'chirib tashlanadi.',
    confirmLabel: 'O\'chirish',
    danger: true,
    onConfirm: () => run(async () => {
      await removeReview(r, id);
    }, 'Sharh o\'chirildi.'),
  });

  return (
    <div className="panel-stack">
      <ErrorNote message={error} />
      {notice ? <div className="sa-notice" role="status">{notice}</div> : null}

      <Card title="Moderatsiya navbati">
        <p className="panel-muted">Kutilayotgan versiyalarni tasdiqlang yoki rad eting, e\'lonlarni bloklang yoki qayta tiklang.</p>
        {!queue.data ? <Loading what="Navbat yuklanmoqda..." /> : queue.data.length === 0 ? <Empty>Moderatsiya kutmoqda narsa yo\u2019q.</Empty> : (
          <div className="sa-table-wrap">
            <table className="sa-table">
              <thead><tr><th>E\'lon</th><th>Nashriyotchi</th><th>Versiya</th><th>Holat</th><th /></tr></thead>
              <tbody>
                {queue.data.map((item) => (
                  <Fragment key={item.version.id}>
                    <tr>
                      <td><span className="sa-table-cell-main">{item.listing.name}</span> <span className="sa-table-cell-mono panel-muted">{item.listing.slug}</span></td>
                      <td>{item.publisher.display_name}</td>
                      <td className="sa-table-cell-mono">{item.version.version ?? '—'}</td>
                      <td><Badge value={item.version.status ?? '—'} /></td>
                      <td className="sa-table-actions">
                        <button type="button" className="button-quiet panel-button-sm" onClick={() => void review(item, true)}>Tasdiqlash</button>
                        <button type="button" className="button-quiet panel-button-sm" onClick={() => void review(item, false)}>Rad etish</button>
                        {item.listing.status === 'suspended' ? (
                          <>
                            <button type="button" className="button-quiet panel-button-sm" onClick={() => void moderateListingAction(item, 'restore')}>Qayta tiklash</button>
                            <button type="button" className="button-quiet panel-button-sm" onClick={() => void moderateListingAction(item, 'remove')}>O'chirish</button>
                          </>
                        ) : item.listing.status !== 'removed' ? (
                          <button type="button" className="button-quiet panel-button-sm" onClick={() => void moderateListingAction(item, 'suspend')}>Bloklash</button>
                        ) : null}
                        <button type="button" className="button-quiet panel-button-sm" aria-expanded={historyId === item.listing.id}
                          onClick={() => setHistoryId(historyId === item.listing.id ? null : item.listing.id)}>
                          Tarix
                        </button>
                      </td>
                    </tr>
                    {historyId === item.listing.id ? (
                      <tr>
                        <td colSpan={5}><ListingHistory listingId={item.listing.id} /></td>
                      </tr>
                    ) : null}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card title="Shikoyat qilingan sharhlar">
        {!reports.data ? <Loading what="Shikoyatlar yuklanmoqda..." /> : reports.data.length === 0 ? <Empty>Shikoyat qilingan sharhlar yo\u2019q.</Empty> : (
          <div className="sa-table-wrap">
            <table className="sa-table">
              <thead><tr><th>Sharh</th><th>Listing ID</th><th>Shikoyat soni</th><th>Sabablar</th><th /></tr></thead>
              <tbody>
                {reports.data.map((rev) => (
                  <tr key={rev.id}>
                    <td className="sa-table-cell-mono">{rev.body.slice(0, 80)}{rev.body.length > 80 ? '...' : ''}</td>
                    <td className="sa-table-cell-mono">{rev.listing_id}</td>
                    <td>{rev.report_count}</td>
                    <td className="sa-table-cell-mono panel-muted">{rev.reasons.join(', ')}</td>
                    <td className="sa-table-actions">
                      <button type="button" className="button-quiet panel-button-sm" onClick={() => void restoreReport(rev.id)}>Qayta tiklash</button>
                      <button type="button" className="button-quiet panel-button-sm" onClick={() => void deleteReport(rev.id)}>O\'chirish</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card title="Nashriyotchilar">
        <p className="panel-muted">Nashriyotchilarni tasdiqlang yoki bloklang. Bloklangan nashriyotchining e'lonlari va o'rnatishlari to'xtatiladi.</p>
        <ErrorNote message={publishers.error} />
        {!publishers.data ? <Loading what="Nashriyotchilar yuklanmoqda..." /> : publishers.data.length === 0 ? <Empty>Nashriyotchilar yo'q.</Empty> : (
          <div className="sa-table-wrap">
            <table className="sa-table">
              <thead><tr><th>Nashriyotchi</th><th>Veb-sayt</th><th>Holat</th><th>Yaratilgan</th><th /></tr></thead>
              <tbody>
                {publishers.data.map((pub) => (
                  <tr key={pub.slug}>
                    <td>
                      <span className="sa-table-cell-main">{pub.display_name}</span>{' '}
                      <span className="sa-table-cell-mono panel-muted">{pub.slug}</span>
                    </td>
                    <td className="sa-table-cell-mono">{pub.website ?? '—'}</td>
                    <td>
                      <Badge value={pub.verified ? 'verified' : 'unverified'} />
                      {pub.suspended ? <> <Badge value="suspended" /></> : null}
                    </td>
                    <td className="sa-table-cell-mono">{formatDate(pub.created_at ?? new Date())}</td>
                    <td className="sa-table-actions">
                      <button type="button" className="button-quiet panel-button-sm"
                        onClick={() => void moderatePublisher(pub, pub.verified ? 'unverify' : 'verify')}>
                        {pub.verified ? 'Tasdiqni olib tashlash' : 'Tasdiqlash'}
                      </button>
                      <button type="button" className="button-quiet panel-button-sm"
                        onClick={() => void moderatePublisher(pub, pub.suspended ? 'restore' : 'suspend')}>
                        {pub.suspended ? 'Qayta tiklash' : 'Bloklash'}
                      </button>
                    </td>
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
