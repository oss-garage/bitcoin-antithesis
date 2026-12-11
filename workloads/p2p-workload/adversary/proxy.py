"""Redirect Core's SOCKS5 requests to local P2P peers and assert on progress
and on the SOCKS5 credentials node1 sends."""

import ast
import asyncio
from collections import OrderedDict
import logging
import re
import threading
import time

from antithesis.assertions import always, sometimes

from peer import Peer
from test_framework.messages import NODE_P2P_V2
from test_framework.p2p import NetworkThread, P2P_SERVICES
from test_framework.socks5 import Socks5Command, Socks5Configuration, Socks5Connection, Socks5Server

logger = logging.getLogger("adversary.proxy")

# Bounds the announcement history kept for attribution.
MAX_ANNOUNCED_ADDRESSES = 65536
# Bounds the credentials remembered per node1 process, and the processes.
MAX_CREDENTIALS = 65536
MAX_PREFIXES = 8

# With -proxyrandomize (the default) node1 sends username = password =
# "<16 hex digits>-<counter>": the prefix is random per process and the counter
# counts that process's SOCKS5 connections (TorStreamIsolationCredentialsGenerator,
# src/netbase.cpp).
CREDENTIALS_FORMAT = re.compile(r"([0-9a-f]{16}-)(0|[1-9][0-9]*)")


class ProxyPeer(Peer):
    def __init__(self, address, port, announced_via=()):
        super().__init__(transport="auto", send_version=True, support_addrv2=True)
        self.proxy_destination = {"address": address, "port": port}
        self.announced_via = frozenset(announced_via)
        self.listener = None
        self.listen_timeout = None
        self.transport_prefix = b""
        self.proxy_credentials = None

    def data_received(self, data):
        if self.transport == "auto":
            # Preserve the v1 header: the framework's v2 responder fallback
            # consumes it without feeding it back into the v1 message parser.
            self.transport_prefix += data
            v1_prefix = self.magic_bytes + b"version\x00\x00\x00\x00\x00"
            if len(self.transport_prefix) < len(v1_prefix) and v1_prefix.startswith(self.transport_prefix):
                return
            data = self.transport_prefix
            self.transport_prefix = b""
            if data.startswith(v1_prefix):
                self.v2_state = None
                self.transport = "v1"
            else:
                self.transport = "v2"
        super().data_received(data)

    def close_listener(self):
        """Release a one-shot listener on the network thread."""
        if self.listener is not None:
            self.listener.close()
            self.listener = None
        if self.listen_timeout is not None:
            self.listen_timeout.cancel()
            self.listen_timeout = None

    def _close(self):
        self.close_listener()
        super()._close()

    def on_open(self):
        self.close_listener()
        super().on_open()
        self.assert_progress()

    def on_verack(self, message):
        super().on_verack(message)
        self.assert_progress()

    def on_close(self):
        super().on_close()
        self.assert_progress()

    def describe(self):
        return {**super().describe(), "proxy_destination": self.proxy_destination,
                "announced_via": sorted(self.announced_via),
                "proxy_credentials": self.proxy_credentials}

    def assert_progress(self):
        # Called on every state change, so it doesn't depend on the announcing
        # driver still running.
        details = self.describe()
        sometimes(
            self.connected_at is not None,
            "The SOCKS5 proxy forwards node1's requested connections to the adversary",
            details,
        )
        sometimes(
            # Re-announcing the same target in both encodings makes the
            # encoding that caused the connection ambiguous.
            self.handshake_complete and self.announced_via == {"addr"},
            "node1 completes an outbound P2P handshake through the proxy after receiving addr",
            details,
        )
        sometimes(
            self.handshake_complete and self.announced_via == {"addrv2"},
            "node1 completes an outbound P2P handshake through the proxy after receiving addrv2",
            details,
        )


def _decode(field):
    """The framework hands over the username and password as the repr of a
    bytearray ("bytearray(b'...')"); None if the client didn't authenticate."""
    if field is None:
        return None
    try:
        return ast.literal_eval(field[len("bytearray("):-1]).decode("latin-1")
    except (ValueError, SyntaxError):
        # Not in that form: keep it as is, so the format check reports it.
        return field


class Negotiation(Socks5Connection):
    """One SOCKS5 connection from node1, timed from accept until node1 has sent
    its credentials and connect request (or the connection ended)."""

    def handle(self):
        self.started_at = time.time()
        self.credentials_at = None
        self.overlapped = False
        self.serv.negotiation_started(self)
        try:
            super().handle()
        finally:
            self.serv.negotiation_ended(self)


