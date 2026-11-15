import Link from 'next/link';

const capabilities = [
  {
    index: '01',
    title: 'Task analysis',
    description: 'Classify incoming work and shape it for the right execution path.',
  },
  {
    index: '02',
    title: 'Model routing',
    description: 'Select an allowed model by task needs, with explicit override controls.',
  },
  {
    index: '03',
    title: 'Agent orchestration',
    description: 'Coordinate focused agents and registered tools through one workspace.',
  },
  {
    index: '04',
    title: 'Self-review',
    description: 'Review generated work and allow bounded correction before completion.',
  },
  {
    index: '05',
    title: 'Secure execution',
    description: 'Keep authenticated access, tool boundaries, and controlled retries in view.',
  },
  {
    index: '06',
    title: 'Operational metrics',
    description: 'Inspect execution counts and breakdowns by model and agent.',
  },
];

const operatingPrinciples = [
  { title: 'Traceable flow', copy: 'Follow a request from analysis through execution and review.' },
  { title: 'Bounded work', copy: 'Use explicit limits for retries, context, and concurrent streams.' },
  { title: 'Policy-aware routing', copy: 'Constrain model choices to configured platform policy.' },
  { title: 'Observable execution', copy: 'Review real run summaries instead of simulated dashboard data.' },
];

export default function HomePage(): React.ReactElement {
  return (
    <main className="landing-page">
      <section className="landing-hero" aria-labelledby="home-title">
        <header className="landing-header">
          <nav className="landing-nav container-marketing" aria-label="Main navigation">
            <Link className="brand-lockup" href="/" aria-label="AI Agent Platform home">
              <span className="brand-mark" aria-hidden="true">AI</span>
              <span>
                <span className="brand-name">AI Agent Platform</span>
                <span className="brand-caption">Orchestration workspace</span>
              </span>
            </Link>

            <div className="landing-nav-links">
              <a className="landing-nav-link" href="#capabilities">Capabilities</a>
              <a className="landing-nav-link" href="#operating-model">Operating model</a>
              <Link className="landing-nav-link" href="/metrics">Metrics</Link>
              <Link className="landing-nav-link" href="/login">Sign in</Link>
            </div>

            <details className="landing-mobile-navigation">
              <summary className="button-secondary">Menu</summary>
              <div className="landing-mobile-menu">
                <Link className="landing-nav-link" href="/chat">Open workspace</Link>
                <a className="landing-nav-link" href="#capabilities">Capabilities</a>
                <a className="landing-nav-link" href="#operating-model">Operating model</a>
                <Link className="landing-nav-link" href="/metrics">Metrics</Link>
                <Link className="landing-nav-link" href="/login">Sign in</Link>
              </div>
            </details>

            <Link className="button-primary" href="/chat">Open workspace</Link>
          </nav>
        </header>

        <div className="landing-hero-inner">
          <div className="landing-hero-copy">
            <p className="eyebrow">Developer platform / multi-agent execution</p>
            <h1 id="home-title" className="landing-hero-title">AI Agent Platform</h1>
            <p className="landing-hero-description">
              Turn complex requests into controlled agent workflows with task analysis, model routing,
              tool execution, and self-review in one secure workspace.
            </p>
            <div className="landing-hero-actions">
              <Link className="button-primary" href="/chat">Open workspace</Link>
              <a className="button-secondary" href="#capabilities">Explore capabilities</a>
            </div>
          </div>

          <div className="landing-visual" aria-label="Platform execution architecture">
            <div className="visual-topline">
              <span className="visual-caption">Execution architecture</span>
              <span className="visual-mode">Configured flow</span>
            </div>
            <div className="workflow-steps">
              <div className="workflow-step">
                <span className="workflow-index">01</span>
                <span className="workflow-label">Task analysis</span>
                <span className="workflow-detail">classify</span>
              </div>
              <div className="workflow-step">
                <span className="workflow-index">02</span>
                <span className="workflow-label">Model routing</span>
                <span className="workflow-detail">select</span>
              </div>
              <div className="workflow-step">
                <span className="workflow-index">03</span>
                <span className="workflow-label">Agent + tools</span>
                <span className="workflow-detail">execute</span>
              </div>
              <div className="workflow-step">
                <span className="workflow-index">04</span>
                <span className="workflow-label">Self-review</span>
                <span className="workflow-detail">verify</span>
              </div>
            </div>
          </div>
        </div>
      </section>

      <section id="capabilities" className="landing-section" aria-labelledby="capabilities-title">
        <div className="container-marketing">
          <p className="eyebrow">Platform capabilities</p>
          <h2 id="capabilities-title" className="section-heading">
            A deliberate path from request to reviewed result.
          </h2>
          <p className="section-description">
            The platform brings routing, orchestration, tool execution, and operational visibility
            together without hiding the stages that shape each run.
          </p>

          <div className="capability-grid">
            {capabilities.map((capability) => (
              <article className="capability-item" key={capability.index}>
                <span className="capability-index">{capability.index}</span>
                <h3 className="capability-title">{capability.title}</h3>
                <p className="capability-copy">{capability.description}</p>
              </article>
            ))}
          </div>
        </div>
      </section>

      <section id="operating-model" className="landing-section landing-section-muted" aria-labelledby="operating-title">
        <div className="container-marketing">
          <p className="eyebrow">Operating model</p>
          <h2 id="operating-title" className="section-heading">
            Control and visibility at every stage.
          </h2>
          <p className="section-description">
            Keep execution understandable for developers and dependable for the teams operating
            agent-powered systems.
          </p>

          <div className="principle-list">
            {operatingPrinciples.map((principle) => (
              <article className="principle-item" key={principle.title}>
                <h3 className="principle-title">{principle.title}</h3>
                <p className="principle-copy">{principle.copy}</p>
              </article>
            ))}
          </div>
        </div>
      </section>

      <section className="landing-section" aria-labelledby="workspace-title">
        <div className="container-marketing">
          <div className="landing-cta">
            <div>
              <p className="eyebrow">AI Agent Platform</p>
              <h2 id="workspace-title" className="section-heading">Move from orchestration to operation.</h2>
              <p className="section-description">
                Work with real conversations and inspect real execution metrics in the platform workspace.
              </p>
            </div>
            <Link className="button-primary" href="/chat">Enter workspace</Link>
          </div>
        </div>
      </section>

      <footer className="landing-footer">
        <div className="landing-footer-inner container-marketing">
          <span>AI Agent Platform / Developer workspace</span>
          <nav className="landing-footer-links" aria-label="Footer navigation">
            <Link href="/chat">Chat</Link>
            <Link href="/metrics">Metrics</Link>
            <Link href="/login">Sign in</Link>
          </nav>
        </div>
      </footer>
    </main>
  );
}
