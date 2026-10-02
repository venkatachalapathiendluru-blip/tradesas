"""
Welcome email + admin notification for new TradeAssist users.
"""

import logging
import threading

logger = logging.getLogger(__name__)

WELCOME_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Welcome to TradeAssist</title>
<style>
  body{margin:0;padding:0;background:#0A0F1C;font-family:'Inter',Arial,sans-serif;color:#f1f5f9;}
  .wrap{max-width:560px;margin:0 auto;padding:32px 16px;}
  .logo-row{display:flex;align-items:center;gap:10px;margin-bottom:32px;}
  .logo-box{width:42px;height:42px;border-radius:10px;background:linear-gradient(135deg,#3B82F6,#1D4ED8);
            display:flex;align-items:center;justify-content:center;font-size:20px;font-weight:900;color:#fff;}
  .brand{font-size:18px;font-weight:800;color:#fff;letter-spacing:-.3px;}
  .hero{background:linear-gradient(135deg,rgba(59,130,246,.12),rgba(139,92,246,.08));
        border:1px solid rgba(59,130,246,.2);border-radius:16px;padding:28px 28px 24px;margin-bottom:24px;}
  .hero-emoji{font-size:36px;margin-bottom:12px;display:block;}
  .hero h1{font-size:22px;font-weight:800;color:#fff;margin:0 0 8px;}
  .hero p{font-size:14px;color:#94a3b8;margin:0;line-height:1.6;}
  .features{margin-bottom:24px;}
  .feat{display:flex;align-items:flex-start;gap:12px;padding:12px 0;border-bottom:1px solid rgba(255,255,255,.06);}
  .feat:last-child{border-bottom:none;}
  .feat-ico{width:36px;height:36px;border-radius:9px;flex-shrink:0;
             display:flex;align-items:center;justify-content:center;font-size:16px;}
  .feat-ico.blue{background:rgba(59,130,246,.15);}
  .feat-ico.green{background:rgba(34,197,94,.15);}
  .feat-ico.purple{background:rgba(139,92,246,.15);}
  .feat-ico.amber{background:rgba(245,158,11,.15);}
  .feat-title{font-size:13px;font-weight:700;color:#e2e8f0;margin-bottom:3px;}
  .feat-desc{font-size:12px;color:#64748b;line-height:1.5;}
  .cta-btn{display:block;text-align:center;background:linear-gradient(135deg,#3B82F6,#6366F1);
            color:#fff;font-weight:700;font-size:15px;padding:14px 28px;
            border-radius:12px;text-decoration:none;margin-bottom:24px;
            letter-spacing:-.1px;}
  .plan-box{background:rgba(255,255,255,.03);border:1px solid rgba(255,255,255,.06);
             border-radius:12px;padding:16px 20px;margin-bottom:24px;}
  .plan-box p{font-size:12px;color:#64748b;margin:0 0 6px;line-height:1.5;}
  .plan-box a{color:#60a5fa;font-weight:600;font-size:12px;}
  .footer{text-align:center;color:#334155;font-size:11px;border-top:1px solid rgba(255,255,255,.04);padding-top:20px;}
  .footer a{color:#475569;}
</style>
</head>
<body>
<div class="wrap">
  <div class="logo-row">
    <div class="logo-box">T</div>
    <span class="brand">TradeAssist</span>
  </div>

  <div class="hero">
    <span class="hero-emoji">👋</span>
    <h1>Welcome, {first_name}!</h1>
    <p>Your F&O intelligence platform is ready. You now have access to live signals, option chain analysis, and sniper entry levels — everything you need to trade smarter.</p>
  </div>

  <div class="features">
    <div class="feat">
      <div class="feat-ico blue">⚡</div>
      <div>
        <div class="feat-title">Daily Setup</div>
        <div class="feat-desc">AI-powered BUY CE / BUY PE signal with 6-gate safety checklist, entry zone, stop loss, and targets every trading day.</div>
      </div>
    </div>
    <div class="feat">
      <div class="feat-ico green">📊</div>
      <div>
        <div class="feat-title">Live Option Chain</div>
        <div class="feat-desc">Real-time OI heatmap, PCR, Max Pain, and ATM Greeks for NIFTY, SENSEX, and BANKNIFTY.</div>
      </div>
    </div>
    <div class="feat">
      <div class="feat-ico purple">🎯</div>
      <div>
        <div class="feat-title">Sniper Levels</div>
        <div class="feat-desc">Precision entry levels calculated from OI walls, support/resistance, and ATM differential.</div>
      </div>
    </div>
    <div class="feat">
      <div class="feat-ico amber">🤖</div>
      <div>
        <div class="feat-title">AutoTrade</div>
        <div class="feat-desc">Connect your Upstox or Kite account to execute trades automatically with built-in risk controls.</div>
      </div>
    </div>
  </div>

  <a href="https://app.sivround.com/marketdata/war-room/" class="cta-btn">
    🚀 Go to Daily Setup →
  </a>

  <div class="plan-box">
    <p>You're on the <strong style="color:#e2e8f0;">Free Plan</strong>. Upgrade to <strong style="color:#60a5fa;">Pro</strong> for unlimited signals, Telegram alerts, and AutoTrade access.</p>
    <a href="https://app.sivround.com/pricing/">View Pro Plans — starting ₹149/mo →</a>
  </div>

  <div class="footer">
    <p>TradeAssist · Indian F&O Intelligence Platform</p>
    <p style="margin-top:6px;"><a href="https://app.sivround.com/">app.sivround.com</a> · <a href="mailto:support@tradeassist.app">support@tradeassist.app</a></p>
    <p style="margin-top:6px;color:#1e293b;">This email was sent because you registered at TradeAssist.</p>
  </div>
</div>
</body>
</html>"""

WELCOME_TEXT = """\
Welcome to TradeAssist, {first_name}!

Your F&O intelligence platform is ready.

What you can do now:
• Daily Setup — BUY CE / BUY PE signal with 6-gate checklist
• Live Option Chain — OI heatmap, PCR, Max Pain
• Sniper Levels — precision entry levels
• AutoTrade — automated order execution

Start here: https://app.sivround.com/marketdata/war-room/

Upgrade to Pro for unlimited signals: https://app.sivround.com/pricing/

TradeAssist Team
"""


def send_welcome_email(user):
    """Send HTML welcome email to a newly registered user (non-blocking)."""

    def _send():
        try:
            from django.core.mail import send_mail
            from django.conf import settings

            first_name = user.first_name or user.username or "Trader"
            send_mail(
                subject="Welcome to TradeAssist — Your F&O Edge Starts Here ⚡",
                message=WELCOME_TEXT.format(first_name=first_name),
                # .replace, not .format: the inline CSS braces ({margin:0…})
                # made .format raise KeyError('margin') — no welcome email
                # was ever delivered.
                html_message=WELCOME_HTML.replace("{first_name}", first_name),
                from_email=getattr(
                    settings, "DEFAULT_FROM_EMAIL", "noreply@tradeassist.app"
                ),
                recipient_list=[user.email],
                fail_silently=True,
            )
            logger.info("Welcome email sent to %s", user.email)
        except Exception as e:
            logger.warning("Welcome email failed for %s: %s", user.email, e)

    if user.email:
        threading.Thread(target=_send, daemon=True).start()


def notify_admin_new_user(user):
    """Notify the admin via Telegram when a new user joins (non-blocking)."""

    def _notify():
        try:
            from accounts.telegram_service import send
            import os

            owner_chat = os.environ.get("TELEGRAM_OWNER_CHAT_ID", "")
            if not owner_chat:
                return

            first_name = user.first_name or ""
            last_name = user.last_name or ""
            full = f"{first_name} {last_name}".strip() or user.username

            msg = (
                "🆕 <b>New TradeAssist User</b>\n\n"
                f"👤 <b>Name:</b> {full}\n"
                f"📧 <b>Email:</b> {user.email or user.username}\n"
                f"📅 <b>Joined:</b> {user.date_joined.strftime('%-d %b %Y %H:%M') if user.date_joined else 'now'}\n\n"
                f"🔗 <a href='https://app.sivround.com/admin-panel/users/'>View in Admin</a>"
            )
            send(owner_chat, msg)
        except Exception as e:
            logger.warning("Admin new-user Telegram notification failed: %s", e)

    threading.Thread(target=_notify, daemon=True).start()
