#!/usr/bin/env python3
"""Make node1 dial several addresses at once with ``addnode <address> onetry``.

Each call runs on its own RPC worker thread and dials through the SOCKS5 proxy
synchronously, so node1 negotiates several proxy connections at the same time,
next to its own connection threads. That is what the proxy's credential checks
need: two dials that pick their stream-isolation credentials concurrently.

Afterwards the driver disconnects the manual connections it caused, so that
they don't pile up (node1 never closes them itself).
"""

import ipaddress
import threading
import time

from antithesis.assertions import sometimes
from antithesis.random import get_random, random_choice

import client
from test_framework.authproxy import AuthServiceProxy

# node1 has 16 RPC worker threads (-rpcthreads); leave some for the other drivers.
MAX_CALLS = 8
RPC_TIMEOUT = 60
# How long to wait for the proxy to see node1's dials.
SETTLE_SECS = 15
POLL_INTERVAL = 0.5


def random_address():
    """A public-looking IPv4 address and port; node1 sends it to the proxy as is."""
    bits = get_random()
    first = random_choice([11, 23, 31, 45, 57, 63, 79, 89, 101, 123])
    ip = ipaddress.IPv4Address((first << 24) | (bits & 0xffffff))
    port = random_choice([8333, 18444, 1 + (bits >> 24) % 65535])
    return str(ip), port


def addnode(target, results, barrier):
    rpc = AuthServiceProxy(client.NODE_RPC_URL, timeout=RPC_TIMEOUT)
    try:
        barrier.wait(timeout=RPC_TIMEOUT)
    except threading.BrokenBarrierError:
        pass
    try:
        rpc.addnode(target, "onetry")
        results[target] = None
    except Exception as e:  # node1 down, RPC in warmup, a fault, ...
        results[target] = repr(e)


def disconnect(addresses):
    rpc = AuthServiceProxy(client.NODE_RPC_URL, timeout=RPC_TIMEOUT)
    for address in addresses:
        try:
            rpc.disconnectnode(address)
        except Exception:  # already gone (-29), or node1 unreachable
            pass


def main():
    count = random_choice(list(range(2, MAX_CALLS + 1)))
    targets = {}
    while len(targets) < count:
        ip, port = random_address()
        targets[f"{ip}:{port}"] = (ip, port)

    results = {}
    barrier = threading.Barrier(count)
    threads = [threading.Thread(target=addnode, args=(t, results, barrier)) for t in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    reached = set()
    try:
        adversary = client.connect()
        deadline = time.monotonic() + SETTLE_SECS
        while True:
            for conn in adversary.proxy_connections():
                destination = conn["proxy_destination"]
                target = (destination["address"], destination["port"])
                if target in targets.values() and conn["connected_at"] is not None:
                    reached.add(target)
            if len(reached) == count or time.monotonic() > deadline:
                break
            time.sleep(POLL_INTERVAL)
    except client.UNAVAILABLE:
        pass

    sometimes(
        len(reached) >= 2,
        "concurrent addnode onetry calls reach the proxy as separate connections",
        {"targets": sorted(targets), "reached": len(reached), "rpc_errors": results},
    )

    disconnect(targets)


if __name__ == "__main__":
    main()
