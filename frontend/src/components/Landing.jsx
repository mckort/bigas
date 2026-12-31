import { Fragment, useEffect } from 'react'
import ThemeToggle from './ThemeToggle'

const GITHUB_REPO_URL = 'https://github.com/mckort/bigas'
const GITHUB_FORK_URL = 'https://github.com/mckort/bigas/fork'
const TUTORIAL_URL =
  'https://github.com/mckort/bigas/blob/main/docs/tutorial-set-up-a-virtual-ai-team.md'
const X_URL = 'https://x.com/bigasmyaiteam'
const DEMO_VIDEO_ID = '8PfE5r0wRM8'
const DEMO_VIDEO_EMBED_URL = `https://www.youtube.com/embed/${DEMO_VIDEO_ID}`
const DEMO_VIDEO_WATCH_URL = `https://youtu.be/${DEMO_VIDEO_ID}`

const DOCUMENT_TITLE = 'Bigas: the control tower for founders building with AI agents'

const NAV_LINKS = [
  { href: '#problem', label: 'Problem' },
  { href: '#tower', label: 'Tower' },
  { href: '#how-it-works', label: 'How it works' },
  { href: '#demo', label: 'Demo' },
  { href: '#modes', label: 'Dev → prod' },
  { href: '#outside-agents', label: 'Outside agents' },
  { href: '#surfaces', label: 'Surfaces' },
  { href: '#team', label: 'AI team' },
  { href: '#quickstart', label: 'Quickstart' },
  { href: '#ai-readiness', label: 'AI readiness' },
  { href: '#faq', label: 'FAQ' },
]

// The desktop header only has room for the main sections; the full list shows as pills below it.
const HEADER_LINKS = NAV_LINKS.filter(({ href }) =>
  ['#tower', '#how-it-works', '#demo', '#outside-agents', '#quickstart', '#faq'].includes(href),
)

const TOWER_CAPABILITIES = [
  {
    title: 'See all the traffic',
    body: 'Every product, card, agent and deploy in one cockpit, on desktop and phone.',
  },
  {
    title: 'Clear what matters',
    body: 'Approvals land in Needs you. Approve, send back, or let routine work continue.',
  },
  {
    title: 'Bring it to production',
    body: 'Reviewed pull requests, versioned releases, deploys and hotfixes. Not just generated code.',
  },
  {
    title: 'Control who gets in',
    body: 'Look, Propose or Operate: each outside agent gets a level per project, and you can pause it at any time.',
  },
]

const INSIGHT_SCREENSHOTS = [
  {
    src: '/marketing/insight-agents.png',
    width: 912,
    height: 648,
    alt: 'Agents page: autonomy score and remaining gaps for each project',
    caption: 'See what agents can handle in each product, and where they still need you.',
    fullWidth: true,
  },
  {
    src: '/marketing/insight-shipped.png',
    width: 912,
    height: 438,
    alt: 'Chart of cards shipped per day, stacked by project',
    caption: 'What shipped, across every product.',
    tall: true,
  },
  {
    src: '/marketing/insight-ai-spend.png',
    width: 912,
    height: 228,
    alt: 'AI costs split by project and by area',
    caption: 'What the AI work costs, and where the money goes.',
  },
  {
    src: '/marketing/insight-key-results.png',
    width: 370,
    height: 214,
    alt: 'Key result health: on track, at risk, off track and unmeasured',
    caption: 'Whether the work moves your goals.',
  },
]

const AI_READINESS = [
  {
    title: 'Approve the OKRs',
    body: 'You set the quarter. Agents research Key Results; you approve them. That gate stays human — everything after is what readiness measures.',
  },
  {
    title: 'Score every project',
    body: 'The Agents cockpit shows one card per board: autonomy %, gaps (daily plan, deploy, marketing…), and who drove the work. Missing steps count as 0% — not “100% AI” just because tickets moved.',
  },
  {
    title: 'Close the gaps',
    body: 'Wire deploy, heal conflicts, post on X, run the daily plan. Autonomy scores reflect what agents can run after OKRs — gaps stay visible until the loop is wired. Observed AI work is separate so manual deploys never inflate the score.',
  },
]

