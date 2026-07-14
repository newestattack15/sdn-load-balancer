#!/usr/bin/env python
"""
dashboard.py — Flask Dashboard for SDN Load-Balancer Stats
==========================================================

Provides:
  1. GET /stats   → JSON endpoint returning current port stats
  2. GET /        → Live-updating HTML dashboard with Chart.js

The dashboard imports the `port_stats` dict directly from controller.py.
If the controller isn't running in the same process, it falls back to
its own local copy that can be populated via a REST bridge.

Usage:
  # Option A: Run standalone (reads stats from controller module)
  python dashboard.py

  # Option B: Run with Flask CLI
  FLASK_APP=dashboard.py flask run --host=0.0.0.0 --port=5000

The dashboard auto-polls /stats every 3 seconds and renders live charts.
"""

import json
import os
import time
from flask import Flask, jsonify, Response

app = Flask(__name__)

# ═══════════════════════════════════════════════════════════════════════
# SHARED STATS FILE — written by the Ryu controller, read by us
# ═══════════════════════════════════════════════════════════════════════

# The controller writes port stats to this JSON file every 5 seconds.
# We read from it on each /stats request.
STATS_FILE = "/tmp/sdn_stats.json"


def _read_stats_from_file():
    """
    Read the latest port stats from the shared JSON file.
    Returns a dict like: { "1": { "1": { "tx_bytes": ..., ... }, ... }, ... }
    """
    try:
        if os.path.exists(STATS_FILE):
            with open(STATS_FILE, "r") as f:
                return json.load(f)
    except (json.JSONDecodeError, IOError) as e:
        print(f"[Dashboard] Warning: Could not read stats file: {e}")
    return {}


# ═══════════════════════════════════════════════════════════════════════
# LINK METADATA — human-readable labels for the dashboard
# ═══════════════════════════════════════════════════════════════════════

# Maps (dpid, port) → descriptive label for the chart legend.
# Only inter-switch links are tracked (ports 3 and 4 on each switch).
LINK_LABELS = {
    (1, 3): "s1 → s2",
    (1, 4): "s1 → s3",
    (2, 3): "s2 → s1",
    (2, 4): "s2 → s3",
    (3, 3): "s3 → s1",
    (3, 4): "s3 → s2",
}


# ═══════════════════════════════════════════════════════════════════════
# API ENDPOINTS
# ═══════════════════════════════════════════════════════════════════════

@app.route("/stats")
def stats_endpoint():
    """
    Return the current port statistics as JSON.

    Response format:
    {
      "timestamp": 1720900000.0,
      "switches": {
        "1": {
          "1": { "tx_bytes": ..., "rx_bytes": ..., "tx_bytes_delta": ..., ... },
          "3": { ... },
          ...
        },
        ...
      },
      "links": {
        "s1 → s2": { "tx_bytes_delta": ..., "rx_bytes_delta": ..., ... },
        ...
      }
    }
    """
    result = {
        "timestamp": time.time(),
        "switches": {},
        "links": {},
    }

    # Read the latest stats from the shared JSON file
    raw_stats = _read_stats_from_file()

    # Pass through all per-switch, per-port stats
    result["switches"] = raw_stats

    # Extract just the inter-switch link stats for easy charting
    for (dpid, port_no), label in LINK_LABELS.items():
        switch_data = raw_stats.get(str(dpid), {})
        stats = switch_data.get(str(port_no), {})
        result["links"][label] = {
            "tx_bytes_delta": stats.get("tx_bytes_delta", 0),
            "rx_bytes_delta": stats.get("rx_bytes_delta", 0),
            "tx_bytes": stats.get("tx_bytes", 0),
            "rx_bytes": stats.get("rx_bytes", 0),
        }

    return jsonify(result)


