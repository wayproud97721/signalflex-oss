import "./tokens.css";
import Appearance from "./Appearance.jsx";
import React, { useEffect, useRef, useState } from "react";
import Icon from "./Icons.jsx";
import dashboardShot from "./product-hero.webp";
import overviewShot from "./product-overview.webp";
import routingShot from "./product-routing.webp";
import historyShot from "./product-history.webp";
import "./landing.css";

const benefits = [
  [
    "Overview",
    "See where a signal needs attention",
    "Check delivery outcomes, open alerts and forwarding status together. If a post takes longer than expected, follow it into the delivery queue.",
    overviewShot,
    "Overview chart comparing hourly message and delivery counts",
  ],
  [
    "Routing",
    "Choose who gets each update",
    "Send currency calls to one group and index alerts to another. For each destination, choose the channels to follow and the media to include.",
    routingShot,
    "Destination groups showing selected sources and delivery rules",
  ],
  [
    "Message history",
    "Check every copy of a post",
    "Find the original by channel, group or date. See which copies arrived, which a filter skipped and what happened to later edits.",
    historyShot,
    "Message history with individual posts, edits and delivery counts",
  ],
];
const workflow = [
  ["Connect", "Link your Telegram account."],
  ["Select", "Choose channels you can share."],
  ["Map", "Connect your bot to a private group or topic."],
  ["Filter", "Choose the text and media each group receives."],
  ["Track", "Check receipts and review any failed sends."],
];
const features = [
  [
    "Accounts",
    "Multiple accounts",
    "Collect posts from channels across your authorized Telegram accounts.",
  ],
  [
    "Destinations",
    "Groups and topics",
    "Organize calls by market, audience or trading desk.",
  ],
  [
    "Sources",
    "Media controls",
    "Allow text and captions, photos, albums or specific file types.",
  ],
  [
    "Edits",
    "Edit synchronization",
    "Track revisions and check which copies reflect a correction.",
  ],
  [
    "Recovery",
    "Recovery scans",
    "Inspect checkpoints and request a scan for missed posts.",
  ],
  [
    "Alerts",
    "Operational alerts",
    "Catch connection problems and send failures in one place.",
  ],
];
const cases = [
  [
    "Signal providers",
    "Publish a call once, then track the copies your subscribers receive.",
  ],
  [
    "Community admins",
    "Separate market commentary from urgent alerts with different group rules.",
  ],
  [
    "Research teams",
    "Bring updates from several channels into a shared desk for review.",
  ],
];
const safeguards = [
  [
    "Infrastructure",
    "Your own server",
    "Run SignalFlex on infrastructure you manage.",
  ],
  [
    "Lock",
    "Member approval",
    "Review new signups and choose which accounts each manager can use.",
  ],
  [
    "Archive",
    "Encrypted backups",
    "Configure backups and test restores before you need them.",
  ],
];

function ProductImage({ src, alt, hero = false }) {
  const ref = useRef(null);
  return (
    <figure className={"sf-image" + (hero ? " sf-image-hero" : "")}>
      <button
        type="button"
        className="sf-enlarge"
        aria-label={"Enlarge " + alt}
        aria-haspopup="dialog"
        onClick={() => ref.current?.showModal()}
      >
        <span className="sf-frame">
          <i />
          <i />
          <i />
          <span>Sample workspace</span>
          <svg
            width="15"
            height="15"
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            aria-hidden="true"
          >
            <path d="M2 6V2h4m4 0h4v4M2 10v4h4m4 0h4v-4" />
          </svg>
        </span>
        <img
          alt={alt}
          src={src}
          loading={hero ? "eager" : "lazy"}
          fetchPriority={hero ? "high" : "auto"}
          decoding="async"
          width={hero ? 1440 : src === overviewShot ? 606 : 920}
          height={hero ? 685 : src === overviewShot ? 346 : 548}
        />
      </button>
      <dialog
        className="sf-lightbox"
        aria-label={alt}
        ref={ref}
        onClick={(e) => {
          if (e.target === ref.current) ref.current.close();
        }}
      >
        <div>
          <button
            type="button"
            aria-label="Close preview"
            onClick={() => ref.current.close()}
          >
            <Icon name="Close" />
          </button>
          <img src={src} loading="lazy" alt={alt} />
        </div>
      </dialog>
    </figure>
  );
}