const OUTSIDE_AGENT_LEVELS = [
  {
    id: 'look',
    title: 'Look',
    body: 'Reads reports, analytics, tickets and deploy status. Changes nothing.',
  },
  {
    id: 'propose',
    title: 'Propose',
    body: 'Look, plus create and move cards, open PRs, and launch Cursor implement through merge. Drafts only — never deploys or live-publishes.',
  },
  {
    id: 'operate',
    title: 'Operate',
    body: 'Propose, plus deploy, release and hotfix directly on Operate projects. Live publish is Off by default; you pick Needs you or Auto per channel (email never Auto).',
  },
]

const HOW_IT_WORKS = [
  {
    title: 'Write a card',
    body: 'On the built-in, Jira-like board: a title, a short brief, maybe a screenshot. One board per GitHub repo.',
  },
  {
    title: 'The AI agents research and plan; you approve',
    body: 'The Product agent writes the description. The CTO agent writes the plan. Each waits in the cockpit for your approve or send back.',
  },
  {
    title: 'A Cursor agent implements; Bigas reviews the pull request',
    body: 'Most cards get a Cursor PR that the CTO agent reviews and autofixes. External posts (Dev.to, HN, X) get a draft on the card instead — Discord Approve when keys exist, or you paste.',
  },
  {
    title: 'You ship',
    body: 'Deploy from the cockpit: straight from main while you build, or as a reviewed version once the project is in production.',
  },
]

const MODES = [
  {
    id: 'development',
    title: 'Development',
    tagline: 'While you build',
    points: [
      'Pull requests merge straight into main.',
      'Deploy ships main as it is, after a risk check.',
      'No versions, no extra branches.',
    ],
  },
  {
    id: 'production',
    title: 'Production',
    tagline: 'Once you have users',
    points: [
      'Work for each version lands on its own release branch (staging-0.2.0).',
      'Prepare deploy reviews the cut, merges it to main through a PR, deploys and tags v0.2.0.',
      'Once a version is merged to main, new cards move to the next version. Hotfixes still go straight to main.',
    ],
  },
]

const SURFACES = [
  {
    id: 'cockpit',
    title: 'Cockpit',
    path: '/',
    summary: 'What needs you.',
    body: 'Approvals and deploy confirms, what the AI is working on, one Ship card per project with live status and GitHub links, and the week in numbers — including Cards shipped, Agents (AI readiness per project), and AI spend dashboards. Built for desktop and phone.',
  },
  {
    id: 'board',
    title: 'Board',
    path: '/board',
    summary: 'Where work ships.',
    body: 'Jira-like and built in: tickets, AI columns, releases. Mark cards Up next so the orchestrator starts research and keeps the queue moving while you approve the gates that still need you. Connect real Jira only if you already run a board you want to keep.',
  },
  {
    id: 'chat',
    title: 'Chat',
    path: '/chat',
    summary: 'Ask the AI agent team.',
    body: 'Chief of Staff or any specialist agent. They use tools and take action — file a card, review a PR, run a deploy — instead of handing you a checklist.',
  },
]

const SPECIALISTS = [
  {
    name: 'Chief of Staff',
    role: 'Default chat agent',
    detail: 'Reasons through requests step by step, coordinates specialists, and takes action rather than asking you to do it.',
  },
  {
    name: 'Product',
    role: 'Product agent',
    detail: 'Researches cards by reading the repo, writes release notes and the weekly update, and keeps the board moving.',
  },
  {
    name: 'CTO',
    role: 'CTO agent',
    detail: 'Plans and reviews by inspecting the code, and autofixes findings.',
  },
  {
    name: 'DevOps',
    role: 'DevOps agent',
    detail: 'Deploys, prepares versioned releases, watches site health, and opens a fix when CI fails.',
  },
  {
    name: 'CFO',
    role: 'CFO agent (optional)',
    detail: 'AI and cloud spend charts plus month-to-date books, with anything unusual flagged.',
  },
  {
    name: 'Marketing',
    role: 'Marketing agent (optional)',
    detail: 'GA4 and paid ads (Google, Meta, LinkedIn, Reddit) when you switch the marketing module on.',
  },
]

