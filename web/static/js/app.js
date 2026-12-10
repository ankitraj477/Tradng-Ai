/**
 * Tradng-Ai Multi-Desk Application Controller
 * Orchestrates real-time state polling, tab switching, and operational controls
 */

let currentTab = 'overview';
let lastStateData = null;
let activeDetailPositionKey = null;
let pollInFlight = false;
let pollAbortController = null;
let heavyAbortController = null;
let hasLoadedInitialFullState = false;

// Initialize on DOM Ready
document.addEventListener('DOMContentLoaded', () => {
    initEquityChart();
    restoreBeginnerGuideState();
    fetchState(true);
    setInterval(() => fetchState(false), 2000);
    setInterval(fetchHeavyHistory, 12000);
    setInterval(updateClock, 1000);
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            closePositionDetail();
            closeKillSwitchModal();
        }
    });
});

function restoreBeginnerGuideState() {
    const body = document.getElementById('beginner-guide-body');
    const btn = document.getElementById('btn-toggle-guide');
    if (!body || !btn) return;
    const collapsed = localStorage.getItem('tradng_hide_guide') === '1';
    body.style.display = collapsed ? 'none' : 'grid';
    btn.textContent = collapsed ? 'Show Guide' : 'Hide Guide';
}

function toggleBeginnerGuide() {
    const body = document.getElementById('beginner-guide-body');
    const btn = document.getElementById('btn-toggle-guide');
    if (!body || !btn) return;
    const isHidden = body.style.display === 'none';
    body.style.display = isHidden ? 'grid' : 'none';
    btn.textContent = isHidden ? 'Hide Guide' : 'Show Guide';
    localStorage.setItem('tradng_hide_guide', isHidden ? '0' : '1');
}

// ----------------------------------------------------------------------
// 1. Tab Switching Controller
// ----------------------------------------------------------------------

function switchDeskTab(tabName) {
    currentTab = tabName;

    // 1. Update Desktop & Mobile Navigation Buttons
    document.querySelectorAll('.tab-btn, .mob-nav-btn').forEach(btn => btn.classList.remove('active'));

    const activeBtn = document.getElementById(`tab-btn-${tabName}`);
    if (activeBtn) activeBtn.classList.add('active');
    const mobBtn = document.getElementById(`mob-tab-btn-${tabName}`);
    if (mobBtn) mobBtn.classList.add('active');

    // 2. Toggle Tab Content Visibility
    const allTabs = ['overview', 'intraday', 'swing', 'fno', 'risk'];
    allTabs.forEach(name => {
        const el = document.getElementById(`tab-${name}`);
        if (el) {
            el.style.display = (name === tabName) ? 'flex' : 'none';
        }
    });

    // Scroll gently to top on mobile tab change
    if (window.innerWidth <= 768) {
        window.scrollTo({ top: 0, behavior: 'smooth' });
    }

    // 3. Re-render current tab with cached data
    if (lastStateData) {
        dispatchTabUpdates(lastStateData);
    }
}

// ----------------------------------------------------------------------
// 2. Real-Time State Polling Engine
// ----------------------------------------------------------------------

async function fetchState(forceFull = false) {
    if (pollInFlight) {
        return;
    }
    pollInFlight = true;
    if (pollAbortController) {
        try { pollAbortController.abort(); } catch (e) {}
    }
    pollAbortController = new AbortController();

    const useFull = forceFull || !hasLoadedInitialFullState;
    const url = useFull ? '/api/state' : '/api/state?light=1';

    try {
        const res = await fetch(url, { signal: pollAbortController.signal });
        if (!res.ok) throw new Error(`HTTP error! status: ${res.status}`);
        const data = await res.json();
        if (useFull) {
            hasLoadedInitialFullState = true;
            lastStateData = data;
        } else {
            lastStateData = {
                ...(lastStateData || {}),
                ...data,
                orders: data.orders !== undefined ? data.orders : (lastStateData ? lastStateData.orders : []),
                trades: data.trades || (lastStateData ? lastStateData.trades : []),
                trades_today: data.trades_today || (lastStateData ? lastStateData.trades_today : []),
                trades_intraday: data.trades_intraday || (lastStateData ? lastStateData.trades_intraday : []),
                trades_swing: data.trades_swing || (lastStateData ? lastStateData.trades_swing : []),
                trades_fno: data.trades_fno || (lastStateData ? lastStateData.trades_fno : []),
                equity_curve: data.equity_curve || (lastStateData ? lastStateData.equity_curve : []),
                learning_strategies: data.learning_strategies || (lastStateData ? lastStateData.learning_strategies : []),
                news: data.news || (lastStateData ? lastStateData.news : []),
            };
        }

        // 1. Update Header Status
        updateHeader(lastStateData);

        // 2. Dispatch to Active and Registered Modules
        dispatchTabUpdates(lastStateData);

        // 3. Keep Position Detail Modal synced live if open
        if (activeDetailPositionKey) {
            renderPositionDetailModal(activeDetailPositionKey.symbol, activeDetailPositionKey.productType);
        }
    } catch (err) {
        if (err && err.name === 'AbortError') {
            return;
        }
        console.error('State poll failed:', err);
        const pulse = document.getElementById('market-phase-badge');
        if (pulse) pulse.textContent = 'RECONNECTING...';
    } finally {
        pollInFlight = false;
    }
}