function BackToTop() {
  const ref = useRef(null);
  useEffect(() => {
    const button = ref.current,
      site = button.closest(".sf-site");
    let handle = 0;
    function place() {
      handle = 0;
      if (window.scrollY < window.innerHeight * 0.65) {
        button.hidden = true;
        return;
      }
      const left = document.documentElement.clientWidth - 54;
      // Find a free spot near the lower edge, using text lines rather than
      // paragraph boxes on narrow displays. Never float over a control.
      const blocked = [];
      if (
        site.querySelector(".sf-header-inner").getBoundingClientRect().right >
        left
      ) {
        const range = document.createRange();
        for (const node of site.querySelectorAll(
          "main :is(h1,h2,h3,p,a,button,summary,small,figure,.sf-icon),footer :is(p,a,small,strong)",
        )) {
          const rect = node.getBoundingClientRect();
          if (
            rect.right < left ||
            rect.top > innerHeight ||
            rect.bottom < innerHeight - 260 ||
            !rect.width
          )
            continue;
          if (node.matches("h1,h2,h3,p")) {
            range.selectNodeContents(node);
            for (const line of range.getClientRects())
              if (line.right >= left) blocked.push(line);
          } else blocked.push(rect);
        }
      }
      const bottom = Array.from({ length: 25 }, (_, i) => 12 + i * 8).find(
        (y) =>
          !blocked.some(
            (rect) =>
              rect.bottom > innerHeight - y - 44 &&
              rect.top < innerHeight - y + 4,
          ),
      );
      button.hidden = bottom == null;
      if (bottom != null) button.style.bottom = bottom + "px";
    }
    function schedule() {
      if (!handle) handle = requestAnimationFrame(place);
    }
    schedule();
    window.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule);
    const observer = new ResizeObserver(schedule);
    observer.observe(site);
    return () => {
      observer.disconnect();
      cancelAnimationFrame(handle);
      window.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
    };
  }, []);
  return (
    <button
      type="button"
      hidden
      ref={ref}
      className="sf-top"
      aria-label="Back to top"
      onClick={() => {
        document
          .querySelector(".sf-header .brand")
          ?.focus({ preventScroll: true });
        window.scrollTo({
          top: 0,
          behavior: matchMedia("(prefers-reduced-motion: reduce)").matches
            ? "instant"
            : "smooth",
        });
      }}
    >
      <svg
        width="20"
        height="20"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        aria-hidden="true"
      >
        <path d="M5 12l7-7 7 7M12 5v15" />
      </svg>
    </button>
  );
}

function Grid({ items }) {
  return (
    <div className="sf-grid">
      {items.map(([icon, title, description]) => (
        <article key={title}>
          <span className="sf-icon">
            <Icon name={icon} size={22} />
          </span>
          <h3>{title}</h3>
          <p>{description}</p>
        </article>
      ))}
    </div>
  );
}

// Standalone exports omit the deployment-specific attribution.
const SiteCredit = import.meta.glob("./site-credit.jsx", {
  eager: true,
  import: "default",
})["./site-credit.jsx"];
const showGitHub = import.meta.env.VITE_SHOW_GITHUB === "true";

const faq = [
  [
    "What does SignalFlex do?",
    "Your bot forwards signals to your Telegram groups. SignalFlex doesn’t place trades or guarantee returns.",
  ],
  [
    "Who approves my account?",
    "The workspace owner reviews your signup. Once approved, select Check again on the waiting screen to open your workspace.",
  ],
  [
    "Which channels can I connect?",
    "Connect your Telegram account and select channels or groups you can access. Only share posts you have permission to distribute.",
  ],
  [
    "Can I filter posts by group?",
    "Yes. Choose sources for each group or topic, then select which types of content to send, such as text, photos or stickers.",
  ],
  [
    "Is AI required?",
    "No. Use Direct mode to copy the original message. You can enable AI formatting separately for selected sources.",
  ],
  [
    "Where can I track updates?",
    "Open Message history to check deliveries by group, Delivery queue to investigate delays and Edit sync to review changes to a post.",
  ],
];