class Proxy(Socks5Server):
    def __init__(self, register_peer, port):
        self.register_peer = register_peer
        self.lock = threading.Lock()
        self.announcements = OrderedDict()
        # The SOCKS5 connections still negotiating, and the current one per
        # handler thread (the framework reports its credentials on that thread).
        self.negotiating = set()
        self.local = threading.local()
        # Per credential prefix (one per node1 process): counter -> the request
        # that used it.
        self.credentials = OrderedDict()
        conf = Socks5Configuration()
        conf.addr = ("0.0.0.0", port)
        conf.unauth = True
        conf.auth = True  # Core's default -proxyrandomize supplies credentials.
        conf.destinations_factory = self._destination
        super().__init__(conf)
        # The framework reports each SOCKS5 command (with its credentials) and
        # each error on this queue. Check the commands; drop the errors, which
        # it logs too.
        self.queue = self
        self.start()

    def run(self):
        # The framework's accept loop, with `Negotiation` handlers.
        while self.is_running():
            sockconn, _ = self.s.accept()
            if self.is_running():
                conn = Negotiation(self, sockconn)
                thread = threading.Thread(None, conn.handle, daemon=True)
                with self._handlers_lock:
                    conn.handler_index = len(self._handlers)
                    self._handlers.append((thread, conn))
                thread.start()

    def negotiation_started(self, negotiation):
        self.local.negotiation = negotiation
        with self.lock:
            if self.negotiating:
                negotiation.overlapped = True
                for other in self.negotiating:
                    other.overlapped = True
            self.negotiating.add(negotiation)

    def negotiation_ended(self, negotiation):
        with self.lock:
            self.negotiating.discard(negotiation)

    def put(self, item):
        """The framework's report of a SOCKS5 command or error, on the handler
        thread, after node1 sent its credentials and connect request and before
        `_destination` runs."""
        if isinstance(item, Socks5Command):
            negotiation = self.local.negotiation
            negotiation.credentials_at = time.time()
            self.negotiation_ended(negotiation)
            self.check_credentials(negotiation, item)

    def check_credentials(self, negotiation, command):
        username, password = _decode(command.username), _decode(command.password)
        request = {
            "username": username,
            "password": password,
            "destination": f"{command.addr.decode('latin-1')}:{command.port}",
            "started_at": negotiation.started_at,
            "credentials_at": negotiation.credentials_at,
            "overlapped": negotiation.overlapped,
        }
        self.local.credentials = username
        match = CREDENTIALS_FORMAT.fullmatch(username or "")
        always(
            username == password and match is not None,
            "node1's SOCKS5 username equals its password and has the stream-isolation format",
            request,
        )
        sometimes(
            negotiation.overlapped,
            "node1 negotiates two SOCKS5 connections at the same time",
            request,
        )
        if match is None:
            return
        prefix, counter = match.group(1), int(match.group(2))
        with self.lock:
            new_process = prefix not in self.credentials
            if new_process:
                self.credentials[prefix] = OrderedDict()
                while len(self.credentials) > MAX_PREFIXES:
                    self.credentials.popitem(last=False)
            self.credentials.move_to_end(prefix)
            used = self.credentials[prefix]
            earlier = used.get(counter)
            if earlier is None:
                used[counter] = request
                while len(used) > MAX_CREDENTIALS:
                    used.popitem(last=False)
            seen_processes = len(self.credentials)
        # Every node1 connection must get its own credentials, so that Tor puts
        # it on its own circuit (stream isolation).
        always(
            earlier is None,
            "node1 never reuses SOCKS5 credentials within one process",
            {"request": request, "earlier_request": earlier},
        )
        sometimes(
            new_process and seen_processes > 1,
            "node1 uses a new SOCKS5 credential prefix after a restart",
            request,
        )

    def announce(self, peer, message, encoding):
        # Hold the lock across the send so that a fast SOCKS5 request can't
        # overtake the record; a failed send records nothing.
        with self.lock:
            peer.send_without_ping(message)
            for address in message.addrs:
                target = (address.ip, address.port)
                self.announcements.setdefault(target, set()).add(encoding)
                self.announcements.move_to_end(target)
            while len(self.announcements) > MAX_ANNOUNCED_ADDRESSES:
                self.announcements.popitem(last=False)

    async def _listen(self, peer):
        if peer.disconnect_requested:
            return None
        # Prepare the framework's inbound handshake without using its finite
        # TestNode listener pool. One listener per request preserves attribution
        # even when several SOCKS connections arrive concurrently.
        peer.peer_accept_connection(
            0, net="regtest", timeout_factor=1.0, supports_v2_p2p=True,
            reconnect=False, services=P2P_SERVICES | NODE_P2P_V2,
        )
        loop = NetworkThread.network_event_loop
        peer.listener = await loop.create_server(lambda: peer, "127.0.0.1", 0)
        if peer.disconnect_requested:
            peer.close_listener()
            return None
        port = peer.listener.sockets[0].getsockname()[1]

        def expired():
            peer.connect_error = "proxy did not reach the local P2P listener"
            peer.peer_disconnect()

        peer.listen_timeout = loop.call_later(10, expired)
        return {"actual_to_addr": "127.0.0.1", "actual_to_port": port}

    def _destination(self, address, port, _client):
        with self.lock:
            peer = ProxyPeer(address, port, self.announcements.get((address, port), ()))
        peer.proxy_credentials = getattr(self.local, "credentials", None)
        self.register_peer(peer)
        peer.assert_progress()
        future = asyncio.run_coroutine_threadsafe(self._listen(peer), NetworkThread.network_event_loop)
        try:
            destination = future.result(timeout=10)
        except (OSError, TimeoutError) as e:
            future.cancel()
            peer.connect_error = str(e)
            peer.peer_disconnect()
            logger.warning("proxy listener failed for %s:%d: %s", address, port, e)
            return None
        if destination is None:
            return None
        logger.info("proxy connection %d: %s:%d -> %s:%d", peer.conn_id,
                    address, port, destination["actual_to_addr"], destination["actual_to_port"])
        return destination