async function fetchHeavyHistory() {
    if (!hasLoadedInitialFullState) return;
    if (heavyAbortController) {
        try { heavyAbortController.abort(); } catch (e) {}
    }
    heavyAbortController = new AbortController();
    const signal = heavyAbortController.signal;
    try {
        const [eqRes, trRes, nwRes] = await Promise.all([
            fetch('/api/equity', { signal }),
            fetch('/api/trades', { signal }),
            fetch('/api/news', { signal }),
        ]);
        const patch = {};
        if (eqRes.ok) {
            const eqJson = await eqRes.json();
            if (Array.isArray(eqJson.equity_curve)) patch.equity_curve = eqJson.equity_curve;
        }
        if (trRes.ok) {
            const trJson = await trRes.json();
            if (Array.isArray(trJson.trades)) patch.trades = trJson.trades;
        }
        if (nwRes.ok) {
            const nwJson = await nwRes.json();
            if (Array.isArray(nwJson.news)) patch.news = nwJson.news;
            if (nwJson.news_stats) patch.news_stats = nwJson.news_stats;
        }
        if (lastStateData && Object.keys(patch).length > 0) {
            lastStateData = { ...lastStateData, ...patch };
            dispatchTabUpdates(lastStateData);
        }
    } catch (err) {
        if (err && err.name !== 'AbortError') {
            console.debug('Background history sync skipped:', err);
        }
    }
}

function updateHeader(data) {
    // 1. Market Phase
    const phase = String(data.market_phase || 'CLOSED').toUpperCase();
    const phaseBadge = document.getElementById('market-phase-badge');
    const pulseDot = document.getElementById('pulse-dot');

    if (phaseBadge) phaseBadge.textContent = phase;
    if (pulseDot) {
        pulseDot.className = 'pulse-dot ' + (phase === 'REGULAR' ? 'open' : (phase === 'PRE_OPEN' ? 'preopen' : 'closed'));
    }

    // 2. Auto-Trading Button State
    const autoBtn = document.getElementById('auto-trade-btn');
    const autoLabel = document.getElementById('auto-trade-label');
    const isAuto = data.auto_trading !== false;

    if (autoBtn) {
        autoBtn.className = 'auto-trade-btn ' + (isAuto ? 'active' : '');
    }
    if (autoLabel) {
        autoLabel.textContent = isAuto ? 'AUTO TRADING ON' : 'AUTO TRADING PAUSED';
    }
}

function dispatchTabUpdates(data) {
    // Always update overview
    updateOverviewTab(data);

    // Update specific tab components
    if (currentTab === 'intraday' || currentTab === 'overview') {
        updateIntradayTab(data);
    }
    if (currentTab === 'swing' || currentTab === 'overview') {
        updateSwingTab(data);
    }
    if (currentTab === 'fno' || currentTab === 'overview') {
        updateFnoTab(data);
    }
    if (currentTab === 'risk' || currentTab === 'overview') {
        updateRiskTab(data);
    }
}

// ----------------------------------------------------------------------
// 3. Operational Action Controls & Authentication
// ----------------------------------------------------------------------

