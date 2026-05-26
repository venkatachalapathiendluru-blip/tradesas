# TradeAssist — Tech Stack Modernisation Roadmap
> **For Claude Code:** This is a live implementation guide. Each phase is self-contained.
> Read the whole document before starting any phase. Follow the order: Phase 1 → 2 → 3.

---

## Project Context

Django trading assistant for Indian F&O markets (NIFTY / BANKNIFTY / SENSEX).
Running at `http://127.0.0.1:8002` in development.

**Core business logic that must NOT be touched:**
- Signal algorithm: `optionchain/data_cache.py` → `_compute_signal()`
- Backtest engine: `marketdata/backtest_engine.py`
- Celery tasks: `accounts/tasks.py`
- Holiday calendar: `optionchain/data_cache.py` → `_NSE_HOLIDAYS`, `_prev_trading_day()`
- All Django models and migrations

**Python venv:** `.venv/bin/python` (use this for all commands)
**Dev server:** `.venv/bin/python manage.py runserver 8002`
**System check:** `.venv/bin/python manage.py check` — must stay at 0 issues after every change.

---

## Phase 1 — FastAPI Hot-Path API (Week 1–2)

### Goal
Replace the 3 highest-traffic Django endpoints with FastAPI equivalents.
Django and FastAPI run **side by side** on different ports.
No Django code is deleted. The React frontend (Phase 2) will call FastAPI.

### Why these 3 endpoints
| Endpoint | Current | Problem |
|----------|---------|---------|
| `GET /marketdata/api/realtime/` | Django sync view | Polled every 2s by all 4 pages — WSGI overhead adds 20–80ms |
| `GET /api/safety-dashboard/` | Django REST Framework | Serializer overhead, no async |
| `GET /option_chain/?index=NIFTY` | Django sync view | Triggers `data_cache.get()` synchronously |

### Directory structure to create
```
trading_assistant/
  fastapi_app/
    __init__.py
    main.py          ← FastAPI app entry, mounts all routers
    routers/
      realtime.py    ← /api/v2/realtime/{index}
      safety.py      ← /api/v2/safety/
      optionchain.py ← /api/v2/optionchain/{index}
    deps.py          ← shared Redis client, cache helpers
    schemas.py       ← Pydantic response models
  run_fastapi.py     ← uvicorn launcher script
```

### Step-by-step implementation

#### 1. Install dependencies
```bash
.venv/bin/python -m pip install fastapi==0.115.0 uvicorn[standard]==0.30.6 httpx==0.27.2
```
Add to `requirements.txt`:
```
fastapi==0.115.0
uvicorn[standard]==0.30.6
httpx==0.27.2
```

#### 2. `fastapi_app/deps.py`
```python
"""Shared dependencies — read from the SAME Redis cache Django populates."""
import json, os
import redis

# Connect to the same Redis db=2 Django uses (prefix "ta:1:optchain:")
_r = redis.Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/2"), decode_responses=True)
CACHE_PREFIX = "ta:1:optchain:"

def get_cache(index: str) -> dict | None:
    raw = _r.get(f"{CACHE_PREFIX}{index}")
    if raw:
        return json.loads(raw)
    return None
```

#### 3. `fastapi_app/schemas.py`
Define Pydantic models for every response shape. Example:
```python
from pydantic import BaseModel
from typing import Optional

class RealtimeResponse(BaseModel):
    status: str
    index: str
    spot: float
    vix: float
    pcr: float
    atm: int
    signal_direction: str
    signal_confidence: int
    signal_label: str
    ce_wall: int
    pe_wall: int
    ts: str
    age_s: float
    ms: float

class SafetyScore(BaseModel):
    index: str
    overall_score: int
    verdict: str
    risk_level: str
    suggested_side: str
    reasoning: str
    positive_factors: list[str]
    negative_factors: list[str]

class SafetyResponse(BaseModel):
    scores: list[SafetyScore]
```

