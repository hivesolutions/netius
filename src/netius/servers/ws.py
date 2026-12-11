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

"""netius.servers.ws

Base WebSocket server implementing the level 13 specification (RFC 6455).
Handles the HTTP upgrade handshake and, together with the associated
connection class, takes care of encoding and decoding the WebSocket frames
exchanged with the client. Incoming buffers are parsed incrementally so
that complete frames are dispatched to the message handling hooks. Meant to
be used as a foundation for concrete WebSocket based servers.
"""

__author__ = "João Magalhães <joamag@hive.pt>"
""" The author(s) of the module """

__copyright__ = "Copyright (c) 2008-2024 Hive Solutions Lda."
""" The copyright for the module """

__license__ = "Apache License, Version 2.0"
""" The license for the module """

import struct
import base64
import hashlib

import netius.common


class WSConnection(netius.Connection):
    """
    Connection based class for the websockets connection,
    should be able to implement the required encoding
    and decoding techniques in compliance with the websockets
    level 13 specification.

    :see: http://tools.ietf.org/html/rfc6455
    """

    def __init__(self, *args, **kwargs):
        netius.Connection.__init__(self, *args, **kwargs)
        self.handshake = False
        self.method = None
        self.path = None
        self.version = None
        self.buffer_l = []
        self.headers = {}
        self.finished = False
        self.pong_pending = False
        self.ping_latest = None

    def send_ws(self, data):
        encoded = netius.common.encode_ws(data, mask=False)
        return self.send(encoded)

    def recv_ws(self, size=netius.CHUNK_SIZE):
        data = self.recv(size=size)
        decoded = netius.common.decode_ws(data)
        return decoded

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
        self.method, self.path, self.version = first.split(" ", 2)

        del self.buffer_l[:]
        self.handshake = True

        if remaining:
            self.add_buffer(remaining)

    def accept_key(self):
        socket_key = self.headers.get("sec-websocket-key", None)
        if not socket_key:
            raise netius.NetiusError("No socket key found in headers")

        value = netius.legacy.bytes(socket_key + WSServer.MAGIC_VALUE)
        hash = hashlib.sha1(value)
        hash_digest = hash.digest()
        accept_key = base64.b64encode(hash_digest)
        accept_key = netius.legacy.str(accept_key)
        return accept_key


