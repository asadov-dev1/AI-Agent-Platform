import type { Metadata } from 'next';
import Link from 'next/link';
import { notFound } from 'next/navigation';
import type { ReactElement } from 'react';

import { PageHero } from '@/components/marketing/site-chrome';
import { PRODUCTS } from '@/lib/marketing/content';

export function generateStaticParams() {
  return PRODUCTS.map((p) => ({ slug: p.slug }));
}

export async function generateMetadata({ params }: { params: Promise<{ slug: string }> }): Promise<Metadata> {
  const key = (await params).slug;
  const product = PRODUCTS.find((p) => p.slug === key);
  return product ? { title: product.name, description: product.summary } : {};
}

export default async function ProductDetail({ params }: { params: Promise<{ slug: string }> }): Promise<ReactElement> {
  const { slug } = await params;
  const product = PRODUCTS.find((p) => p.slug === slug);
  if (!product) notFound();
  const others = PRODUCTS.filter((p) => p.slug !== slug).slice(0, 3);
  return (
    <>
      <PageHero eyebrow="Product" title={product.name} lead={product.description}>
        <div className="mk-actions">
          <Link className="mk-btn mk-btn-primary" href="/register">Get started</Link>
          <Link className="mk-btn mk-btn-ghost" href="/demo">See it in the demo</Link>
        </div>
      </PageHero>
      <section className="mk-section"><div className="mk-container mk-grid mk-grid-2">
        <article className="mk-card"><h2 className="mk-h3">What you get</h2><ul className="mk-list">{product.points.map((x) => <li key={x}>{x}</li>)}</ul></article>
        <article className="mk-card"><h2 className="mk-h3">Built-in safeguards</h2><ul className="mk-list">{product.safeguards.map((x) => <li key={x}>{x}</li>)}</ul></article>
      </div></section>
      <section className="mk-section mk-section-alt"><div className="mk-container">
        <h2 className="mk-h2">Explore more</h2>
        <div className="mk-grid mk-grid-3">{others.map((p) => <Link key={p.slug} className="mk-card mk-card-link" href={`/product/${p.slug}`}><h3 className="mk-h3">{p.name}</h3><p className="mk-muted">{p.summary}</p></Link>)}</div>
      </div></section>
    </>
  );
}
