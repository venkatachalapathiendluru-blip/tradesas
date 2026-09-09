import { Link } from 'react-router-dom'
import {
  Activity, ArrowRight, BarChart3, Brain, Check, ChevronRight, Crosshair,
  Moon, ShieldCheck, Sparkles, Target, Zap,
} from 'lucide-react'

const ENGINES = [
  { icon: Activity, tone: 'green', title: 'Trend Engine', text: 'Reads momentum, breadth, PCR and structure together before it assigns a bias.' },
  { icon: Zap, tone: 'cyan', title: 'Quick Scalp Engine', text: 'Finds short momentum bursts with precise entries, stops and fast targets.' },
  { icon: BarChart3, tone: 'violet', title: 'Volume Profile', text: 'Maps value areas, POC reactions and the levels where larger orders leave a footprint.' },
  { icon: Target, tone: 'amber', title: 'Smart Money', text: 'Tracks OI shifts, gamma pressure and order blocks so you see the move forming.' },
  { icon: Moon, tone: 'blue', title: 'Overnight Engine', text: 'Carries closing structure, global cues and key levels into the next session.' },
  { icon: Brain, tone: 'pink', title: 'Harmonics Engine', text: 'Scores pattern completion and reversal zones without making you draw every line.' },
]

const FEATURES = ['Live CE / PE signals', 'Option chain with OI and Greeks', 'Risk score before every setup', 'Paper trading and broker execution', 'Backtesting and historical data', 'Night plan for the next session']

function MiniChart() {
  return (
    <div className="landing-chart" aria-label="Illustrative upward market chart">
      <div className="landing-chart-grid" />
      <div className="landing-bars">{[28, 42, 34, 54, 48, 68, 57, 76, 70, 92, 84, 100].map((height, i) => <span key={i} style={{ height: `${height}%` }} />)}</div>
      <div className="landing-line"><i /><i /><i /><i /><i /><i /><i /><i /><i /><i /></div>
      <div className="landing-price-tag">24,735.60</div>
    </div>
  )
}

