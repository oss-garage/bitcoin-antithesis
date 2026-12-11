"""Blocks and coins for the adversary: a MiniWallet that works over node1's RPC,
and regtest blocks built with the functional test framework.

The setup chain (heights 1 to `SETUP_HEIGHT`) pays its coinbases to the
MiniWallet address and fans some of them out into many small coins. Blocks the
adversary builds later pay to a bare OP_TRUE nobody spends, so a reorg never
takes coins away from the wallet, and forks never start below `SETUP_HEIGHT`, so
the setup chain and its coins stay put.
"""

import time

from test_framework.authproxy import AuthServiceProxy
from test_framework.blocktools import create_block, create_coinbase, script_BIP34_coinbase_height
from test_framework.script import CScript
from test_framework.wallet import MiniWallet

import client

# 110 coinbases to the wallet, then one block with the fan-out transactions.
SETUP_MATURE_BLOCKS = 110
FANOUT_COINBASES = 10
FANOUT_OUTPUTS = 250
SETUP_HEIGHT = SETUP_MATURE_BLOCKS + 1


def node_rpc(timeout=30):
    """A fresh RPC connection to node1. Each call that fails leaves the proxy in
    a state not worth reasoning about, so callers make a new one per attempt."""
    return AuthServiceProxy(client.NODE_RPC_URL, timeout=timeout)


class RpcMiniWallet(MiniWallet):
    """MiniWallet over a plain RPC connection instead of a TestNode.

    MiniWallet only calls RPCs on its node, so an `AuthServiceProxy` works. Its
    rescan reads every mempool transaction by default, one RPC each; with a
    full mempool that is thousands of calls, so the drivers spend confirmed
    coins only and skip it. Coins already spent in node1's mempool then get
    double-spent, which node1 rejects or treats as a replacement.
    """

    def rescan_utxos(self, *, include_mempool=False):
        super().rescan_utxos(include_mempool=include_mempool)


def build_branch(parent_hash, parent_height, parent_time, length, nonce):
    """`length` coinbase-only blocks on top of `parent_hash` (hex), each made
    distinct from competing blocks by `nonce` in its coinbase."""
    blocks = []
    prev, height, ntime = int(parent_hash, 16), parent_height, parent_time
    for _ in range(length):
        height += 1
        # After the parent (so above median time past) and current, so that
        # node1 stays out of IBD and fetches the branch directly.
        ntime = max(ntime + 1, int(time.time()))
        coinbase = create_coinbase(height)
        coinbase.vin[0].scriptSig = CScript(
            bytes(script_BIP34_coinbase_height(height)) + bytes(CScript([nonce & 0xffffffff]))
        )
        block = create_block(prev, coinbase, ntime=ntime)
        block.solve()
        blocks.append(block)
        prev = block.hash_int
    return blocks