#### 4. `fastapi_app/routers/realtime.py`
```python
import time
from fastapi import APIRouter
from fastapi_app.deps import get_cache
from fastapi_app.schemas import RealtimeResponse

router = APIRouter(prefix="/api/v2", tags=["realtime"])

@router.get("/realtime/{index}", response_model=RealtimeResponse)
async def realtime(index: str = "NIFTY"):
    index = index.upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"
    t0 = time.perf_counter()
    data = get_cache(index)
    if not data:
        return RealtimeResponse(status="warming", index=index, spot=0, vix=17.0,
                                pcr=1.0, atm=0, signal_direction="WAIT",
                                signal_confidence=50, signal_label="LOW",
                                ce_wall=0, pe_wall=0,
                                ts="--:--:--", age_s=999,
                                ms=round((time.perf_counter()-t0)*1000, 1))
    sig = data.get("signal") or {}
    return RealtimeResponse(
        status="live",
        index=index,
        spot=float(data.get("spot") or 0),
        vix=float(data.get("vix") or 0),
        pcr=float(data.get("pcr") or 0),
        atm=int(data.get("atm") or 0),
        signal_direction=sig.get("direction", "WAIT"),
        signal_confidence=int(sig.get("confidence") or 50),
        signal_label=sig.get("confidence_label", "LOW"),
        ce_wall=int(data.get("ce_wall") or 0),
        pe_wall=int(data.get("pe_wall") or 0),
        ts=data.get("ts", "--:--:--"),
        age_s=float(data.get("age_s") or 0),
        ms=round((time.perf_counter()-t0)*1000, 1),
    )
```

#### 5. `fastapi_app/routers/safety.py`
Port `_compute_live_safety()` from `marketdata/api_views.py` directly — it already reads from the cache. Wrap it in an async FastAPI route.

#### 6. `fastapi_app/routers/optionchain.py`
Read from Redis cache. Return ATM±5 chain slice with CE/PE OI, IV, price, delta, theta.

#### 7. `fastapi_app/main.py`
```python
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi_app.routers import realtime, safety, optionchain

app = FastAPI(title="TradeAssist API v2", version="2.0.0")

app.add_middleware(CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:8002"],
    allow_methods=["*"], allow_headers=["*"])

app.include_router(realtime.router)
app.include_router(safety.router)
app.include_router(optionchain.router)

@app.get("/health")
async def health():
    return {"ok": True}
```

#### 8. `run_fastapi.py`
```python
import uvicorn
if __name__ == "__main__":
    uvicorn.run("fastapi_app.main:app", host="0.0.0.0", port=8003,
                reload=True, log_level="info")
```

#### 9. Auto-generated API docs
After running, visit `http://localhost:8003/docs` — FastAPI generates Swagger UI automatically.

### Phase 1 verification checklist
- [ ] `GET http://localhost:8003/health` → `{"ok": true}`
- [ ] `GET http://localhost:8003/api/v2/realtime/NIFTY` → response in < 5ms
- [ ] `GET http://localhost:8003/api/v2/safety/` → `{"scores": [...]}`
- [ ] `GET http://localhost:8003/api/v2/optionchain/NIFTY` → ATM chain slice
- [ ] Django still works: `http://localhost:8002/marketdata/daily-setup/`
- [ ] `.venv/bin/python manage.py check` → 0 issues

---

## Phase 2 — React Frontend (Week 3–6)

### Goal
Replace Django-rendered HTML templates with a React SPA.
Django still serves auth, admin, Celery tasks. React calls FastAPI for data.

### Tech choices (same as Zerodha Kite, Groww, Upstox)
| Need | Choice | Why |
|------|--------|-----|
| Framework | **React 18 + TypeScript** | Industry standard for trading UIs |
| Build | **Vite** | 10× faster than CRA, HMR in < 100ms |
| State | **Zustand** | Lightweight, no boilerplate (better than Redux for trading) |
| Data fetching | **TanStack Query (React Query)** | Auto-refetch, caching, stale-while-revalidate |
| Charts | **Lightweight Charts (TradingView)** | The actual library Kite uses — candlesticks, OI heatmap |
| Styling | **Tailwind CSS** | Already familiar from current CSS variables pattern |
| WebSocket | **native browser WebSocket** | Phase 3 adds WS server |

