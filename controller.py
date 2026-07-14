#!/usr/bin/env python
"""
controller.py — Ryu SDN Controller with Load-Balanced Forwarding
================================================================

This Ryu application provides three core functions:

1.  L2 Learning Switch (baseline)
    - Learns MAC→port mappings from incoming packets
    - Forwards known destinations directly; floods unknowns

2.  Port Statistics Polling
    - Requests per-port stats from every connected switch every 5 seconds
    - Stores cumulative byte/packet counts AND computed utilization deltas
    - Exposes stats via a module-level dict for the Flask dashboard

3.  Load-Balanced Path Selection (choose_path)
    - When a new flow arrives (packet-in with unknown destination),
      the controller evaluates all available paths between the source
      and destination switches
    - Picks the path whose inter-switch links have the LOWEST recent
      byte count (least congested)
    - Installs OpenFlow flow rules along the entire chosen path

Topology assumed (must match topology.py):
    s1 port3 ↔ s2 port3
    s1 port4 ↔ s3 port3
    s2 port4 ↔ s3 port4

    Host ports:
    s1: port1=h1(00:00:00:00:00:01), port2=h2(00:00:00:00:00:02)
    s2: port1=h3(00:00:00:00:00:03), port2=h4(00:00:00:00:00:04)
    s3: port1=h5(00:00:00:00:00:05), port2=h6(00:00:00:00:00:06)

Usage:
    ryu-manager controller.py --ofp-tcp-listen-port 6633
"""

import json
import os
import time
from collections import defaultdict

from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import CONFIG_DISPATCHER, MAIN_DISPATCHER, set_ev_cls
from ryu.ofproto import ofproto_v1_3
from ryu.lib.packet import packet, ethernet, ether_types
from ryu.lib import hub

# ═══════════════════════════════════════════════════════════════════════
# GLOBAL STATE
# ═══════════════════════════════════════════════════════════════════════

# Path to the shared stats file that the Flask dashboard reads.
# Both processes (Ryu controller + Flask) access this file.
STATS_FILE = "/tmp/sdn_stats.json"

# port_stats[dpid][(port_no)] = {
#     "tx_bytes": <int>,       ← cumulative transmitted bytes
#     "rx_bytes": <int>,       ← cumulative received bytes
#     "tx_packets": <int>,     ← cumulative transmitted packets
#     "rx_packets": <int>,     ← cumulative received packets
#     "tx_bytes_delta": <int>, ← bytes transmitted since last poll
#     "rx_bytes_delta": <int>, ← bytes received since last poll
#     "timestamp": <float>,    ← epoch time of last update
# }
port_stats = defaultdict(dict)

# Previous snapshot for delta calculation
_prev_stats = defaultdict(dict)


# ═══════════════════════════════════════════════════════════════════════
# TOPOLOGY KNOWLEDGE (hard-coded to match topology.py)
# ═══════════════════════════════════════════════════════════════════════

# Mapping: MAC address → (switch dpid, port number)
# This tells us where each host is physically attached.
MAC_TO_LOCATION = {
    "00:00:00:00:00:01": (1, 1),  # h1 on s1 port 1
    "00:00:00:00:00:02": (1, 2),  # h2 on s1 port 2
    "00:00:00:00:00:03": (2, 1),  # h3 on s2 port 1
    "00:00:00:00:00:04": (2, 2),  # h4 on s2 port 2
    "00:00:00:00:00:05": (3, 1),  # h5 on s3 port 1
    "00:00:00:00:00:06": (3, 2),  # h6 on s3 port 2
}

# Inter-switch links: maps (switch_dpid, port) → (remote_dpid, remote_port)
# This encodes the physical cabling between switches.
SWITCH_LINKS = {
    (1, 3): (2, 3),  # s1 port 3 ↔ s2 port 3
    (2, 3): (1, 3),
    (1, 4): (3, 3),  # s1 port 4 ↔ s3 port 3
    (3, 3): (1, 4),
    (2, 4): (3, 4),  # s2 port 4 ↔ s3 port 4
    (3, 4): (2, 4),
}

