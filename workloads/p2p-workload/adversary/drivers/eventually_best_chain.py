#!/usr/bin/env python3
"""Once faults stop, node1's tip is the most-work valid chain it has been given.

Every block the adversary builds is valid, and only the adversary builds blocks
after setup. So once faults stop and the adversary announces the best chain it
holds, node1 must end up with a tip at least as high as that chain's (regtest
blocks all have the same work), and no chain node1 holds in full
(getchaintips "valid-fork" or "valid-headers") may outweigh its active one.
The second part covers blocks the adversary has forgotten across a restart of
its container.

The headers go out on every open connection, so node1 also hears them from an
outbound peer, which it downloads from even when a branch is too long to fetch
directly.
"""

import json
import time

from antithesis.assertions import always

import chain
import client

HANDSHAKE_TIMEOUT = 30.0
REANNOUNCE_SECS = 30.0
POLL_INTERVAL = 1.0
FULL_DATA = ("valid-fork", "valid-headers")


def announce(adversary, best):
    if best is None:
        return 0
    hashes = adversary.branch(best["hash"])
    sent = 0
    for connection in adversary.list_connections():
        if connection["connected"] and connection["handshake_complete"]:
            try:
                sent += adversary.announce_blocks(connection["id"], hashes)
            except KeyError:  # closed to make room meanwhile
                pass
    return sent


def observe(best):
    """node1's chain state, and whether its tip is the most-work chain it has."""
    rpc = chain.node_rpc()
    tips = rpc.getchaintips()
    active = next(t for t in tips if t["status"] == "active")
    heavier = [t for t in tips if t["status"] in FULL_DATA and t["height"] > active["height"]]
    behind = best is not None and active["height"] < best["height"]
    state = {"active": active, "heavier_full_tips": heavier, "adversary_best": best,
             "tips": len(tips), "invalid_tips": [t for t in tips if t["status"] == "invalid"]}
    return not heavier and not behind, state


def main():
    start = time.monotonic()
    deadline = start + client.EVENTUALLY_BUDGET_SECS

    # Wait until the adversary is listening and node1 completes a handshake.
    while True:
        try:
            adversary = client.connect()
            fresh = adversary.new_connection(
                transport="v1", handshake_timeout=HANDSHAKE_TIMEOUT
            )
            if fresh["handshake_complete"]:
                break
        except client.UNAVAILABLE as e:
            print(f"best_chain: adversary unavailable: {e}")
        if time.monotonic() > deadline:
            return
        time.sleep(POLL_INTERVAL)

    best = adversary.best_block()
    ok, state, announced_at = False, None, None
    while True:
        if announced_at is None or time.monotonic() - announced_at > REANNOUNCE_SECS:
            print(f"best_chain: announced {json.dumps(best)} on {announce(adversary, best)} connection(s)")
            announced_at = time.monotonic()
        try:
            ok, state = observe(best)
        except Exception as e:  # RPC warming up after a restart
            print(f"best_chain: node1 not answering: {e}")
        if ok or time.monotonic() > deadline:
            break
        time.sleep(POLL_INTERVAL)

    if state is None:
        # node1 completed a handshake but never answered an RPC.
        state = {"adversary_best": best}
    print(f"best_chain: ok={ok} {json.dumps(state)}")
    always(
        ok,
        "node1's tip is eventually the most-work valid chain it has been given",
        {**state, "seconds": round(time.monotonic() - start, 1)},
    )


if __name__ == "__main__":
    main()
