// marketdata/static/marketdata/js/safety_dashboard.js
/**
 * Option Buyer Safety Dashboard JavaScript
 */

let currentIndex = 'NIFTY';

// Initialize on page load
document.addEventListener('DOMContentLoaded', function() {
    loadSafetyDashboard();

    // Index selector
    document.getElementById('indexSelect').addEventListener('change', function(e) {
        currentIndex = e.target.value;
        loadSafetyDashboard();
    });

    // Auto-refresh every 5 minutes
    setInterval(function() {
        if (isMarketOpen()) {
            loadSafetyDashboard();
        }
    }, 5 * 60 * 1000);
});

/**
 * Load complete safety dashboard data
 */
async function loadSafetyDashboard() {
    try {
        const response = await fetch(`/api/safety-dashboard/?index=${currentIndex}`);
        const data = await response.json();

        if (data) {
            updateSafetyScore(data.safety_score);
            updateATRCard(data.atr);
            updateVIXCard(data.vix);
            updateOICard(data.oi);
            updateIVCard(data.iv);
            updateStructureCard(data.structure);

            document.getElementById('lastUpdated').textContent =
                new Date(data.timestamp).toLocaleString();
        }
    } catch (error) {
        console.error('Error loading safety dashboard:', error);
        showError('Failed to load dashboard data');
    }
}

/**
 * Update Safety Score Hero Section
 */
function updateSafetyScore(data) {
    if (!data) {
        document.getElementById('scoreValue').textContent = '--';
        return;
    }

    const score = data.overall_score;
    const verdict = data.verdict;
    const riskLevel = data.risk_level;
    const suggestedSide = data.suggested_side;
    const confidence = data.confidence_level;

    // Update score
    document.getElementById('scoreValue').textContent = score;

    // Update circle color
    const circle = document.getElementById('scoreCircle');
    circle.className = 'safety-score-circle';
    if (score >= 70) {
        circle.classList.add('safe');
    } else if (score >= 50) {
        circle.classList.add('neutral');
    } else {
        circle.classList.add('unsafe');
    }

    // Update verdict badge
    const verdictBadge = document.getElementById('verdictBadge');
    verdictBadge.className = 'verdict-badge';
    verdictBadge.textContent = formatVerdict(verdict);

    if (verdict.includes('SAFE')) {
        verdictBadge.classList.add('safe');
    } else if (verdict.includes('UNSAFE')) {
        verdictBadge.classList.add('unsafe');
    } else {
        verdictBadge.classList.add('neutral');
    }

    // Update suggested action
    const actionText = getSuggestedActionText(verdict, suggestedSide);
    document.getElementById('suggestedAction').textContent = actionText;

    // Update risk level
    const riskBadge = document.getElementById('riskLevel');
    riskBadge.className = 'risk-level ' + riskLevel.toLowerCase();
    riskBadge.textContent = `${riskLevel} Risk`;

    // Update confidence
    document.getElementById('confidenceLevel').textContent = `${confidence}%`;
}

/**
 * Update ATR Card
 */
function updateATRCard(data) {
    if (!data) {
        document.getElementById('atrValue').textContent = '--';
        return;
    }

    const score = getScoreFromSafetyData('atr');

    document.getElementById('atrScore').textContent = score || '--';
    document.getElementById('atrValue').textContent = parseFloat(data.atr_14).toFixed(2);

    const change = parseFloat(data.vs_average);
    const changeElem = document.getElementById('atrChange');
    changeElem.className = 'indicator-change ' + (change >= 0 ? 'positive' : 'negative');
    changeElem.textContent = `${change >= 0 ? '+' : ''}${change.toFixed(1)}% vs Average`;

    const stateElem = document.getElementById('atrState');
    stateElem.textContent = data.volatility_state;
    stateElem.className = 'indicator-state ' + getStateClass(data.volatility_state);

    document.getElementById('atrDetails').innerHTML = `
        <div class="metric">
            <span>ATR %:</span>
            <span class="metric-value">${parseFloat(data.atr_percentage).toFixed(2)}%</span>
        </div>
        <div class="metric">
            <span>Day Movement:</span>
            <span class="metric-value">${parseFloat(data.current_day_movement).toFixed(2)}</span>
        </div>
        <div class="metric">
            <span>Movement vs ATR:</span>
            <span class="metric-value">${parseFloat(data.movement_vs_atr).toFixed(1)}%</span>
        </div>
        <div class="metric">
            <span>Safe for Buying:</span>
            <span class="metric-value">${data.safe_for_buying ? '✅ Yes' : '❌ No'}</span>
        </div>
    `;
}

