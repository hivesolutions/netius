#!/usr/bin/python
# -*- coding: utf-8 -*-

# Hive Netius System
# Copyright (c) 2008-2024 Hive Solutions Lda.
#
# This file is part of Hive Netius System.
#
# Hive Netius System is free software: you can redistribute it and/or modify
# it under the terms of the Apache License as published by the Apache
# Foundation, either version 2.0 of the License, or (at your option) any
# later version.
#
# Hive Netius System is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# Apache License for more details.
#
# You should have received a copy of the Apache License along with
# Hive Netius System. If not, see <http://www.apache.org/licenses/>.

"""netius.clients.ws

Asynchronous client for the WebSockets protocol (RFC 6455) built on top
of the Netius stream infra-structure. Performs the HTTP upgrade handshake,
generating and validating the Sec-WebSocket-Accept key against the magic
value, and then switches to framed communication. Decodes inbound frames
and masks the outbound ones as required for client side usage, buffering
partial data until a complete frame is available. Emits each decoded
message through an event for real-time bidirectional communication.

Example:
    WS_URL=wss://echo.websocket.org/ python -m netius.clients.ws
"""

__author__ = "João Magalhães <joamag@hive.pt>"
""" The author(s) of the module """

__copyright__ = "Copyright (c) 2008-2024 Hive Solutions Lda."
""" The copyright for the module """

__license__ = "Apache License, Version 2.0"
""" The license for the module """

import uuid
import struct
import base64
import hashlib

import netius.common


