import Image from 'next/image';
import type { ReactElement } from 'react';

const SHOTS = [
  { src: '/screenshots/agents.png', alt: 'Agents page: building a custom agent with an explicit list of permitted tools and their risk levels' },
  { src: '/screenshots/goals.png', alt: 'Goals page: a new goal with plan review, critic model and token, cost and time budgets' },
  { src: '/screenshots/workflows.png', alt: 'Workflows page' },
  { src: '/screenshots/settings.png', alt: 'Settings page: profile, AI provider and model preferences, sign-in security and support access' },
] as const;

/** Unedited screenshots of the running application (captured with
 * frontend/screenshots/app.capture.ts on an isolated stack with a fresh
 * account). */
export function ProductPreview(): ReactElement {
  return (
    <figure className="mk-shots" aria-label="Screenshots of the application">
      <Image className="mk-shot-main" src={SHOTS[0].src} alt={SHOTS[0].alt} width={1440} height={900} priority sizes="(max-width: 900px) 100vw, 50vw" />
      <div className="mk-shot-row">
        {SHOTS.slice(1).map((s) => <Image key={s.src} className="mk-shot-thumb" src={s.src} alt={s.alt} width={1440} height={900} sizes="(max-width: 900px) 33vw, 16vw" />)}
      </div>
      <figcaption className="mk-small mk-muted">Real screenshots of the application with a new, empty account. For a guided tour with sample data, try the interactive demo.</figcaption>
    </figure>
  );
}
