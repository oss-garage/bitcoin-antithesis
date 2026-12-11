"""Wait for node1 and the adversary, give node1 a chain with spendable coins,
then tell Antithesis that setup is complete.

The chain: node1 mines `SETUP_MATURE_BLOCKS` blocks to the MiniWallet address,
so the first `FANOUT_COINBASES` coinbases are mature, splits each of those into
`FANOUT_OUTPUTS` coins, and mines one more block to confirm the splits. The
blocks carry the current time, so node1 leaves initial block download.
"""

import time

from antithesis.lifecycle import setup_complete

import chain
import client

POLL_INTERVAL = 1.0


def wait_for_node():
    while True:
        try:
            # A fresh proxy per attempt: a refused connection leaves the old one
            # in a state that is not worth reasoning about.
            info = chain.node_rpc().getblockchaininfo()
            print(f"node1: ready (chain: {info['chain']}, blocks: {info['blocks']})")
            return info
        except Exception as e:  # connection refused, RPC in warmup, ...
            print(f"node1: not ready ({e})")
            time.sleep(POLL_INTERVAL)


def wait_for_adversary():
    while True:
        try:
            client.connect("adversary")
            print("adversary: ready")
            return
        except client.UNAVAILABLE as e:
            print(f"adversary: not ready ({e})")
            time.sleep(POLL_INTERVAL)


def build_chain():
    rpc = chain.node_rpc(timeout=120)
    if rpc.getblockcount() >= chain.SETUP_HEIGHT:
        print("node1: setup chain already there")
        return
    wallet = chain.RpcMiniWallet(rpc)
    wallet.generate(chain.SETUP_MATURE_BLOCKS)
    for _ in range(chain.FANOUT_COINBASES):
        wallet.send_self_transfer_multi(from_node=rpc, num_outputs=chain.FANOUT_OUTPUTS)
    wallet.generate(1)
    print(f"node1: mined the setup chain, {len(wallet.get_utxos(mark_as_spent=False))} spendable coins")


def main():
    print("Health checker: waiting for node1 and the adversary...")
    wait_for_node()
    wait_for_adversary()
    build_chain()

    info = chain.node_rpc().getblockchaininfo()
    setup_complete(
        {
            "message": "node1 has the setup chain and the adversary is listening",
            "chain_height": info["blocks"],
            "initialblockdownload": info["initialblockdownload"],
        }
    )
    print(f"Health checker: setup_complete signaled at height {info['blocks']}, "
          f"initialblockdownload={info['initialblockdownload']}, exiting")


if __name__ == "__main__":
    main()
