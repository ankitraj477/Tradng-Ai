/**
 * Risk & Quant Audit JavaScript Module
 * Handles peak equity, maximum drawdown, circuit breaker status, and news sentiment
 */

function updateRiskTab(data) {
    if (!data) return;

    // 1. Peak Equity & Drawdown
    const peakVal = Number(data.peak !== undefined ? data.peak : (data.peak_equity || data.portfolio || data.equity || 100000));
    const peakEl = document.getElementById('val-risk-peak');
    if (peakEl) peakEl.textContent = formatINR(peakVal);

    const maxDdPct = Math.abs(Number(data.drawdown !== undefined ? data.drawdown : (data.max_drawdown_pct || 0)));
    const ddEl = document.getElementById('val-risk-dd');
    const ddPill = document.getElementById('val-risk-dd-pill');
    if (ddEl) ddEl.textContent = maxDdPct.toFixed(2) + '%';
    if (ddPill) {
        ddPill.textContent = maxDdPct > 10.0 ? "TIER 1" : "HEALTHY";
        ddPill.className = 'pill ' + (maxDdPct > 10.0 ? 'pill-rose' : 'pill-emerald');
    }

    // 2. Circuit Breaker Status
    const circuitEl = document.getElementById('val-circuit-status');
    const halted = data.halted === true;
    const paused = data.auto_trading === false;
    if (circuitEl) {
        if (halted) {
            circuitEl.textContent = "KILL SWITCH TRIPPED";
            circuitEl.className = "stat-val text-down";
        } else if (paused) {
            circuitEl.textContent = "AUTO TRADING PAUSED";
            circuitEl.className = "stat-val text-amber";
        } else {
            circuitEl.textContent = "NORMAL ACTIVE";
            circuitEl.className = "stat-val text-up";
        }
    }

    const dailyLossPill = document.getElementById('risk-daily-loss-pill');
    if (dailyLossPill && data.config && data.config.daily_loss_limit_pct !== undefined) {
        const dl = Math.abs(Number(data.config.daily_loss_limit_pct)).toFixed(1);
        dailyLossPill.textContent = `Daily Loss Limit: -${dl}%`;
    }

    // 2b. Live Strategy Learning Table
    const learnBody = document.getElementById('learning-weights-tbody');
    if (learnBody && Array.isArray(data.learning_strategies)) {
        if (data.learning_strategies.length === 0) {
            learnBody.innerHTML = `<tr><td colspan="6" style="text-align:center; color:var(--text-muted);">No strategy metrics available yet.</td></tr>`;
        } else {
            learnBody.innerHTML = data.learning_strategies.map(s => {
                const deskCls = String(s.desk || '').includes('F&O') ? 'pill-cyan'
                    : (String(s.desk || '').includes('Swing') ? 'pill-emerald' : 'pill-amber');
                const wrText = s.win_rate !== null && s.win_rate !== undefined
                    ? `${Number(s.win_rate).toFixed(1)}% (${s.trades || 0})`
                    : `-- (${s.trades || 0} trades)`;
                const pfText = s.profit_factor !== null && s.profit_factor !== undefined
                    ? Number(s.profit_factor).toFixed(2)
                    : '--';
                const multVal = Number(s.multiplier !== undefined ? s.multiplier : 1.0);
                return `
                    <tr>
                        <td><strong>${escapeHtml(s.name)}</strong></td>
                        <td><span class="pill ${deskCls}">${escapeHtml(s.desk)}</span></td>
                        <td>${escapeHtml(s.regime)}</td>
                        <td class="font-mono">${escapeHtml(wrText)}</td>
                        <td class="font-mono ${s.profit_factor >= 1 ? 'text-up' : ''}">${escapeHtml(pfText)}</td>
                        <td><span class="pill ${multVal >= 1 ? 'pill-emerald' : 'pill-amber'}">${multVal.toFixed(2)}x</span></td>
                    </tr>`;
            }).join('');
        }
    }

    // 3. News Sentiment Feed
    const news = data.news_stats || { total: 0, positive: 0, negative: 0, neutral: 0 };
    const newsSentEl = document.getElementById('val-news-sentiment');
    const newsCountsEl = document.getElementById('val-news-counts');
    const newsPill = document.getElementById('val-news-sentiment-pill');

    if (newsCountsEl) {
        newsCountsEl.textContent = `Total: ${news.total || 0} · Pos: ${news.positive || 0} · Neg: ${news.negative || 0}`;
    }

    let sentimentLabel = "NEUTRAL / STABLE";
    let pillClass = "pill pill-cyan";
    if (news.positive > news.negative && news.positive > 0) {
        sentimentLabel = "BULLISH CATALYST";
        pillClass = "pill pill-emerald";
    } else if (news.negative > news.positive) {
        sentimentLabel = "CAUTION / HEADWINDS";
        pillClass = "pill pill-rose";
    }

    if (newsSentEl) newsSentEl.textContent = sentimentLabel;
    if (newsPill) {
        newsPill.textContent = sentimentLabel;
        newsPill.className = pillClass;
    }
}

