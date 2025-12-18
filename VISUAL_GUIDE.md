# 🎨 Visual Reference Guide - Market Data Dashboard

## Quick Visual Reference for All Elements

---

## 🔴 Live Market Indicator

```
Location: Top-Left Corner (20px, 20px)

Market Closed:
   ⚫  <-- Red dot, static

Market Open (9:15 AM - 3:30 PM):
   🟢  <-- Green dot, pulsing animation

Hover: Shows tooltip "Market Closed" or "Live Market - Trading Active"
```

---

## 📊 Header Section

```
┌─────────────────────────────────────────────────────────────────┐
│  🏛️ NIFTY Market Tracker   [NIFTY] [SENSEX] [BANKNIFTY]        │
│                                                                  │
│  Logo + Title               White    Semi-    Semi-             │
│                            (Selected) transparent transparent    │
└─────────────────────────────────────────────────────────────────┘

Colors:
- Background: Blue gradient (#1e3a8a → #3b82f6 → #60a5fa)
- Selected Button: White background, blue text
- Unselected: Transparent white, white text
- Hover: Light glow effect
```

---

## 🔘 Refresh Controls

```
Location: Left side, below indicator

┌──────────────────┐
│  🔄 Refresh Today │  <-- Green gradient button
└──────────────────┘

┌──────────────────┐
│  ⏸️ Auto: OFF    │  <-- Toggle (gray when off)
└──────────────────┘

┌──────────────────┐
│  Next: 28s       │  <-- Countdown timer
└──────────────────┘

Active Auto-Refresh:
┌──────────────────┐
│  ▶️ Auto: ON     │  <-- Green background
└──────────────────┘
```

---

## 📈 Summary Cards

```
┌─────────────────────┐  ┌─────────────────────┐  ┌─────────────────────┐
│  📈 Bullish Days    │  │  📉 Bearish Days    │  │  ⚖️ Neutral Days    │
│  52 (45%)           │  │  38 (33%)           │  │  25 (22%)           │
│  ████████░░         │  │  ██████░░░░         │  │  ████░░░░░░         │
└─────────────────────┘  └─────────────────────┘  └─────────────────────┘

Green border           Red border            Purple border
```

---

## 📋 Main Data Table

```
┌──────────────────────────────────────────────────────────────────────┐
│ S.No │ Date    │ Open   │ Low    │ High   │ Close  │ Points │ ... │
├──────────────────────────────────────────────────────────────────────┤
│  1   │ Mon...  │ 23450  │ 23320  │ 23580  │ 23520  │ +70    │ ... │  <-- Normal row
├──────────────────────────────────────────────────────────────────────┤
│  2   │ Wed...  │ 23500  │ 23400  │ 23650  │ 23580  │ +80    │ ... │  <-- Today (green)
└──────────────────────────────────────────────────────────────────────┘

Header Colors:
- Background: Blue gradient
- Text: White (always, even on hover)

Row Colors:
- Even rows: Light gray (#f9fafb)
- Hover: Light blue gradient (#dbeafe → #e0f2fe)
- Today: Green gradient (#d1fae5 → #a7f3d0) with thick left border

Text Colors:
- Points: Green (+) or Red (-)
- Decision: Green (Bullish) / Red (Bearish) / Purple (Neutral)
```

---

## 📊 FII/DII Columns

```
FII Net:
┌─────────────┐
│ +1,250.50   │  <-- Green if positive, Red if negative
│ ████████░░  │  <-- Animated bar (width = percentage)
│ FII Flow    │  <-- Label
└─────────────┘

DII Net:
┌─────────────┐
│ -890.25     │  <-- Red if negative, Green if positive
│ ███░░░░░░░  │  <-- Animated bar
│ DII Flow    │
└─────────────┘

Bar Colors:
- Green: Positive flow (inflow)
- Red: Negative flow (outflow)
- Gray: Zero/neutral
```

---

## 🎯 Action Buttons

