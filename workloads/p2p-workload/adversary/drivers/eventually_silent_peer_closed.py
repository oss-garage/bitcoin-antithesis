#!/usr/bin/env python3
"""Once faults stop, node1 closes an inbound connection that never completes the
version handshake, once -peertimeout (60 s) has passed.

`CConnman::InactivityCheck` runs on every pass of the socket thread. Once a
connection is older than -peertimeout, it disconnects a peer that never sent or
was never sent anything ("socket no message in first 60 seconds", a silent v1
peer), and one that hasn't completed the version handshake ("version handshake
timeout", a v2 peer that finished BIP324 but never sent its version). Without
this, peers that never authenticate hold node1's inbound slots forever.

The silent connection is opened right after a normal one completes its
handshake, so node1 is known to be up and accepting. node1 starts its clock at
accept(), a moment after our connect; the bound leaves 30 s of slack for that
and for the socket thread's passes.
"""

import json
import time

from antithesis.assertions import always, sometimes
from antithesis.random import random_choice

import client

PEER_TIMEOUT_SECS = 60
CLOSE_BOUND_SECS = PEER_TIMEOUT_SECS + 30
HANDSHAKE_TIMEOUT = 30.0
RETRY_INTERVAL = 1.0


def main():
    start = time.monotonic()
    deadline = start + client.EVENTUALLY_BUDGET_SECS

    # A restarted adversary container may not be listening yet.
    while True:
        try:
            adversary = client.connect()
            break
        except client.UNAVAILABLE as e:
            print(f"silent_peer: adversary unavailable: {e}")
            if time.monotonic() > deadline:
                return
            time.sleep(RETRY_INTERVAL)

    # Wait until node1 is back and completing handshakes.
    while True:
        probe = adversary.new_connection(
            transport=random_choice(client.TRANSPORTS), handshake_timeout=HANDSHAKE_TIMEOUT
        )
        if probe["handshake_complete"]:
            break
        if time.monotonic() > deadline:
            print(f"silent_peer: node1 never completed a handshake: {json.dumps(probe)}")
            return
        time.sleep(RETRY_INTERVAL)

    while True:
        transport = random_choice(client.TRANSPORTS)
        silent = adversary.new_connection(transport=transport, send_version=False, handshake_timeout=0)
        print(f"silent_peer: opened {json.dumps(silent)}")
        if not silent["connected"]:
            return
        result = adversary.wait_closed(silent["id"], CLOSE_BOUND_SECS)
        print(f"silent_peer: {json.dumps(result)}")
        if not result["closed_by_adversary"]:
            break
        # `_make_room` closed it to fit newer connections; nothing to judge.
        if time.monotonic() > deadline:
            return

    seconds = None if result["closed_at"] is None else round(result["closed_at"] - result["connected_at"], 1)
    details = {"transport": transport, "seconds_open": seconds, "connection": result}
    always(
        not result["connected"],
        "node1 closes an inbound connection that never completes the version handshake within 90 seconds once faults stop",
        details,
    )
    sometimes(
        not result["connected"] and transport == "v1",
        "node1 closes a silent v1 inbound connection that never sent a byte",
        details,
    )
    sometimes(
        not result["connected"] and transport == "v2",
        "node1 closes a v2 inbound connection that never sent its version",
        details,
    )


if __name__ == "__main__":
    main()