const FAQ = [
  {
    q: 'Who is on the AI agent team?',
    a: 'Chief of Staff plus Product, CTO, DevOps, CFO, and optional Marketing. They reason with tools in chat and run the board loop. A Cursor coding agent implements the card. Outside agents (Grok, Claude Code, Cursor) are separate: you connect them with a limited token. You choose which gates need you.',
  },
  {
    q: 'Is bigas.me a signup page?',
    a: 'No. This host is a private running instance, not a public account. Only the operator can sign in. The product is open source on GitHub — fork it and run your own.',
  },
  {
    q: 'What do I need to try it locally?',
    a: 'An LLM API key is enough. The setup wizard writes .env; Docker Compose or pip gets you to http://localhost:8080 in about five minutes, with the board and chat working.',
  },
  {
    q: 'What does it take to connect a repo?',
    a: 'A GitHub token, a Cursor API key, and Bigas running on a URL GitHub can reach (Docker/VPS, Fly.io, or Cloud Run). One script adds the review workflow to your repo. A coding agent can do the whole setup with you: the repo has instructions for it.',
  },
  {
    q: 'How do I move a project from development to production?',
    a: 'Click Go to production on its Ship card. Bigas previews the steps, then adds the release workflows, creates version 0.1.0 and its staging branch, and sends new work there. Prepare deploy merges that branch to main.',
  },
  {
    q: 'Do I need Jira or Google Cloud?',
    a: 'Not for local use: the board is built in. Production can run on Docker/VPS, Fly.io, or Google Cloud Run. Jira is optional.',
  },
  {
    q: 'Do agents auto-start work?',
    a: 'Only what you put in front of them. Drag a card, or mark it Up next so the queue starts research. You choose which gates need you. Nothing reaches production unless you approve it or have given an agent Operate on that project.',
  },
  {
    q: 'What is AI readiness?',
    a: 'A score on the cockpit Agents page for each project: how close agents are to running the full loop after you approve OKRs — create and move tickets, implement, review, heal conflicts, deploy, marketing, reports. Gaps (for example no deploy workflow) count as 0%. “Observed work by AI” is separate: it only looks at events that already ran, so a manual deploy does not make the project look 100% autonomous.',
  },
  {
    q: 'What are outside agents?',
    a: 'Grok, Claude Code, Cursor, or any other MCP client you connect with a limited token. Policies (Look, Propose, Operate), per-project caps, External communication (Off / Needs you / Auto per channel), rate limits and tool allowlists are set in the cockpit and enforced on every MCP call. The cockpit Agents page shows AI readiness cards per project, MCP traffic, latency, and missing-tool attempts. Your own Cursor and Claude keep full access; pause or remove an outside agent without touching them.',
  },
  {
    q: 'What is Up next?',
    a: 'A queue on the board. Mark the cards you want to move; Bigas (or a schedule) kicks To Do into Research, and safe Description/Design gates can auto-approve while deploy asks and final approval still wait for you.',
  },
]

function GitHubIcon({ className = 'w-[18px] h-[18px]' }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d="M12 .3a12 12 0 00-3.79 23.4c.6.11.82-.26.82-.58v-2.02c-3.34.73-4.04-1.61-4.04-1.61-.55-1.39-1.33-1.76-1.33-1.76-1.09-.74.08-.73.08-.73 1.2.09 1.84 1.24 1.84 1.24 1.07 1.83 2.81 1.3 3.5 1 .11-.78.42-1.3.76-1.6-2.67-.3-5.47-1.33-5.47-5.93 0-1.31.47-2.38 1.24-3.22-.12-.3-.54-1.52.12-3.18 0 0 1.01-.32 3.3 1.23a11.5 11.5 0 016 0c2.29-1.55 3.3-1.23 3.3-1.23.66 1.66.24 2.88.12 3.18.77.84 1.24 1.91 1.24 3.22 0 4.61-2.81 5.62-5.49 5.92.43.37.81 1.1.81 2.22v3.29c0 .32.22.7.82.58A12 12 0 0012 .3z" />
    </svg>
  )
}

function SectionHeading({ id, headingId, eyebrow, title, lead }) {
  return (
    <header id={id} className="scroll-mt-24 max-w-2xl">
      {eyebrow ? (
        <p className="text-xs font-semibold uppercase tracking-wider text-accent mb-2">{eyebrow}</p>
      ) : null}
      <h2
        id={headingId}
        className="text-2xl sm:text-3xl font-bold tracking-tight text-balance"
      >
        {title}
      </h2>
      {lead ? <p className="mt-3 text-muted text-base sm:text-lg leading-relaxed">{lead}</p> : null}
    </header>
  )
}

