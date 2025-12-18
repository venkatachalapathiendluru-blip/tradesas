{% load static %}
<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>{{ index }} Market Tracker</title>

  <!-- Fonts & Icons -->
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&display=swap" rel="stylesheet">
  <link href="https://cdn.jsdelivr.net/npm/bootstrap-icons/font/bootstrap-icons.css" rel="stylesheet">

  <style>
    :root {
      --bull: #00ff88;
      --bear: #ff3b3b;
      --neutral: #c0c0c0;
      --bg-dark: #0d0d0d;
      --bg-light: #f5f5f5;
      --card-bg-dark: rgba(25,25,25,0.8);
      --card-bg-light: rgba(255,255,255,0.9);
      --glow-green: 0 0 15px rgba(0,255,136,0.5);
      --glow-red: 0 0 15px rgba(255,59,59,0.5);
      --text-dark: #f8f9fa;
      --text-light: #1a1a1a;
      transition: all 0.3s ease;
    }

    /* --- Theme Modes --- */
    [data-theme="dark"] body {
      background: var(--bg-dark);
      color: var(--text-dark);
    }
    [data-theme="light"] body {
      background: var(--bg-light);
      color: var(--text-light);
    }

    body {
      font-family: 'Inter', sans-serif;
      margin: 0;
      padding: 0;
      overflow-x: hidden;
    }

    /* --- Header --- */
    .topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      background: linear-gradient(135deg, #0f0f0f, #1a1a1a);
      color: white;
      padding: 14px 25px;
      position: sticky;
      top: 0;
      z-index: 1000;
      border-bottom: 1px solid #222;
    }
    .topbar .left, .topbar .right {
      display: flex;
      align-items: center;
      gap: 15px;
    }
    .topbar button, .theme-toggle {
      background: none;
      border: 1px solid rgba(255,255,255,0.2);
      border-radius: 8px;
      padding: 6px 12px;
      color: white;
      cursor: pointer;
      font-weight: 600;
      transition: all 0.3s ease;
    }
    .topbar button.active {
      background: var(--bull);
      color: #000;
      box-shadow: var(--glow-green);
    }
    .topbar button:hover {
      transform: scale(1.05);
    }

    .market-status {
      font-weight: 600;
    }
    .market-open {
      color: var(--bull);
      text-shadow: var(--glow-green);
    }
    .market-closed {
      color: var(--bear);
      text-shadow: var(--glow-red);
    }

    .theme-toggle {
      font-size: 1.4rem;
    }

    /* --- Summary Cards --- */
    .cards {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 20px;
      margin: 30px;
    }
    .card {
      padding: 18px;
      border-radius: 14px;
      backdrop-filter: blur(8px);
      color: white;
      box-shadow: 0 0 20px rgba(0,0,0,0.3);
      text-align: center;
      font-weight: 600;
      transition: all 0.3s ease;
    }
    .card.bullish {
      background: linear-gradient(145deg, #00ff8840, #00994d30);
      border: 1px solid var(--bull);
      box-shadow: var(--glow-green);
    }
    .card.bearish {
      background: linear-gradient(145deg, #ff3b3b40, #cc000030);
      border: 1px solid var(--bear);
      box-shadow: var(--glow-red);
    }
    .card.neutral {
      background: linear-gradient(145deg, #aaaaaa40, #88888820);
      border: 1px solid var(--neutral);
    }
    .card:hover {
      transform: translateY(-4px);
      opacity: 0.95;
    }

    /* --- Table --- */
    table {
      width: 100%;
      border-collapse: collapse;
      background: rgba(20,20,20,0.85);
      border-radius: 12px;
      overflow: hidden;
      margin: 20px 0;
      color: white;
    }
    thead {
      background: linear-gradient(90deg, #00ff88, #ff3b3b);
    }
    th, td {
      padding: 10px 8px;
      text-align: center;
      font-size: 14px;
    }
    tr:nth-child(even) {
      background: rgba(255,255,255,0.05);
    }
    tr:hover {
      background: rgba(255,255,255,0.1);
    }

    .points-positive { color: var(--bull); font-weight: 600; }
    .points-negative { color: var(--bear); font-weight: 600; }
    .bias-chip {
      display: inline-block;
      padding: 3px 8px;
      border-radius: 8px;
      font-weight: 600;
      color: #000;
      font-size: 12px;
    }
    .bias-bull { background: var(--bull); }
    .bias-bear { background: var(--bear); }
    .bias-neu { background: var(--neutral); }

    /* --- Loading Overlay --- */
    #loadingOverlay {
      display: none;
      position: fixed;
      top: 0; left: 0;
      width: 100%; height: 100%;
      background: rgba(0,0,0,0.7);
      color: white;
      justify-content: center;
      align-items: center;
      flex-direction: column;
      font-size: 1.3rem;
      z-index: 20000;
      backdrop-filter: blur(4px);
    }
    #loadingOverlay.active {
      display: flex;
    }
    .spinner {
      width: 60px; height: 60px;
      border: 6px solid rgba(255,255,255,0.3);
      border-top-color: var(--bull);
      border-radius: 50%;
      animation: spin 1s linear infinite;
      margin-bottom: 15px;
    }
    @keyframes spin {
      0% { transform: rotate(0deg); }
      100% { transform: rotate(360deg); }
    }

    /* --- Toast --- */
    .toast {
      position: fixed;
      top: 20px; right: 20px;
      background: var(--card-bg-dark);
      color: white;
      padding: 14px 20px;
      border-radius: 12px;
      box-shadow: 0 0 20px rgba(0,255,136,0.4);
      animation: slideIn 0.4s ease, fadeOut 1s ease 3s forwards;
      z-index: 9999;
    }
    @keyframes slideIn {
      from { opacity: 0; transform: translateX(100%); }
      to { opacity: 1; transform: translateX(0); }
    }
    @keyframes fadeOut {
      to { opacity: 0; transform: translateY(-10px); }
    }

    /* Responsive */
    @media (max-width: 768px) {
      .topbar { flex-direction: column; gap: 10px; text-align: center; }
      .cards { margin: 15px; grid-template-columns: 1fr 1fr; }
      th, td { font-size: 12px; padding: 6px; }
    }
  </style>
</head>

<body>
  <div class="topbar">
    <div class="left">
      <button class="{% if index == 'NIFTY' %}active{% endif %}" onclick="location.href='{% url 'nifty_list' %}'">NIFTY</button>
      <button class="{% if index == 'SENSEX' %}active{% endif %}" onclick="location.href='{% url 'sensex_list' %}'">SENSEX</button>
      <button class="{% if index == 'BANKNIFTY' %}active{% endif %}" onclick="location.href='{% url 'banknifty_list' %}'">BANKNIFTY</button>
    </div>
    <div class="right">
      <span id="dateTime"></span> |
      <span id="marketStatus" class="market-status"></span>
      <button onclick="autoRefresh()" title="Auto Refresh 🔄"><i class="bi bi-arrow-repeat"></i></button>
      <button class="theme-toggle" onclick="toggleTheme()"><i class="bi bi-sun"></i></button>
    </div>
  </div>

  <!-- Cards -->
  <div class="cards">
    <div class="card bullish">📈 Bullish: {{ bullish_days }} ({{ bullish_percent }}%)</div>
    <div class="card bearish">📉 Bearish: {{ bearish_days }} ({{ bearish_percent }}%)</div>
    <div class="card neutral">⚖️ Neutral: {{ neutral_days }} ({{ neutral_percent }}%)</div>
    <div class="card">📊 Total: {{ total_days }}</div>
  </div>

  <!-- Table -->
  <div style="padding: 0 20px;">
    <table>
      <thead>
        <tr>
          <th>Date</th>
          <th>Open</th>
          <th>High</th>
          <th>Low</th>
          <th>Close</th>
          <th>Points</th>
          <th>FII</th>
          <th>DII</th>
          <th>Bias</th>
        </tr>
      </thead>
      <tbody>
        {% for rec in records %}
        <tr>
          <td>{{ rec.date|date:"d M Y" }}</td>
          <td>{{ rec.open }}</td>
          <td>{{ rec.high }}</td>
          <td>{{ rec.low }}</td>
          <td>{{ rec.close }}</td>
          <td class="{% if rec.points >= 0 %}points-positive{% else %}points-negative{% endif %}">
            {% if rec.points >= 0 %}+{% endif %}{{ rec.points }}
          </td>
          <td><div style="width:60px; height:6px; background:linear-gradient(90deg,#00ff88 {{ rec.fii_percent }}%,#222 0); border-radius:4px;"></div></td>
          <td><div style="width:60px; height:6px; background:linear-gradient(90deg,#ff3b3b {{ rec.dii_percent }}%,#222 0); border-radius:4px;"></div></td>
          <td>
            {% if rec.bias == 'Strong Bullish' %}
              <span class="bias-chip bias-bull">🚀 Bull</span>
            {% elif rec.bias == 'Strong Bearish' %}
              <span class="bias-chip bias-bear">🔻 Bear</span>
            {% else %}
              <span class="bias-chip bias-neu">⚖️ Neutral</span>
            {% endif %}
          </td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
  </div>

  <!-- Loading Overlay -->
  <div id="loadingOverlay">
    <div class="spinner"></div>
    <div>Updating market data...</div>
  </div>

  <!-- Toast -->
  {% if messages %}
  <div class="toast">
    {% for message in messages %}
      {{ message }}
    {% endfor %}
  </div>
  {% endif %}

  <script>
    // === Theme Toggle ===
    function toggleTheme() {
      const html = document.documentElement;
      const current = html.getAttribute('data-theme');
      const newTheme = current === 'dark' ? 'light' : 'dark';
      html.setAttribute('data-theme', newTheme);
      localStorage.setItem('theme', newTheme);
    }

    (function () {
      const saved = localStorage.getItem('theme');
      if (saved) document.documentElement.setAttribute('data-theme', saved);
    })();

    // === Date & Market Status ===
    function updateTime() {
      const now = new Date();
      const time = now.toLocaleString('en-IN', { timeZone: 'Asia/Kolkata' });
      document.getElementById('dateTime').innerText = time;
      const h = now.getHours(), m = now.getMinutes();
      const open = (h > 9 || (h === 9 && m >= 15)) && (h < 15 || (h === 15 && m <= 30));
      const status = document.getElementById('marketStatus');
      status.innerHTML = open ? '🟢 Market Open' : '🔴 Market Closed';
      status.className = 'market-status ' + (open ? 'market-open' : 'market-closed');
    }
    setInterval(updateTime, 1000);
    updateTime();

    // === Auto Refresh ===
    function autoRefresh() {
      const overlay = document.getElementById('loadingOverlay');
      overlay.classList.add('active');
      setTimeout(() => location.reload(), 2000);
    }

    // === Toast Auto Hide ===
    setTimeout(() => {
      const toast = document.querySelector('.toast');
      if (toast) toast.remove();
    }, 4000);
  </script>
</body>
</html>
