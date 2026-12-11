"""P2P connection state shared by the adversary server and SOCKS5 proxy."""

import time

from test_framework.messages import MSG_BLOCK, MSG_TYPE_MASK, msg_block
from test_framework.p2p import NetworkThread, P2PInterface

# Every block the adversary has built, by hash (int), as (CBlock, height).
# Guarded by ``p2p_lock``. Any connection serves them when node1 asks.
BLOCKS = {}


class Peer(P2PInterface):
    """One connection to node1, remembering what the handshake and pings did.

    The ``on_*`` callbacks run on the network thread; everything they record is
    read by request threads under ``p2p_lock`` (``connected_at``/``closed_at``
    are single assignments and read without it, like ``is_connected``).
    """

    def __init__(self, *, transport, send_version, **kwargs):
        super().__init__(**kwargs)
        # Assigned when the adversary registers the connection.
        self.conn_id = None
        self.transport = transport
        self.sent_version = send_version
        self.created_at = time.time()
        self.connected_at = None
        self.closed_at = None
        # Why the connection never opened, if it didn't.
        self.connect_error = None
        self.verack_at = None
        # By nonce, so that concurrent pings on one connection don't mix.
        self.pongs = {}
        self.disconnect_requested = False

    def on_open(self):
        if self.disconnect_requested:
            self._transport.abort()
            return
        self.connected_at = time.time()

    def peer_disconnect(self):
        # Also covers a connect or listen still in flight (see `on_open`).
        self.disconnect_requested = True
        NetworkThread.network_event_loop.call_soon_threadsafe(self._close)

    def _close(self):
        if self._transport is not None:
            self._transport.abort()

    def on_close(self):
        self.closed_at = time.time()

    def on_verack(self, message):
        self.verack_at = time.time()

    def on_pong(self, message):
        self.pongs[message.nonce] = time.time()

    def on_getdata(self, message):
        for inv in message.inv:
            if inv.type & MSG_TYPE_MASK == MSG_BLOCK and inv.hash in BLOCKS:
                self.send_without_ping(msg_block(BLOCKS[inv.hash][0]))

    @property
    def handshake_complete(self):
        return self.verack_at is not None

    @property
    def settled(self):
        """Whether the connection is over: it closed, or it never opened."""
        return not self.is_connected and (
            self.closed_at is not None or self.connect_error is not None
        )

    def describe(self):
        """A plain-data snapshot; call with ``p2p_lock`` held."""
        return {
            "id": self.conn_id,
            "transport": self.transport,
            "sent_version": self.sent_version,
            "connected": self.is_connected,
            "handshake_complete": self.handshake_complete,
            "created_at": self.created_at,
            "connected_at": self.connected_at,
            "verack_at": self.verack_at,
            "closed_at": self.closed_at,
            "connect_error": self.connect_error,
            "message_count": dict(self.message_count),
        }