function getAuthToken() {
    const urlParams = new URLSearchParams(window.location.search);
    const urlToken = urlParams.get('token');
    if (urlToken) {
        localStorage.setItem('tradng_dashboard_token', urlToken);
        document.cookie = `tradng_token=${urlToken}; path=/; SameSite=Strict`;
        return urlToken;
    }
    const stored = localStorage.getItem('tradng_dashboard_token');
    if (stored) return stored;
    return 'tradng-pro-2026';
}

async function fetchWithAuth(url, options = {}) {
    const token = getAuthToken();
    const headers = options.headers || {};
    if (token) {
        headers['Authorization'] = `Bearer ${token}`;
        headers['X-API-Token'] = token;
    }
    return fetch(url, { ...options, headers });
}

async function toggleAutoTrading() {
    const btn = document.getElementById('auto-trade-btn');
    const label = document.getElementById('auto-trade-label');
    const currentlyActive = btn ? btn.classList.contains('active') : true;
    const targetState = !currentlyActive;

    // Instant optimistic visual feedback
    if (btn) {
        btn.className = 'auto-trade-btn ' + (targetState ? 'active' : '');
    }
    if (label) {
        label.textContent = targetState ? 'AUTO TRADING ON' : 'AUTO TRADING PAUSED';
    }

    try {
        const res = await fetchWithAuth('/api/auto-trading/toggle', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled: targetState })
        });
        if (res.status === 401) {
            alert('Authentication Required: Invalid or missing token.');
            fetchState();
            return;
        }
        const result = await res.json().catch(() => ({}));
        if (!res.ok) {
            alert('Toggle failed: ' + (result.error || `HTTP ${res.status}`));
            fetchState();
            return;
        }
        const finalState = result.auto_trading !== undefined ? result.auto_trading : targetState;
        if (btn) {
            btn.className = 'auto-trade-btn ' + (finalState ? 'active' : '');
        }
        if (label) {
            label.textContent = finalState ? 'AUTO TRADING ON' : 'AUTO TRADING PAUSED';
        }
        fetchState();
    } catch (err) {
        alert('Failed to toggle auto trading: ' + err.message);
        fetchState();
    }
}

function openKillSwitchModal() {
    const modal = document.getElementById('kill-switch-modal');
    if (modal) modal.style.display = 'flex';
}

function closeKillSwitchModal() {
    const modal = document.getElementById('kill-switch-modal');
    if (modal) modal.style.display = 'none';
}

async function executeKillSwitch() {
    const btn = document.getElementById('btn-confirm-kill-switch');
    const reasonInput = document.getElementById('kill-switch-reason');
    const reason = reasonInput ? reasonInput.value : 'Operator Manual Flatten';

    if (btn) {
        btn.disabled = true;
        btn.textContent = 'FLATTENING ALL...';
    }

    try {
        const res = await fetchWithAuth('/api/kill-switch/flatten', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reason: reason })
        });
        if (res.status === 401) {
            alert('Authentication Required: Invalid or missing token.');
            return;
        }
        const result = await res.json().catch(() => ({}));
        if (!res.ok) {
            alert('Kill switch failed: ' + (result.error || `HTTP ${res.status}`));
            return;
        }
        closeKillSwitchModal();
        alert(`Emergency Flatten Complete: ${result.closed_count || 0} positions closed.`);
        fetchState();
    } catch (err) {
        alert('Kill switch execution failed: ' + err.message);
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.textContent = 'Confirm & Flatten All';
        }
    }
}

