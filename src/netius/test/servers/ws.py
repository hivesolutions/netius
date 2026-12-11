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

__author__ = "João Magalhães <joamag@hive.pt>"
""" The author(s) of the module """

__copyright__ = "Copyright (c) 2008-2024 Hive Solutions Lda."
""" The copyright for the module """

__license__ = "Apache License, Version 2.0"
""" The license for the module """

import struct
import logging
import unittest

import netius
import netius.servers

from netius.servers import ws

REQUEST = (
    b"GET /chat HTTP/1.1\r\n"
    b"Host: localhost\r\n"
    b"Upgrade: websocket\r\n"
    b"Connection: Upgrade\r\n"
    b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
    b"Sec-WebSocket-Version: 13\r\n\r\n"
)
""" The upgrade request of the example of the RFC 6455, whose key
is the one that the specification uses to demonstrate the accept
key that a server has to answer with """

ACCEPT_KEY = "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
""" The accept key that the RFC 6455 names as the answer to the
key of the request above, used as the vector of the handshake """


class WSConnectionTest(unittest.TestCase):

    def setUp(self):
        unittest.TestCase.setUp(self)
        self.server = netius.servers.WSServer(level=logging.CRITICAL)
        self.connection = self._make_connection()

    def tearDown(self):
        unittest.TestCase.tearDown(self)
        self.server.cleanup()

    def test_send_ws(self):
        self.connection.send_ws(b"Hello World")

        # the payload that a server sends is never masked, as the masking
        # is only applied to the frames that travel towards it
        decoded, remaining = netius.common.decode_ws(self._data())
        self.assertEqual(decoded, b"Hello World")
        self.assertEqual(remaining, b"")

    def test_add_buffer(self):
        self.connection.add_buffer(b"first")
        self.connection.add_buffer(b"second")

        # the buffer joins the reads that it gathers and is emptied by the
        # reading of it, so that the data is only handled once
        self.assertEqual(self.connection.get_buffer(), b"firstsecond")
        self.assertEqual(self.connection.get_buffer(), b"")

    def test_get_buffer_keep(self):
        self.connection.add_buffer(b"first")

        # the reading may keep the buffer in place, which the handshake
        # needs so that the data is still there for a second attempt
        self.assertEqual(self.connection.get_buffer(delete=False), b"first")
        self.assertEqual(self.connection.get_buffer(), b"first")

    def test_do_handshake(self):
        self.connection.add_buffer(REQUEST)

        self.connection.do_handshake()

        # the request line and the headers of the upgrade are gathered, the
        # names of the headers being lowered so that they may be resolved
        self.assertEqual(self.connection.handshake, True)
        self.assertEqual(self.connection.method, "GET")
        self.assertEqual(self.connection.path, "/chat")
        self.assertEqual(self.connection.version, "HTTP/1.1")
        self.assertEqual(self.connection.headers["upgrade"], "websocket")
        self.assertEqual(
            self.connection.headers["sec-websocket-key"], "dGhlIHNhbXBsZSBub25jZQ=="
        )

    def test_do_handshake_remaining(self):
        frame = netius.common.encode_ws(b"Hello World")
        self.connection.add_buffer(REQUEST + frame)

        self.connection.do_handshake()

        # the bytes that follow the headers belong to the frames that come
        # after the handshake, so they are kept for the parsing that follows
        self.assertEqual(self.connection.get_buffer(), frame)

    def test_do_handshake_partial(self):
        self.connection.add_buffer(REQUEST[:40])

        # a handshake whose headers have not been completely received yet
        # cannot be performed, which is reported so that it may be retried
        self.assertRaises(netius.DataError, self.connection.do_handshake)

    def test_do_handshake_repeated(self):
        self.connection.add_buffer(REQUEST)
        self.connection.do_handshake()

        # the handshake of a connection happens once alone, so a second
        # attempt at it is refused instead of resetting the state
        self.assertRaises(netius.NetiusError, self.connection.do_handshake)

    def test_accept_key(self):
        self.connection.add_buffer(REQUEST)
        self.connection.do_handshake()

        # the accept key is the one that the specification names for the
        # key of the request, which is the vector of the handshake
        self.assertEqual(self.connection.accept_key(), ACCEPT_KEY)

    def test_accept_key_missing(self):
        self.connection.add_buffer(b"GET /chat HTTP/1.1\r\nHost: localhost\r\n\r\n")
        self.connection.do_handshake()

        # a request that names no key cannot be answered, as there is
        # nothing from which the accept key may be built
        self.assertRaises(netius.NetiusError, self.connection.accept_key)

    def _make_connection(self):
        # builds a connection without the underlying socket, replacing the
        # sending by one that gathers the payload that would reach the client
        connection = ws.WSConnection(
            owner=self.server, socket=None, address=("127.0.0.1", 9090)
        )
        connection.data = []
        connection.send = lambda data, **kwargs: connection.data.append(
            netius.legacy.bytes(data)
        )
        return connection

    def _data(self):
        return b"".join(self.connection.data)