/**
 * Update VIX Card
 */
function updateVIXCard(data) {
    if (!data) {
        document.getElementById('vixValue').textContent = '--';
        return;
    }

    const score = getScoreFromSafetyData('vix');

    document.getElementById('vixScore').textContent = score || '--';
    document.getElementById('vixValue').textContent = parseFloat(data.vix_value).toFixed(2);

    const change = parseFloat(data.vix_change_percent);
    const changeElem = document.getElementById('vixChange');
    changeElem.className = 'indicator-change ' + (change >= 0 ? 'positive' : 'negative');
    changeElem.textContent = `${change >= 0 ? '+' : ''}${change.toFixed(2)}% (${data.trend})`;

    const stateElem = document.getElementById('vixState');
    stateElem.textContent = data.vix_state;
    stateElem.className = 'indicator-state ' + getVIXStateClass(data.vix_state);

    document.getElementById('vixDetails').innerHTML = `
        <div class="metric">
            <span>5-Day Avg:</span>
            <span class="metric-value">${parseFloat(data.vix_5day_avg).toFixed(2)}</span>
        </div>
        <div class="metric">
            <span>20-Day Avg:</span>
            <span class="metric-value">${parseFloat(data.vix_20day_avg).toFixed(2)}</span>
        </div>
        <div class="metric">
            <span>Percentile:</span>
            <span class="metric-value">${parseFloat(data.vix_percentile).toFixed(1)}%</span>
        </div>
        <div class="metric">
            <span>Safe for Buying:</span>
            <span class="metric-value">${data.safe_for_buying ? '✅ Yes' : '❌ No'}</span>
        </div>
    `;

    if (data.alert_message) {
        document.getElementById('vixDetails').innerHTML += `
            <div style="margin-top: 8px; padding: 8px; background: rgba(255, 82, 82, 0.1); border-radius: 6px; font-size: 12px; color: var(--danger);">
                ${data.alert_message}
            </div>
        `;
    }
}

/**
 * Update OI Card
 */
function updateOICard(data) {
    if (!data) {
        document.getElementById('oiPCR').textContent = '--';
        return;
    }

    const score = getScoreFromSafetyData('oi');

    document.getElementById('oiScore').textContent = score || '--';
    document.getElementById('oiPCR').textContent = `PCR: ${parseFloat(data.pcr_oi).toFixed(3)}`;

    const sentimentElem = document.getElementById('oiSentiment');
    sentimentElem.textContent = data.sentiment;
    sentimentElem.className = 'indicator-change';

    const stateElem = document.getElementById('oiState');
    stateElem.textContent = data.oi_interpretation.replace(/_/g, ' ');
    stateElem.className = 'indicator-state ' + getSentimentClass(data.sentiment);

    const callOIChange = parseFloat(data.call_oi_change_percent);
    const putOIChange = parseFloat(data.put_oi_change_percent);

    document.getElementById('oiDetails').innerHTML = `
        <div class="metric">
            <span>Call OI:</span>
            <span class="metric-value">${formatLargeNumber(data.call_oi_total)}</span>
        </div>
        <div class="metric">
            <span>Call OI Δ:</span>
            <span class="metric-value ${callOIChange >= 0 ? 'positive' : 'negative'}">
                ${callOIChange >= 0 ? '+' : ''}${callOIChange.toFixed(2)}%
            </span>
        </div>
        <div class="metric">
            <span>Put OI:</span>
            <span class="metric-value">${formatLargeNumber(data.put_oi_total)}</span>
        </div>
        <div class="metric">
            <span>Put OI Δ:</span>
            <span class="metric-value ${putOIChange >= 0 ? 'positive' : 'negative'}">
                ${putOIChange >= 0 ? '+' : ''}${putOIChange.toFixed(2)}%
            </span>
        </div>
        <div class="metric">
            <span>Max Pain:</span>
            <span class="metric-value">${data.max_pain_strike}</span>
        </div>
    `;
}

/**
 * Update IV Card
 */