export default function Landing({ onSignIn }) {
  useEffect(() => {
    const previousTitle = document.title
    document.title = DOCUMENT_TITLE
    return () => {
      document.title = previousTitle
    }
  }, [])

  function handleSignIn(e) {
    if (onSignIn) {
      e.preventDefault()
      onSignIn()
    }
  }

  return (
    <div className="min-h-screen-safe bg-bg flex flex-col">
      <header className="header-bar">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 h-14 sm:h-16 flex items-center justify-between gap-3">
          <a href="/" className="flex items-center gap-2.5 min-w-0 shrink-0">
            <img
              src="/bigas-logo.png"
              alt=""
              className="h-9 w-9 rounded-lg object-cover shadow-soft"
              width={36}
              height={36}
            />
            <span className="font-semibold tracking-tight truncate">Bigas</span>
          </a>
          <nav className="hidden lg:flex items-center gap-1 text-sm whitespace-nowrap" aria-label="Page sections">
            {HEADER_LINKS.map(({ href, label }) => (
              <a key={href} href={href} className="btn-ghost px-3 py-2 min-h-0 text-sm">
                {label}
              </a>
            ))}
          </nav>
          <div className="flex items-center gap-1 sm:gap-2 shrink-0">
            <ThemeToggle />
            <a href="/login" className="btn-secondary text-sm px-3 sm:px-4 min-h-[40px]" onClick={handleSignIn}>
              <span className="sm:hidden">Sign in</span>
              <span className="hidden sm:inline">Sign in to this instance</span>
            </a>
          </div>
        </div>
      </header>

      <main className="flex-1">
        {/* Hero */}
        <section className="border-b border-border bg-gradient-to-b from-[var(--bigas-blue-soft)] to-transparent">
          <div className="max-w-6xl mx-auto px-4 sm:px-6 py-12 sm:py-20">
            <div className="max-w-3xl">
              <p className="text-sm font-medium text-accent mb-3">Open source · self-hosted</p>
              <h1 className="text-2xl sm:text-4xl lg:text-5xl font-bold tracking-tight text-balance leading-tight">
                The control tower for founders building with AI agents
              </h1>
              <p className="mt-4 text-base sm:text-lg text-muted leading-relaxed max-w-2xl">
                Run all your products from one place. Agents plan, build and review the work. You decide what
                gets cleared for production.
              </p>
              <p className="mt-3 text-base sm:text-lg text-muted leading-relaxed max-w-2xl">
                <strong className="font-semibold text-text">Bigas</strong> (Latin for <em>team</em>) takes a
                card from idea to pull request to release, across every repo you run. Bring your own agents
                too, with limits you set.
              </p>
              <p className="mt-3 text-sm text-muted max-w-2xl">
                <strong className="font-medium text-text/90">bigas.me</strong> is one running instance,
                not a signup. Primary path: fork the repo and run locally in about five minutes.
              </p>
              <div className="mt-8 flex flex-col sm:flex-row flex-wrap gap-3">
                <a
                  href={GITHUB_FORK_URL}
                  className="btn-accent rounded-lg px-5 py-3 min-h-[48px] font-semibold justify-center"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  Try it locally in 5 minutes
                </a>
                <a
                  href={GITHUB_REPO_URL}
                  className="btn-secondary rounded-lg px-5 py-3 min-h-[48px] font-semibold gap-2 justify-center"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <GitHubIcon />
                  Star on GitHub
                </a>
                <a href="/login" className="btn-ghost rounded-lg px-5 py-3 min-h-[48px] font-semibold" onClick={handleSignIn}>
                  Sign in to this instance
                </a>
              </div>
              <p className="mt-4 text-xs sm:text-sm text-muted max-w-2xl leading-relaxed">
                The local trial needs only an LLM key. Connecting a repo also needs a server GitHub can reach,
                a GitHub token and a Cursor API key.
              </p>
              <nav
                className="mt-8 flex flex-wrap gap-2 lg:hidden"
                aria-label="Jump to section"
              >
                {NAV_LINKS.map(({ href, label }) => (
                  <a
                    key={href}
                    href={href}
                    className="text-xs text-muted bg-surface border border-border rounded-full px-3 py-1.5 hover:text-text"
                  >
                    {label}
                  </a>
                ))}
              </nav>
              <figure className="mt-10">
                <img
                  src="/marketing/cockpit.png"
                  alt="Cockpit dashboard: this week’s numbers, a Ship card per project, and AI work in progress"
                  className="w-full h-auto rounded-xl border border-border shadow-soft"
                  width={838}
                  height={1024}
                  loading="lazy"
                  decoding="async"
                />
              </figure>
            </div>
          </div>
        </section>

        {/* Problem */}
        <section id="problem" className="py-12 sm:py-16 border-b border-border scroll-mt-24">
          <div className="max-w-6xl mx-auto px-4 sm:px-6 grid lg:grid-cols-2 gap-10 lg:gap-16 items-start">
            <SectionHeading
              eyebrow="The problem"
              title="Your agents are fast. Keeping track of them is the hard part."
              lead="One agent on one repo is easy. Several agents across several products is air traffic."
            />
            <ul className="space-y-4 text-sm sm:text-base text-text/90 leading-relaxed">
              <li className="card p-4 sm:p-5">
                Work is spread across editors, pull requests, deploys and chat threads, and nobody sees all of it.
              </li>
              <li className="card p-4 sm:p-5">
                Coding agents stop at the pull request. Reviewing, versioning, releasing and hotfixing is still
                on you.
              </li>
              <li className="card p-4 sm:p-5">
                Giving an outside agent access usually means giving it far more than it needs.
              </li>
            </ul>
          </div>
        </section>

        {/* What the tower does */}
        <section id="tower" className="py-12 sm:py-16 border-b border-border bg-surface/40 scroll-mt-24" aria-labelledby="tower-heading">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <SectionHeading headingId="tower-heading" title="What the tower does" />
            <ul className="mt-10 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
              {TOWER_CAPABILITIES.map(({ title, body }) => (
                <li key={title} className="card p-5 flex flex-col gap-3">
                  <h3 className="font-semibold">{title}</h3>
                  <p className="text-sm text-muted leading-relaxed">{body}</p>
                </li>
              ))}
            </ul>
            <h3 className="mt-12 text-lg sm:text-xl font-semibold tracking-tight">
              Insight into the work. Control over what happens next.
            </h3>
            <div className="mt-6 grid lg:grid-cols-2 gap-8 items-start">
              {INSIGHT_SCREENSHOTS.map(({ src, width, height, alt, caption, fullWidth, tall }) => (
                <figure key={src} className={fullWidth ? 'lg:col-span-2' : tall ? 'lg:row-span-2' : ''} style={{ maxWidth: fullWidth ? undefined : width }}>
                  <img
                    src={src}
                    alt={alt}
                    width={width}
                    height={height}
                    loading="lazy"
                    decoding="async"
                    className="w-full h-auto rounded-xl border border-border shadow-soft"
                  />
                  <figcaption className="mt-2 text-xs sm:text-sm text-muted">{caption}</figcaption>
                </figure>
              ))}
            </div>
          </div>
        </section>

        {/* How it works */}
        <section className="py-12 sm:py-16 border-b border-border">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <SectionHeading
              id="how-it-works"
              eyebrow="How it works"
              title="One loop for every card"
              lead="Humans decide. Agents do the work you put in front of them. You choose which gates need you."
            />
            <ol className="mt-10 grid sm:grid-cols-2 lg:grid-cols-4 gap-4">
              {HOW_IT_WORKS.map(({ title, body }, index) => (
                <li key={title} className="card p-5 flex flex-col gap-3">
                  <span
                    className="flex h-8 w-8 items-center justify-center rounded-full bg-accent-muted text-accent text-sm font-semibold border border-accent/20"
                    aria-hidden="true"
                  >
                    {index + 1}
                  </span>
                  <h3 className="font-semibold">{title}</h3>
                  <p className="text-sm text-muted leading-relaxed">{body}</p>
                </li>
              ))}
            </ol>
          </div>
        </section>

        {/* Product walkthrough */}
        <section className="py-12 sm:py-16 border-b border-border" aria-labelledby="demo-heading">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <SectionHeading
              id="demo"
              headingId="demo-heading"
              eyebrow="Watch it"
              title="From a board card to a live deploy"
              lead="A short walkthrough of researching, planning, implementing, reviewing, and shipping — with you deciding what gets cleared."
            />
            <div className="mt-8 max-w-4xl">
              <div className="relative w-full overflow-hidden rounded-xl border border-border shadow-soft bg-elevated aspect-video">
                <iframe
                  src={DEMO_VIDEO_EMBED_URL}
                  title="Bigas product walkthrough: from a board card to a live deploy"
                  className="absolute inset-0 h-full w-full"
                  allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
                  referrerPolicy="strict-origin-when-cross-origin"
                  allowFullScreen
                  loading="lazy"
                />
              </div>
              <p className="mt-3 text-sm text-muted">
                Prefer YouTube?{' '}
                <a
                  href={DEMO_VIDEO_WATCH_URL}
                  className="underline hover:text-text"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  Open the walkthrough
                </a>
                .
              </p>
            </div>
          </div>
        </section>

        {/* Development and production */}
        <section className="py-12 sm:py-16 border-b border-border" aria-labelledby="modes-heading">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <SectionHeading
              id="modes"
              headingId="modes-heading"
              eyebrow="Development → production"
              title="Start fast. Get strict when users arrive."
              lead="Every project runs in one of two modes. Switching is one button in the cockpit: Go to production."
            />
            <div className="mt-10 grid md:grid-cols-[1fr_auto_1fr] gap-4 items-stretch">
              {MODES.map(({ id, title, tagline, points }, i) => (
                <Fragment key={id}>
                  {i === 1 && (
                    <div className="hidden md:flex items-center justify-center text-accent text-sm font-semibold px-2">
                      <span className="rounded-full border border-accent/30 bg-accent-muted px-3 py-1.5 whitespace-nowrap">
                        Go to production →
                      </span>
                    </div>
                  )}
                  <article className={`card p-5 sm:p-6 ${id === 'production' ? 'border-accent/40' : ''}`}>
                    <p className="text-xs font-semibold uppercase tracking-wider text-muted">{tagline}</p>
                    <h3 className="mt-1 text-xl font-semibold">{title}</h3>
                    <ul className="mt-4 space-y-2 text-sm text-muted leading-relaxed">
                      {points.map((point) => (
                        <li key={point} className="flex gap-2">
                          <span className="text-accent" aria-hidden="true">
                            ✓
                          </span>
                          <span>{point}</span>
                        </li>
                      ))}
                    </ul>
                  </article>
                </Fragment>
              ))}
            </div>
            <p className="mt-6 text-sm text-muted max-w-3xl">
              Go to production adds the release workflows to your repo, creates version 0.1.0 and its
              release branch, and sends new work there. Prepare deploy merges that branch to main. It shows
              every step before it runs.
            </p>
          </div>
        </section>

        {/* Outside agents */}
        <section className="py-12 sm:py-16 border-b border-border" aria-labelledby="outside-agents-heading">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <SectionHeading
              id="outside-agents"
              headingId="outside-agents-heading"
              eyebrow="Outside agents"
              title="Hand work to agents, not the keys"
              lead="Connect Grok, Claude Code, Cursor, or any MCP client with a limited token. Levels, projects and services are set in the cockpit and enforced on every tool call — so an outside agent never gets your full access by accident."
            />
            <div className="mt-10 grid lg:grid-cols-2 gap-8 lg:gap-12 items-start">
              <div className="space-y-6">
                <div className="card p-5 sm:p-6">
                  <p className="text-xs font-semibold uppercase tracking-wider text-accent">Works via MCP</p>
                  <p className="mt-2 text-sm sm:text-base text-text/90 leading-relaxed">
                    Outside agents talk to Bigas over the standard{' '}
                    <strong className="font-semibold text-text">Model Context Protocol</strong> endpoint
                    (<code className="text-[0.85em] bg-surface px-1 rounded">POST /mcp</code>). The same tools
                    your chat team uses — tickets, PRs, analytics, deploys — with a token that only that
                    agent holds. Your own Cursor and Claude keep full owner access.
                  </p>
                </div>
                <div>
                  <h3 className="text-sm font-semibold mb-3">Policies you set and Bigas enforces</h3>
                  <ul className="space-y-3">
                    {OUTSIDE_AGENT_LEVELS.map(({ id, title, body }) => (
                      <li key={id} className="card p-4 sm:p-5 flex gap-3">
                        <span className="shrink-0 mt-0.5 flex h-7 min-w-[4.5rem] items-center justify-center rounded-md bg-accent-muted text-accent text-xs font-semibold border border-accent/20">
                          {title}
                        </span>
                        <p className="text-sm text-muted leading-relaxed">{body}</p>
                      </li>
                    ))}
                  </ul>
                  <div className="card p-4 sm:p-5 mt-3">
                    <p className="text-xs font-semibold uppercase tracking-wider text-accent">
                      Per project and per service
                    </p>
                    <p className="mt-2 text-sm text-muted leading-relaxed">
                      Cap each portfolio project below the agent level (Operate on one product, Propose on
                      another). Cursor implement follows Propose or Operate on that project — not a separate
                      toggle. For Operate projects, set External communication per channel (X, Discord,
                      Dev.to, email) to Off, Needs you, or Auto.
                    </p>
                  </div>
                  <p className="mt-4 text-sm text-muted leading-relaxed">
                    Raise daily proposal caps, pause one agent or all of them, and revoke a leaked token —
                    without touching your own sessions. Deploys run when you grant Operate; live publish and
                    email stay on the matrix you set.
                  </p>
                </div>
              </div>
              <figure>
                <img
                  src="/marketing/outside-agents.png"
                  alt="Outside agents policy panel: Look, Propose and Operate levels, per-project caps, daily limits, and which MCP tools run without asking"
                  className="w-full h-auto rounded-xl border border-border shadow-soft"
                  width={1024}
                  height={728}
                  loading="lazy"
                  decoding="async"
                />
                <figcaption className="mt-3 text-xs text-muted">
                  Per-agent level, projects, services, limits — plus the Agents page for AI readiness cards,
                  MCP traffic, latency, and missing-tool attempts.
                </figcaption>
              </figure>
            </div>
          </div>
        </section>

        {/* Three surfaces */}
        <section className="py-12 sm:py-16 border-b border-border" aria-labelledby="surfaces-heading">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <SectionHeading
              id="surfaces"
              headingId="surfaces-heading"
              eyebrow="Three surfaces"
              title="Cockpit, board and chat"
              lead="After you sign in, these are the places work lives. Objectives (OKRs) and marketing reports are optional."
            />
            <div className="mt-10 grid sm:grid-cols-2 lg:grid-cols-3 gap-4 sm:gap-6">
              {SURFACES.map(({ id, title, path, summary, body }) => (
                <article key={id} className="card p-5 sm:p-6 flex flex-col h-full">
                  <p className="text-xs font-mono text-muted">{path}</p>
                  <h3 className="mt-2 text-xl font-semibold">
                    {title}
                  </h3>
                  <p className="text-sm font-medium text-accent mt-1">{summary}</p>
                  <p className="mt-3 text-sm text-muted leading-relaxed flex-1">{body}</p>
                </article>
              ))}
            </div>
          </div>
        </section>

        {/* AI agent team */}
        <section className="py-12 sm:py-16 border-b border-border bg-surface/40">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <SectionHeading
              id="team"
              eyebrow="AI agent team"
              title="Your in-house AI agents"
              lead="Built-in agents for planning, review and releases. Finance and marketing are optional."
            />
            <ul className="mt-10 grid sm:grid-cols-2 lg:grid-cols-3 gap-4">
              {SPECIALISTS.map(({ name, role, detail }) => (
                <li key={name} className="card p-5">
                  <h3 className="font-semibold">{name}</h3>
                  <p className="text-xs text-accent mt-0.5">{role}</p>
                  <p className="mt-2 text-sm text-muted leading-relaxed">{detail}</p>
                </li>
              ))}
            </ul>
          </div>
        </section>

        {/* Quickstart */}
        <section className="py-12 sm:py-16 border-b border-border bg-surface/40">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <SectionHeading
              id="quickstart"
              eyebrow="Quickstart"
              title="Fork and run locally in about five minutes"
              lead="Only an LLM API key required for the MVP — no Google Cloud or Firebase for local dev."
            />
            <div className="mt-8 flex flex-col lg:flex-row gap-6 lg:gap-10">
              <pre className="flex-1 text-xs sm:text-sm bg-elevated border border-border rounded-xl p-4 sm:p-5 overflow-x-auto leading-relaxed shadow-soft">
                <code>{`git clone https://github.com/mckort/bigas.git
cd bigas
python scripts/setup.py          # wizard → .env
docker compose up --build        # or: pip install -r requirements.txt && python run_core.py

# Open http://localhost:8080 → the cockpit
# Dev sign-in: any email + token bigas-dev-token`}</code>
              </pre>
              <div className="lg:w-72 shrink-0 flex flex-col gap-3">
                <a
                  href={GITHUB_FORK_URL}
                  className="btn-accent rounded-lg px-5 py-3 min-h-[48px] font-semibold text-center"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  Fork on GitHub
                </a>
                <a
                  href={TUTORIAL_URL}
                  className="btn-secondary rounded-lg px-5 py-3 min-h-[48px] font-semibold text-center text-sm"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  Step-by-step tutorial
                </a>
                <p className="text-xs text-muted leading-relaxed">
                  Build the UI once:{' '}
                  <code className="text-[0.85em] bg-surface px-1 rounded">cd frontend && npm run build</code>
                </p>
              </div>
            </div>
          </div>
        </section>

        {/* AI readiness */}
        <section className="py-12 sm:py-16 border-b border-border" aria-labelledby="ai-readiness-heading">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <SectionHeading
              id="ai-readiness"
              headingId="ai-readiness-heading"
              eyebrow="AI readiness"
              title="See what your agents can handle, and what still needs you"
              lead="After you approve OKRs, Bigas scores every board: which post-OKR steps agents can run, where gaps remain, and how much observed work they drove this week."
            />
            <ol className="mt-10 grid sm:grid-cols-3 gap-4">
              {AI_READINESS.map(({ title, body }, index) => (
                <li key={title} className="card p-5 flex flex-col gap-3">
                  <span
                    className="flex h-8 w-8 items-center justify-center rounded-full bg-accent-muted text-accent text-sm font-semibold border border-accent/20"
                    aria-hidden="true"
                  >
                    {index + 1}
                  </span>
                  <h3 className="font-semibold">{title}</h3>
                  <p className="text-sm text-muted leading-relaxed">{body}</p>
                </li>
              ))}
            </ol>
            <p className="mt-8 text-sm text-muted max-w-3xl leading-relaxed">
              Open{' '}
              <a href="/cockpit/agents" className="underline hover:text-text font-medium text-text">
                /cockpit/agents
              </a>{' '}
              on your instance: one card per project, step gaps called out, agent breakdown underneath. OKR
              approval is the permanent human gate — readiness is everything after that.
            </p>
          </div>
        </section>

        {/* FAQ */}
        <section className="py-12 sm:py-16">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <SectionHeading id="faq" eyebrow="FAQ" title="Common questions" />
            <div className="mt-8 space-y-3 max-w-3xl">
              {FAQ.map(({ q, a }) => (
                <details key={q} className="card group">
                  <summary className="cursor-pointer list-none px-4 sm:px-5 py-4 font-medium text-sm sm:text-base flex items-center justify-between gap-3">
                    <span>{q}</span>
                    <span
                      className="text-muted text-lg leading-none transition-transform group-open:rotate-45"
                      aria-hidden="true"
                    >
                      +
                    </span>
                  </summary>
                  <div className="px-4 sm:px-5 pb-4 pt-0 text-sm text-muted leading-relaxed border-t border-border/60">
                    {a}
                  </div>
                </details>
              ))}
            </div>
          </div>
        </section>
      </main>

      <footer className="border-t border-border bg-elevated/50">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 py-10 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-6">
          <div className="flex items-center gap-3">
            <img src="/bigas-logo.png" alt="" className="h-8 w-8 rounded-md object-cover" width={32} height={32} />
            <div>
              <p className="font-semibold text-sm">Bigas</p>
              <p className="text-xs text-muted">The control tower for founders building with AI agents</p>
            </div>
          </div>
          <div className="flex flex-wrap gap-x-4 gap-y-2 text-sm text-muted">
            <a href={GITHUB_REPO_URL} className="hover:text-text inline-flex items-center gap-1.5" target="_blank" rel="noopener noreferrer">
              <GitHubIcon className="w-4 h-4" />
              GitHub
            </a>
            <a href={X_URL} className="hover:text-text" target="_blank" rel="noopener noreferrer">
              @bigasmyaiteam
            </a>
            <a href="/login" className="hover:text-text" onClick={handleSignIn}>
              Sign in to this instance
            </a>
          </div>
        </div>
        <p className="text-center text-xs text-muted pb-6 px-4">
          Open source under{' '}
          <a href={`${GITHUB_REPO_URL}/blob/main/LICENSE`} className="underline hover:text-text" target="_blank" rel="noopener noreferrer">
            LICENSE
          </a>
          . This site is a demo instance — not a product signup.
        </p>
      </footer>
    </div>
  )
}