class WSServerTest(unittest.TestCase):

    def setUp(self):
        unittest.TestCase.setUp(self)
        self.server = netius.servers.WSServer(level=logging.CRITICAL)

    def tearDown(self):
        unittest.TestCase.tearDown(self)
        self.server.cleanup()

    def test_on_data(self):
        connection = self._make_connection()

        self.server.on_data(connection, netius.common.encode_ws(b"Hello World"))

        # a data frame is unmasked and delivered as a message, without any
        # frame being sent back to the client
        self.assertEqual(self.messages, [b"Hello World"])
        self.assertEqual(connection.data, [])
        self.assertEqual(connection.closed, None)

    def test_on_data_close(self):
        connection = self._make_connection()
        close = netius.common.encode_ws(
            struct.pack("!H", 1000), opcode=netius.common.CLOSE_OPCODE
        )
        frame = netius.common.encode_ws(b"Hello World")

        self.server.on_data(connection, close + frame)

        # the close frame is answered with one echoing its code and the
        # connection is closed once it's flushed, so the frame that follows
        # it (and the close frame itself) never reach the handler
        self.assertEqual(
            self._frames(connection),
            [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1000))],
        )
        self.assertEqual(self.messages, [])
        self.assertEqual(connection.closed, dict(flush=True))

    def test_on_data_close_later(self):
        connection = self._make_connection()
        self.server.on_data(
            connection,
            netius.common.encode_ws(
                struct.pack("!H", 1000), opcode=netius.common.CLOSE_OPCODE
            ),
        )

        self.server.on_data(connection, netius.common.encode_ws(b"Hello World"))
        self.server.on_data(
            connection,
            netius.common.encode_ws(b"beat", opcode=netius.common.PING_OPCODE),
        )
        self.server.on_data(
            connection,
            netius.common.encode_ws(
                struct.pack("!H", 1001), opcode=netius.common.CLOSE_OPCODE
            ),
        )

        # the connection is still read while its close frame is flushed, but
        # the data read meanwhile is ignored, so nothing is delivered nor sent
        # after the close frame (neither a pong nor a second close frame)
        self.assertEqual(self.messages, [])
        self.assertEqual(
            self._frames(connection),
            [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1000))],
        )

    def test_on_data_close_handler(self):
        connection = self._make_connection()

        def on_data_ws(connection, data):
            self.messages.append(data)
            self.server._close_ws(connection, code=1008)

        self.server.on_data_ws = on_data_ws
        frames = (
            netius.common.encode_ws(b"bad")
            + netius.common.encode_ws(b"next")
            + netius.common.encode_ws(b"beat", opcode=netius.common.PING_OPCODE)
        )

        self.server.on_data(connection, frames)

        # a closing started by the handler of a message stops the parsing of
        # the frames that follow it in the same read, so the next message is
        # not delivered and the ping is not answered
        self.assertEqual(self.messages, [b"bad"])
        self.assertEqual(
            self._frames(connection),
            [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1008))],
        )

    def test_on_data_closed_handler(self):
        connection = self._make_connection()

        def on_data_ws(connection, data):
            self.messages.append(data)
            connection.status = netius.CLOSED

        self.server.on_data_ws = on_data_ws
        frames = (
            netius.common.encode_ws(b"bad")
            + netius.common.encode_ws(b"next")
            + netius.common.encode_ws(b"beat", opcode=netius.common.PING_OPCODE)
        )

        self.server.on_data(connection, frames)

        # a connection closed by the handler of a message (without a close
        # frame) stops the parsing of the frames that follow it as well, so
        # the next message is not delivered and the ping is not answered
        self.assertEqual(self.messages, [b"bad"])
        self.assertEqual(connection.data, [])
        self.assertEqual(connection.pong_pending, False)

    def test_on_data_ping(self):
        connection = self._make_connection()
        ping = netius.common.encode_ws(b"beat", opcode=netius.common.PING_OPCODE)
        frame = netius.common.encode_ws(b"Hello World")

        self.server.on_data(connection, ping + frame)

        # the ping frame is answered with a pong one carrying its payload,
        # and the parsing goes on with the frame that follows it
        self.assertEqual(
            self._frames(connection), [(netius.common.PONG_OPCODE, b"beat")]
        )
        self.assertEqual(self.messages, [b"Hello World"])
        self.assertEqual(connection.closed, None)

    def test_on_data_pong(self):
        connection = self._make_connection()

        self.server.on_data(
            connection,
            netius.common.encode_ws(b"beat", opcode=netius.common.PONG_OPCODE),
        )

        # a pong frame answers a ping that the server sent, so there's
        # nothing to be delivered nor to be sent back for it
        self.assertEqual(self.messages, [])
        self.assertEqual(connection.data, [])

    def test_on_data_control_size(self):
        connection = self._make_connection()

        self.server.on_data(
            connection,
            netius.common.encode_ws(b"x" * 126, opcode=netius.common.PING_OPCODE),
        )

        # a control frame carrying more than the allowed payload fails the
        # connection with a protocol error instead of being answered
        self.assertEqual(
            self._frames(connection),
            [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1002))],
        )
        self.assertEqual(connection.closed, dict(flush=True))

    def test_on_data_control_final(self):
        connection = self._make_connection()
        ping = netius.common.encode_ws(
            b"beat", final=False, opcode=netius.common.PING_OPCODE
        )
        frame = netius.common.encode_ws(b"Hello World")

        self.server.on_data(connection, ping + frame)

        # a control frame may not be fragmented, so one that is not final
        # fails the connection, ending the parsing of the frames after it
        self.assertEqual(
            self._frames(connection),
            [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1002))],
        )
        self.assertEqual(self.messages, [])
        self.assertEqual(connection.closed, dict(flush=True))

    def test_on_data_partial(self):
        connection = self._make_connection()
        frame = netius.common.encode_ws(b"Hello World")

        self.server.on_data(connection, frame[:1])
        self.server.on_data(connection, frame[1:6])
        self.assertEqual(self.messages, [])

        # a frame received across several reads (even with a single byte
        # in the first one) is only delivered once it's complete
        self.server.on_data(connection, frame[6:])
        self.assertEqual(self.messages, [b"Hello World"])

    def test_on_close_ws(self):
        connection = self._make_connection()

        self.server.on_close_ws(connection, struct.pack("!H", 1001) + b"going away")

        # the code of the close frame is echoed without the reason that the
        # client attached to it, and the connection is closed once flushed
        self.assertEqual(
            self._frames(connection),
            [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1001))],
        )
        self.assertEqual(connection.finished, True)
        self.assertEqual(connection.closed, dict(flush=True))

    def test_on_close_ws_empty(self):
        connection = self._make_connection()

        self.server.on_close_ws(connection, b"")

        # a close frame without a code is answered with an empty one, as
        # there's no code to be echoed back to the client
        self.assertEqual(self._frames(connection), [(netius.common.CLOSE_OPCODE, b"")])
        self.assertEqual(connection.closed, dict(flush=True))

    def test_on_close_ws_invalid(self):
        for code in (0, 999, 1004, 1005, 1006, 1015, 2000, 5000):
            connection = self._make_connection()

            self.server.on_close_ws(connection, struct.pack("!H", code))

            # a code that a peer may not send (reserved or unassigned) is not
            # echoed, the connection being failed with a protocol error
            self.assertEqual(
                self._frames(connection),
                [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1002))],
            )
            self.assertEqual(connection.closed, dict(flush=True))

        connection = self._make_connection()

        self.server.on_close_ws(connection, b"\x03")

        # a payload too short to carry a code is a protocol error as well
        self.assertEqual(
            self._frames(connection),
            [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1002))],
        )

        connection = self._make_connection()

        self.server.on_close_ws(connection, struct.pack("!H", 1000) + b"\xff")

        # and so is a reason that is not valid UTF-8, even after a valid code
        self.assertEqual(
            self._frames(connection),
            [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1002))],
        )

    def test_on_ping_ws(self):
        connection = self._make_connection()

        self.server.on_ping_ws(connection, b"")

        # a ping frame without payload is answered with an empty pong one
        self.assertEqual(self._frames(connection), [(netius.common.PONG_OPCODE, b"")])

    def test_on_ping_ws_pending(self):
        connection = self._make_connection()

        self.server.on_ping_ws(connection, b"first")
        self.server.on_ping_ws(connection, b"second")
        self.server.on_ping_ws(connection, b"third")

        # while the pong of the first ping is still being written the other
        # pings are not answered, keeping the payload of the latest alone
        self.assertEqual(
            self._frames(connection), [(netius.common.PONG_OPCODE, b"first")]
        )
        self.assertEqual(connection.ping_latest, b"third")

        self._deliver(connection)

        # once that pong is written the latest ping is answered, and nothing
        # more is sent once the second pong is written as well
        self.assertEqual(
            self._frames(connection),
            [
                (netius.common.PONG_OPCODE, b"first"),
                (netius.common.PONG_OPCODE, b"third"),
            ],
        )
        self._deliver(connection)
        self.assertEqual(len(self._frames(connection)), 2)
        self.assertEqual(connection.pong_pending, False)

    def test_on_ping_ws_hook(self):
        connection = self._make_connection()
        pings = []

        def on_ping_ws(connection, data):
            pings.append(data)
            ws.WSServer.on_ping_ws(self.server, connection, data)

        self.server.on_ping_ws = on_ping_ws
        for data in (b"first", b"second", b"third"):
            self.server.on_data(
                connection,
                netius.common.encode_ws(data, opcode=netius.common.PING_OPCODE),
            )
        self._deliver(connection)

        # the hook runs once for each ping received, as the ping kept while
        # the pong was written is answered without running it once again
        self.assertEqual(pings, [b"first", b"second", b"third"])
        self.assertEqual(
            self._frames(connection),
            [
                (netius.common.PONG_OPCODE, b"first"),
                (netius.common.PONG_OPCODE, b"third"),
            ],
        )

    def test_on_pong_ws(self):
        connection = self._make_connection()

        self.server.on_pong_ws(connection, b"beat")

        # nothing is sent back for a pong frame, which is already an answer
        self.assertEqual(connection.data, [])
        self.assertEqual(connection.closed, None)

    def test__handshake_response(self):
        result = self.server._handshake_response(ACCEPT_KEY)

        # the answer of the handshake names the upgrade that was accepted
        # together with the key that proves it, ending in an empty line
        self.assertEqual(result.startswith("HTTP/1.1 101"), True)
        self.assertEqual("Upgrade: websocket\r\n" in result, True)
        self.assertEqual("Sec-WebSocket-Accept: " + ACCEPT_KEY in result, True)
        self.assertEqual(result.endswith("\r\n\r\n"), True)

    def test__close_ws(self):
        connection = self._make_connection()

        self.server._close_ws(connection, code=4000)

        # the close frame carries the code and the connection is marked as
        # finished, being closed once the frame has been flushed
        self.assertEqual(
            self._frames(connection),
            [(netius.common.CLOSE_OPCODE, struct.pack("!H", 4000))],
        )
        self.assertEqual(connection.finished, True)
        self.assertEqual(connection.closed, dict(flush=True))

    def test__close_ws_empty(self):
        connection = self._make_connection()

        self.server._close_ws(connection)

        # without a code the close frame carries no payload at all
        self.assertEqual(self._frames(connection), [(netius.common.CLOSE_OPCODE, b"")])

    def test__pong_callback(self):
        connection = self._make_connection()
        self.server.on_ping_ws(connection, b"first")
        self.server.on_ping_ws(connection, b"second")
        self.server._close_ws(connection)

        self._deliver(connection)

        # the ping kept while the pong was written is not answered once the
        # closing handshake has started, as no frame may follow the close one
        self.assertEqual(
            self._frames(connection),
            [
                (netius.common.PONG_OPCODE, b"first"),
                (netius.common.CLOSE_OPCODE, b""),
            ],
        )
        self.assertEqual(connection.ping_latest, None)
        self.assertEqual(connection.pong_pending, False)

    def _make_connection(self):
        # builds a connection whose handshake is already done, replacing the
        # sending and the closing by operations that record their usage, with
        # the callbacks of the data held until delivered, and the handling of
        # the messages by one that gathers them
        connection = ws.WSConnection(
            owner=self.server, socket=None, address=("127.0.0.1", 9090)
        )
        connection.handshake = True
        connection.data = []
        connection.callbacks = []
        connection.closed = None
        connection.send = lambda data, **kwargs: self._send(connection, data, **kwargs)
        connection.close = lambda **kwargs: setattr(connection, "closed", kwargs)
        self.messages = []
        self.server.on_data_ws = lambda connection, data: self.messages.append(data)
        return connection

    def _send(self, connection, data, callback=None, **kwargs):
        # accumulates the data that would otherwise be sent through the
        # socket, holding its callback until the data is delivered
        connection.data.append(netius.legacy.bytes(data))
        if callback:
            connection.callbacks.append(callback)
        return len(data)

    def _deliver(self, connection):
        # runs the callbacks that were being held by the connection, as if
        # the data associated with them had just reached the client
        callbacks = list(connection.callbacks)
        del connection.callbacks[:]
        for callback in callbacks:
            callback(connection)

    def _frames(self, connection):
        # decodes the frames that were sent to the client into a sequence
        # of operation code and payload pairs, verifying that none of them
        # is masked, as a server never masks the frames that it sends
        frames = []
        data = b"".join(connection.data)
        while data:
            self.assertEqual(netius.legacy.ord(data[1]) & 0x80, 0)
            opcode = netius.legacy.ord(data[0]) & 0x0F
            decoded, data = netius.common.decode_ws(data)
            frames.append((opcode, decoded))
        return frames
