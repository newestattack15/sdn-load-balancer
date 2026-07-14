#!/usr/bin/env python
"""
topology.py — Custom Mininet Topology for SDN Load-Balancing Demo
=================================================================

Topology layout (triangle mesh of switches):

        h1  h2              h5  h6
         \  /                \  /
          s1 ──────────────── s3
           \                 /
            \               /
             \             /
              \           /
               \         /
                s2──────┘
               /  \
             h3    h4

Three switches form a triangle:
  • s1 ↔ s2  (link)
  • s2 ↔ s3  (link)
  • s1 ↔ s3  (link)

This gives TWO paths between any non-adjacent pair of switches:
  e.g. h1 → s1 → s3 → h5    (direct path)
       h1 → s1 → s2 → s3 → h5  (indirect path via s2)

Hosts:
  h1, h2 → connected to s1
  h3, h4 → connected to s2
  h5, h6 → connected to s3

Port assignments (deterministic, referenced by the controller):
  s1:  port 1 = h1,  port 2 = h2,  port 3 = s2,  port 4 = s3
  s2:  port 1 = h3,  port 2 = h4,  port 3 = s1,  port 4 = s3
  s3:  port 1 = h5,  port 2 = h6,  port 3 = s1,  port 4 = s2

Usage:
  sudo mn --custom topology.py --topo sdnlb --controller=remote,ip=127.0.0.1,port=6633
  — OR —
  sudo python topology.py   (runs directly with the RemoteController)
"""

from mininet.topo import Topo
from mininet.net import Mininet
from mininet.node import OVSSwitch, RemoteController
from mininet.cli import CLI
from mininet.log import setLogLevel, info
from mininet.link import TCLink


class SDNLoadBalanceTopo(Topo):
    """
    A 3-switch triangle topology with 6 hosts.

    The triangle of switches ensures there are always at least two
    disjoint paths between hosts on different switches, which is the
    prerequisite for any load-balancing strategy to be meaningful.
    """

    def build(self):
        # ── Step 1: Create switches (OpenFlow 1.3) ──────────────────────
        # We set protocols='OpenFlow13' so that the switches negotiate
        # OpenFlow 1.3 with the Ryu controller.
        info("*** Creating switches\n")
        s1 = self.addSwitch("s1", protocols="OpenFlow13")
        s2 = self.addSwitch("s2", protocols="OpenFlow13")
        s3 = self.addSwitch("s3", protocols="OpenFlow13")

        # ── Step 2: Create hosts ────────────────────────────────────────
        # Each host pair is assigned to one switch for a clean topology.
        info("*** Creating hosts\n")
        h1 = self.addHost("h1", ip="10.0.0.1/24", mac="00:00:00:00:00:01")
        h2 = self.addHost("h2", ip="10.0.0.2/24", mac="00:00:00:00:00:02")
        h3 = self.addHost("h3", ip="10.0.0.3/24", mac="00:00:00:00:00:03")
        h4 = self.addHost("h4", ip="10.0.0.4/24", mac="00:00:00:00:00:04")
        h5 = self.addHost("h5", ip="10.0.0.5/24", mac="00:00:00:00:00:05")
        h6 = self.addHost("h6", ip="10.0.0.6/24", mac="00:00:00:00:00:06")

        # ── Step 3: Connect hosts to their switches ─────────────────────
        # These links determine host-facing port numbers (ports 1 & 2).
        # The order matters: the first addLink for a switch gets port 1,
        # the second gets port 2, etc.
        info("*** Creating host-switch links\n")
        self.addLink(h1, s1)  # s1 port 1
        self.addLink(h2, s1)  # s1 port 2

        self.addLink(h3, s2)  # s2 port 1
        self.addLink(h4, s2)  # s2 port 2

        self.addLink(h5, s3)  # s3 port 1
        self.addLink(h6, s3)  # s3 port 2

        # ── Step 4: Connect switches in a triangle ──────────────────────
        # These inter-switch links use TCLink so we can optionally set
        # bandwidth/delay constraints for more realistic simulations.
        #
        # Link bandwidth is set to 10 Mbps to make congestion visible
        # quickly during iperf tests.
        info("*** Creating inter-switch links (triangle)\n")
        self.addLink(s1, s2, bw=10)  # s1 port 3  ↔  s2 port 3
        self.addLink(s1, s3, bw=10)  # s1 port 4  ↔  s3 port 3
        self.addLink(s2, s3, bw=10)  # s2 port 4  ↔  s3 port 4


# Register the topology so Mininet's --topo flag can find it.
topos = {"sdnlb": SDNLoadBalanceTopo}


def run():
    """Standalone runner: starts the topology with a remote controller."""
    setLogLevel("info")

    topo = SDNLoadBalanceTopo()
    net = Mininet(
        topo=topo,
        switch=OVSSwitch,
        controller=None,   # We add our own remote controller below
        link=TCLink,        # Use TCLink so BW limits are enforced
        autoSetMacs=False,  # We set MACs explicitly above
    )

    # Point to the Ryu controller running on localhost:6633.
    info("*** Adding remote controller (127.0.0.1:6633)\n")
    net.addController(
        "c0",
        controller=RemoteController,
        ip="127.0.0.1",
        port=6633,
    )

    info("*** Starting network\n")
    net.start()

    # Print useful connection info
    info("\n*** Topology is up! Port assignments:\n")
    info("    s1: port1=h1, port2=h2, port3→s2, port4→s3\n")
    info("    s2: port1=h3, port2=h4, port3→s1, port4→s3\n")
    info("    s3: port1=h5, port2=h6, port3→s1, port4→s2\n")
    info("\n*** Entering CLI (type 'exit' to quit)\n")

    CLI(net)

    info("*** Stopping network\n")
    net.stop()


if __name__ == "__main__":
    run()
