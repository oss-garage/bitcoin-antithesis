#!/usr/bin/env python3
"""Send node1 a batch of transactions over p2p and check its mempool limit.

The transactions spend the setup chain's coins with the MiniWallet, at sizes
from a minimal 104 vB to nearly the 100 kvB standardness limit and at feerates
Antithesis picks, so node1's 5 MB mempool (-maxmempool=5) fills, trims and
replaces. Coins are drawn at random from the confirmed ones, so some spends
conflict with what is already in the mempool.

node1 adds a transaction and trims its mempool to -maxmempool under one hold of
the mempool lock, and getmempoolinfo reads under the same lock, so no snapshot
may show more memory in use than the limit.
"""

from decimal import Decimal
import json
import time

from antithesis.assertions import always, sometimes
from antithesis.random import random_choice

import chain
import client

BATCH_SIZES = [1, 2, 5, 10, 20]
# 0 means MiniWallet's minimal transaction (104 vB).
TARGET_VSIZES = [0, 1_000, 10_000, 50_000, 99_000, 99_000]
FEERATES_SAT_PER_VB = [1, 2, 3, 5, 10, 20, 50, 100]
HANDSHAKE_TIMEOUT = 30.0
# Time for node1 to process what was sent before the mempool is read.
SETTLE_SECS = 2.0


def make_transactions(rpc):
    wallet = chain.RpcMiniWallet(rpc)
    coins = wallet.get_utxos(mark_as_spent=False, confirmed_only=True)
    txs = []
    for _ in range(random_choice(BATCH_SIZES)):
        feerate = Decimal(random_choice(FEERATES_SAT_PER_VB)) / 100_000  # BTC/kvB
        tx = wallet.create_self_transfer(
            utxo_to_spend=random_choice(coins),
            fee_rate=feerate,
            target_vsize=random_choice(TARGET_VSIZES),
        )
        txs.append(tx)
    return txs


def pick_connection(adversary):
    # Inbound connections only: node1 drops a block-relay-only outbound peer
    # that sends it a transaction.
    connections = [c for c in adversary.list_connections()
                   if c["connected"] and c["handshake_complete"] and "proxy_destination" not in c]
    if connections and random_choice([True, True, False]):
        return random_choice(connections)
    return adversary.new_connection(transport=random_choice(client.TRANSPORTS), handshake_timeout=HANDSHAKE_TIMEOUT)


def main():
    try:
        adversary = client.connect()
        txs = make_transactions(chain.node_rpc())
    except Exception as e:  # adversary or node1 restarting, partitioned, ...
        print(f"transactions: not ready: {e}")
        return

    connection = pick_connection(adversary)
    if not connection["handshake_complete"]:
        return
    try:
        sent = adversary.send_transactions(connection["id"], [tx["hex"] for tx in txs])
    except KeyError:  # closed to make room since it was picked
        return
    print(f"transactions: sent {sent} of {len(txs)} on connection {connection['id']}")
    if sent == 0:
        return

    time.sleep(SETTLE_SECS)
    try:
        rpc = chain.node_rpc()
        info = rpc.getmempoolinfo()
        mempool = set(rpc.getrawmempool())
        accepted = sum(1 for tx in txs[:sent] if tx["txid"] in mempool)
    except Exception as e:
        print(f"transactions: node1 not answering: {e}")
        return

    details = {"mempool": {k: str(v) for k, v in info.items()}, "sent": sent, "accepted": accepted,
               "vsizes": [tx["tx"].get_vsize() for tx in txs[:sent]]}
    print(f"transactions: {json.dumps(details)}")
    always(
        info["usage"] <= info["maxmempool"],
        "node1's mempool never uses more memory than -maxmempool",
        details,
    )
    sometimes(
        accepted > 0,
        "node1 accepts a transaction the adversary sent over p2p into its mempool",
        details,
    )
    # The rolling minimum feerate rises above -minrelaytxfee only when node1
    # trims its mempool to the limit.
    sometimes(
        info["mempoolminfee"] > info["minrelaytxfee"],
        "node1's mempool is full and evicts transactions by feerate",
        details,
    )


if __name__ == "__main__":
    main()
