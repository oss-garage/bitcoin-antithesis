#!/usr/bin/env python3
"""node1 never holds more than 11 automatic outbound connections.

Every automatic outbound connection (full-relay, block-relay-only, feeler,
addr-fetch) holds a grant of node1's outbound semaphore, which has 8 + 2 + 1 =
11 slots. A v1 retry of a v2 connection takes over the old connection's grant
rather than drawing a new one. So whatever node1's threads, the proxy and the
faults do to the outbound connections, getpeerinfo never lists more than 11 of
them. Manual (addnode) and private-broadcast connections have semaphores of
their own and don't count.

This samples getpeerinfo for a while, during the other drivers and faults.
"""

import time

from antithesis.assertions import always, sometimes

import client
from test_framework.authproxy import AuthServiceProxy

MAX_AUTOMATIC_OUTBOUND = 8 + 2 + 1
AUTOMATIC_OUTBOUND_TYPES = ["outbound-full-relay", "block-relay-only", "feeler", "addr-fetch"]
SAMPLE_SECS = 60.0
POLL_INTERVAL = 0.5


def getpeerinfo():
    """node1's peers, or None if it didn't answer."""
    try:
        return AuthServiceProxy(client.NODE_RPC_URL).getpeerinfo()
    except Exception:  # node1 restarting, partitioned, RPC in warmup, ...
        return None


def main():
    deadline = time.monotonic() + SAMPLE_SECS
    while time.monotonic() < deadline:
        peers = getpeerinfo()
        if peers is not None:
            types = [peer["connection_type"] for peer in peers]
            counts = {t: types.count(t) for t in AUTOMATIC_OUTBOUND_TYPES}
            total = sum(counts.values())
            details = {"automatic_outbound": total, "by_type": counts, "peers": len(peers)}
            always(
                total <= MAX_AUTOMATIC_OUTBOUND,
                "node1 never holds more than 11 automatic outbound connections",
                details,
            )
            # Close to the bound is where a slot-accounting bug would show.
            sometimes(
                total >= MAX_AUTOMATIC_OUTBOUND - 1,
                "node1 holds at least 10 automatic outbound connections",
                details,
            )
        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
