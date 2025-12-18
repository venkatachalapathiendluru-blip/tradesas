# 🔴 Start Live Trade Plan Generation

## Quick Start - Generate Live Plans During Market Hours

The system will automatically monitor the market from **9:15 AM to 3:30 PM** and generate trade plans when valid setups are found.

### Option 1: Continuous Monitoring (Recommended)

Run this command to start the live plan generator:

```bash
python manage.py market_to_tradeplan_worker --instrument NIFTY
```

**What it does:**
- ✅ Checks market every 2 minutes (120 seconds)
- ✅ Only runs during market hours (9:15 AM - 3:30 PM)
- ✅ Skips weekends automatically
- ✅ Generates plans when valid setups are found
- ✅ Limits to max 3 pending plans at a time
- ✅ Logs all activity

**Output example:**
```
Trade Plan Worker started for NIFTY
Interval: 120s, Once: False, Force: False

--- Cycle at 09:45:23 ---
Created plan: CE@24500 (Confidence: HIGH 72.5%)
  Reason: Bullish breakout with strong trend alignment
  Entry: 150.00, SL: 112.50, Target: 210.00
  Lots: 2, Wait: 5-10 minutes
  
Sleeping 120s until next cycle...

--- Cycle at 09:47:23 ---
No plan generated (conditions not met)

Sleeping 120s until next cycle...
```

### Option 2: Generate Once (Manual)

Generate a single plan right now:

```bash
python manage.py market_to_tradeplan_worker --once --instrument NIFTY
```

### Option 3: Force Generation (Testing)

Force generate even outside market hours:

```bash
python manage.py market_to_tradeplan_worker --once --force --instrument NIFTY
```

## Configuration

### Check Settings

```bash
# View current settings
http://127.0.0.1:8000/market-intelligence/trade-plans/settings/
```

### Important Settings

| Setting | Default | Description |
|---------|---------|-------------|
| **Enabled** | True | Master switch for plan generation |
| **Skip First N Minutes** | 15 | Wait 15 min after market open |
| **Min Confidence** | 35 | Minimum confidence to create plan |
| **Max VIX Threshold** | 25 | Don't trade if VIX > 25 |
| **Entry Window** | 15 min | Time window to enter trade |
| **Auto Execute** | False | Auto-execute high confidence plans |

## How It Works

### 1. Market Hours Check
- Runs only between **9:15 AM - 3:30 PM**
- Skips first 15 minutes (9:15-9:30) for market stabilization
- Automatically skips weekends

### 2. Setup Detection
The system looks for:
- ✅ **Trend Alignment**: Multi-timeframe trend confirmation
- ✅ **Breakout**: Price breaking key levels
- ✅ **Safety Score**: Market conditions safe for option buying
- ✅ **VIX**: Volatility within acceptable range
- ✅ **Pattern Matching**: Similar historical setups
- ✅ **FII/DII Flow**: Institutional buying/selling

### 3. Plan Generation
When a valid setup is found:
- Calculates ATM strike price
- Determines CE (Call) or PE (Put) based on trend
- Sets stop loss (25% by default)
- Sets target (40% by default)
- Calculates lot sizing based on risk
- Estimates wait time for entry

### 4. Plan Status Flow
```
PENDING → READY → EXECUTED → CLOSED
   ↓         ↓         ↓
CANCELLED  EXPIRED  (WIN/LOSS/BREAKEVEN)
```

## View Generated Plans

### Dashboard
```
http://127.0.0.1:8000/market-intelligence/trade-plans/
```

Shows:
- Latest pending plan
- Market mode (SAFE/DANGER/WARNING)
- Quick stats (win rate, recent performance)
- Recent history

### History Page
```
http://127.0.0.1:8000/market-intelligence/trade-plans/history/
```

Filter by:
- Type: 🔴 Live or 📊 Historical
- Status: PENDING, READY, EXECUTED, etc.
- Result: WIN, LOSS, BREAKEVEN
- Confidence: HIGH, MEDIUM, LOW
- Date range

## Run in Background (Production)

### Using Screen
```bash
# Start screen session
screen -S tradeplan_worker

# Run worker
python manage.py market_to_tradeplan_worker --instrument NIFTY

# Detach: Press Ctrl+A then D

# Reattach later
screen -r tradeplan_worker
```

### Using Systemd (Linux)

