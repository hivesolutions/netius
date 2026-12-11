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
import base64
import unittest

import netius
import netius.clients

from netius.clients import ws

KEY = "dGhlIHNhbXBsZSBub25jZQ=="
""" The key of the example of the RFC 6455, whose accept key is
the one that the specification uses to demonstrate the handshake """

ACCEPT_KEY = "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
""" The accept key that the RFC 6455 names as the answer to the
key above, used as the vector of the validation """

RESPONSE = (
    b"HTTP/1.1 101 Switching Protocols\r\n"
    b"Upgrade: websocket\r\n"
    b"Connection: Upgrade\r\n"
    b"Sec-WebSocket-Accept: " + netius.legacy.bytes(ACCEPT_KEY) + b"\r\n\r\n"
)
""" The answer of a server to the upgrade request, carrying the
accept key that the specification names for the key above """


class WSProtocolTest(unittest.TestCase):

    def setUp(self):
        unittest.TestCase.setUp(self)
        self.protocol = ws.WSProtocol()
        self.protocol.key = KEY

    def tearDown(self):
        unittest.TestCase.tearDown(self)
        self.protocol.close()

    def test__key(self):
        result = ws.WSProtocol._key()

        # the key is the base 64 of sixteen bytes, which is what the
        # specification asks a client to offer in the handshake
        self.assertEqual(len(base64.b64decode(result)), 16)
        self.assertNotEqual(result, ws.WSProtocol._key())

    def test_on_data(self):
        self._handshake()

        self.protocol.on_data(netius.common.encode_ws(b"Hello World", mask=False))

        # a data frame is delivered as a message, without any frame being
        # sent back to the server
        self.assertEqual(self.messages, [b"Hello World"])
        self.assertEqual(self.transport.data, [])
        self.assertEqual(self.closed, [])

    def test_on_data_close(self):
        self._handshake()
        close = netius.common.encode_ws(
            struct.pack("!H", 1000), opcode=netius.common.CLOSE_OPCODE, mask=False
        )
        frame = netius.common.encode_ws(b"Hello World", mask=False)

        self.protocol.on_data(close + frame)

        # the close frame is answered with one echoing its code and both the
        # transport (gracefully, flushing it) and the protocol are closed, so
        # the frame that follows it (and the close frame) never reach the
        # handler
        self.assertEqual(
            self._frames(), [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1000))]
        )
        self.assertEqual(self.messages, [])
        self.assertEqual(self.transport.closed, True)
        self.assertEqual(self.transport.aborted, False)
        self.assertEqual(self.closed, [self.protocol])

    def test_on_data_close_later(self):
        self._handshake()
        self.protocol.on_data(
            netius.common.encode_ws(
                struct.pack("!H", 1000), opcode=netius.common.CLOSE_OPCODE, mask=False
            )
        )

        # gathers the messages through the handler itself, as the closing of
        # the protocol unbinds the event through which they're gathered
        self.protocol.on_data_ws = lambda data: self.messages.append(data)
        self.protocol.on_data(netius.common.encode_ws(b"Hello World", mask=False))

        # the data that arrives after the closing of the protocol is ignored,
        # so it's neither delivered nor answered
        self.assertEqual(self.messages, [])
        self.assertEqual(len(self._frames()), 1)

    def test_on_data_close_handler(self):
        self._handshake()
        self.protocol.bind("message", lambda protocol, data: protocol.close())
        frames = (
            netius.common.encode_ws(b"bad", mask=False)
            + netius.common.encode_ws(b"next", mask=False)
            + netius.common.encode_ws(
                b"beat", opcode=netius.common.PING_OPCODE, mask=False
            )
        )

        self.protocol.on_data(frames)

        # a closing started by the handler of a message stops the parsing of
        # the frames that follow it in the same read, so the next message is
        # not delivered and the ping is not answered
        self.assertEqual(self.messages, [b"bad"])
        self.assertEqual(self.transport.data, [])

    def test_on_data_ping(self):
        self._handshake()
        ping = netius.common.encode_ws(
            b"beat", opcode=netius.common.PING_OPCODE, mask=False
        )
        frame = netius.common.encode_ws(b"Hello World", mask=False)

        self.protocol.on_data(ping + frame)

        # the ping frame is answered with a pong one carrying its payload,
        # and the parsing goes on with the frame that follows it
        self.assertEqual(self._frames(), [(netius.common.PONG_OPCODE, b"beat")])
        self.assertEqual(self.messages, [b"Hello World"])
        self.assertEqual(self.closed, [])

    def test_on_data_pong(self):
        self._handshake()

        self.protocol.on_data(
            netius.common.encode_ws(
                b"beat", opcode=netius.common.PONG_OPCODE, mask=False
            )
        )

        # a pong frame answers a ping that the client sent, so there's
        # nothing to be delivered nor to be sent back for it
        self.assertEqual(self.messages, [])
        self.assertEqual(self.transport.data, [])

    def test_on_data_control_size(self):
        self._handshake()

        self.protocol.on_data(
            netius.common.encode_ws(
                b"x" * 126, opcode=netius.common.PING_OPCODE, mask=False
            )
        )

        # a control frame carrying more than the allowed payload fails the
        # connection with a protocol error instead of being answered
        self.assertEqual(
            self._frames(), [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1002))]
        )
        self.assertEqual(self.closed, [self.protocol])

    def test_on_data_control_final(self):
        self._handshake()
        ping = netius.common.encode_ws(
            b"beat", final=False, opcode=netius.common.PING_OPCODE, mask=False
        )
        frame = netius.common.encode_ws(b"Hello World", mask=False)

        self.protocol.on_data(ping + frame)

        # a control frame may not be fragmented, so one that is not final
        # fails the connection, ending the parsing of the frames after it
        self.assertEqual(
            self._frames(), [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1002))]
        )
        self.assertEqual(self.messages, [])
        self.assertEqual(self.closed, [self.protocol])

    def test_on_data_partial(self):
        self._handshake()
        frame = netius.common.encode_ws(b"Hello World", mask=False)

        self.protocol.on_data(frame[:1])
        self.protocol.on_data(frame[1:6])
        self.assertEqual(self.messages, [])

        # a frame received across several reads (even with a single byte
        # in the first one) is only delivered once it's complete
        self.protocol.on_data(frame[6:])
        self.assertEqual(self.messages, [b"Hello World"])

    def test_on_close_ws(self):
        self._handshake()

        self.protocol.on_close_ws(struct.pack("!H", 1001) + b"going away")

        # the code of the close frame is echoed without the reason that the
        # server attached to it, and the protocol is closed
        self.assertEqual(
            self._frames(), [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1001))]
        )
        self.assertEqual(self.closed, [self.protocol])

    def test_on_close_ws_empty(self):
        self._handshake()

        self.protocol.on_close_ws(b"")

        # a close frame without a code is answered with an empty one, as
        # there's no code to be echoed back to the server
        self.assertEqual(self._frames(), [(netius.common.CLOSE_OPCODE, b"")])
        self.assertEqual(self.closed, [self.protocol])

    def test_on_close_ws_invalid(self):
        for data in (
            struct.pack("!H", 1005),
            struct.pack("!H", 2000),
            b"\x03",
            struct.pack("!H", 1000) + b"\xff",
        ):
            self.protocol = ws.WSProtocol()
            self._handshake()

            self.protocol.on_close_ws(data)

            # a code that a peer may not send, a payload too short to carry one
            # or a reason that is not valid UTF-8 is not echoed, the connection
            # being failed with a protocol error instead
            self.assertEqual(
                self._frames(),
                [(netius.common.CLOSE_OPCODE, struct.pack("!H", 1002))],
            )
            self.assertEqual(self.closed, [self.protocol])

    def test_on_close_ws_delayed(self):
        self._handshake()
        self.protocol.pause_writing()
        self.protocol.send_ws(b"Hello World")

        self.protocol.on_close_ws(struct.pack("!H", 1000))

        # the data delayed by the paused writing (a text frame) is written
        # before the close frame and the transport is closed gracefully
        # (flushing both) instead of being aborted, which would discard them
        self.assertEqual(
            self._frames(),
            [
                (0x01, b"Hello World"),
                (netius.common.CLOSE_OPCODE, struct.pack("!H", 1000)),
            ],
        )
        self.assertEqual(self.transport.closed, True)
        self.assertEqual(self.transport.aborted, False)

    def test_on_ping_ws(self):
        self._handshake()

        self.protocol.on_ping_ws(b"beat")

        # a ping frame is answered with a pong one carrying its payload,
        # masked as every frame that a client sends
        self.assertEqual(self._frames(), [(netius.common.PONG_OPCODE, b"beat")])

    def test_on_ping_ws_pending(self):
        self._handshake()
        self.protocol.pause_writing()

        self.protocol.on_ping_ws(b"first")
        self.protocol.on_ping_ws(b"second")
        self.protocol.on_ping_ws(b"third")

        # while the pong of the first ping is held by the paused writing the
        # other pings are not answered, keeping the payload of the latest alone
        self.assertEqual(self._frames(), [])
        self.assertEqual(self.protocol.ping_latest, b"third")

        self.protocol.resume_writing()

        # once the writing is resumed the first pong is written and then the
        # latest ping is answered, so a pong is never queued after another
        self.assertEqual(
            self._frames(),
            [
                (netius.common.PONG_OPCODE, b"first"),
                (netius.common.PONG_OPCODE, b"third"),
            ],
        )
        self.assertEqual(self.protocol.pong_pending, False)
        self.assertEqual(self.protocol.ping_latest, None)

    def test_on_ping_ws_hook(self):
        self._handshake()
        pings = []

        def on_ping_ws(data):
            pings.append(data)
            ws.WSProtocol.on_ping_ws(self.protocol, data)

        self.protocol.on_ping_ws = on_ping_ws
        self.protocol.pause_writing()
        for data in (b"first", b"second", b"third"):
            self.protocol.on_data(
                netius.common.encode_ws(
                    data, opcode=netius.common.PING_OPCODE, mask=False
                )
            )
        self.protocol.resume_writing()

        # the hook runs once for each ping received, as the ping kept while
        # the pong was held is answered without running it once again
        self.assertEqual(pings, [b"first", b"second", b"third"])
        self.assertEqual(
            self._frames(),
            [
                (netius.common.PONG_OPCODE, b"first"),
                (netius.common.PONG_OPCODE, b"third"),
            ],
        )

    def test_on_pong_ws(self):
        self._handshake()

        self.protocol.on_pong_ws(b"beat")

        # nothing is sent back for a pong frame, which is already an answer
        self.assertEqual(self.transport.data, [])
        self.assertEqual(self.closed, [])

    def test_add_buffer(self):
        self.protocol.add_buffer(b"first")
        self.protocol.add_buffer(b"second")

        # the buffer joins the reads that it gathers and is emptied by the
        # reading of it, so that the data is only handled once
        self.assertEqual(self.protocol.get_buffer(), b"firstsecond")
        self.assertEqual(self.protocol.get_buffer(), b"")

    def test_get_buffer_keep(self):
        self.protocol.add_buffer(b"first")

        # the reading may keep the buffer in place, which the handshake
        # needs so that the data is still there for a second attempt
        self.assertEqual(self.protocol.get_buffer(delete=False), b"first")
        self.assertEqual(self.protocol.get_buffer(), b"first")

    def test_do_handshake(self):
        self.protocol.add_buffer(RESPONSE)

        self.protocol.do_handshake()

        # the status line and the headers of the answer are gathered, the
        # names of the headers being lowered so that they may be resolved
        self.assertEqual(self.protocol.handshake, True)
        self.assertEqual(self.protocol.version, "HTTP/1.1")
        self.assertEqual(self.protocol.code, "101")
        self.assertEqual(self.protocol.headers["upgrade"], "websocket")

    def test_do_handshake_remaining(self):
        frame = netius.common.encode_ws(b"Hello World", mask=False)
        self.protocol.add_buffer(RESPONSE + frame)

        self.protocol.do_handshake()

        # the bytes that follow the headers belong to the frames that come
        # after the handshake, so they are kept for the parsing that follows
        self.assertEqual(self.protocol.get_buffer(), frame)

    def test_do_handshake_partial(self):
        self.protocol.add_buffer(RESPONSE[:30])

        # an answer whose headers have not been completely received yet
        # cannot be handled, which is reported so that it may be retried
        self.assertRaises(netius.DataError, self.protocol.do_handshake)

    def test_do_handshake_repeated(self):
        self.protocol.add_buffer(RESPONSE)
        self.protocol.do_handshake()

        # the handshake of a protocol happens once alone, so a second
        # attempt at it is refused instead of resetting the state
        self.assertRaises(netius.NetiusError, self.protocol.do_handshake)

    def test_validate_key(self):
        self.protocol.add_buffer(RESPONSE)
        self.protocol.do_handshake()

        # the accept key of the answer is the one that the specification
        # names for the key that was offered, so it validates
        self.assertEqual(self.protocol.validate_key(), None)

    def test_validate_key_missing(self):
        self.protocol.add_buffer(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n"
        )
        self.protocol.do_handshake()

        # an answer that names no accept key proves nothing, so it is
        # refused instead of being taken for a valid handshake
        self.assertRaises(netius.NetiusError, self.protocol.validate_key)

    def test_validate_key_invalid(self):
        self.protocol.add_buffer(
            b"HTTP/1.1 101 Switching Protocols\r\n"
            b"Sec-WebSocket-Accept: aW52YWxpZCBhY2NlcHQga2V5\r\n\r\n"
        )
        self.protocol.do_handshake()

        # an accept key that does not follow from the key that was offered
        # is refused, as it does not prove that the peer read the request
        self.assertRaises(netius.SecurityError, self.protocol.validate_key)

    def test__close_ws(self):
        self._handshake()

        self.protocol._close_ws(code=4000)

        # the close frame carries the code and is written before the transport
        # is closed (gracefully), together with the protocol
        self.assertEqual(
            self._frames(), [(netius.common.CLOSE_OPCODE, struct.pack("!H", 4000))]
        )
        self.assertEqual(self.transport.closed, True)
        self.assertEqual(self.closed, [self.protocol])

    def test__close_ws_transport(self):
        self._handshake()
        self.protocol._transport = None

        self.protocol._close_ws()

        # without a transport (eg: not yet connected) there's nothing to be
        # written, so the protocol alone is closed
        self.assertEqual(self.transport.data, [])
        self.assertEqual(self.transport.closed, False)
        self.assertEqual(self.closed, [self.protocol])

    def test__pong_callback(self):
        self._handshake()
        self.protocol.pause_writing()
        self.protocol.on_ping_ws(b"first")
        self.protocol.on_ping_ws(b"second")
        self.protocol._close_ws()

        self.protocol._pong_callback(self.transport)

        # the ping kept while the pong was held is not answered once the
        # protocol is closed, as no frame may follow the close one
        self.assertEqual(
            self._frames(),
            [
                (netius.common.PONG_OPCODE, b"first"),
                (netius.common.CLOSE_OPCODE, b""),
            ],
        )
        self.assertEqual(self.protocol.ping_latest, None)
        self.assertEqual(self.protocol.pong_pending, False)

    def _handshake(self):
        # marks the handshake of the protocol as done, setting a transport
        # that records the data written to it and gathering both the messages
        # and the closing that the protocol triggers
        self.protocol.key = KEY
        self.protocol.handshake = True
        self.transport = _MockTransport()
        self.protocol._transport = self.transport
        self.messages = []
        self.closed = []
        self.protocol.bind("message", lambda protocol, data: self.messages.append(data))
        self.protocol.bind("close", lambda protocol: self.closed.append(protocol))

    def _frames(self):
        # decodes the frames written to the server into a sequence of operation
        # code and payload pairs, unmasking their payload and verifying that all
        # of them are masked, as a client masks every frame that it sends
        frames = []
        data = b"".join(self.transport.data)
        while data:
            self.assertEqual(netius.legacy.ord(data[1]) & 0x80, 0x80)
            opcode = netius.legacy.ord(data[0]) & 0x0F
            decoded, data = netius.common.decode_ws(data)
            frames.append((opcode, decoded))
        return frames


class _MockTransport(object):

    def __init__(self):
        self.data = []
        self.closed = False
        self.aborted = False

    def write(self, data):
        self.data.append(netius.legacy.bytes(data))

    def close(self):
        self.closed = True

    def abort(self):
        self.aborted = True

    def is_closing(self):
        return self.closed or self.aborted
