
import unittest

from protocol import (
    OP_RRQ,
    OP_WRQ,
    OP_DATA,
    OP_ACK,
    OP_ERROR,
    ERROR_FILE_NOT_FOUND,
    ERROR_ACCESS_VIOLATION,
    ERROR_FILE_EXISTS,
    TFTPProtocolError,
    parse_opcode,
    parse_request,
    parse_data,
    parse_ack,
    parse_error,
    build_data,
    build_ack,
    build_error,
)


class TFTPProtocolTests(unittest.TestCase):

    def test_parse_rrq(self):
        packet = b"\x00\x01read_write/file.txt\x00octet\x00"

        opcode, filename = parse_request(packet)

        self.assertEqual(opcode, OP_RRQ)
        self.assertEqual(filename, "read_write/file.txt")

    def test_parse_wrq(self):
        packet = b"\x00\x02write_only/file.txt\x00octet\x00"

        opcode, filename = parse_request(packet)

        self.assertEqual(opcode, OP_WRQ)
        self.assertEqual(filename, "write_only/file.txt")

    def test_parse_invalid_requests(self):
        invalid_packets = (
            b"",
            b"\x00",
            b"\x00\x03",
            b"\x00\x01",
            b"\x00\x01\x00octet\x00",
            b"\x00\x01file.txt\x00\x00",
            b"\x00\x01file.txt\x00netascii\x00",
            b"\x00\x01file.txt\x00octet\x00blksize\x00512\x00",
        )

        for packet in invalid_packets:
            with self.subTest(packet=packet):
                with self.assertRaises(TFTPProtocolError):
                    parse_request(packet)

    def test_parse_opcode(self):
        self.assertEqual(parse_opcode(b"\x00\x01"), OP_RRQ)
        self.assertEqual(parse_opcode(b"\x00\x05"), OP_ERROR)

        with self.assertRaises(TFTPProtocolError):
            parse_opcode(b"\x00")

    def test_build_and_parse_data(self):
        content = b"Hello TFTP"

        packet = build_data(1, content)
        block, data = parse_data(packet)

        self.assertEqual(packet[:4], b"\x00\x03\x00\x01")
        self.assertEqual(block, 1)
        self.assertEqual(data, content)

    def test_data_boundaries(self):
        for size in (0, 1, 511, 512):
            with self.subTest(size=size):
                content = b"A" * size

                packet = build_data(1, content)
                block, data = parse_data(packet)

                self.assertEqual(block, 1)
                self.assertEqual(data, content)

    def test_invalid_data(self):
        invalid_packets = (
            b"",
            b"\x00\x03",
            b"\x00\x03\x00",
            b"\x00\x03\x00\x00",
            b"\x00\x03\x00\x01" + b"A" * 513,
            b"\x00\x04\x00\x01",
        )

        for packet in invalid_packets:
            with self.subTest(packet_length=len(packet)):
                with self.assertRaises(TFTPProtocolError):
                    parse_data(packet)

        with self.assertRaises(ValueError):
            build_data(1, b"A" * 513)

        with self.assertRaises(ValueError):
            build_data(0, b"")

        with self.assertRaises(ValueError):
            build_data(65536, b"")

    def test_build_and_parse_ack(self):
        for block in (0, 1, 512, 65535):
            with self.subTest(block=block):
                packet = build_ack(block)

                self.assertEqual(
                    packet,
                    b"\x00\x04" + block.to_bytes(2, "big"),
                )

                self.assertEqual(parse_ack(packet), block)

    def test_invalid_ack(self):
        invalid_packets = (
            b"",
            b"\x00\x04",
            b"\x00\x04\x00",
            b"\x00\x04\x00\x01\x00",
            b"\x00\x03\x00\x01",
        )

        for packet in invalid_packets:
            with self.subTest(packet_length=len(packet)):
                with self.assertRaises(TFTPProtocolError):
                    parse_ack(packet)

    def test_build_and_parse_error(self):
        cases = (
            (ERROR_FILE_NOT_FOUND, "File not found"),
            (ERROR_ACCESS_VIOLATION, "Access violation"),
            (ERROR_FILE_EXISTS, "File already exists"),
        )

        for code, expected_message in cases:
            with self.subTest(code=code):
                packet = build_error(code)

                self.assertEqual(
                    int.from_bytes(packet[:2], "big"),
                    OP_ERROR,
                )

                parsed_code, message = parse_error(packet)

                self.assertEqual(parsed_code, code)
                self.assertEqual(message, expected_message)

    def test_custom_error_message(self):
        packet = build_error(0, "Test error")

        code, message = parse_error(packet)

        self.assertEqual(code, 0)
        self.assertEqual(message, "Test error")

    def test_invalid_error(self):
        with self.assertRaises(ValueError):
            build_error(99)

        invalid_packets = (
            b"\x00\x05",
            b"\x00\x05\x00\x01",
            b"\x00\x05\x00\x01message",
            b"\x00\x05\x00\x01a\x00b\x00",
        )

        for packet in invalid_packets:
            with self.subTest(packet=packet):
                with self.assertRaises(TFTPProtocolError):
                    parse_error(packet)


if __name__ == "__main__":
    unittest.main(verbosity=2)