class WSProtocol(netius.StreamProtocol):
    """
    Abstract WebSockets protocol to be used for real-time bidirectional
    communication on top of the HTTP protocol.

    :see: https://tools.ietf.org/html/rfc6455
    """

    MAGIC_VALUE = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    """ The magic value used by the websocket protocol as part
    of the key generation process in the handshake """

    @classmethod
    def _key(cls, size=16):
        seed = str(uuid.uuid4())
        seed = netius.legacy.bytes(seed)[:size]
        seed = base64.b64encode(seed)
        return netius.legacy.str(seed)

    def __init__(self, *args, **kwargs):
        netius.StreamProtocol.__init__(self, *args, **kwargs)
        self.host = None
        self.port = None
        self.ssl = False
        self.path = None
        self.key = None
        self.version = None
        self.code = None
        self.code_s = None
        self.handshake = False
        self.buffer_l = []
        self.headers = {}
        self.pong_pending = False
        self.ping_latest = None

    def connection_made(self, transport):
        netius.StreamProtocol.connection_made(self, transport)
        data = (
            "GET %s HTTP/1.1\r\n" % self.path
            + "Upgrade: websocket\r\n"
            + "Connection: Upgrade\r\n"
            + "Host: %s\r\n" % self.host
            + "Origin: http://%s\r\n" % self.host
            + "Sec-WebSocket-Key: %s\r\n" % self.key
            + "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.send(data)

    def on_data(self, data):
        netius.StreamProtocol.on_data(self, data)

        # iterates while there's still data pending to be parsed from the
        # current message received using the HTTP or WS protocols, stopping
        # once the protocol is closed or closing (eg: closing handshake
        # started), as nothing more is to be handled from then on
        while data and not self.is_closed_or_closing():
            if self.handshake:
                # retrieves the current (pending) buffer of data for the
                # protocol and tries to run the decoder of websockets
                # frame on the complete set of data pending in case there's
                # a problem the (pending) data is added to the buffer
                buffer = self.get_buffer()
                data = buffer + data
                try:
                    final = netius.legacy.ord(data[0]) & 0x80 > 0
                    opcode = netius.legacy.ord(data[0]) & 0x0F
                    decoded, data = netius.common.decode_ws(data)
                except netius.DataError:
                    self.add_buffer(data)
                    break

                # the control frames are handled by the protocol itself instead
                # of being delivered as data, as their payload is not part of
                # any message, failing the connection (protocol error) for the
                # ones that are not final or that carry more than the allowed
                # payload, note that the parsing ends once the closing starts
                if opcode in (
                    netius.common.CLOSE_OPCODE,
                    netius.common.PING_OPCODE,
                    netius.common.PONG_OPCODE,
                ):
                    if not final or len(decoded) > netius.common.CONTROL_SIZE:
                        self._close_ws(code=netius.common.CLOSE_PROTOCOL)
                    elif opcode == netius.common.CLOSE_OPCODE:
                        self.on_close_ws(decoded)
                    elif opcode == netius.common.PING_OPCODE:
                        self.on_ping_ws(decoded)
                    else:
                        self.on_pong_ws(decoded)
                    continue

                # calls the callback method in the protocol notifying
                # it about the new (decoded) data that has been received
                self.receive_ws(decoded)

                # calls the proper callback handler for the data
                # that has been received with the decoded data
                self.on_data_ws(decoded)

            else:
                # adds the current data to the internal protocol
                # buffer to be processed latter, by the handshake
                self.add_buffer(data)

                # tries to run the handshake operation for the
                # current protocol in case it fails due to an
                # handshake error must delay the execution to the
                # next iteration (not enough data)
                try:
                    self.do_handshake()
                except netius.DataError:
                    return

                # validates (and computes) the accept key value according
                # to the provided value, in case there's an error an exception
                # should be raised (finishing the protocol)
                self.validate_key()

                # calls the on handshake event handler for the current
                # protocol to notify the current object
                self.on_handshake()

                # retrieves the current buffer value as the data that is still
                # pending to be parsed from the current protocol, this is
                # required so that the complete client buffer is flushed
                data = self.get_buffer()

    def on_data_ws(self, data):
        self.trigger("message", self, data)

    def on_close_ws(self, data):
        # a close frame is answered with one echoing its code (without the
        # reason) so that the closing handshake is completed, an invalid one
        # (eg: a code that a peer may not send) failing the connection with
        # a protocol error instead, as defined by the specification
        if not netius.common.valid_close_ws(data):
            self._close_ws(code=netius.common.CLOSE_PROTOCOL)
            return
        code = struct.unpack("!H", data[:2])[0] if data else None
        self._close_ws(code=code)

    def on_ping_ws(self, data):
        # the answer to a ping frame is a pong one carrying the same payload
        # (masked as every frame sent by a client), while a previous pong is
        # still pending the payload is kept to be answered after it
        # (replacing any other kept one), so that only the most recent ping
        # is answered, as allowed by the specification, and a peer that never
        # reads cannot grow the data pending to be sent
        if self.pong_pending:
            self.ping_latest = data
            return
        self._send_pong(data)

    def on_pong_ws(self, data):
        pass

    def on_handshake(self):
        self.trigger("handshake", self)

    def connect_ws(self, url, callback=None, loop=None):
        cls = self.__class__

        parsed = netius.legacy.urlparse(url)
        self.ssl = parsed.scheme == "wss"
        self.host = parsed.hostname
        self.port = parsed.port or (self.ssl and 443 or 80)
        self.path = parsed.path or "/"

        loop = netius.connect_stream(
            lambda: self, host=self.host, port=self.port, ssl=self.ssl, loop=loop
        )

        self.key = cls._key()

        if callback:
            self.bind("handshake", callback, oneshot=True)

        return loop, self

    def send_ws(self, data, callback=None):
        encoded = netius.common.encode_ws(data, mask=True)
        return self.send(encoded, callback=callback)

    def receive_ws(self, decoded):
        pass

    def add_buffer(self, data):
        self.buffer_l.append(data)

    def get_buffer(self, delete=True):
        if not self.buffer_l:
            return b""
        buffer = b"".join(self.buffer_l)
        if delete:
            del self.buffer_l[:]
        return buffer

    def do_handshake(self):
        if self.handshake:
            raise netius.NetiusError("Handshake already done")

        buffer = b"".join(self.buffer_l)
        end_index = buffer.find(b"\r\n\r\n")
        if end_index == -1:
            raise netius.DataError("Missing data for handshake")

        data = buffer[: end_index + 4]
        remaining = buffer[end_index + 4 :]

        lines = data.split(b"\r\n")
        for line in lines[1:]:
            values = line.split(b":", 1)
            values_l = len(values)
            if not values_l == 2:
                continue

            key, value = values
            key = key.strip()
            key = netius.legacy.str(key)
            key = key.lower()
            value = value.strip()
            value = netius.legacy.str(value)
            self.headers[key] = value

        first = lines[0]
        first = netius.legacy.str(first)
        self.version, self.code, self.code_s = first.split(" ", 2)

        del self.buffer_l[:]
        self.handshake = True

        if remaining:
            self.add_buffer(remaining)

    def validate_key(self):
        accept_key = self.headers.get("sec-websocket-accept", None)
        if not accept_key:
            raise netius.NetiusError("No accept key found in headers")

        value = netius.legacy.bytes(self.key + WSProtocol.MAGIC_VALUE)
        hash = hashlib.sha1(value)
        hash_digest = hash.digest()
        _accept_key = base64.b64encode(hash_digest)
        _accept_key = netius.legacy.str(_accept_key)

        if not _accept_key == accept_key:
            raise netius.SecurityError("Invalid accept key provided")

    def _close_ws(self, code=None):
        # sends the close frame (masked as every frame sent by a client) and
        # closes the transport gracefully, writing before it the data that is
        # still delayed by a paused writing, so that both are flushed before
        # the socket is closed, notice that the transport is unset before the
        # protocol is closed as that would abort it (discarding pending data)
        payload = b"" if code == None else struct.pack("!H", code)
        frame = netius.common.encode_ws(
            payload, opcode=netius.common.CLOSE_OPCODE, mask=True
        )
        transport = self._transport
        if transport:
            for item, _address, _callback in self._delayed:
                transport.write(item)
            del self._delayed[:]
            transport.write(frame)
            transport.close()
            self._transport = None
        self.close()

    def _send_pong(self, data):
        # sends the pong frame with the payload, marking the pong as pending
        # until it has been handed to the transport (as notified by the sending
        # callback), which pauses the writing once its buffer is full
        self.pong_pending = True
        self.send(
            netius.common.encode_ws(data, opcode=netius.common.PONG_OPCODE, mask=True),
            callback=self._pong_callback,
        )

    def _pong_callback(self, transport):
        # the pong has been handed to the transport so the ping kept meanwhile
        # (if any) is answered now, unless the protocol is already closed or
        # closing
        self.pong_pending = False
        data = self.ping_latest
        self.ping_latest = None
        if data == None or self.is_closed_or_closing():
            return
        self._send_pong(data)


class WSClient(netius.ClientAgent):

    protocol = WSProtocol

    @classmethod
    def connect_ws_s(cls, url, callback=None, loop=None):
        protocol = cls.protocol()
        return protocol.connect_ws(url, callback=callback, loop=loop)


if __name__ == "__main__":

    def on_handshake(protocol):
        protocol.send_ws("Hello World")

    def on_message(protocol, data):
        print(data)
        protocol.close()

    def on_close(protocol):
        netius.compat_loop(loop).stop()

    url = netius.conf("WS_URL", "ws://echo.websocket.org/")

    loop, protocol = WSClient.connect_ws_s(url)

    protocol.bind("handshake", on_handshake)
    protocol.bind("message", on_message)
    protocol.bind("close", on_close)

    loop.run_forever()
    loop.close()
else:
    __path__ = []