function escapeAttr(val) {
    return String(val ?? '')
        .replace(/&/g, '&amp;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
}

function escapeHtml(val) {
    return escapeAttr(val);
}

function formatHoldingDuration(mins, daysHeld) {
    const m = Math.max(0, Number(mins || 0));
    const d = Number(daysHeld || 0);
    if (d > 0) {
        const hrs = Math.floor((m % 1440) / 60);
        return `${d}d ${hrs}h (${m}m)`;
    }
    if (m >= 60) {
        const h = Math.floor(m / 60);
        const rem = m % 60;
        return `${h}h ${rem}m`;
    }
    return `${m} min`;
}

function openPositionDetail(symbol, productType) {
    activeDetailPositionKey = { symbol: String(symbol || ''), productType: String(productType || '') };
    renderPositionDetailModal(activeDetailPositionKey.symbol, activeDetailPositionKey.productType);
    const modal = document.getElementById('position-detail-modal');
    if (modal) modal.style.display = 'flex';
}

function closePositionDetail() {
    activeDetailPositionKey = null;
    const modal = document.getElementById('position-detail-modal');
    if (modal) modal.style.display = 'none';
}

function renderPositionDetailModal(symbol, productType) {
    const positions = (lastStateData && lastStateData.positions) ? lastStateData.positions : [];
    const pos = positions.find(p =>
        String(p.symbol) === String(symbol) &&
        (!productType || String(p.product_type || '').toUpperCase() === String(productType).toUpperCase())
    ) || positions.find(p => String(p.symbol) === String(symbol));
    if (!pos) {
        const symEl = document.getElementById('pos-detail-symbol');
        const stratEl = document.getElementById('pos-detail-strategy');
        if (symEl) symEl.textContent = symbol || '--';
        if (stratEl) stratEl.textContent = 'Closed / No longer active in portfolio';
        return;
    }

    const ptype = String(pos.product_type || 'INTRADAY').toUpperCase();
    const side = String(pos.side || 'LONG').toUpperCase();
    const pnl = Number(pos.pnl || 0);
    const pnlPct = Number(pos.pnl_pct || 0);
    const pnlPrefix = pnl >= 0 ? '+' : '';
    const pnlClass = pnl >= 0 ? 'text-up' : 'text-down';

    document.getElementById('pos-detail-symbol').textContent = pos.symbol || '--';
    document.getElementById('pos-detail-strategy').textContent = pos.strategy || 'Algorithmic Setup';

    const deskPill = document.getElementById('pos-detail-desk-pill');
    if (deskPill) {
        deskPill.textContent = ptype;
        deskPill.className = 'pill ' + (ptype === 'FNO' ? 'pill-cyan' : (ptype === 'SWING' ? 'pill-emerald' : 'pill-amber'));
    }

    const sidePill = document.getElementById('pos-detail-side-pill');
    if (sidePill) {
        sidePill.textContent = side;
        sidePill.className = 'pill ' + ((side === 'LONG' || side === 'BUY') ? 'pill-emerald' : 'pill-rose');
    }

    const pnlEl = document.getElementById('pos-detail-pnl');
    if (pnlEl) {
        pnlEl.textContent = `${pnlPrefix}${formatINR(pnl)}`;
        pnlEl.className = 'font-mono ' + pnlClass;
    }
    const pnlPctEl = document.getElementById('pos-detail-pnl-pct');
    if (pnlPctEl) {
        pnlPctEl.textContent = `(${pnlPrefix}${pnlPct.toFixed(2)}%)`;
        pnlPctEl.className = 'font-mono ' + pnlClass;
    }

    document.getElementById('pos-detail-opened').textContent =
        pos.opened_at_ist || (pos.opened_at ? String(pos.opened_at).replace('T', ' ').slice(0, 19) : '--');
    document.getElementById('pos-detail-duration').textContent =
        formatHoldingDuration(pos.holding_minutes, pos.days_held);

    const entryPx = Number(pos.entry_price || 0);
    const currPx = Number(pos.current_price || entryPx);
    const targetPx = pos.target ? Number(pos.target) : 0;
    const slPx = pos.stop_loss ? Number(pos.stop_loss) : 0;

    document.getElementById('pos-detail-entry').textContent = formatINR(entryPx);
    document.getElementById('pos-detail-current').textContent = formatINR(currPx);
    const entryLbl = document.getElementById('pos-detail-entry-label');
    const currLbl = document.getElementById('pos-detail-current-label');
    const isMultiLeg = ptype === 'FNO' && Array.isArray(pos.legs) && pos.legs.length > 1;
    if (entryLbl) entryLbl.textContent = isMultiLeg ? 'Net Spread Entry' : 'Bought / Entry Price';
    if (currLbl) currLbl.textContent = isMultiLeg ? 'Net Spread Live Value' : 'Current Market Price';
    document.getElementById('pos-detail-target').textContent = targetPx > 0 ? formatINR(targetPx) : 'Dynamic / Trail';
    document.getElementById('pos-detail-sl').textContent = slPx > 0 ? formatINR(slPx) : '--';
    document.getElementById('pos-detail-qty').textContent = String(pos.qty || 0);

    const capUsed = Number(pos.entry_cost || (entryPx * Number(pos.qty || 1)));
    document.getElementById('pos-detail-cap').textContent = formatINR(capUsed);
    document.getElementById('pos-detail-cap-label').textContent =
        (ptype === 'FNO' && side !== 'LONG' && side !== 'BUY') ? 'Margin / Risk Reserved' : 'Capital / Cost Deployed';

    const fnoSection = document.getElementById('pos-detail-fno-section');
    const isFno = ptype === 'FNO' || Boolean(pos.option_type) || Boolean(pos.expiry_date) || (Array.isArray(pos.legs) && pos.legs.length > 0);
    if (fnoSection) {
        fnoSection.style.display = isFno ? 'block' : 'none';
    }
    if (isFno) {
        const optType = String(pos.option_type || '').toUpperCase();
        const optDisplay = pos.option_label || (optType === 'CE' ? 'Call (CE)' : (optType === 'PE' ? 'Put (PE)' : (optType || 'F&O Option')));
        document.getElementById('pos-detail-opt-type').textContent = optDisplay;
        document.getElementById('pos-detail-expiry').textContent = pos.expiry_date || '--';
        const strikeVal = Number(pos.strike_price || 0);
        document.getElementById('pos-detail-strike').textContent = strikeVal > 0 ? strikeVal.toLocaleString('en-IN') : '--';

        const symStr = String(pos.symbol || '');
        const underlying = symStr.includes('BANKNIFTY') ? 'BANKNIFTY' : (symStr.includes('NIFTY') ? 'NIFTY' : (pos.sector || 'F&O'));
        document.getElementById('pos-detail-underlying').textContent = `${underlying} (${pos.sleeve || 'fno'})`;

        let legs = Array.isArray(pos.legs) ? pos.legs : [];
        if (legs.length === 0 && typeof pos.legs_info === 'string' && pos.legs_info.trim()) {
            try {
                const parsed = JSON.parse(pos.legs_info);
                if (Array.isArray(parsed)) legs = parsed;
            } catch (e) {
                legs = [];
            }
        }
        const legsWrap = document.getElementById('pos-detail-legs-wrap');
        const legsList = document.getElementById('pos-detail-legs-list');
        if (legsWrap && legsList) {
            if (legs.length > 0) {
                legsWrap.style.display = 'block';
                legsList.innerHTML = legs.map(leg => {
                    const act = String(leg.action || side).toUpperCase();
                    const ltype = String(leg.type || optType || '').toUpperCase();
                    const ltypeLabel = ltype === 'CE' ? 'Call (CE)' : (ltype === 'PE' ? 'Put (PE)' : ltype);
                    const pillCls = act === 'BUY' ? 'pill-emerald' : 'pill-rose';
                    const name = escapeAttr(leg.name || `${underlying} ${leg.strike || ''} ${ltype}`);
                    const livePxStr = (leg.live_price !== undefined && leg.live_price !== null)
                        ? ` · LTP ${formatINR(leg.live_price)}`
                        : '';
                    return `
                        <div class="pos-detail-leg-row">
                            <div style="display:flex; align-items:center; gap:8px;">
                                <span class="pill ${pillCls}">${escapeAttr(act)}</span>
                                <span class="font-mono" style="font-weight:700;">${name}</span>
                            </div>
                            <span class="font-mono" style="color:var(--text-muted);">${escapeAttr(ltypeLabel)}${livePxStr} · Qty ${escapeAttr(leg.qty || pos.qty || '')}</span>
                        </div>`;
                }).join('');
            } else {
                legsWrap.style.display = 'none';
                legsList.innerHTML = '';
            }
        }
    }
}

function updateClock() {
    const clockEl = document.getElementById('clock');
    if (clockEl) {
        const now = new Date();
        const istOffset = 5.5 * 60 * 60 * 1000;
        const istNow = new Date(now.getTime() + (now.getTimezoneOffset() * 60000) + istOffset);
        clockEl.textContent = istNow.toTimeString().slice(0, 8) + ' IST';
    }
    if (typeof updateSquareOffCountdown === 'function') {
        updateSquareOffCountdown();
    }
}