class WSServer(netius.StreamServer):
    """
    Base class for the creation of websocket server, should
    handle both the upgrading/handshaking of the connection
    and together with the associated connection class the
    encoding and decoding of the frames.
    """

    MAGIC_VALUE = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    """ The magic value used by the websocket protocol as part
    of the key generation process in the handshake """

    def on_data(self, connection, data):
        netius.StreamServer.on_data(self, connection, data)

        # iterates while there's still data pending to be parsed from the
        # current message received using the HTTP or WS protocols, stopping
        # once the closing handshake has started (close frame sent), as the
        # connection is then only waiting for the flushing of that frame, or
        # once the connection is closed (eg: by the handler of a message)
        while data and not connection.finished and not connection.is_closed():
            if connection.handshake:
                # retrieves the current (pending) buffer of data for the
                # connection and tries to run the decoder of websockets
                # frame on the complete set of data pending in case there's
                # a problem the (pending) data is added to the buffer
                buffer = connection.get_buffer()
                data = buffer + data
                try:
                    final = netius.legacy.ord(data[0]) & 0x80 > 0
                    opcode = netius.legacy.ord(data[0]) & 0x0F
                    decoded, data = netius.common.decode_ws(data)
                except netius.DataError:
                    connection.add_buffer(data)
                    break

                # the control frames are handled by the server itself instead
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
                        self._close_ws(connection, code=netius.common.CLOSE_PROTOCOL)
                    elif opcode == netius.common.CLOSE_OPCODE:
                        self.on_close_ws(connection, decoded)
                    elif opcode == netius.common.PING_OPCODE:
                        self.on_ping_ws(connection, decoded)
                    else:
                        self.on_pong_ws(connection, decoded)
                    continue

                self.on_data_ws(connection, decoded)

            else:
                # adds the current data to the internal connection
                # buffer to be processed latter, by the handshake
                connection.add_buffer(data)

                # tries to run the handshake operation for the
                # current connection in case it fails due to an
                # handshake error must delay the execution to the
                # next iteration (not enough data)
                try:
                    connection.do_handshake()
                except netius.DataError:
                    return

                # retrieves (and computes) the accept key value for
                # the current request and sends it as the handshake
                # response to the client side
                accept_key = connection.accept_key()
                response = self._handshake_response(accept_key)
                connection.send(response)

                # calls the on handshake event handler for the current
                # connection to notify the current object
                self.on_handshake(connection)

                # retrieves the current buffer value as the data that is still
                # pending to be parsed from the current connection, this is
                # required so that the complete client buffer is flushed
                data = connection.get_buffer()

    def build_connection(self, socket, address, ssl=False):
        return WSConnection(owner=self, socket=socket, address=address, ssl=ssl)

    def send_ws(self, connection, data):
        encoded = netius.common.encode_ws(data, mask=False)
        return connection.send(encoded)

    def on_data_ws(self, connection, data):
        pass

    def on_close_ws(self, connection, data):
        # a close frame is answered with one echoing its code (without the
        # reason) so that the closing handshake is completed, an invalid one
        # (eg: a code that a peer may not send) failing the connection with
        # a protocol error instead, as defined by the specification
        if not netius.common.valid_close_ws(data):
            self._close_ws(connection, code=netius.common.CLOSE_PROTOCOL)
            return
        code = struct.unpack("!H", data[:2])[0] if data else None
        self._close_ws(connection, code=code)

    def on_ping_ws(self, connection, data):
        # the answer to a ping frame is a pong one carrying the same payload,
        # while a previous pong is still being written the payload is kept to
        # be answered after it (replacing any other kept one), so that only the
        # most recent ping is answered, as allowed by the specification, and a
        # peer that never reads cannot grow the data pending to be sent
        if connection.pong_pending:
            connection.ping_latest = data
            return
        self._send_pong(connection, data)

    def on_pong_ws(self, connection, data):
        pass

    def on_handshake(self, connection):
        pass

    def _handshake_response(self, accept_key):
        """
        Returns the response contents of the handshake operation for
        the provided accept key.

        The key value should already be calculated according to the
        specification.

        :type accept_key: String
        :param accept_key: The accept key to be used in the creation
        of the response message.
        :rtype: String
        :return: The response message contents generated according to
        the specification and the provided accept key.
        """

        data = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            + "Upgrade: websocket\r\n"
            + "Connection: Upgrade\r\n"
            + "Sec-WebSocket-Accept: %s\r\n\r\n" % accept_key
        )
        return data

    def _close_ws(self, connection, code=None):
        # sends the close frame (with the code, if any) and closes the
        # connection once it has been flushed, marking it as finished so
        # that no more data is parsed and no other frame is sent while
        # that happens
        payload = b"" if code == None else struct.pack("!H", code)
        connection.send(
            netius.common.encode_ws(
                payload, opcode=netius.common.CLOSE_OPCODE, mask=False
            )
        )
        connection.finished = True
        connection.close(flush=True)

    def _send_pong(self, connection, data):
        # sends the pong frame with the payload, marking the pong as pending
        # until it has been written (as notified by the sending callback)
        connection.pong_pending = True
        connection.send(
            netius.common.encode_ws(data, opcode=netius.common.PONG_OPCODE, mask=False),
            callback=self._pong_callback,
        )

    def _pong_callback(self, connection):
        # the pong has been written so the ping kept meanwhile (if any) is
        # answered now, unless the closing handshake has already started
        connection.pong_pending = False
        data = connection.ping_latest
        connection.ping_latest = None
        if data == None or connection.finished:
            return
        self._send_pong(connection, data)