```
┌────────────────────────────────────────────┐
│  📖  🔍  ⏰  ⏱️  ⏳  ⌛                     │
│  │    │   │   │   │   └─ 2-minute data   │
│  │    │   │   │   └───── 5-minute data   │
│  │    │   │   └───────── 30-minute data  │
│  │    │   └───────────── Hourly data     │
│  │    └───────────────── Expand details  │
│  └────────────────────── Daily summary   │
└────────────────────────────────────────────┘

Colors:
- Default: Light gray (#f3f4f6)
- Hover: Lighter gray (#e2e8f0)
- Active: Blue gradient with shadow
```

---

## 📑 Accordion Tables

### Hourly Data (⏰)
```
┌─────────────────────────────────────────────────────────┐
│ Time  │ Open   │ High   │ Low    │ Close  │ Points ... │  <-- Blue gradient header
├─────────────────────────────────────────────────────────┤
│ 09:15 │ 23450  │ 23480  │ 23430  │ 23470  │ +20    ... │  <-- Light purple row
│ 10:15 │ 23470  │ 23520  │ 23460  │ 23510  │ +40    ... │  <-- White row
└─────────────────────────────────────────────────────────┘

Header: Blue (#1e3a8a → #3b82f6)
Rows: Alternating light purple / white
Hover: Light blue
```

### 30-Minute Data (⏱️)
```
Header: Green (#10b981 → #059669)
Rows: Alternating light green / white
Hover: Slightly darker green
```

### 5-Minute Data (⏳)
```
Header: Orange (#f59e0b → #d97706)
Rows: Alternating light orange / white
Hover: Slightly darker orange
```

### 2-Minute Data (⌛)
```
Header: Red (#ef4444 → #dc2626)
Rows: Alternating light red / white
Hover: Slightly darker red
```

---

## 🔔 Notifications

```
Success:
┌─────────────────────────────────┐
│  ✅ Updated: 23,520 (+70)       │  <-- Green background
└─────────────────────────────────┘

Warning:
┌─────────────────────────────────┐
│  ⚠️ Market is closed            │  <-- Orange background
└─────────────────────────────────┘

Error:
┌─────────────────────────────────┐
│  ❌ Update failed               │  <-- Red background
└─────────────────────────────────┘

Location: Top-right corner
Duration: 3 seconds, then fades out
Animation: Slides in from right
```

---

## 🎨 Color Palette

### Primary Colors:
```
Blue (Primary):     #3b82f6  ████  Headers, Primary Actions
Green (Bullish):    #10b981  ████  Positive, Buy, Live
Red (Bearish):      #ef4444  ████  Negative, Sell, Closed
Purple (Neutral):   #8b5cf6  ████  Neutral sentiment
Orange (Warning):   #f59e0b  ████  Alerts, 5-min data
```

### Background Colors:
```
White:              #ffffff  ████  Cards, Table rows
Light Gray:         #f9fafb  ████  Even rows
Light Blue:         #dbeafe  ████  Hover states
Light Green:        #d1fae5  ████  Today's row
```

### Text Colors:
```
Dark:               #1a202c  ████  Primary text
Medium:             #6b7280  ████  Secondary text
White:              #ffffff  ████  On dark backgrounds
```

---

## 🖱️ Interactive States

### Buttons:
```
Normal:    [  Button  ]  <-- Solid color with shadow
Hover:     [  Button  ]  <-- Lifted (translateY -2px), bigger shadow
Active:    [  Button  ]  <-- Pressed (translateY 0px)
Disabled:  [  Button  ]  <-- Faded (opacity 0.5)
```

### Table Rows:
```
Normal:    │ 23450 │ 23520 │ +70 │
Hover:     │ 23450 │ 23520 │ +70 │  <-- Light blue background, slightly scaled
Today:     │ 23450 │ 23520 │ +70 │  <-- Green background, thick left border
Updating:  │ 23450 │ 23520 │ +70 │  <-- Pulsing animation
```

### Cards:
```
Normal:    ┌───────────┐
           │   Card    │
           └───────────┘

Hover:     ┌───────────┐
           │   Card    │  <-- Lifted up, bigger shadow
           └───────────┘
```

---

## 📱 Mobile View Adjustments

```
Desktop (1920px+):
┌─────────────────────────────────────────────────────────────┐
│ 🟢  Controls    Header              Summary Cards  Table... │
│     Left side   Center              Full width              │
└─────────────────────────────────────────────────────────────┘

Mobile (<768px):
┌──────────────┐
│ 🟢 Controls  │  <-- Repositioned
│ Header       │  <-- Stacked
│ Summary Card │  <-- Single column
│ Summary Card │
│ Table...     │  <-- Scrollable
└──────────────┘
```