function updateIVCard(data) {
    if (!data) {
        document.getElementById('ivValue').textContent = '--';
        return;
    }

    const score = getScoreFromSafetyData('iv');

    document.getElementById('ivScore').textContent = score || '--';
    document.getElementById('ivValue').textContent = `${parseFloat(data.avg_atm_iv).toFixed(2)}%`;

    const change = parseFloat(data.avg_atm_iv_change);
    const changeElem = document.getElementById('ivChange');
    changeElem.className = 'indicator-change ' + (change >= 0 ? 'positive' : 'negative');
    changeElem.textContent = `${change >= 0 ? '+' : ''}${change.toFixed(2)}% (${data.iv_trend})`;

    const stateElem = document.getElementById('ivState');
    stateElem.textContent = data.iv_state.replace(/_/g, ' ');
    stateElem.className = 'indicator-state ' + getIVStateClass(data.iv_state);

    document.getElementById('ivDetails').innerHTML = `
        <div class="metric">
            <span>Call IV:</span>
            <span class="metric-value">${parseFloat(data.call_iv).toFixed(2)}%</span>
        </div>
        <div class="metric">
            <span>Put IV:</span>
            <span class="metric-value">${parseFloat(data.put_iv).toFixed(2)}%</span>
        </div>
        <div class="metric">
            <span>IV Rank:</span>
            <span class="metric-value">${parseFloat(data.iv_rank).toFixed(1)}</span>
        </div>
        <div class="metric">
            <span>IV Crush:</span>
            <span class="metric-value">${data.iv_crush_detected ? '⚠️ YES' : '✅ NO'}</span>
        </div>
    `;

    if (data.alert_message) {
        document.getElementById('ivDetails').innerHTML += `
            <div style="margin-top: 8px; padding: 8px; background: rgba(255, 82, 82, 0.1); border-radius: 6px; font-size: 12px; color: var(--danger);">
                ${data.alert_message}
            </div>
        `;
    }
}

/**
 * Update Structure Card
 */
function updateStructureCard(data) {
    if (!data) {
        document.getElementById('structureType').textContent = '--';
        return;
    }

    const score = getScoreFromSafetyData('structure');

    document.getElementById('structureScore').textContent = score || '--';
    document.getElementById('structureType').textContent = data.structure_type.replace(/_/g, ' ');

    const trendStrength = data.trend_strength;
    const trendElem = document.getElementById('structureTrend');
    trendElem.textContent = `Trend Strength: ${trendStrength}/100`;
    trendElem.className = 'indicator-change';

    const stateElem = document.getElementById('structureState');
    const callSafe = data.safe_for_call_buying;
    const putSafe = data.safe_for_put_buying;
    const avoid = data.avoid_trading;

    if (avoid) {
        stateElem.textContent = 'AVOID TRADING';
        stateElem.className = 'indicator-state bad';
    } else if (callSafe) {
        stateElem.textContent = 'CALL BUYING SAFE';
        stateElem.className = 'indicator-state good';
    } else if (putSafe) {
        stateElem.textContent = 'PUT BUYING SAFE';
        stateElem.className = 'indicator-state good';
    } else {
        stateElem.textContent = 'NEUTRAL';
        stateElem.className = 'indicator-state neutral';
    }

    document.getElementById('structureDetails').innerHTML = `
        <div class="metric">
            <span>Support:</span>
            <span class="metric-value">${data.nearest_support ? parseFloat(data.nearest_support).toFixed(2) : '--'}</span>
        </div>
        <div class="metric">
            <span>Resistance:</span>
            <span class="metric-value">${data.nearest_resistance ? parseFloat(data.nearest_resistance).toFixed(2) : '--'}</span>
        </div>
        <div class="metric">
            <span>Breakout:</span>
            <span class="metric-value">${data.breakout_confirmed ? `✅ ${data.breakout_direction}` : '❌ No'}</span>
        </div>
        <div class="metric">
            <span>Volume Spike:</span>
            <span class="metric-value">${data.volume_spike ? '✅ Yes' : '❌ No'}</span>
        </div>
    `;
}

/**
 * Get score from current safety data
 */
function getScoreFromSafetyData(indicator) {
    // This will be populated from safety_score data
    const safetyScore = window.currentSafetyScore;
    if (!safetyScore) return '--';

    return safetyScore[`${indicator}_score`] || '--';
}

/**
 * Update safety data (trigger backend update)
 */
async function updateSafetyData() {
    const btn = document.getElementById('btnUpdate');
    const status = document.getElementById('updateStatus');
    const overlay = document.getElementById('loadingOverlay');

    btn.disabled = true;
    status.textContent = 'Fetching latest data from NSE...';
    overlay.classList.add('active');

    try {
        const response = await fetch('/api/safety-engine/update/', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCookie('csrftoken')
            },
            body: JSON.stringify({ index: currentIndex })
        });

        const result = await response.json();

        if (result.status === 'success') {
            status.textContent = '✅ Update successful!';
            status.style.color = 'var(--success)';

            // Reload dashboard
            setTimeout(() => {
                loadSafetyDashboard();
            }, 1000);
        } else {
            status.textContent = `⚠️ ${result.message}`;
            status.style.color = 'var(--danger)';
        }
    } catch (error) {
        console.error('Update error:', error);
        status.textContent = '❌ Update failed';
        status.style.color = 'var(--danger)';
    } finally {
        overlay.classList.remove('active');
        btn.disabled = false;

        setTimeout(() => {
            status.textContent = '';
        }, 5000);
    }
}

