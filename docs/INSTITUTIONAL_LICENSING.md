# One subscription, many users: licensing and protection

Guidance for the business side, plus what the platform already enforces. It is not legal advice: have a securities lawyer turn the terms below into your actual agreement.

## The problem

An institute (or a friend group) buys one account and passes its signals to everyone it knows: forwarded Telegram messages, screenshots, a shared login, a webhook feed. You can never stop a person from retyping a number. What you can do is make sharing inconvenient, traceable and contractually forbidden, and sell institutions the licence they actually need.

## 1. Two licences, stated plainly

| | Personal | Institutional / team |
|---|---|---|
| Who | One individual, for their own trading | A business, advisory, trading desk or institute |
| Seats | 1 account, 1 login at a time, 1 Telegram chat | N named seats; each person has their own account, login and Telegram |
| Redistribution | Not allowed (no forwarding, screenshots for others, group chats, resale, webhook relays) | Allowed only inside the named team, never to clients or the public |
| Price | Plans in `accounts/views.py` (`PLAN_PRICES`) | Per seat, with a minimum number of seats and a yearly term |

**Suggested seat pricing (adjust to your market):** keep the per-seat price near the monthly plan for 1–4 seats and step it down for larger teams (for example 5–9 seats, 10–24 seats, 25+). Charge a platform fee or a minimum so one "team" of two is not cheaper than two individuals. Give the institute an owner account that can see which seats are active.

## 2. Terms to add (ask your lawyer to draft)

- Personal use only; no redistribution, resale, publication or copying of signals, in any form, to any third party.
- One account per person; account sharing is a breach. One Telegram account per TradeAssist account; groups and channels are not permitted.
- Webhooks and API access are for the account holder's own systems only.
- Signals carry a per-account identifier and invisible marker; you may use it to identify the source of a leak.
- Remedies: warning, suspension, termination without refund, and a right to claim losses if signals were resold.
- Not investment advice; the user trades at their own risk (also needed for SEBI reasons below).

## 3. Enforcement ladder

1. **Detect:** `/admin-panel/sharing/` ranks paid accounts by networks, devices, login frequency and fast network changes; a daily Telegram message lists new suspects. A flag is a reason to look, not proof (people travel and change phones).
2. **Ask:** message the account holder, state the rule, offer team seats.
3. **Restrict:** after a second flag, force a password reset and end all sessions.
4. **Suspend / terminate:** if signals are being resold or posted publicly. Keep the evidence (the alert text with its ID, the account's login history).
5. **Take down:** report the public channel or group to Telegram / WhatsApp and send a notice under your terms.

## 4. Tracing a leak

Every Telegram alert carries a visible `ID ABC123` and an invisible fingerprint after the title; the War Room footer shows the same ID to paying members. If a message appears in a public group: paste the ID (or the whole message, which can be decoded with `accounts.telegram_format.extract_fingerprint`) into `/admin-panel/sharing/` → "Find account". An ID can be stripped by someone who retypes the message, so treat a match as strong evidence, not proof, and a missing ID as "unknown".

## 5. What the platform enforces today

| Control | Effect |
|---|---|
| Live signals locked for anonymous, free and expired viewers during market hours and while any signal is open | Nobody gets the live product without a plan |
| Webhooks and signal API require an active plan (free keys see signals 24 h late) | A free account cannot stream signals out |
| One login session per account (the old one is ended) | A shared login keeps kicking people out |
| One Telegram chat per account; private chats only; linked only via a one-time link from the logged-in site | No groups, no strangers, no chat-ID spoofing |
| Alerts only to linked chats of accounts with an active plan; stops automatically when the plan lapses | A cancelled account stops feeding others |
| Per-account ID in every alert and on the War Room | A leak points back to one account |
| Sharing detector + daily owner alert | You find shared accounts without reading logs |

## 6. What cannot be prevented

A subscriber can still read the signal and tell someone. The defences above make it slower, riskier and traceable, and the product's real value (your own lot size, stop, daily goal, automatic execution on your own broker) does not travel in a screenshot. Price and package so that an institute finds seats cheaper than the risk of a termination and a notice.

## 7. Regulatory note

Recommending trades for a fee, and running automated execution, can be regulated activities in India (research analyst and algo-trading rules). A reseller who forwards your signals to clients is in the same territory, which is another reason the terms should forbid it. Get written advice before charging institutions.