### Directory structure
```
trading_assistant/
  frontend/                ← React app root
    package.json
    vite.config.ts
    tsconfig.json
    tailwind.config.js
    src/
      main.tsx             ← ReactDOM.render entry
      App.tsx              ← Router + global state
      api/
        client.ts          ← axios/fetch wrapper pointing to :8003
        realtime.ts        ← useRealtime() hook
        safety.ts          ← useSafety() hook
        optionchain.ts     ← useOptionChain() hook
      store/
        index.ts           ← Zustand store (selectedIndex, theme, user)
      pages/
        Signals.tsx        ← replaces accounts/signals.html
        DailySetup.tsx     ← replaces marketdata/daily_setup.html
        Decision.tsx       ← replaces marketdata/trade_decision.html
        OptionChain.tsx    ← replaces optionchain/chain.html
        Sniper.tsx         ← replaces sniper/sniper_dashboard.html
        Safety.tsx         ← replaces marketdata/safety_dashboard.html
        Backtest.tsx       ← replaces marketdata/backtest.html
        NightPlan.tsx      ← replaces marketdata/night_plan.html
      components/
        layout/
          Sidebar.tsx      ← exact replica of current sidebar
          Ticker.tsx       ← top ticker strip
          ExpiryBadge.tsx  ← replaces JS expiry calculator
        trading/
          SignalCard.tsx   ← BUY CE / BUY PE / WAIT card
          EntryZone.tsx    ← premium entry zone with BUY AT MARKET logic
          OptionChainTable.tsx ← ATM±10 strikes table
          PnLChart.tsx     ← Lightweight Charts equity curve
          SafetyRing.tsx   ← SVG donut chart for safety score
          ThetaWarn.tsx    ← 1-DTE theta crush banner
        ui/
          Badge.tsx
          StatCard.tsx
          LevelBox.tsx
```

### Step-by-step implementation

#### 1. Bootstrap React app
```bash
cd /home/venkat/trade/trading_assistant
.venv/bin/python -m pip install nodeenv
# OR use system node if available:
node --version  # need v18+
npm create vite@latest frontend -- --template react-ts
cd frontend && npm install
npm install @tanstack/react-query zustand axios
npm install -D tailwindcss postcss autoprefixer
npx tailwindcss init -p
npm install lightweight-charts
```

#### 2. `vite.config.ts` — proxy FastAPI
```typescript
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 3000,
    proxy: {
      '/api/v2': 'http://localhost:8003',  // FastAPI
      '/api':    'http://localhost:8002',  // Django (auth, backtest)
      '/admin':  'http://localhost:8002',
    }
  }
})
```

#### 3. Global Zustand store (`src/store/index.ts`)
```typescript
import { create } from 'zustand'

interface AppStore {
  index: 'NIFTY' | 'BANKNIFTY' | 'SENSEX'
  theme: 'dark' | 'light'
  setIndex: (i: AppStore['index']) => void
  toggleTheme: () => void
}

export const useStore = create<AppStore>((set) => ({
  index: 'NIFTY',
  theme: 'dark',
  setIndex: (index) => set({ index }),
  toggleTheme: () => set((s) => ({ theme: s.theme === 'dark' ? 'light' : 'dark' })),
}))
```

#### 4. Realtime hook (`src/api/realtime.ts`)
```typescript
import { useQuery } from '@tanstack/react-query'
import { useStore } from '../store'

export function useRealtime() {
  const index = useStore((s) => s.index)
  return useQuery({
    queryKey: ['realtime', index],
    queryFn: () => fetch(`/api/v2/realtime/${index}`).then(r => r.json()),
    refetchInterval: 2000,          // 2s poll — same as current window.RT
    staleTime: 1500,
  })
}
```

#### 5. SignalCard component (`src/components/trading/SignalCard.tsx`)
Replicate the exact visual: direction badge (▲ BUY CE / ▼ BUY PE / WAIT), confidence ring,
entry zone (BUY AT MARKET for HIGH confidence), T1/T2/SL levels.

#### 6. ExpiryBadge component (`src/components/trading/ExpiryBadge.tsx`)
Port the JS `getNextExpiry()` / `prevTradingDay()` logic from `base_trading.html` to TypeScript.
Use the same `NSE_HOLIDAYS_2026` array (already validated — copy exactly).