# All pre-computed paths between every pair of switches.
# Each path is a list of (dpid, in_port, out_port) tuples describing
# how a packet traverses each switch along the route.
#
# FORMAT:  PATHS[(src_dpid, dst_dpid)] = [
#     [ (dpid, in_port, out_port), ... ],   ← path option A
#     [ (dpid, in_port, out_port), ... ],   ← path option B
# ]
#
# "in_port" is where the packet enters the switch,
# "out_port" is where it exits toward the next hop.
# For the first switch, in_port will be filled dynamically (host port).
# For the last switch, out_port will be filled dynamically (host port).
#
# We use None as a placeholder for ports that depend on the actual
# source/destination host (filled in at runtime by choose_path).

PATHS = {
    # ── s1 → s2: two paths ──
    (1, 2): [
        # Direct:  s1 → s2
        [(1, None, 3), (2, 3, None)],
        # Indirect: s1 → s3 → s2
        [(1, None, 4), (3, 3, 4), (2, 4, None)],
    ],
    # ── s1 → s3: two paths ──
    (1, 3): [
        # Direct:  s1 → s3
        [(1, None, 4), (3, 3, None)],
        # Indirect: s1 → s2 → s3
        [(1, None, 3), (2, 3, 4), (3, 4, None)],
    ],
    # ── s2 → s1: two paths ──
    (2, 1): [
        # Direct:  s2 → s1
        [(2, None, 3), (1, 3, None)],
        # Indirect: s2 → s3 → s1
        [(2, None, 4), (3, 4, 3), (1, 4, None)],
    ],
    # ── s2 → s3: two paths ──
    (2, 3): [
        # Direct:  s2 → s3
        [(2, None, 4), (3, 4, None)],
        # Indirect: s2 → s1 → s3
        [(2, None, 3), (1, 3, 4), (3, 3, None)],
    ],
    # ── s3 → s1: two paths ──
    (3, 1): [
        # Direct:  s3 → s1
        [(3, None, 3), (1, 4, None)],
        # Indirect: s3 → s2 → s1
        [(3, None, 4), (2, 4, 3), (1, 3, None)],
    ],
    # ── s3 → s2: two paths ──
    (3, 2): [
        # Direct:  s3 → s2
        [(3, None, 4), (2, 4, None)],
        # Indirect: s3 → s1 → s2
        [(3, None, 3), (1, 4, 3), (2, 3, None)],
    ],
}