---

## 🎯 Visual Hierarchy

```
1. Live Indicator (Top-left)     🟢  <-- Immediate status
2. Header (Large, centered)      🏛️ NIFTY Market Tracker
3. Index Buttons (Prominent)     [NIFTY] [SENSEX] [BANKNIFTY]
4. Summary Cards (Wide)          📈 Statistics
5. Main Table (Focus)            📋 Detailed data
6. Refresh Controls (Side)       🔄 Secondary actions
```

---

## ✨ Animation Effects

### Live Indicator:
```
Keyframes: pulse-dot
0%:   Scale 1.0, shadow 20px
50%:  Scale 1.2, shadow 30px  <-- Expands and brightens
100%: Scale 1.0, shadow 20px
Duration: 2 seconds, infinite
```

### Refresh Icon:
```
Keyframes: rotate
0%:   Rotate 0deg
100%: Rotate 360deg  <-- Full spin
Duration: 1 second, infinite (when refreshing)
```

### Hover Effects:
```
All interactive elements:
- Transform: translateY(-2px)  <-- Lift up
- Shadow: Enhanced
- Transition: 300ms ease
```

### Row Flash:
```
When updated:
1. Scale to 1.02 (expand)
2. Hold for 100ms
3. Scale back to 1.0
Transition: 300ms ease
```

---

## 🔍 Tooltip Examples

```
Live Indicator:
  Hover → "Live Market - Trading Active"
  Hover → "Market Closed"

Action Buttons:
  📖 → "Daily Summary"
  🔍 → "Expand FII/DII"
  ⏰ → "Hourly Data"
  ⏱️ → "30-Minute Data"
  ⏳ → "5-Minute Data"
  ⌛ → "2-Minute Data"
```

---

## 📐 Spacing & Sizing

```
Container Padding:
- Left: 60px (room for controls)
- Right: 30px
- Top/Bottom: 20px

Element Margins:
- Between sections: 25-30px
- Between cards: 15-20px
- Between buttons: 8-12px

Border Radius:
- Cards: 16px
- Buttons: 12px
- Small elements: 10px
- Inputs: 8-10px

Font Sizes:
- Headers: 2rem (32px)
- Subheaders: 1.6rem (25.6px)
- Body: 0.95rem (15.2px)
- Small text: 0.85rem (13.6px)
```

---

## 🎨 Gradient Recipes

### Header:
```css
background: linear-gradient(135deg,
  #1e3a8a 0%,   /* Dark blue */
  #3b82f6 50%,  /* Medium blue */
  #60a5fa 100%  /* Light blue */
);
```

### Buttons (Green):
```css
background: linear-gradient(135deg,
  #10b981 0%,   /* Green */
  #059669 100%  /* Darker green */
);
```

### Buttons (Red):
```css
background: linear-gradient(135deg,
  #ef4444 0%,   /* Red */
  #dc2626 100%  /* Darker red */
);
```

### Today's Row:
```css
background: linear-gradient(90deg,
  #d1fae5 0%,   /* Light green */
  #a7f3d0 100%  /* Medium green */
);
```

---

## 🎯 User Flow Visual

```
1. User visits page
   ↓
2. Sees live indicator (🟢/🔴)
   ↓
3. Checks today's row (green highlight)
   ↓
4. Views updated data
   ↓
5. [Optional] Clicks refresh for latest
   ↓
6. [Optional] Enables auto-refresh
   ↓
7. Data updates every 30s automatically
```

---

## ✅ Visual Quality Checklist

- ✅ All text readable (4.5:1 contrast minimum)
- ✅ Colors consistent throughout
- ✅ Hover states obvious
- ✅ Animations smooth (60fps)
- ✅ No jank or flicker
- ✅ Proper spacing (breathing room)
- ✅ Visual hierarchy clear
- ✅ Interactive elements obvious
- ✅ Mobile-friendly sizes
- ✅ Professional appearance

---

**Every visual element designed for clarity and purpose.** 🎨