#### 7. Page routing (`src/App.tsx`)
```typescript
import { BrowserRouter, Routes, Route } from 'react-router-dom'
import { QueryClientProvider, QueryClient } from '@tanstack/react-query'

const qc = new QueryClient()

export default function App() {
  return (
    <QueryClientProvider client={qc}>
      <BrowserRouter>
        <Routes>
          <Route path="/signals"              element={<Signals />} />
          <Route path="/marketdata/daily-setup" element={<DailySetup />} />
          <Route path="/marketdata/decision"  element={<Decision />} />
          <Route path="/option_chain"         element={<OptionChain />} />
          <Route path="/sniper/dashboard"     element={<Sniper />} />
          <Route path="/marketdata/safety"    element={<Safety />} />
          <Route path="/marketdata/backtest"  element={<Backtest />} />
          <Route path="/marketdata/night-plan" element={<NightPlan />} />
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  )
}
```

#### 8. Django serves the built React app
After `npm run build`, copy `frontend/dist` to Django static:
```python
# trading_assistant/settings.py — add:
REACT_BUILD_DIR = BASE_DIR / "frontend" / "dist"
```
Add a catch-all Django view to serve `index.html` for all React routes:
```python
# trading_assistant/urls.py — add at BOTTOM:
from django.views.generic import TemplateView
urlpatterns += [path("app/", TemplateView.as_view(template_name="react_index.html"))]
```

### Phase 2 verification checklist
- [ ] `npm run dev` starts at `http://localhost:3000`
- [ ] Signals page shows live price updating every 2s
- [ ] SignalCard shows BUY CE / BUY PE / WAIT with correct confidence
- [ ] EntryZone shows "BUY AT MARKET" for HIGH confidence signals
- [ ] ExpiryBadge matches sidebar expiry dates exactly
- [ ] ThetaWarn banner appears when DTE ≤ 1
- [ ] Safety page shows 3-index rings without needing management command
- [ ] Backtest page renders equity curve chart (Chart.js → Lightweight Charts)
- [ ] Theme toggle (dark/light) persists in localStorage
- [ ] Mobile layout works (sidebar collapses to bottom nav)

---

## Phase 3 — WebSocket Push (Week 7–8)

### Goal
Eliminate 2-second polling. FastAPI pushes price updates the moment cache refreshes.
Latency drops from ~2000ms to ~50ms.

### Architecture
```
optionchain/data_cache.py
  _store(index, data)           ← already writes to Redis
       │
       ▼
Redis pub/sub channel           ← NEW: publish "channel:NIFTY" on every write
       │
       ▼
FastAPI WebSocket server        ← subscribes to Redis pub/sub, forwards to browser
       │
       ▼
React useWebSocket() hook       ← replaces useQuery refetchInterval
```

### Implementation

#### 1. Publish from cache on every update
In `optionchain/data_cache.py`, inside `_store()`, after writing to Redis:
```python
# Add after existing Redis write:
_redis_client.publish(f"ta:stream:{index}", json.dumps({
    "index": index,
    "spot": data["spot"],
    "vix": data["vix"],
    "signal": data.get("signal", {}),
    "ts": data.get("ts", ""),
}))
```

#### 2. FastAPI WebSocket endpoint (`fastapi_app/routers/stream.py`)
```python
import asyncio, json, redis.asyncio as aioredis
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter()

@router.websocket("/ws/stream/{index}")
async def stream(websocket: WebSocket, index: str):
    await websocket.accept()
    r = aioredis.from_url("redis://localhost:6379/2")
    pubsub = r.pubsub()
    await pubsub.subscribe(f"ta:stream:{index.upper()}")
    try:
        async for msg in pubsub.listen():
            if msg["type"] == "message":
                await websocket.send_text(msg["data"])
    except WebSocketDisconnect:
        pass
    finally:
        await pubsub.unsubscribe()
        await r.aclose()
```