Create `/etc/systemd/system/tradeplan-worker.service`:

```ini
[Unit]
Description=Trade Plan Worker
After=network.target

[Service]
Type=simple
User=venkat
WorkingDirectory=/home/venkat/Downloads/trading_assistant
ExecStart=/home/venkat/.pyenv/versions/3.12.3/bin/python manage.py market_to_tradeplan_worker --instrument NIFTY
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Then:
```bash
sudo systemctl daemon-reload
sudo systemctl enable tradeplan-worker
sudo systemctl start tradeplan-worker
sudo systemctl status tradeplan-worker
```

### Using Supervisor

Create `/etc/supervisor/conf.d/tradeplan-worker.conf`:

```ini
[program:tradeplan-worker]
command=/home/venkat/.pyenv/versions/3.12.3/bin/python manage.py market_to_tradeplan_worker --instrument NIFTY
directory=/home/venkat/Downloads/trading_assistant
user=venkat
autostart=true
autorestart=true
redirect_stderr=true
stdout_logfile=/var/log/tradeplan-worker.log
```

Then:
```bash
sudo supervisorctl reread
sudo supervisorctl update
sudo supervisorctl start tradeplan-worker
```

## Monitor Plans

### Real-time Monitoring Command

There's also a separate monitor for tracking active trades:

```bash
python manage.py tradeplan_monitor --instrument NIFTY
```

This monitors:
- Entry conditions for PENDING plans
- Stop loss hits for EXECUTED trades
- Target hits for EXECUTED trades
- Auto-closes trades when SL/Target hit

## Example Workflow

### Morning Routine (9:00 AM)

1. **Start the worker**:
   ```bash
   python manage.py market_to_tradeplan_worker --instrument NIFTY
   ```

2. **Open dashboard** in browser:
   ```
   http://127.0.0.1:8000/market-intelligence/trade-plans/
   ```

3. **Wait for setup** (worker checks every 2 minutes)

4. **When plan appears**:
   - Review the plan details
   - Check confidence score
   - Verify entry price, SL, target
   - Execute manually or wait for auto-execute

5. **Monitor the trade**:
   - Track in dashboard
   - Get alerts when SL/Target hit
   - Close manually if needed

### End of Day (3:30 PM)

- Worker automatically stops checking
- Review day's performance in History page
- Analyze what worked/didn't work

## Troubleshooting

### No Plans Generated?

Check:
1. **Market hours**: Is it between 9:30-3:30 PM?
2. **Settings enabled**: Check settings page
3. **VIX too high**: VIX > 25 blocks plans
4. **Existing plans**: Max 3 pending plans allowed
5. **Market data**: Is live data flowing?

### Check Logs

```bash
# View Django logs
tail -f logs/django.log

# Check worker output
# (if running in screen/systemd, check respective logs)
```

### Force Generate (Testing)

```bash
# Generate regardless of conditions
python manage.py market_to_tradeplan_worker --once --force
```

## Advanced Options

### Custom Interval

Check every 60 seconds instead of 120:
```bash
python manage.py market_to_tradeplan_worker --interval 60
```

### Multiple Instruments

Run separate workers for each:
```bash
# Terminal 1
python manage.py market_to_tradeplan_worker --instrument NIFTY

# Terminal 2
python manage.py market_to_tradeplan_worker --instrument BANKNIFTY
```

## API Integration

You can also trigger plan generation via API:

```bash
curl -X POST http://localhost:8000/market-intelligence/trade-plans/api/trade-plans/generate/ \
  -H "Content-Type: application/json" \
  -d '{"instrument": "NIFTY", "force": false}'
```

## Summary

**To start live trading right now:**

```bash
# 1. Start the worker
python manage.py market_to_tradeplan_worker --instrument NIFTY

# 2. Open dashboard
# http://127.0.0.1:8000/market-intelligence/trade-plans/

# 3. Wait for plans to appear (checks every 2 minutes)

# 4. Execute trades manually or enable auto-execute
```

**The system will:**
- ✅ Monitor market continuously during trading hours
- ✅ Generate plans when valid setups are found
- ✅ Calculate optimal entry, SL, and targets
- ✅ Suggest lot sizing based on risk
- ✅ Track performance automatically

---

**🔴 LIVE TRADING IS NOW READY!**

Start the worker and watch for trade opportunities!