@app.route("/")
def dashboard():
    """
    Serve the live-updating HTML dashboard.

    The page uses Chart.js (loaded from CDN) to render a real-time
    line chart showing tx_bytes_delta per inter-switch link. It polls
    the /stats endpoint every 3 seconds.
    """
    html = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>SDN Load Balancer — Live Dashboard</title>
    <meta name="description" content="Real-time network utilization dashboard for SDN load-balanced topology">
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&display=swap" rel="stylesheet">
    <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.6/dist/chart.umd.min.js"></script>
    <style>
        /* ── Design System ─────────────────────────────────────── */
        :root {
            --bg-primary: #0a0e1a;
            --bg-secondary: #111827;
            --bg-card: rgba(17, 24, 39, 0.8);
            --bg-card-hover: rgba(30, 41, 59, 0.9);
            --border-subtle: rgba(99, 102, 241, 0.15);
            --border-glow: rgba(99, 102, 241, 0.4);
            --text-primary: #f1f5f9;
            --text-secondary: #94a3b8;
            --text-muted: #64748b;
            --accent-indigo: #818cf8;
            --accent-violet: #a78bfa;
            --accent-cyan: #22d3ee;
            --accent-emerald: #34d399;
            --accent-rose: #fb7185;
            --accent-amber: #fbbf24;
            --gradient-hero: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            --gradient-card: linear-gradient(145deg, rgba(99,102,241,0.05) 0%, rgba(139,92,246,0.05) 100%);
            --shadow-glow: 0 0 30px rgba(99, 102, 241, 0.1);
            --shadow-card: 0 4px 24px rgba(0, 0, 0, 0.3);
            --radius-lg: 16px;
            --radius-md: 12px;
            --radius-sm: 8px;
        }

        * {
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }

        body {
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
            background: var(--bg-primary);
            color: var(--text-primary);
            min-height: 100vh;
            overflow-x: hidden;
        }

        /* ── Animated background ───────────────────────────────── */
        body::before {
            content: '';
            position: fixed;
            top: 0; left: 0;
            width: 100%; height: 100%;
            background:
                radial-gradient(ellipse at 20% 50%, rgba(99,102,241,0.08) 0%, transparent 50%),
                radial-gradient(ellipse at 80% 20%, rgba(139,92,246,0.06) 0%, transparent 50%),
                radial-gradient(ellipse at 50% 80%, rgba(34,211,238,0.04) 0%, transparent 50%);
            pointer-events: none;
            z-index: 0;
        }

        /* ── Header ────────────────────────────────────────────── */
        .header {
            position: relative;
            z-index: 1;
            padding: 32px 48px 24px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            border-bottom: 1px solid var(--border-subtle);
            backdrop-filter: blur(20px);
            background: rgba(10, 14, 26, 0.6);
        }

        .header-left {
            display: flex;
            align-items: center;
            gap: 16px;
        }

        .logo {
            width: 44px;
            height: 44px;
            border-radius: var(--radius-md);
            background: var(--gradient-hero);
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 20px;
            font-weight: 700;
            box-shadow: 0 0 20px rgba(99, 102, 241, 0.3);
        }

        .header h1 {
            font-size: 22px;
            font-weight: 700;
            background: linear-gradient(135deg, var(--text-primary) 0%, var(--accent-indigo) 100%);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
            background-clip: text;
            letter-spacing: -0.02em;
        }

        .header h1 span {
            font-weight: 400;
            opacity: 0.6;
        }

        .status-badge {
            display: flex;
            align-items: center;
            gap: 8px;
            padding: 8px 16px;
            border-radius: 100px;
            background: rgba(34, 211, 238, 0.1);
            border: 1px solid rgba(34, 211, 238, 0.2);
            font-size: 13px;
            font-weight: 500;
            color: var(--accent-cyan);
        }

        .status-dot {
            width: 8px;
            height: 8px;
            border-radius: 50%;
            background: var(--accent-emerald);
            animation: pulse 2s ease-in-out infinite;
        }

        @keyframes pulse {
            0%, 100% { opacity: 1; box-shadow: 0 0 0 0 rgba(52, 211, 153, 0.4); }
            50% { opacity: 0.8; box-shadow: 0 0 0 6px rgba(52, 211, 153, 0); }
        }

        /* ── Main content ──────────────────────────────────────── */
        .container {
            position: relative;
            z-index: 1;
            max-width: 1400px;
            margin: 0 auto;
            padding: 32px 48px;
        }

        /* ── KPI Row ───────────────────────────────────────────── */
        .kpi-row {
            display: grid;
            grid-template-columns: repeat(4, 1fr);
            gap: 20px;
            margin-bottom: 32px;
        }

        .kpi-card {
            background: var(--bg-card);
            border: 1px solid var(--border-subtle);
            border-radius: var(--radius-lg);
            padding: 24px;
            backdrop-filter: blur(12px);
            transition: all 0.3s cubic-bezier(0.4, 0, 0.2, 1);
            position: relative;
            overflow: hidden;
        }

        .kpi-card::before {
            content: '';
            position: absolute;
            top: 0; left: 0;
            width: 100%; height: 3px;
            border-radius: var(--radius-lg) var(--radius-lg) 0 0;
        }

        .kpi-card:nth-child(1)::before { background: var(--accent-indigo); }
        .kpi-card:nth-child(2)::before { background: var(--accent-emerald); }
        .kpi-card:nth-child(3)::before { background: var(--accent-amber); }
        .kpi-card:nth-child(4)::before { background: var(--accent-rose); }

        .kpi-card:hover {
            border-color: var(--border-glow);
            transform: translateY(-2px);
            box-shadow: var(--shadow-glow);
        }

        .kpi-label {
            font-size: 12px;
            font-weight: 500;
            text-transform: uppercase;
            letter-spacing: 0.08em;
            color: var(--text-muted);
            margin-bottom: 8px;
        }

        .kpi-value {
            font-size: 28px;
            font-weight: 700;
            letter-spacing: -0.02em;
            color: var(--text-primary);
        }

        .kpi-unit {
            font-size: 14px;
            font-weight: 400;
            color: var(--text-secondary);
            margin-left: 4px;
        }

        /* ── Chart Card ────────────────────────────────────────── */
        .chart-section {
            display: grid;
            grid-template-columns: 1fr;
            gap: 24px;
        }

        .chart-card {
            background: var(--bg-card);
            border: 1px solid var(--border-subtle);
            border-radius: var(--radius-lg);
            padding: 28px;
            backdrop-filter: blur(12px);
            box-shadow: var(--shadow-card);
            transition: border-color 0.3s ease;
        }

        .chart-card:hover {
            border-color: var(--border-glow);
        }

        .chart-title {
            font-size: 16px;
            font-weight: 600;
            color: var(--text-primary);
            margin-bottom: 4px;
        }

        .chart-subtitle {
            font-size: 13px;
            color: var(--text-muted);
            margin-bottom: 24px;
        }

        .chart-wrapper {
            position: relative;
            height: 340px;
        }

        /* ── Stats Grid ────────────────────────────────────────── */
        .stats-grid {
            margin-top: 24px;
        }

        .stats-grid-title {
            font-size: 16px;
            font-weight: 600;
            color: var(--text-primary);
            margin-bottom: 16px;
        }

        .link-stats-grid {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 16px;
        }

        .link-stat-card {
            background: var(--gradient-card);
            border: 1px solid var(--border-subtle);
            border-radius: var(--radius-md);
            padding: 20px;
            transition: all 0.3s ease;
        }

        .link-stat-card:hover {
            border-color: var(--border-glow);
            background: var(--bg-card-hover);
        }

        .link-name {
            font-size: 14px;
            font-weight: 600;
            margin-bottom: 12px;
            display: flex;
            align-items: center;
            gap: 8px;
        }

        .link-color-dot {
            width: 10px;
            height: 10px;
            border-radius: 50%;
            flex-shrink: 0;
        }

        .link-metric {
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding: 6px 0;
            border-bottom: 1px solid rgba(255,255,255,0.03);
        }

        .link-metric:last-child {
            border-bottom: none;
        }

        .link-metric-label {
            font-size: 12px;
            color: var(--text-muted);
        }

        .link-metric-value {
            font-size: 13px;
            font-weight: 600;
            font-variant-numeric: tabular-nums;
        }

        /* ── Responsive ────────────────────────────────────────── */
        @media (max-width: 1024px) {
            .kpi-row { grid-template-columns: repeat(2, 1fr); }
            .link-stats-grid { grid-template-columns: repeat(2, 1fr); }
            .container { padding: 24px; }
            .header { padding: 24px; }
        }

        @media (max-width: 640px) {
            .kpi-row { grid-template-columns: 1fr; }
            .link-stats-grid { grid-template-columns: 1fr; }
        }
    </style>
