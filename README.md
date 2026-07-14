# SDN Load Balancer with Mininet + Ryu

A software-defined networking project that demonstrates **dynamic load-balanced forwarding** across a multi-path topology. A Ryu controller monitors link utilization in real time and routes new flows through the least congested path.

![Python](https://img.shields.io/badge/Python-3.8+-3776AB?style=flat&logo=python&logoColor=white)
![Ryu](https://img.shields.io/badge/Ryu-SDN_Controller-FF6B35?style=flat)
![Mininet](https://img.shields.io/badge/Mininet-Network_Emulator-00B4D8?style=flat)
![OpenFlow](https://img.shields.io/badge/OpenFlow-1.3-10B981?style=flat)

### Live Dashboard

![SDN Load Balancer Dashboard — Live Charts](screenshot1.png)

![SDN Load Balancer Dashboard — Per-Link Stats](screenshot2.png)

*Real-time link utilization monitoring with per-link statistics across the triangle topology*

---

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│                    Control Plane                             │
│                                                              │
│   ┌──────────────┐         ┌──────────────────────┐         │
│   │ Ryu Controller│ ◄──────► Flask Dashboard       │         │
│   │ (controller.py)│        │ (dashboard.py)        │         │
│   │               │        │  • /stats JSON API    │         │
│   │ • L2 learning │        │  • Chart.js live UI   │         │
│   │ • Stats poll  │        └──────────────────────┘         │
│   │ • choose_path │                                          │
│   └──────┬───────┘                                          │
│          │ OpenFlow 1.3                                      │
├──────────┼──────────────────────────────────────────────────┤
│          │          Data Plane (Mininet)                      │
│          ▼                                                   │
│   h1  h2          h5  h6                                     │
│    \  /            \  /                                      │
│     s1 ──────────── s3                                       │
│      \             /                                         │
│       \           /                                          │
│        s2────────┘                                           │
│       /  \                                                   │
│     h3    h4                                                 │
│                                                              │
│   Triangle topology: every switch-pair has 2 paths           │
└─────────────────────────────────────────────────────────────┘
```

### Port Assignments

| Switch | Port 1 | Port 2 | Port 3 | Port 4 |
|--------|--------|--------|--------|--------|
| **s1** | h1     | h2     | → s2   | → s3   |
| **s2** | h3     | h4     | → s1   | → s3   |
| **s3** | h5     | h6     | → s1   | → s2   |

---

## Prerequisites

This project runs on **Linux** (Mininet requires a Linux kernel for network namespaces).

### Install Mininet

```bash
# Ubuntu/Debian
sudo apt-get install mininet

# Or install from source for the latest version
git clone https://github.com/mininet/mininet.git
cd mininet
sudo ./util/install.sh -a
```

### Install Ryu

```bash
pip install ryu
```

### Install Flask

```bash
pip install flask
```

### Verify Installation

```bash
# Check Mininet
sudo mn --version

# Check Ryu
ryu-manager --version

# Check Python packages
python -c "import ryu; import flask; print('All imports OK')"
```

---

## Quick Start

You need **3 terminal windows** (all commands run on the same Linux machine).

### Terminal 1 — Start the Ryu Controller

```bash
cd /path/to/sdn-load-balancer
ryu-manager controller.py --ofp-tcp-listen-port 6633 --verbose
```

The controller will wait for switches to connect. You should see:
```
LoadBalanceController initialized
```

### Terminal 2 — Start the Mininet Topology

```bash
cd /path/to/sdn-load-balancer
sudo python topology.py
```

Or use the Mininet CLI directly:
```bash
sudo mn --custom topology.py --topo sdnlb --controller=remote,ip=127.0.0.1,port=6633 --link tc
```

Once the topology starts, the Ryu controller should log:
```
Switch s1 connected (dpid=1)
Switch s2 connected (dpid=2)
Switch s3 connected (dpid=3)
```

### Terminal 3 — Start the Flask Dashboard

```bash
cd /path/to/sdn-load-balancer
python dashboard.py
```

Open **http://localhost:5000** in your browser to see the live dashboard.

---

## Generating Test Traffic

From the Mininet CLI (Terminal 2), use these commands to generate traffic and observe load balancing:

### Basic Connectivity Test

```bash
# Ping all hosts to populate MAC tables
mininet> pingall
```

### iperf Between Hosts on Different Switches

```bash
# Start an iperf server on h5 (on switch s3)
mininet> h5 iperf -s &

# Send TCP traffic from h1 (on switch s1) to h5
mininet> h1 iperf -c 10.0.0.5 -t 30

# While that's running, start ANOTHER flow:
# Start an iperf server on h6
mininet> h6 iperf -s &

# Send traffic from h2 to h6
mininet> h2 iperf -c 10.0.0.6 -t 30
```

### Watch Load Balancing in Action

1. Start one iperf flow: `h1 → h5`
2. Watch the dashboard — traffic flows through one path (e.g., s1 → s3 direct)
3. Start a second iperf flow: `h2 → h6`
4. The controller should route the second flow through the **alternate path** (s1 → s2 → s3) because the direct path is now congested
5. Check the Ryu controller logs for `choose_path` decisions:

```
┌── choose_path: evaluating 2 paths from s1 → s3
│   Path 0: s1 → s3  →  congestion_score = 1250000 bytes
│   Path 1: s1 → s2 → s3  →  congestion_score = 0 bytes
└── Selected: s1 → s2 → s3 (score=0)
```

### UDP Traffic (Higher Throughput)

```bash
# UDP floods are useful for saturating links quickly
mininet> h1 iperf -c 10.0.0.5 -u -b 8M -t 30
mininet> h2 iperf -c 10.0.0.6 -u -b 8M -t 30
```

---

## How the Load-Balancing Works

### The Decision Algorithm (`choose_path`)

The controller maintains a **congestion score** for each candidate path:

```
congestion_score(path) = Σ tx_bytes_delta(link)  for each inter-switch link in path
```

Where:
- **`tx_bytes_delta`** = bytes transmitted on that port during the last 5-second polling interval
- The sum runs over all inter-switch hops (not host-facing ports)

**Path selection**: The path with the **lowest** congestion score wins.

### Step-by-Step Flow

```
1. Packet arrives at switch s1 (table-miss → controller)
2. Controller sees: src=h1 (on s1), dst=h5 (on s3)
3. Looks up all paths from s1→s3:
   • Path A: s1 → s3 (direct, 1 inter-switch hop)
   • Path B: s1 → s2 → s3 (indirect, 2 inter-switch hops)
4. For Path A, checks: tx_bytes_delta on s1:port4
5. For Path B, checks: tx_bytes_delta on s1:port3 + s2:port4
6. Picks whichever path has the lower total
7. Installs flow rules on EVERY switch along the chosen path
8. Sends the original packet out immediately (no drop)
```

### Why Deltas Instead of Cumulative Counts?

Cumulative byte counters grow monotonically and reflect all-time usage, not current load. By computing the **delta** (difference between consecutive polls), we capture the **recent** traffic pattern, which is what matters for routing decisions.

### Idle Timeout

Flow rules are installed with an **idle_timeout of 30 seconds**. If no matching packet traverses the switch for 30s, the rule is automatically removed. This ensures:
- Stale rules don't accumulate in switch flow tables
- New flows trigger fresh `choose_path` decisions
- The controller continuously adapts to changing traffic

---

## API Reference

### `GET /stats`

Returns current port statistics as JSON.

**Response:**
```json
{
  "timestamp": 1720900000.0,
  "switches": {
    "1": {
      "1": {
        "tx_bytes": 12345,
        "rx_bytes": 54321,
        "tx_packets": 100,
        "rx_packets": 200,
        "tx_bytes_delta": 1234,
        "rx_bytes_delta": 5432,
        "timestamp": 1720900000.0
      }
    }
  },
  "links": {
    "s1 → s2": {
      "tx_bytes_delta": 1234,
      "rx_bytes_delta": 5432,
      "tx_bytes": 12345,
      "rx_bytes": 54321
    }
  }
}
```

### `GET /`

Serves the live HTML dashboard with auto-updating charts.

---

## Project Structure

```
sdn-load-balancer/
├── topology.py      # Mininet topology (3 switches, 6 hosts, triangle mesh)
├── controller.py    # Ryu controller (L2 learning + stats + load balancing)
├── dashboard.py     # Flask dashboard (REST API + Chart.js UI)
└── README.md        # This file
```

---

## Troubleshooting

| Issue | Solution |
|-------|---------|
| `Error: could not connect to controller` | Start Ryu first, then Mininet |
| `pingall` shows packet loss | Wait 5-10 seconds for MAC learning, then retry |
| Dashboard shows empty charts | Ensure controller is running and switches are connected |
| `Permission denied` on Mininet | Use `sudo` — Mininet needs root for network namespaces |
| Port stats all zeros | Generate some traffic first (`pingall` or `iperf`) |
| `ImportError: controller` in dashboard | Run dashboard from the same directory as controller.py |

---

## License

This project is provided as-is for educational and demonstration purposes.