export function LandingPage() {
  return (
    <div className="landing-page">
      <div className="landing-ticker"><span className="landing-live-dot" /> NSE LIVE <span>NIFTY <b>24,735.60</b> <em>+0.82%</em></span><span>SENSEX <b>81,215.56</b> <em>+0.54%</em></span><span className="landing-ticker-muted">MARKET INTELLIGENCE FOR INDIAN F&amp;O</span></div>
      <header className="landing-nav">
        <Link to="/" className="landing-brand"><span className="landing-brand-mark"><Sparkles /></span><span>TradeAssist <b>Pro</b></span></Link>
        <nav className="landing-nav-links"><a href="#engines">Engines</a><a href="#platform">Platform</a><a href="#pricing">Pricing</a></nav>
        <div className="landing-nav-actions"><span className="landing-status"><i /> 6 engines live</span><Link to="/app/signals" className="landing-signin">Sign in</Link><Link to="/app/cockpit" className="landing-button landing-button-small">Open workspace <ArrowRight /></Link></div>
      </header>

      <main>
        <section className="landing-hero landing-section">
          <div className="landing-hero-copy">
            <div className="landing-kicker"><span /> SEBI-AWARE F&amp;O WORKFLOW</div>
            <h1>Trading decisions.<br /><span>Engineered.</span></h1>
            <p className="landing-lead">TradeAssist Pro brings signals, option-chain structure, risk controls and execution into one focused desk for Indian index traders.</p>
            <div className="landing-hero-actions"><Link to="/app/cockpit" className="landing-button">Launch trading workspace <ArrowRight /></Link><a href="#platform" className="landing-text-link">See what is inside <ChevronRight /></a></div>
            <div className="landing-proof"><div><b>500+</b><span>strategy parameters</span></div><div><b>7+ yr</b><span>NSE history</span></div><div><b>24/7</b><span>risk monitoring</span></div></div>
          </div>
          <div className="landing-hero-visual">
            <div className="landing-scan-line" />
            <div className="landing-preview-window">
              <div className="landing-preview-top"><span className="landing-preview-dots"><i /><i /><i /></span><span>TRADEASSIST / LIVE DESK</span><span className="landing-preview-live"><i /> LIVE</span></div>
              <div className="landing-preview-heading"><div><small>NIFTY · 5 MINUTE DECISION</small><h2>BUY CALL</h2><p>Trend and flow align above the opening range</p></div><strong>A<span>+</span><small>QUALITY</small></strong></div>
              <MiniChart />
              <div className="landing-preview-levels"><div><small>ENTRY ZONE</small><b>₹102 — ₹108</b></div><div><small>TARGET 1</small><b className="green">₹135 <span>↑</span></b></div><div><small>STOP LOSS</small><b className="red">₹88.5</b></div></div>
              <div className="landing-preview-footer"><span><ShieldCheck /> Safety gate passed</span><span><Activity /> 82% confidence</span><span><Crosshair /> SL locked</span></div>
            </div>
            <div className="landing-float landing-float-top"><span className="landing-float-icon green"><Zap /></span><div><b>Signal confirmed</b><small>OI + momentum aligned</small></div><strong>09:42</strong></div>
            <div className="landing-float landing-float-bottom"><span className="landing-float-icon violet"><ShieldCheck /></span><div><b>Risk managed</b><small>Max loss ₹1,250</small></div><span className="landing-check"><Check /></span></div>
          </div>
        </section>

        <section id="platform" className="landing-section landing-platform">
          <div className="landing-section-heading"><div><div className="landing-kicker"><span /> ONE DESK. EVERY EDGE.</div><h2>Everything your trade<br /><span>needs before the click.</span></h2></div><p>From first scan to post-trade review, the platform keeps the important context visible and the risky decisions explicit.</p></div>
          <div className="landing-feature-grid">{FEATURES.map((feature, i) => <div key={feature} className="landing-feature"><span>0{i + 1}</span><Check /><b>{feature}</b></div>)}</div>
        </section>

        <section id="engines" className="landing-section landing-engines">
          <div className="landing-section-heading"><div><div className="landing-kicker"><span /> SIX ENGINES. ONE BRAIN.</div><h2>Signals are just<br /><span>the beginning.</span></h2></div><p>Independent engines look for different edges in the same market. Their combined read is what reaches your decision screen.</p></div>
          <div className="landing-engine-grid">{ENGINES.map(({ icon: Icon, tone, title, text }) => <article key={title} className="landing-engine-card"><span className={`landing-engine-icon ${tone}`}><Icon /></span><h3>{title}</h3><p>{text}</p><a href="#platform">Explore engine <ChevronRight /></a></article>)}</div>
        </section>

        <section id="pricing" className="landing-section landing-pricing"><div className="landing-pricing-copy"><div className="landing-kicker"><span /> START WITHOUT COMMITMENT</div><h2>A serious desk.<br /><span>A simple start.</span></h2><p>Begin in paper mode, validate your workflow, then connect your broker when the process earns it.</p><Link to="/app/cockpit" className="landing-button">Enter paper mode <ArrowRight /></Link></div><div className="landing-price-card"><div className="landing-price-top"><span>DAY PASS</span><small>NO AUTO-RENEW</small></div><div className="landing-price"><b>₹299</b><span>/ day</span></div><div className="landing-price-rule" />{['All live signals for 24 hours', 'Option chain and safety score', 'Paper AutoTrade included', 'No long-term commitment'].map(item => <div className="landing-price-item" key={item}><Check /> {item}</div>)}<Link to="/app/cockpit" className="landing-price-button">Get started <ArrowRight /></Link></div></section>
      </main>
      <footer className="landing-footer"><Link to="/" className="landing-brand"><span className="landing-brand-mark"><Sparkles /></span><span>TradeAssist <b>Pro</b></span></Link><span>F&amp;O intelligence for disciplined traders</span><span>Paper first. Risk always visible.</span></footer>
    </div>
  )
}