</head>
<body>
    <!-- ── Header ────────────────────────────────────────────── -->
    <header class="header">
        <div class="header-left">
            <div class="logo">⬡</div>
            <h1>SDN Load Balancer <span>/ Dashboard</span></h1>
        </div>
        <div class="status-badge">
            <div class="status-dot"></div>
            Polling every 3s
        </div>
    </header>

    <!-- ── Main Content ──────────────────────────────────────── -->
    <div class="container">
        <!-- KPI Cards -->
        <div class="kpi-row">
            <div class="kpi-card">
                <div class="kpi-label">Total TX Throughput</div>
                <div class="kpi-value" id="kpi-tx">0<span class="kpi-unit">B/s</span></div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Total RX Throughput</div>
                <div class="kpi-value" id="kpi-rx">0<span class="kpi-unit">B/s</span></div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Active Links</div>
                <div class="kpi-value" id="kpi-links">0</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Last Updated</div>
                <div class="kpi-value" id="kpi-time" style="font-size:18px;">—</div>
            </div>
        </div>

        <!-- Chart -->
        <div class="chart-section">
            <div class="chart-card">
                <div class="chart-title">Link Utilization Over Time</div>
                <div class="chart-subtitle">TX bytes delta per inter-switch link (sampled every 5s by controller, polled every 3s by dashboard)</div>
                <div class="chart-wrapper">
                    <canvas id="utilizationChart"></canvas>
                </div>
            </div>
        </div>

        <!-- Per-link stats grid -->
        <div class="stats-grid">
            <div class="stats-grid-title">Per-Link Statistics</div>
            <div class="link-stats-grid" id="linkStatsGrid">
                <!-- Populated dynamically -->
            </div>
        </div>
    </div>

    <script>
    // ════════════════════════════════════════════════════════════════
    // CHART CONFIGURATION
    // ════════════════════════════════════════════════════════════════

    // Color palette for the 6 inter-switch links
    const LINK_COLORS = {
        's1 → s2': { line: '#818cf8', bg: 'rgba(129,140,248,0.15)' },
        's1 → s3': { line: '#a78bfa', bg: 'rgba(167,139,250,0.15)' },
        's2 → s1': { line: '#22d3ee', bg: 'rgba(34,211,238,0.15)' },
        's2 → s3': { line: '#34d399', bg: 'rgba(52,211,153,0.15)' },
        's3 → s1': { line: '#fbbf24', bg: 'rgba(251,191,36,0.15)' },
        's3 → s2': { line: '#fb7185', bg: 'rgba(251,113,133,0.15)' },
    };

    // Maximum data points shown on the X axis before scrolling
    const MAX_DATA_POINTS = 40;

    // Initialize Chart.js with dark theme
    const ctx = document.getElementById('utilizationChart').getContext('2d');
    const chart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: [],
            datasets: Object.entries(LINK_COLORS).map(([label, colors]) => ({
                label: label,
                data: [],
                borderColor: colors.line,
                backgroundColor: colors.bg,
                borderWidth: 2,
                fill: true,
                tension: 0.35,        // Smooth curves
                pointRadius: 0,       // Hide points for cleaner look
                pointHoverRadius: 5,
                pointHoverBackgroundColor: colors.line,
            })),
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            interaction: {
                mode: 'index',
                intersect: false,
            },
            plugins: {
                legend: {
                    position: 'top',
                    align: 'end',
                    labels: {
                        color: '#94a3b8',
                        font: { family: 'Inter', size: 12, weight: '500' },
                        usePointStyle: true,
                        pointStyle: 'circle',
                        padding: 20,
                    },
                },
                tooltip: {
                    backgroundColor: 'rgba(17, 24, 39, 0.95)',
                    borderColor: 'rgba(99, 102, 241, 0.3)',
                    borderWidth: 1,
                    titleColor: '#f1f5f9',
                    bodyColor: '#94a3b8',
                    titleFont: { family: 'Inter', weight: '600' },
                    bodyFont: { family: 'Inter' },
                    padding: 12,
                    cornerRadius: 8,
                    callbacks: {
                        label: function(context) {
                            return context.dataset.label + ': ' +
                                   formatBytes(context.parsed.y) + '/interval';
                        }
                    }
                },
            },
            scales: {
                x: {
                    grid: { color: 'rgba(99,102,241,0.06)', drawBorder: false },
                    ticks: { color: '#64748b', font: { family: 'Inter', size: 11 }, maxRotation: 0 },
                },
                y: {
                    beginAtZero: true,
                    grid: { color: 'rgba(99,102,241,0.06)', drawBorder: false },
                    ticks: {
                        color: '#64748b',
                        font: { family: 'Inter', size: 11 },
                        callback: function(value) { return formatBytes(value); }
                    },
                    title: {
                        display: true,
                        text: 'TX Bytes (delta)',
                        color: '#64748b',
                        font: { family: 'Inter', size: 12 },
                    },
                },
            },
            animation: {
                duration: 400,
                easing: 'easeOutQuart',
            },
        },
    });

    // ════════════════════════════════════════════════════════════════
    // UTILITY FUNCTIONS
    // ════════════════════════════════════════════════════════════════

    /**
     * Format raw byte counts into human-readable strings.
     * e.g., 1536 → "1.5 KB", 2097152 → "2.0 MB"
     */
    function formatBytes(bytes) {
        if (!bytes || bytes <= 0 || isNaN(bytes)) return '0 B';
        const units = ['B', 'KB', 'MB', 'GB'];
        const k = 1024;
        const i = Math.min(Math.max(0, Math.floor(Math.log(bytes) / Math.log(k))), units.length - 1);
        return (bytes / Math.pow(k, i)).toFixed(1) + ' ' + units[i];
    }

    /**
     * Format epoch timestamp to HH:MM:SS
     */
    function formatTime(epoch) {
        const d = new Date(epoch * 1000);
        return d.toLocaleTimeString('en-US', { hour12: false });
    }

    // ════════════════════════════════════════════════════════════════
    // STATS POLLING LOOP
    // ════════════════════════════════════════════════════════════════

    /**
     * Fetch /stats and update the chart + KPI cards + link grid.
     * Called every 3 seconds via setInterval.
     */
    async function pollStats() {
        try {
            const response = await fetch('/stats');
            const data = await response.json();

            // ── Update the time label on the chart ──
            const timeLabel = formatTime(data.timestamp);
            chart.data.labels.push(timeLabel);

            // Trim old data points to prevent memory bloat
            if (chart.data.labels.length > MAX_DATA_POINTS) {
                chart.data.labels.shift();
            }

            // ── Update each link's dataset ──
            let totalTxDelta = 0;
            let totalRxDelta = 0;
            let activeLinks = 0;

            const linkNames = Object.keys(LINK_COLORS);
            linkNames.forEach((linkName, idx) => {
                const linkData = data.links[linkName] || {};
                const txDelta = linkData.tx_bytes_delta || 0;
                const rxDelta = linkData.rx_bytes_delta || 0;

                chart.data.datasets[idx].data.push(txDelta);
                if (chart.data.datasets[idx].data.length > MAX_DATA_POINTS) {
                    chart.data.datasets[idx].data.shift();
                }

                totalTxDelta += txDelta;
                totalRxDelta += rxDelta;
                if (txDelta > 0 || rxDelta > 0) activeLinks++;
            });

            chart.update('none'); // 'none' = skip animation for smoother updates

            // ── Update KPI cards ──
            document.getElementById('kpi-tx').innerHTML =
                formatBytes(totalTxDelta) + '<span class="kpi-unit">/5s</span>';
            document.getElementById('kpi-rx').innerHTML =
                formatBytes(totalRxDelta) + '<span class="kpi-unit">/5s</span>';
            document.getElementById('kpi-links').textContent = activeLinks;
            document.getElementById('kpi-time').textContent = timeLabel;

            // ── Update per-link stats grid ──
            updateLinkGrid(data.links);

        } catch (err) {
            console.error('Failed to fetch stats:', err);
        }
    }

    /**
     * Rebuild the per-link stats cards below the chart.
     */
    function updateLinkGrid(links) {
        const grid = document.getElementById('linkStatsGrid');
        grid.innerHTML = '';

        Object.entries(LINK_COLORS).forEach(([linkName, colors]) => {
            const stats = links[linkName] || {};
            const card = document.createElement('div');
            card.className = 'link-stat-card';
            card.innerHTML = `
                <div class="link-name">
                    <span class="link-color-dot" style="background:${colors.line}"></span>
                    ${linkName}
                </div>
                <div class="link-metric">
                    <span class="link-metric-label">TX Delta</span>
                    <span class="link-metric-value" style="color:${colors.line}">${formatBytes(stats.tx_bytes_delta || 0)}</span>
                </div>
                <div class="link-metric">
                    <span class="link-metric-label">RX Delta</span>
                    <span class="link-metric-value">${formatBytes(stats.rx_bytes_delta || 0)}</span>
                </div>
                <div class="link-metric">
                    <span class="link-metric-label">TX Total</span>
                    <span class="link-metric-value">${formatBytes(stats.tx_bytes || 0)}</span>
                </div>
                <div class="link-metric">
                    <span class="link-metric-label">RX Total</span>
                    <span class="link-metric-value">${formatBytes(stats.rx_bytes || 0)}</span>
                </div>
            `;
            grid.appendChild(card);
        });
    }

    // ── Start polling ──
    pollStats();                    // Initial fetch immediately
    setInterval(pollStats, 3000);   // Then every 3 seconds
    </script>
</body>
</html>"""
    return Response(html, mimetype="text/html")


# ═══════════════════════════════════════════════════════════════════════
# MAIN — standalone runner
# ═══════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("=" * 60)
    print("  SDN Load Balancer Dashboard")
    print("  Open http://localhost:5000 in your browser")
    print("=" * 60)
    app.run(host="0.0.0.0", port=5000, debug=True)