/**
 * Helper Functions
 */

function formatVerdict(verdict) {
    return verdict.replace(/_/g, ' ').replace(/SAFE/g, '✅ SAFE').replace(/UNSAFE/g, '⚠️ UNSAFE');
}

function getSuggestedActionText(verdict, side) {
    if (verdict.includes('SAFE_CALL')) {
        return '📈 Suggested: Buy CALL Options';
    } else if (verdict.includes('SAFE_PUT')) {
        return '📉 Suggested: Buy PUT Options';
    } else if (verdict.includes('UNSAFE')) {
        return '🚫 Suggested: Stay Out / Wait';
    } else {
        return '⏸️ Suggested: Wait for Better Setup';
    }
}

function getStateClass(state) {
    if (state === 'HIGH' || state === 'EXTREME') return 'good';
    if (state === 'LOW') return 'bad';
    return 'neutral';
}

function getVIXStateClass(state) {
    if (state === 'HIGH' || state === 'EXTREME') return 'neutral';
    if (state === 'LOW') return 'bad';
    return 'good';
}

function getSentimentClass(sentiment) {
    if (sentiment === 'BULLISH' || sentiment === 'BEARISH') return 'good';
    return 'neutral';
}

function getIVStateClass(state) {
    if (state === 'NORMAL' || state === 'HIGH') return 'good';
    if (state === 'EXTREMELY_LOW' || state === 'LOW') return 'bad';
    return 'neutral';
}

function formatLargeNumber(num) {
    if (num >= 10000000) return (num / 10000000).toFixed(2) + 'Cr';
    if (num >= 100000) return (num / 100000).toFixed(2) + 'L';
    return num.toLocaleString();
}

function getCookie(name) {
    let cookieValue = null;
    if (document.cookie && document.cookie !== '') {
        const cookies = document.cookie.split(';');
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            if (cookie.substring(0, name.length + 1) === (name + '=')) {
                cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                break;
            }
        }
    }
    return cookieValue;
}

function isMarketOpen() {
    const now = new Date();
    const day = now.getDay();
    const hours = now.getHours();
    const minutes = now.getMinutes();
    const time = hours * 60 + minutes;

    // Monday-Friday
    if (day >= 1 && day <= 5) {
        // 9:15 AM to 3:30 PM
        if (time >= 555 && time <= 930) {
            return true;
        }
    }
    return false;
}

function showError(message) {
    const status = document.getElementById('updateStatus');
    status.textContent = `❌ ${message}`;
    status.style.color = 'var(--danger)';

    setTimeout(() => {
        status.textContent = '';
    }, 5000);
}

// Store safety score globally for reference
window.currentSafetyScore = null;

// Intercept safety score data
const originalLoadSafetyDashboard = loadSafetyDashboard;
loadSafetyDashboard = async function() {
    const response = await fetch(`/api/safety-dashboard/?index=${currentIndex}`);
    const data = await response.json();

    if (data && data.safety_score) {
        window.currentSafetyScore = data.safety_score;

        // Update reasoning and factors
        document.getElementById('reasoningContent').textContent =
            data.safety_score.reasoning || 'No reasoning available';

        // Update positive factors
        const posFactors = data.safety_score.positive_factors || [];
        document.getElementById('positiveFactors').innerHTML = posFactors.length > 0
            ? posFactors.map(f => `<li>✓ ${f}</li>`).join('')
            : '<li>No positive factors detected</li>';

        // Update negative factors
        const negFactors = data.safety_score.negative_factors || [];
        document.getElementById('negativeFactors').innerHTML = negFactors.length > 0
            ? negFactors.map(f => `<li>✗ ${f}</li>`).join('')
            : '<li>No risk factors detected</li>';
    }

    // Call original update functions
    updateSafetyScore(data.safety_score);
    updateATRCard(data.atr);
    updateVIXCard(data.vix);
    updateOICard(data.oi);
    updateIVCard(data.iv);
    updateStructureCard(data.structure);

    document.getElementById('lastUpdated').textContent =
        new Date(data.timestamp).toLocaleString();
};
