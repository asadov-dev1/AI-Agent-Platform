'use client';

import type { ReactElement, SVGProps } from 'react';

/** Inline SVG icons for the Super Admin dashboard. No external dependency.
 *  Every icon receives `size` (default 20) and `className`. Colors come from
 *  `currentColor` so they inherit the surrounding text color. */
export function Icon({
  name,
  size = 20,
  className = '',
  ...props
}: { name: string; size?: number; className?: string } & SVGProps<SVGSVGElement>): ReactElement | null {
  const icons: Record<string, ReactElement> = {
    dashboard: <DashboardIcon size={size} className={className} {...props} />,
    users: <UsersIcon size={size} className={className} {...props} />,
    organizations: <OrganizationsIcon size={size} className={className} {...props} />,
    jobs: <JobsIcon size={size} className={className} {...props} />,
    executions: <ExecutionsIcon size={size} className={className} {...props} />,
    marketplace: <MarketplaceIcon size={size} className={className} {...props} />,
    billing: <BillingIcon size={size} className={className} {...props} />,
    providers: <ProvidersIcon size={size} className={className} {...props} />,
    operations: <OperationsIcon size={size} className={className} {...props} />,
    models: <ModelsIcon size={size} className={className} {...props} />,
    support: <SupportIcon size={size} className={className} {...props} />,
    content: <ContentIcon size={size} className={className} {...props} />,
    settings: <SettingsIcon size={size} className={className} {...props} />,
    audit: <AuditIcon size={size} className={className} {...props} />,
    inbox: <InboxIcon size={size} className={className} {...props} />,
    home: <HomeIcon size={size} className={className} {...props} />,
    signout: <SignoutIcon size={size} className={className} {...props} />,
    chat: <ChatIcon size={size} className={className} {...props} />,
    security: <SecurityIcon size={size} className={className} {...props} />,
    search: <SearchIcon size={size} className={className} {...props} />,
    filter: <FilterIcon size={size} className={className} {...props} />,
    refresh: <RefreshIcon size={size} className={className} {...props} />,
    add: <AddIcon size={size} className={className} {...props} />,
    edit: <EditIcon size={size} className={className} {...props} />,
    delete: <DeleteIcon size={size} className={className} {...props} />,
    restore: <RestoreIcon size={size} className={className} {...props} />,
    suspend: <SuspendIcon size={size} className={className} {...props} />,
    unlock: <UnlockIcon size={size} className={className} {...props} />,
    key: <KeyIcon size={size} className={className} {...props} />,
    session: <SessionIcon size={size} className={className} {...props} />,
    shield: <ShieldIcon size={size} className={className} {...props} />,
    warning: <WarningIcon size={size} className={className} {...props} />,
    success: <SuccessIcon size={size} className={className} {...props} />,
    info: <InfoIcon size={size} className={className} {...props} />,
    error: <ErrorIcon size={size} className={className} {...props} />,
    clock: <ClockIcon size={size} className={className} {...props} />,
    user: <UserIcon size={size} className={className} {...props} />,
    lock: <LockIcon size={size} className={className} {...props} />,
    mfa: <MfaIcon size={size} className={className} {...props} />,
    organization: <OrganizationIcon size={size} className={className} {...props} />,
    building: <BuildingIcon size={size} className={className} {...props} />,
    rocket: <RocketIcon size={size} className={className} {...props} />,
    code: <CodeIcon size={size} className={className} {...props} />,
    globe: <GlobeIcon size={size} className={className} {...props} />,
    layers: <LayersIcon size={size} className={className} {...props} />,
    bar: <BarIcon size={size} className={className} {...props} />,
    pie: <PieIcon size={size} className={className} {...props} />,
    activity: <ActivityIcon size={size} className={className} {...props} />,
    inbox2: <Inbox2Icon size={size} className={className} {...props} />,
    file: <FileIcon size={size} className={className} {...props} />,
    mail: <MailIcon size={size} className={className} {...props} />,
    chevronRight: <ChevronRightIcon size={size} className={className} {...props} />,
    chevronLeft: <ChevronLeftIcon size={size} className={className} {...props} />,
    menu: <MenuIcon size={size} className={className} {...props} />,
    x: <XIcon size={size} className={className} {...props} />,
    check: <CheckIcon size={size} className={className} {...props} />,
    send: <SendIcon size={size} className={className} {...props} />,
    alertTriangle: <AlertTriangleIcon size={size} className={className} {...props} />,
    database: <DatabaseIcon size={size} className={className} {...props} />,
    cpu: <CpuIcon size={size} className={className} {...props} />,
    network: <NetworkIcon size={size} className={className} {...props} />,
    cloud: <CloudIcon size={size} className={className} {...props} />,
    download: <DownloadIcon size={size} className={className} {...props} />,
    upload: <UploadIcon size={size} className={className} {...props} />,
    printer: <PrinterIcon size={size} className={className} {...props} />,
    crown: <CrownIcon size={size} className={className} {...props} />,
    star: <StarIcon size={size} className={className} {...props} />,
    heart: <HeartIcon size={size} className={className} {...props} />,
    gift: <GiftIcon size={size} className={className} {...props} />,
    layout: <LayoutIcon size={size} className={className} {...props} />,
  };
  return icons[name] ?? null;
}

