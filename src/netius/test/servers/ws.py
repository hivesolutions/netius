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
        self.assertEqual(connection.closed, False)

    def test_on_data_close(self):
        connection = self._make_connection()
        close = netius.common.encode_ws(struct.pack("!H", 1000), opcode=ws.CLOSE_OPCODE)
        frame = netius.common.encode_ws(b"Hello World")

        self.server.on_data(connection, close + frame)

        # the close frame is answered with one echoing its code and the
        # connection is closed, so the frame that follows it (and the close
        # frame itself) never reach the handler of the messages
        self.assertEqual(
            self._frames(connection), [(ws.CLOSE_OPCODE, struct.pack("!H", 1000))]
        )
        self.assertEqual(self.messages, [])
        self.assertEqual(connection.closed, True)

    def test_on_data_ping(self):
        connection = self._make_connection()
        ping = netius.common.encode_ws(b"beat", opcode=ws.PING_OPCODE)
        frame = netius.common.encode_ws(b"Hello World")

        self.server.on_data(connection, ping + frame)

        # the ping frame is answered with a pong one carrying its payload,
        # and the parsing goes on with the frame that follows it
        self.assertEqual(self._frames(connection), [(ws.PONG_OPCODE, b"beat")])
        self.assertEqual(self.messages, [b"Hello World"])
        self.assertEqual(connection.closed, False)

    def test_on_data_pong(self):
        connection = self._make_connection()

        self.server.on_data(
            connection, netius.common.encode_ws(b"beat", opcode=ws.PONG_OPCODE)
        )

        # a pong frame answers a ping that the server sent, so there's
        # nothing to be delivered nor to be sent back for it
        self.assertEqual(self.messages, [])
        self.assertEqual(connection.data, [])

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
        # client attached to it, and the connection is closed
        self.assertEqual(
            self._frames(connection), [(ws.CLOSE_OPCODE, struct.pack("!H", 1001))]
        )
        self.assertEqual(connection.closed, True)

    def test_on_close_ws_empty(self):
        connection = self._make_connection()

        self.server.on_close_ws(connection, b"")

        # a close frame without a code is answered with an empty one, as
        # there's no code to be echoed back to the client
        self.assertEqual(self._frames(connection), [(ws.CLOSE_OPCODE, b"")])
        self.assertEqual(connection.closed, True)

    def test_on_ping_ws(self):
        connection = self._make_connection()

        self.server.on_ping_ws(connection, b"")

        # a ping frame without payload is answered with an empty pong one
        self.assertEqual(self._frames(connection), [(ws.PONG_OPCODE, b"")])

    def test_on_pong_ws(self):
        connection = self._make_connection()

        self.server.on_pong_ws(connection, b"beat")

        # nothing is sent back for a pong frame, which is already an answer
        self.assertEqual(connection.data, [])
        self.assertEqual(connection.closed, False)

    def test__handshake_response(self):
        result = self.server._handshake_response(ACCEPT_KEY)

        # the answer of the handshake names the upgrade that was accepted
        # together with the key that proves it, ending in an empty line
        self.assertEqual(result.startswith("HTTP/1.1 101"), True)
        self.assertEqual("Upgrade: websocket\r\n" in result, True)
        self.assertEqual("Sec-WebSocket-Accept: " + ACCEPT_KEY in result, True)
        self.assertEqual(result.endswith("\r\n\r\n"), True)

    def _make_connection(self):
        # builds a connection whose handshake is already done, replacing the
        # sending and the closing by operations that record their usage and
        # the handling of the messages by one that gathers them
        connection = ws.WSConnection(
            owner=self.server, socket=None, address=("127.0.0.1", 9090)
        )
        connection.handshake = True
        connection.data = []
        connection.closed = False
        connection.send = lambda data, **kwargs: connection.data.append(
            netius.legacy.bytes(data)
        )
        connection.close = lambda **kwargs: setattr(connection, "closed", True)
        self.messages = []
        self.server.on_data_ws = lambda connection, data: self.messages.append(data)
        return connection

    def _frames(self, connection):
        # decodes the frames that were sent to the client into a sequence
        # of operation code and payload pairs
        frames = []
        data = b"".join(connection.data)
        while data:
            opcode = netius.legacy.ord(data[0]) & 0x0F
            decoded, data = netius.common.decode_ws(data)
            frames.append((opcode, decoded))
        return frames