export default function LandingPage({ signedIn, go, Brand }) {
  function link(path, text, primary = false) {
    return (
      <a
        className={primary ? "sf-button sf-primary" : ""}
        href={path}
        onClick={(e) => {
          if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
          e.preventDefault();
          go(path);
          window.scrollTo(0, 0);
        }}
      >
        {text}
        {primary && <Icon name="Arrow" />}
      </a>
    );
  }
  const open = link("/dashboard", "Open dashboard", true);
  const login = link("/login", "Sign in");

  const [expanded, toggle] = React.useState(false);
  const menu = React.useRef(null);
  const access = signedIn ? open : link("/signup", "Get started", true);
  return (
    <div className="sf-site">
      <a className="sf-skip" href="#content">
        Skip to content
      </a>
      <header
        className="sf-header"
        onKeyDown={(e) => {
          if (e.key === "Escape" && expanded) {
            toggle(false);
            menu.current.focus();
          }
        }}
      >
        <div className="sf-wrap sf-header-inner">
          <Brand />
          <button
            ref={menu}
            aria-label={expanded ? "Close menu" : "Menu"}
            aria-controls="navigation"
            aria-expanded={expanded}
            className="sf-menu-toggle"
            onClick={() => toggle(!expanded)}
          >
            <Icon name={expanded ? "Close" : "Menu"} size={22} />
          </button>
          <nav
            className="sf-nav"
            id="navigation"
            aria-label="Main navigation"
            data-expanded={expanded}
          >
            <div className="sf-nav-links" onClick={() => toggle(false)}>
              <a href="#features">Features</a>
              <a href="#steps">How it works</a>
              <a href="#uses">Use cases</a>
              <a href="#faq">FAQ</a>
            </div>
            <div className="sf-nav-actions">
              {!signedIn && login}
              {access}
            </div>
          </nav>
          <Appearance />
        </div>
      </header>
      <main id="content" tabIndex={-1}>
        <section className="sf-hero">
          <div className="sf-wrap sf-hero-inner">
            <div>
              <p className="sf-eyebrow">Telegram signal automation</p>
              <h1>Send each signal to the right Telegram groups.</h1>
              <p className="sf-intro">
                Forward trading signals from your channels through your own bot
                and track every delivery in one workspace.
              </p>
              <div className="sf-actions">
                {access}
                <a href="#steps">
                  How it works <Icon name="Arrow" size={16} />
                </a>
              </div>
              {!signedIn && (
                <small className="sf-registration">
                  <Icon name="Lock" size={15} />
                  New accounts need workspace owner approval.
                </small>
              )}
            </div>
            <ProductImage
              hero
              src={dashboardShot}
              alt="SignalFlex dashboard with delivery activity and workspace navigation"
            />
          </div>
        </section>
        <section
          className="sf-wrap sf-compare sf-section"
          aria-labelledby="comparison-title"
        >
          <div>
            <p className="sf-eyebrow">The problem</p>
            <h2 id="comparison-title">One call, too many copies</h2>
            <p>
              A correction lands in a source channel. Now you have to find every
              group where you pasted the original and update each copy by hand.
            </p>
          </div>
          <div>
            <p className="sf-eyebrow">With SignalFlex</p>
            <h2>Set the route once</h2>
            <p>
              Your bot forwards eligible posts to the groups you choose. When a
              source changes a call, you can follow the edit across its
              destinations.
            </p>
          </div>
        </section>
        <div className="sf-band" id="product">
          <div className="sf-wrap sf-tour">
            {benefits.map(([name, title, body, src, alt]) => (
              <section className="sf-benefit" key={name}>
                <div>
                  <p className="sf-eyebrow">{name}</p>
                  <h2>{title}</h2>
                  <p>{body}</p>
                </div>
                <ProductImage src={src} alt={alt} />
              </section>
            ))}
          </div>
        </div>
        <section id="steps" className="sf-wrap sf-section">
          <p className="sf-eyebrow">How it works</p>
          <h2>From source channel to delivery</h2>
          <ol className="sf-steps">
            {workflow.map(([title, body], i) => (
              <li key={title}>
                <span aria-hidden="true">0{i + 1}</span>
                <h3>{title}</h3>
                <p>{body}</p>
              </li>
            ))}
          </ol>
        </section>
        <section id="features" className="sf-band">
          <div className="sf-wrap sf-section">
            <p className="sf-eyebrow">Features</p>
            <h2>Control what gets forwarded</h2>
            <Grid items={features} />
          </div>
        </section>
        <section id="uses" className="sf-wrap sf-section">
          <p className="sf-eyebrow">Use cases</p>
          <h2>One workflow for different audiences</h2>
          <div className="sf-cases">
            {cases.map(([title, body]) => (
              <article key={title}>
                <h3>{title}</h3>
                <p>{body}</p>
              </article>
            ))}
          </div>
        </section>
        <section className="sf-options" id="ai">
          <div className="sf-wrap sf-section sf-split">
            <div>
              <p className="sf-eyebrow">Optional AI</p>
              <h2>Keep the original or format a signal for review</h2>
            </div>
            <div className="sf-modes">
              <div>
                <Icon name="Delivery" size={22} />
                <div>
                  <h3>Direct forwarding</h3>
                  <p>
                    Pass the original text and allowed media through your bot
                    without using AI.
                  </p>
                </div>
              </div>
              <div>
                <Icon name="AI" size={22} />
                <div>
                  <h3>AI formatting</h3>
                  <p>
                    Organize authorized inputs into entries, stops and targets.
                    Compare the result with its source before relying on it.
                  </p>
                </div>
              </div>
            </div>
          </div>
        </section>
        <section id="control" className="sf-wrap sf-section">
          <p className="sf-eyebrow">Control and safety</p>
          <h2>Run your workspace on your terms</h2>
          <Grid items={safeguards} />
        </section>
        <section className="sf-band" id="faq">
          <div className="sf-wrap sf-section sf-faq">
            <h2>Frequently asked questions</h2>
            <p>From channel setup to delivery.</p>
            <div className="sf-questions">
              {faq.map(([q, a], index) => (
                <details key={q} open={index === 0}>
                  <summary>
                    {q}
                    <span className="sf-expand" aria-hidden="true" />
                  </summary>
                  <p>{a}</p>
                </details>
              ))}
            </div>
            <p className="sf-faq-start">
              Ready to try it?{" "}
              {signedIn ? link("/dashboard", "Open dashboard") : link("/signup", "Get started")}
            </p>
          </div>
        </section>
        <section className="sf-wrap sf-section sf-final">
          <div>
            <h2>Ready to route your first signal?</h2>
            <p>Start with one source channel and one private group.</p>
          </div>
          {access}
        </section>
      </main>
      <footer className="sf-footer">
        <div className="sf-wrap">
          <div className="sf-footer-inner">
            <div className="sf-about">
              <Brand />
              <p>Forward Telegram signals and track every delivery.</p>
            </div>
            <nav aria-label="Product">
              <strong>Product</strong>
              <a href="#product">Overview</a>
              <a href="#features">Features</a>
              <a href="#uses">Use cases</a>
              <a href="#ai">Optional AI</a>
            </nav>
            <nav aria-label="Resources">
              <strong>Resources</strong>
              <a href="#steps">How it works</a>
              <a href="#control">Safety</a>
              <a href="#faq">FAQ</a>
              {showGitHub && (
                <a href="https://github.com/wayproud97721/signalflex-oss">
                  <svg
                    viewBox="0 0 24 24"
                    width="18"
                    height="18"
                    fill="currentColor"
                    aria-hidden="true"
                  >
                    <path d="M12 .5a11.8 11.8 0 0 0-3.73 23c.59.11.8-.26.8-.57v-2.2c-3.28.71-3.97-1.39-3.97-1.39-.54-1.36-1.31-1.72-1.31-1.72-1.07-.74.08-.72.08-.72 1.19.09 1.81 1.22 1.81 1.22 1.05 1.8 2.76 1.28 3.43.98.11-.76.41-1.28.75-1.57-2.62-.3-5.38-1.31-5.38-5.84 0-1.29.46-2.35 1.22-3.18-.12-.3-.53-1.5.12-3.14 0 0 1-.32 3.25 1.22a11.3 11.3 0 0 1 5.92 0c2.25-1.54 3.24-1.22 3.24-1.22.65 1.64.24 2.84.12 3.14.76.83 1.22 1.89 1.22 3.18 0 4.54-2.76 5.54-5.39 5.83.43.37.8 1.09.8 2.2v3.21c0 .31.21.68.81.57A11.8 11.8 0 0 0 12 .5Z" />
                  </svg>
                  GitHub
                </a>
              )}
            </nav>
            <nav aria-label="Workspace">
              <strong>Workspace</strong>
              {signedIn ? (
                link("/dashboard", "Open dashboard")
              ) : (
                <>
                  {login}
                  {link("/signup", "Sign up")}
                </>
              )}
            </nav>
          </div>
          <div className="sf-baseline">
            <small>© {new Date().getFullYear()} SignalFlex</small>
            {SiteCredit && <SiteCredit />}
          </div>
        </div>
      </footer>
      <BackToTop />
    </div>
  );
}
