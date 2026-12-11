#!/usr/bin/env python3
"""Build a branch of blocks off node1's recent chain and announce it to node1.

Antithesis picks where the branch forks (node1's tip, a few blocks below it,
or the tip of a fork node1 already knows) and how long it is, so it can extend
node1's chain, compete with it at less or equal work, or outweigh it and force
a reorg. The adversary announces the headers; node1 fetches the blocks from
whichever connection it likes, since every connection serves them.

Forks never start below the setup chain, so its coins stay spendable.
"""

import json
import time

from antithesis.assertions import sometimes
from antithesis.random import get_random, random_choice

import chain
import client

# How far below node1's tip the branch forks, and how many blocks it adds on
# top of the fork point. A branch longer than its fork depth outweighs node1's
# chain. Both stay well below the 16 blocks node1 fetches directly on a headers
# announcement.
FORK_DEPTHS = [0, 0, 1, 1, 2, 3, 5]
EXTRA_LENGTHS = [-1, 0, 1, 1, 2, 3]
HANDSHAKE_TIMEOUT = 30.0
# How long node1 gets to switch to a heavier branch before this driver stops
# watching. Faults can stop it; the eventually driver judges the outcome.
SWITCH_TIMEOUT = 20.0
POLL_INTERVAL = 0.5
# Each block is at least a second newer than its parent, so bursts of branches
# can run ahead of the clock, and node1 rejects headers more than two hours
# ahead (time-too-new). Skip a fork point this far ahead of now.
MAX_FORK_POINT_AHEAD = 60 * 60


def pick_fork_point(rpc):
    """A block node1 knows, at or above the setup height: (hash, height, time)."""
    tip_height = rpc.getblockcount()
    forks = [t for t in rpc.getchaintips()
             if t["status"] == "valid-fork" and t["height"] >= chain.SETUP_HEIGHT]
    if forks and random_choice([False, False, True]):
        base = random_choice(forks)["hash"]
    else:
        depth = random_choice(FORK_DEPTHS)
        base = rpc.getblockhash(max(chain.SETUP_HEIGHT, tip_height - depth))
    header = rpc.getblockheader(base)
    return base, header["height"], header["time"]


def pick_connection(adversary):
    connections = [c for c in adversary.list_connections() if c["connected"] and c["handshake_complete"]]
    if connections and random_choice([True, True, False]):
        return random_choice(connections)
    return adversary.new_connection(transport=random_choice(client.TRANSPORTS), handshake_timeout=HANDSHAKE_TIMEOUT)


def main():
    try:
        adversary = client.connect()
        rpc = chain.node_rpc()
        old_tip = rpc.getbestblockhash()
        old_height = rpc.getblockcount()
        base, base_height, base_time = pick_fork_point(rpc)
    except Exception as e:  # adversary or node1 restarting, partitioned, ...
        print(f"blocks: not ready: {e}")
        return

    if base_time > time.time() + MAX_FORK_POINT_AHEAD:
        print(f"blocks: fork point {base} is more than an hour ahead of the clock, skipping")
        return

    depth = old_height - base_height
    length = max(1, depth + random_choice(EXTRA_LENGTHS))
    blocks = chain.build_branch(base, base_height, base_time, length, get_random())
    adversary.add_blocks([(b.serialize().hex(), base_height + 1 + i) for i, b in enumerate(blocks)])
    new_tip = blocks[-1].hash_hex

    connection = pick_connection(adversary)
    if not connection["handshake_complete"]:
        return
    try:
        sent = adversary.announce_blocks(connection["id"], [b.hash_hex for b in blocks])
    except KeyError:  # closed to make room since it was picked
        return
    details = {"fork_depth": depth, "length": length, "old_tip": old_tip, "old_height": old_height,
               "base": base, "new_tip": new_tip, "connection": connection["id"]}
    print(f"blocks: {json.dumps(details)} sent={sent}")
    if not sent or base_height + length <= old_height:
        return

    # A heavier branch: watch node1 switch to it.
    deadline = time.monotonic() + SWITCH_TIMEOUT
    while time.monotonic() < deadline:
        try:
            rpc = chain.node_rpc()
            if rpc.getbestblockhash() == new_tip:
                # confirmations is -1 for a block off the active chain.
                reorged = rpc.getblockheader(old_tip)["confirmations"] == -1
                sometimes(reorged, "node1 reorgs to a competing chain the adversary sent", details)
                return
        except Exception:
            pass
        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
