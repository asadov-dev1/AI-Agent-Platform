import type { Metadata } from 'next';
import { Geist_Mono, Manrope } from 'next/font/google';
import type { ReactNode } from 'react';

import { AuthProvider } from '@/components/providers/auth-provider';
import './globals.css';

const manrope = Manrope({
  variable: '--font-manrope',
  subsets: ['latin'],
});

const geistMono = Geist_Mono({
  variable: '--font-geist-mono',
  subsets: ['latin'],
});

export const metadata: Metadata = {
  title: 'AI Agent Platform',
  description: 'Secure multi-agent platform interface',
};

export default function RootLayout({ children }: Readonly<{ children: ReactNode }>): React.ReactElement {
  return (
    <html lang="en" data-scroll-behavior="smooth" className={`${manrope.variable} ${geistMono.variable} h-full antialiased`}>
      <body className="min-h-full bg-background text-foreground antialiased">
        <AuthProvider>{children}</AuthProvider>
      </body>
    </html>
  );
}