/* ── individual icons ── */

function DashboardIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <rect x="3" y="3" width="7" height="7" /><rect x="14" y="3" width="7" height="7" /><rect x="14" y="14" width="7" height="7" /><rect x="3" y="14" width="7" height="7" />
    </svg>
  );
}
function UsersIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" /><circle cx="9" cy="7" r="4" /><path d="M23 21v-2a4 4 0 0 0-3-3.87" /><path d="M16 3.13a4 4 0 0 1 0 7.75" />
    </svg>
  );
}
function OrganizationsIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <rect x="2" y="3" width="20" height="14" rx="2" ry="2" /><line x1="8" y1="21" x2="16" y2="21" /><line x1="12" y1="17" x2="12" y2="21" />
    </svg>
  );
}
function JobsIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <circle cx="13" cy="6" r="3" /><circle cx="17" cy="14" r="3" /><path d="M6.28 18.86A8 8 0 1 1 20.71 5.15a8 8 0 0 1-7.71 9.63z" />
    </svg>
  );
}
function ExecutionsIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polygon points="12 2 2 7 12 12 22 7 12 2" /><polyline points="2 17 12 22 22 17" /><polyline points="2 12 12 17 22 12" />
    </svg>
  );
}
function MarketplaceIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M3 3v18h18" /><path d="M3 9h18" />
    </svg>
  );
}
function BillingIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <line x1="12" y1="1" x2="12" y2="23" /><path d="M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6" />
    </svg>
  );
}
function ProvidersIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M3 2v20h23V2z" /><rect x="8" y="3" width="8" height="18" rx="2" ry="2" />
    </svg>
  );
}
function OperationsIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <rect x="3" y="3" width="18" height="18" rx="2" ry="2" /><line x1="3" y1="9" x2="21" y2="9" /><line x1="9" y1="21" x2="9" y2="9" />
    </svg>
  );
}
function ModelsIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M12 2L2 7l10 5 10-5-10-5z" /><path d="M2 17l10 5 10-5" /><path d="M12 12L2 17l10-5 10 5-10 5z" />
    </svg>
  );
}
function SupportIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M15 17h5l-1.405-1.405A2 2 0 0 1 18 14.146V11a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v3.146a2 2 0 0 1 0.586 1.414L5 17h5v-2a3 3 0 1 1 6 0v2z" />
    </svg>
  );
}
function ContentIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <line x1="8" y1="17" x2="16" y2="17" /><polyline points="7 9 12 15 17 9" /><line x1="16" y1="7" x2="8" y2="7" />
    </svg>
  );
}
function SettingsIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-0.9A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h0.9A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v0.9a1.65 1.65 0 0 0 1.82.33a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-0.9a1.65 1.65 0 0 0-1.82 1.51" />
    </svg>
  );
}
function AuditIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <circle cx="12" cy="12" r="10" /><polyline points="12 6 12 12 16 14" />
    </svg>
  );
}
function InboxIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polyline points="14 2 6 9 14 21" /><path d="M15 13v6a1 1 0 0 0 1 1h4a1 1 0 0 0 1-1v-6z" />
    </svg>
  );
}
function HomeIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" /><polyline points="9 22 9 12 15 12 15 22" />
    </svg>
  );
}
function SignoutIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" /><polyline points="16 17 21 12 16 7" /><line x1="21" y1="12" x2="9" y2="12" />
    </svg>
  );
}
function ChatIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8.5" />
    </svg>
  );
}
function SecurityIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
    </svg>
  );
}
function SearchIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <circle cx="11" cy="11" r="8" /><line x1="21" y1="21" x2="16.65" y2="16.65" />
    </svg>
  );
}
function FilterIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polygon points="22 3 2 3 10 12.46 22 3" /><polyline points="7 5 7 21" /><polyline points="16 5 16 21" />
    </svg>
  );
}
function RefreshIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M1 4v4h4" /><path d="M23 20v-4h-4" /><path d="M20.49 9A9 9 0 0 0 5.64 5.64L1 10m22 4l-4.64-4.36A9 9 0 0 1 3.51 15" />
    </svg>
  );
}
function AddIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <line x1="12" y1="5" x2="12" y2="19" /><line x1="5" y1="12" x2="19" y2="12" />
    </svg>
  );
}
function EditIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" /><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z" />
    </svg>
  );
}
function DeleteIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polyline points="3 6 5 6 21 6" /><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
    </svg>
  );
}
function RestoreIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polyline points="4 10 10 14 21 9" /><path d="M21 9v9a4 4 0 0 1-4 4h-7" />
    </svg>
  );
}
function SuspendIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <rect x="6" y="4" width="4" height="16" /><rect x="14" y="4" width="4" height="16" />
    </svg>
  );
}
function UnlockIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <rect x="3" y="11" width="18" height="11" rx="2" ry="2" /><path d="M7 11V7a5 5 0 0 1 10 0v4" />
    </svg>
  );
}
function KeyIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M21 2l-2 2" /><path d="M7.05 17.05c-24-24-24 24 0 48" /><path d="M11.05 11.05C14.98 7.12 17 4 17 4h5s3 2.02 3 7l-7 7-7-7z" />
    </svg>
  );
}
function SessionIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <rect x="3" y="3" width="18" height="18" rx="2" ry="2" /><line x1="3" y1="9" x2="21" y2="9" /><line x1="9" y1="21" x2="9" y2="9" />
    </svg>
  );
}
function ShieldIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
    </svg>
  );
}
function WarningIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" /><line x1="12" y1="9" x2="12" y2="13" /><line x1="12" y1="17" x2="12.01" y2="17" />
    </svg>
  );
}
function SuccessIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M22 11.08V12a10 10 0 1 1-5.93-9.14" /><polyline points="22 4 12 14.01 9 11.01" />
    </svg>
  );
}
function InfoIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <circle cx="12" cy="12" r="10" /><line x1="12" y1="16" x2="12" y2="12" /><line x1="12" y1="8" x2="12.01" y2="8" />
    </svg>
  );
}
function ErrorIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <circle cx="12" cy="12" r="10" /><line x1="15" y1="9" x2="9" y2="15" /><line x1="9" y1="9" x2="15" y2="15" />
    </svg>
  );
}
function ClockIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <circle cx="12" cy="12" r="10" /><polyline points="12 6 12 12 16 14" />
    </svg>
  );
}
function UserIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2" /><circle cx="12" cy="7" r="4" />
    </svg>
  );
}
function LockIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <rect x="3" y="11" width="18" height="11" rx="2" ry="2" /><path d="M7 11V7a5 5 0 0 1 10 0v4" />
    </svg>
  );
}
function MfaIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <circle cx="12" cy="12" r="10" /><line x1="12" y1="8" x2="12.01" y2="8" /><line x1="12" y1="12" x2="12" y2="16" />
    </svg>
  );
}
function OrganizationIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M10 20v-6h4v6h5v-8h3L12 3 2 12h3v8z" />
    </svg>
  );
}
function BuildingIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M4 20h16V4l-8-4-8 4Z" /><path d="M12 12l4 4" />
    </svg>
  );
}
function RocketIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M3 16a7 7 0 0 1 4.65-11.7L21 12l-7.3 5.7A7 7 0 0 1 3 16z" /><path d="M14.5 4.5a7 7 0 0 1 5 5" /><path d="M12 12l4 4" />
    </svg>
  );
}
function CodeIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polyline points="10 20 15 12 10 4" /><polyline points="21 12 6 12" />
    </svg>
  );
}
function GlobeIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <circle cx="12" cy="12" r="10" /><line x1="2" y1="12" x2="22" y2="12" /><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z" />
    </svg>
  );
}
function LayersIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polygon points="12 2 2 7 12 12 22 7 12 2" /><polyline points="2 17 12 22 22 17" /><polyline points="2 12 12 17 22 12" />
    </svg>
  );
}
function BarIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M3 3v16a1 1 0 0 0 1 1h16" /><path d="M18 17V5" /><path d="M13 13V5" /><path d="M6 21V5" />
    </svg>
  );
}
function PieIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M21.21 8.21A9 9 0 1 1 11.21 3.79" /><line x1="21" y1="21" x2="12" y2="12" />
    </svg>
  );
}
function ActivityIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
    </svg>
  );
}
function Inbox2Icon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <rect x="1" y="6" width="22" height="12" rx="2" ry="2" /><path d="M16 2H8a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2z" />
    </svg>
  );
}
function FileIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z" /><polyline points="13 2 13 9 20 9" />
    </svg>
  );
}
function MailIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z" /><polyline points="22 6 12 13 2 6" />
    </svg>
  );
}
function ChevronRightIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polyline points="9 18 15 12 9 6" />
    </svg>
  );
}
function ChevronLeftIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polyline points="15 18 9 12 15 6" />
    </svg>
  );
}
function MenuIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <line x1="3" y1="12" x2="21" y2="12" /><line x1="3" y1="6" x2="21" y2="6" /><line x1="3" y1="18" x2="21" y2="18" />
    </svg>
  );
}
function XIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <line x1="18" y1="6" x2="6" y2="18" /><line x1="6" y1="6" x2="18" y2="18" />
    </svg>
  );
}
function CheckIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polyline points="20 6 9 17 4 12" />
    </svg>
  );
}
function AlertTriangleIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
    </svg>
  );
}
function DatabaseIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <ellipse cx="12" cy="5" rx="9" ry="3" /><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5" /><path d="M3 12a9 3 0 0 0 18 0" /><path d="M12 12a9 3 0 0 0-18 0" />
    </svg>
  );
}
function CpuIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <rect x="4" y="4" width="16" height="16" rx="2" ry="2" /><rect x="9.5" y="9.5" width="5" height="5" rx="1" ry="1" />
    </svg>
  );
}
function NetworkIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z" /><polyline points="22 6 12 13 2 6" />
    </svg>
  );
}
function CloudIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M18.17 9.88C19.5 9.5 21 7 21 5a3 3 0 0 0-3-3h-3a7 7 0 1 0-11.13 5.54c-.62-.38-1.37-.64-2.19-.64A4 4 0 0 0 3 8c0 2.21 1.79 4 4 4h.31c1.5 0 2.86-.79 3.55-2" />
    </svg>
  );
}
function DownloadIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="7 10 12 15 17 10" /><line x1="12" y1="15" x2="12" y2="3" />
    </svg>
  );
}
function UploadIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="17 8 12 3 7 8" /><line x1="12" y1="3" x2="12" y2="15" />
    </svg>
  );
}
function PrinterIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polyline points="6 9 6 2 18 2 18 9" /><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2" />
    </svg>
  );
}
function CrownIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M23 13a10 10 0 0 1-1 5c-1.8 1.4-4 2.2-6 2.2-3.52 0-6-1.8-6-2.2A10 10 0 0 1 1 13c0-4 2.8-8 8-8s8 4 8 8Z" /><polyline points="17 13 14 3 11 13" /><line x1="12" y1="3" x2="12" y2="21" />
    </svg>
  );
}
function StarIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
    </svg>
  );
}
function HeartIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.04 3 5.57 1.17 1.19 2.5 2 4 2.43z" />
    </svg>
  );
}
function GiftIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <path d="M8 7H4a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h16a1 1 0 0 0 1-1V8a1 1 0 0 0-1-1h-4M8 7V4m4 3h4m-4 3v4m0 0H4m4 0h16" />
    </svg>
  );
}
function LayoutIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <rect x="3" y="3" width="7" height="7" /><rect x="14" y="3" width="7" height="7" /><rect x="14" y="14" width="7" height="7" /><rect x="3" y="14" width="7" height="7" />
    </svg>
  );
}
function SendIcon({ size = 20, className = "", ...p }: { size?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "size" | "className">): ReactElement {
  return (
    <svg width={size} height={size} className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}>
      <line x1="22" y1="2" x2="11" y2="13" /><polygon points="22 2 15 22 11 13 2 9 22 2" />
    </svg>
  );
}