#### 3. React hook (`src/api/stream.ts`)
```typescript
import { useEffect, useRef } from 'react'
import { useStore } from '../store'
import { useQueryClient } from '@tanstack/react-query'

export function useRealtimeStream() {
  const index = useStore((s) => s.index)
  const qc = useQueryClient()
  const ws = useRef<WebSocket | null>(null)

  useEffect(() => {
    ws.current = new WebSocket(`ws://localhost:8003/ws/stream/${index}`)
    ws.current.onmessage = (e) => {
      const data = JSON.parse(e.data)
      // Directly update React Query cache — no re-fetch needed
      qc.setQueryData(['realtime', index], (old: any) => ({ ...old, ...data }))
    }
    return () => ws.current?.close()
  }, [index])
}
```
Call `useRealtimeStream()` once in `App.tsx`. Remove `refetchInterval: 2000` from `useRealtime()`.

### Phase 3 verification checklist
- [ ] Browser DevTools → Network → WS tab shows live frames arriving
- [ ] Price updates appear in < 100ms after cache refresh
- [ ] Reconnects automatically on disconnect (add `onclose` retry with backoff)
- [ ] Works for all 3 indices simultaneously (3 WS connections)
- [ ] No polling fallback needed — but keep it as emergency backup if WS unavailable

---

## Running everything together

Create `start.sh` (already exists — update it):
```bash
#!/bin/bash
# Start all services

# 1. Redis (must be running already)
# sudo systemctl start redis

# 2. Django (models, admin, auth, Celery tasks)
.venv/bin/python manage.py runserver 8002 &

# 3. FastAPI (high-performance API)
.venv/bin/python run_fastapi.py &

# 4. Celery worker (background tasks)
.venv/bin/celery -A trading_assistant worker -l info &

# 5. Celery beat (scheduled tasks: BHAV download 4:30 PM, backtest Sunday 6 AM)
.venv/bin/celery -A trading_assistant beat -l info &

# 6. React dev server (Phase 2+)
# cd frontend && npm run dev &

echo "All services started."
echo "  Django:  http://localhost:8002"
echo "  FastAPI: http://localhost:8003"
echo "  Docs:    http://localhost:8003/docs"
echo "  React:   http://localhost:3000  (Phase 2)"
```

---

## Key invariants — never break these

1. **`_compute_signal()` in `optionchain/data_cache.py` is the single source of truth** for direction + confidence. All pages must read from it, never recompute.

2. **`_prev_trading_day()` in `optionchain/data_cache.py`** handles NSE holiday calendar. The same `_NSE_HOLIDAYS` frozenset must be used by FastAPI too — import it, don't copy it.

3. **HIGH confidence → BUY AT MARKET.** Never show a dip-wait entry range when `confidence_label == "HIGH"`. This is the ₹77 lesson — the price won't dip on strong bullish days.

4. **Entry zone uses real premiums.** `signal.premium` is the live ATM option price from the cache. Never use `spot * 0.004` as an estimate.

5. **Redis key format:** `ta:1:optchain:{INDEX}` (db=2, prefix `ta:`, version `1:`). FastAPI must read the same key Django writes.

6. **Django manages DB.** FastAPI is stateless — no direct DB access. If FastAPI needs DB data (e.g., backtest history), it calls Django's existing API endpoint.

---

## Files Claude Code must NOT modify

- `optionchain/data_cache.py` — signal engine core (only add pub/sub in Phase 3)
- `marketdata/backtest_engine.py` — backtest logic
- `accounts/signal_engine.py` — signal computation
- `marketdata/migrations/` — never touch
- `trading_assistant/settings.py` — only add, never delete
- Any `*_NSE_HOLIDAYS*` or `*_prev_trading_day*` — holiday logic is validated

---

## Environment variables

```bash
# .env (already exists — add these for Phase 1+)
REDIS_URL=redis://localhost:6379/2     # FastAPI reads same cache as Django
FASTAPI_PORT=8003
DJANGO_PORT=8002
REACT_PORT=3000
```

---

## Current signal accuracy baseline (from backtest)

Before any migration, record these numbers. They should not change after migration
since signal logic is not being modified:

- NIFTY 90-day: ~52–60% accuracy (without NSE BHAV data)
- Expected with BHAV: ~58–65%
- Avg P&L per trade: ~+2.3%

**If accuracy drops after migration, something in the signal pipeline changed. Roll back.**