class LoadBalanceController(app_manager.RyuApp):
    """
    Ryu application combining L2 learning, port-stats polling,
    and load-balanced path selection across a triangle topology.
    """

    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # mac_to_port[dpid][mac] = port_no
        # Standard L2 learning table: remembers which port a MAC was
        # last seen on, per switch.
        self.mac_to_port = defaultdict(dict)

        # Reference to connected datapaths (switches) for stats requests.
        # datapaths[dpid] = datapath object
        self.datapaths = {}

        # Launch the stats-polling loop as a green thread.
        # hub.spawn runs the function in a cooperative coroutine so it
        # doesn't block the main event loop.
        self.monitor_thread = hub.spawn(self._stats_polling_loop)

        self.logger.info("LoadBalanceController initialized")

    # ═══════════════════════════════════════════════════════════════════
    # 1. SWITCH SETUP — install table-miss flow entry
    # ═══════════════════════════════════════════════════════════════════

    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        """
        Called when a switch first connects and completes the handshake.

        We install a low-priority "table-miss" flow entry that sends
        any unmatched packet to the controller (OFPP_CONTROLLER).
        This is essential for the learning switch to receive the first
        packet of every new flow.
        """
        datapath = ev.msg.datapath
        dpid = datapath.id
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        # Save the datapath reference so we can send stats requests later
        self.datapaths[dpid] = datapath
        self.logger.info("Switch s%s connected (dpid=%s)", dpid, dpid)

        # Table-miss entry: match everything, send to controller
        match = parser.OFPMatch()
        actions = [parser.OFPActionOutput(
            ofproto.OFPP_CONTROLLER,
            ofproto.OFPCML_NO_BUFFER,  # Send the full packet, not just a buffer ID
        )]
        self._add_flow(datapath, priority=0, match=match, actions=actions)

    # ═══════════════════════════════════════════════════════════════════
    # 2. PORT STATISTICS POLLING
    # ═══════════════════════════════════════════════════════════════════

    def _stats_polling_loop(self):
        """
        Background loop that requests port statistics from every
        connected switch every 5 seconds.

        Why 5 seconds?
        - Frequent enough to detect congestion shifts promptly
        - Infrequent enough to avoid overwhelming the control channel
        - A practical default for demonstrations; tune for production

        The loop runs indefinitely via hub.sleep (cooperative yield).
        """
        while True:
            for dpid, datapath in self.datapaths.items():
                self._request_port_stats(datapath)
            # Yield control for 5 seconds (non-blocking sleep)
            hub.sleep(5)

    def _request_port_stats(self, datapath):
        """
        Send an OFPPortStatsRequest to the given switch.

        We request stats for ALL ports (OFPP_ANY). The reply will
        arrive asynchronously and be handled by _port_stats_reply_handler.
        """
        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

        req = parser.OFPPortStatsRequest(
            datapath,
            flags=0,
            port_no=ofproto.OFPP_ANY,  # Request stats for every port
        )
        datapath.send_msg(req)
        self.logger.debug("Requested port stats from s%s", datapath.id)

    @set_ev_cls(ofp_event.EventOFPPortStatsReply, MAIN_DISPATCHER)
    def _port_stats_reply_handler(self, ev):
        """
        Handle the port statistics reply from a switch.

        For each port, we:
        1. Store the raw cumulative counters (tx/rx bytes and packets)
        2. Compute deltas since the last poll for utilization tracking
        3. Timestamp the measurement for the dashboard

        The deltas are what choose_path() uses to judge congestion:
        a high delta means the link was busy during the last interval.
        """
        dpid = ev.msg.datapath.id
        now = time.time()

        for stat in ev.msg.body:
            port_no = stat.port_no

            # Skip the LOCAL port (controller connection), it's not a data port
            if port_no >= 0xfffffffe:
                continue

            # ── Compute deltas from previous poll ──
            prev = _prev_stats[dpid].get(port_no, {})
            prev_tx = prev.get("tx_bytes", 0)
            prev_rx = prev.get("rx_bytes", 0)

            tx_delta = stat.tx_bytes - prev_tx if prev_tx else 0
            rx_delta = stat.rx_bytes - prev_rx if prev_rx else 0

            # ── Store current stats in the global dict ──
            port_stats[dpid][port_no] = {
                "tx_bytes": stat.tx_bytes,
                "rx_bytes": stat.rx_bytes,
                "tx_packets": stat.tx_packets,
                "rx_packets": stat.rx_packets,
                "tx_bytes_delta": tx_delta,
                "rx_bytes_delta": rx_delta,
                "timestamp": now,
            }

            # ── Save snapshot for next delta calculation ──
            _prev_stats[dpid][port_no] = {
                "tx_bytes": stat.tx_bytes,
                "rx_bytes": stat.rx_bytes,
            }

        self.logger.debug(
            "Updated port stats for s%s: %d ports",
            dpid,
            len(ev.msg.body),
        )

        # ── Write stats to shared JSON file for the dashboard ──
        self._write_stats_to_file()

    # ═══════════════════════════════════════════════════════════════════
    # 3. PACKET-IN HANDLER (L2 Learning + Load-Balanced Forwarding)
    # ═══════════════════════════════════════════════════════════════════

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def _packet_in_handler(self, ev):
        """
        Called whenever a switch forwards a packet to the controller
        (i.e., no flow rule matched, so the table-miss entry triggered).

        Logic:
        1. Parse the Ethernet header to get src/dst MAC
        2. Learn the source MAC → ingress port mapping
        3. If destination is known AND both hosts are on known switches:
              → Use choose_path() for inter-switch load-balanced routing
              → Install flow rules along the chosen path
        4. If destination is on the SAME switch:
              → Forward directly to the known port
        5. Otherwise:
              → Flood the packet to discover the destination
        """
        msg = ev.msg
        datapath = msg.datapath
        dpid = datapath.id
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        in_port = msg.match["in_port"]

        # Parse the packet to get Ethernet header
        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocol(ethernet.ethernet)

        if eth is None:
            return

        # Ignore LLDP packets (used for topology discovery, not data)
        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            return

        src_mac = eth.src
        dst_mac = eth.dst

        self.logger.info(
            "Packet-in: s%s port%s  %s → %s",
            dpid, in_port, src_mac, dst_mac,
        )

        # ── Step 2: Learn source MAC ──
        self.mac_to_port[dpid][src_mac] = in_port

        # ── Step 3/4/5: Determine output ──

        # Check if both src and dst are known hosts with fixed locations
        src_location = MAC_TO_LOCATION.get(src_mac)
        dst_location = MAC_TO_LOCATION.get(dst_mac)

        if dst_location is not None and src_location is not None:
            dst_dpid, dst_port = dst_location
            src_dpid, src_port = src_location

            if src_dpid == dpid and dst_dpid == dpid:
                # ── Same switch: forward directly ──
                out_port = dst_port
                actions = [parser.OFPActionOutput(out_port)]
                match = parser.OFPMatch(
                    in_port=in_port,
                    eth_dst=dst_mac,
                    eth_src=src_mac,
                )
                self._add_flow(datapath, priority=10, match=match, actions=actions)
                self._send_packet_out(msg, actions)
                return

            elif src_dpid != dst_dpid:
                # ── Different switches: use load-balanced path ──
                self._install_load_balanced_path(
                    src_mac, dst_mac,
                    src_dpid, src_port,
                    dst_dpid, dst_port,
                    msg,
                )
                return

        # ── Fallback: destination unknown → flood ──
        if dst_mac in self.mac_to_port.get(dpid, {}):
            out_port = self.mac_to_port[dpid][dst_mac]
        else:
            out_port = ofproto.OFPP_FLOOD

        actions = [parser.OFPActionOutput(out_port)]

        # Only install a flow if we're not flooding
        if out_port != ofproto.OFPP_FLOOD:
            match = parser.OFPMatch(in_port=in_port, eth_dst=dst_mac)
            self._add_flow(datapath, priority=5, match=match, actions=actions)

        self._send_packet_out(msg, actions)

    # ═══════════════════════════════════════════════════════════════════
    # 4. LOAD-BALANCED PATH SELECTION — choose_path()
    # ═══════════════════════════════════════════════════════════════════

    def choose_path(self, src_dpid, dst_dpid):
        """
        Dynamically select the best path between two switches based on
        current link utilization.

        ┌─────────────────────────────────────────────────────────────┐
        │  ALGORITHM OVERVIEW                                         │
        │                                                             │
        │  1. Look up all pre-computed paths from src_dpid to dst_dpid│
        │  2. For each candidate path, compute a "congestion score":  │
        │     → Sum the tx_bytes_delta of every inter-switch link     │
        │       along that path                                       │
        │     → tx_bytes_delta = bytes transmitted in the last 5s     │
        │  3. Pick the path with the LOWEST congestion score          │
        │     → This routes traffic through the least-busy links      │
        │  4. On tie (or no stats yet), pick the first path           │
        │     (i.e., the direct/shorter path)                         │
        └─────────────────────────────────────────────────────────────┘

        Why tx_bytes_delta instead of cumulative bytes?
        ─────────────────────────────────────────────────
        Cumulative counters grow forever and don't reflect CURRENT load.
        The delta (bytes in the last polling interval) captures recent
        traffic patterns, making the decision responsive to changing
        conditions.

        Why sum across all links in a path?
        ──────────────────────────────────────
        A path is only as good as its most congested link, but summing
        gives us an overall picture. A more sophisticated approach would
        use max() (bottleneck metric), but sum works well for this
        topology where paths differ by 1-2 hops.

        Parameters
        ----------
        src_dpid : int
            Datapath ID of the source switch
        dst_dpid : int
            Datapath ID of the destination switch

        Returns
        -------
        list of (dpid, in_port, out_port) tuples
            The chosen path, with None placeholders for host-facing ports
        """
        # Get all candidate paths between these two switches
        candidates = PATHS.get((src_dpid, dst_dpid), [])

        if not candidates:
            self.logger.warning(
                "No paths found from s%s to s%s!", src_dpid, dst_dpid
            )
            return []

        best_path = None
        best_score = float("inf")  # Lower is better

        self.logger.info(
            "┌── choose_path: evaluating %d paths from s%s → s%s",
            len(candidates), src_dpid, dst_dpid,
        )

        for i, path in enumerate(candidates):
            # ── Compute congestion score for this path ──
            # We examine each hop along the path and look at the
            # tx_bytes_delta of the outgoing port on each switch.
            congestion_score = 0

            for dpid, _in_port, out_port in path:
                # Only score inter-switch links (out_port is not None)
                # Host-facing ports (None) are endpoints, not bottlenecks
                if out_port is not None:
                    stats = port_stats.get(dpid, {}).get(out_port, {})
                    # tx_bytes_delta: how many bytes were sent out this
                    # port in the last polling interval (5 seconds)
                    delta = stats.get("tx_bytes_delta", 0)
                    congestion_score += delta

            self.logger.info(
                "│   Path %d: %s  →  congestion_score = %d bytes",
                i,
                " → ".join(f"s{d}" for d, _, _ in path),
                congestion_score,
            )

            # ── Pick the path with the lowest score ──
            if congestion_score < best_score:
                best_score = congestion_score
                best_path = path

        self.logger.info(
            "└── Selected: %s (score=%d)",
            " → ".join(f"s{d}" for d, _, _ in best_path),
            best_score,
        )

        return best_path

    def _install_load_balanced_path(
        self, src_mac, dst_mac,
        src_dpid, src_port,
        dst_dpid, dst_port,
        original_msg,
    ):
        """
        Choose the best path and install flow rules on every switch
        along that path.

        For each switch in the path:
        - Match on (eth_src, eth_dst)
        - Action: output to the appropriate port (next hop or host)

        Also sends the original packet out along the chosen path so the
        first packet isn't dropped while flow rules are being installed.
        """
        path = self.choose_path(src_dpid, dst_dpid)
        if not path:
            return

        self.logger.info(
            "Installing flow rules for %s → %s along path: %s",
            src_mac, dst_mac,
            " → ".join(f"s{d}" for d, _, _ in path),
        )

        first_out_port = None  # Track the output port on the first switch

        for idx, (dpid, in_port, out_port) in enumerate(path):
            datapath = self.datapaths.get(dpid)
            if datapath is None:
                self.logger.error("Datapath s%s not connected!", dpid)
                continue

            parser = datapath.ofproto_parser

            # ── Fill in the None placeholders ──
            # First switch: in_port = the host port of the source
            if idx == 0:
                actual_in_port = src_port
            else:
                actual_in_port = in_port

            # Last switch: out_port = the host port of the destination
            if idx == len(path) - 1:
                actual_out_port = dst_port
            else:
                actual_out_port = out_port

            if idx == 0:
                first_out_port = actual_out_port

            # ── Create match and action ──
            match = parser.OFPMatch(
                eth_src=src_mac,
                eth_dst=dst_mac,
            )
            actions = [parser.OFPActionOutput(actual_out_port)]

            # Install with a moderate priority and an idle timeout
            # so stale rules get cleaned up automatically
            self._add_flow(
                datapath,
                priority=20,
                match=match,
                actions=actions,
                idle_timeout=30,  # Remove rule after 30s of inactivity
            )

            self.logger.info(
                "  s%s: in_port=%s → out_port=%s",
                dpid, actual_in_port, actual_out_port,
            )

        # ── Send the original packet out on the first switch ──
        # This ensures the first packet isn't dropped while the flow
        # rules propagate to the other switches.
        if first_out_port is not None:
            parser = original_msg.datapath.ofproto_parser
            actions = [parser.OFPActionOutput(first_out_port)]
            self._send_packet_out(original_msg, actions)

    def _write_stats_to_file(self):
        """
        Serialize the current port_stats to a JSON file so the Flask
        dashboard (running in a separate process) can read it.

        We write to a temp file first, then rename, to avoid the
        dashboard reading a half-written file.
        """
        try:
            # Convert defaultdict keys to strings for JSON serialization
            data = {}
            for dpid, ports in port_stats.items():
                data[str(dpid)] = {}
                for port_no, stats in ports.items():
                    data[str(dpid)][str(port_no)] = stats

            tmp_file = STATS_FILE + ".tmp"
            with open(tmp_file, "w") as f:
                json.dump(data, f)
            os.replace(tmp_file, STATS_FILE)
        except Exception as e:
            self.logger.error("Failed to write stats file: %s", e)

    # ═══════════════════════════════════════════════════════════════════
    # UTILITY METHODS
    # ═══════════════════════════════════════════════════════════════════

    def _add_flow(self, datapath, priority, match, actions,
                  idle_timeout=0, hard_timeout=0):
        """
        Helper to install a flow entry on a switch.

        Parameters
        ----------
        datapath : ryu.controller.controller.Datapath
            The switch to install the flow on
        priority : int
            Flow priority (higher = matched first)
        match : OFPMatch
            The match criteria
        actions : list
            The actions to apply to matching packets
        idle_timeout : int
            Seconds of inactivity before the rule is removed (0 = never)
        hard_timeout : int
            Seconds before the rule is forcibly removed (0 = never)
        """
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        # Wrap actions in an "apply-actions" instruction
        instructions = [
            parser.OFPInstructionActions(
                ofproto.OFPIT_APPLY_ACTIONS,
                actions,
            )
        ]

        flow_mod = parser.OFPFlowMod(
            datapath=datapath,
            priority=priority,
            match=match,
            instructions=instructions,
            idle_timeout=idle_timeout,
            hard_timeout=hard_timeout,
        )
        datapath.send_msg(flow_mod)

    def _send_packet_out(self, msg, actions):
        """
        Send the buffered packet out through the specified actions.

        If the switch buffered the packet (buffer_id != NO_BUFFER),
        we reference the buffer. Otherwise, we include the raw packet
        data in the PacketOut message.
        """
        datapath = msg.datapath
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        in_port = msg.match["in_port"]

        if msg.buffer_id != ofproto.OFP_NO_BUFFER:
            # Switch has the packet buffered; reference it by ID
            out = parser.OFPPacketOut(
                datapath=datapath,
                buffer_id=msg.buffer_id,
                in_port=in_port,
                actions=actions,
            )
        else:
            # No buffer; include the raw packet data
            out = parser.OFPPacketOut(
                datapath=datapath,
                buffer_id=ofproto.OFP_NO_BUFFER,
                in_port=in_port,
                actions=actions,
                data=msg.data,
            )

        datapath.send_msg(out)
