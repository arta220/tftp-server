
import socket
import struct
import tempfile
import threading
import time
import unittest

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from server import TFTPServer
from storage import Storage


SERVER_HOST = "127.0.0.1"
BLOCK_SIZE = 512


class TFTPError(Exception):
    def __init__(self, code, message):
        self.code = code
        self.message = message
        super().__init__(f"TFTP ERROR {code}: {message}")


class TFTPIntegrationTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "server_files"

        self.root.mkdir()

        for directory in ("read_write", "read_only", "write_only"):
            (self.root / directory).mkdir()

        self.clients = []

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind((SERVER_HOST, 0))
            self.port = probe.getsockname()[1]

        self.storage_patch = patch(
            "transfer.Storage",
            return_value=Storage(self.root),
        )

        self.port_patch = patch("server.PORT", self.port)

        self.storage_patch.start()
        self.port_patch.start()

        self.server = TFTPServer()

        self.server_thread = threading.Thread(
            target=self.server.run,
            daemon=True,
        )

        self.server_thread.start()

        deadline = time.monotonic() + 3

        while time.monotonic() < deadline:
            if (
                self.server.sock is not None
                and self.server.sock.getsockname()[1] == self.port
            ):
                break

            if not self.server_thread.is_alive():
                self.fail("Сервер неожиданно завершился")

            time.sleep(0.01)

        else:
            self.fail("Сервер не запустился вовремя")

    def tearDown(self):
        self.server.stop()
        self.server_thread.join(timeout=3)

        for client in self.clients:
            client.close()

        self.port_patch.stop()
        self.storage_patch.stop()

        self.temp.cleanup()

    def new_client(self):
        sock = socket.socket(
            socket.AF_INET,
            socket.SOCK_DGRAM,
        )

        sock.bind((SERVER_HOST, 0))
        sock.settimeout(5)

        self.clients.append(sock)

        return sock

    def receive(self, sock, allow_error=False):
        packet, address = sock.recvfrom(2048)

        if len(packet) < 2:
            raise AssertionError("Сервер прислал слишком короткий пакет")

        opcode = struct.unpack("!H", packet[:2])[0]

        if opcode == 5:
            if len(packet) < 5 or packet[-1] != 0:
                raise AssertionError("Некорректный ERROR-пакет")

            if allow_error:
                return packet, address

            code = struct.unpack("!H", packet[2:4])[0]
            message = packet[4:-1].decode("ascii", errors="replace")

            raise TFTPError(code, message)

        return packet, address

    def make_request(self, opcode, filename):
        return (
            struct.pack("!H", opcode)
            + filename.encode()
            + b"\0octet\0"
        )

    def rrq(self, filename):
        sock = self.new_client()

        request = self.make_request(1, filename)
        sock.sendto(request, (SERVER_HOST, self.port))

        result = bytearray()
        expected_block = 1
        transfer_id = None

        while True:
            packet, address = self.receive(sock)

            if transfer_id is None:
                transfer_id = address
            else:
                self.assertEqual(address, transfer_id)

            self.assertGreaterEqual(len(packet), 4)

            opcode, block = struct.unpack("!HH", packet[:4])

            self.assertEqual(opcode, 3)
            self.assertEqual(block, expected_block)

            data = packet[4:]
            self.assertLessEqual(len(data), BLOCK_SIZE)

            result.extend(data)

            sock.sendto(
                struct.pack("!HH", 4, block),
                transfer_id,
            )

            if len(data) < BLOCK_SIZE:
                break

            expected_block += 1

        return bytes(result)

    def wrq(self, filename, content):
        sock = self.new_client()

        request = self.make_request(2, filename)
        sock.sendto(request, (SERVER_HOST, self.port))

        packet, transfer_id = self.receive(sock)

        self.assertEqual(len(packet), 4)

        opcode, block = struct.unpack("!HH", packet)

        self.assertEqual(opcode, 4)
        self.assertEqual(block, 0)

        chunks = [
            content[i:i + BLOCK_SIZE]
            for i in range(0, len(content), BLOCK_SIZE)
        ]

        if not chunks or len(content) % BLOCK_SIZE == 0:
            chunks.append(b"")

        for number, chunk in enumerate(chunks, 1):
            data_packet = (
                struct.pack("!HH", 3, number)
                + chunk
            )

            sock.sendto(data_packet, transfer_id)

            packet, address = self.receive(sock)

            self.assertEqual(address, transfer_id)
            self.assertEqual(len(packet), 4)

            opcode, ack_block = struct.unpack("!HH", packet)

            self.assertEqual(opcode, 4)
            self.assertEqual(ack_block, number)

    def test_transfer_different_sizes(self):
        sizes = (0, 511, 512, 513, 1024, 1025)

        for size in sizes:
            with self.subTest(size=size):
                content = bytes(i % 256 for i in range(size))

                read_name = f"read_write/rrq_{size}.bin"
                write_name = f"write_only/wrq_{size}.bin"

                (self.root / read_name).write_bytes(content)

                received = self.rrq(read_name)

                self.assertEqual(received, content)

                self.wrq(write_name, content)

                saved = (self.root / write_name).read_bytes()

                self.assertEqual(saved, content)

        print("Передача файлов разных размеров пройдена")

    def test_access_and_file_errors(self):
        (self.root / "read_write" / "existing.txt").write_bytes(b"test")

        cases = (
            (1, "read_write/missing.txt", 1),
            (1, "write_only/existing.txt", 2),
            (1, "../outside.txt", 2),
            (1, "/etc/passwd", 2),
            (1, "unknown/file.txt", 2),
            (2, "read_only/new.txt", 2),
            (2, "read_write/existing.txt", 6),
        )

        for opcode, filename, expected_code in cases:
            with self.subTest(filename=filename, opcode=opcode):
                sock = self.new_client()

                sock.sendto(
                    self.make_request(opcode, filename),
                    (SERVER_HOST, self.port),
                )

                with self.assertRaises(TFTPError) as context:
                    self.receive(sock)

                self.assertEqual(
                    context.exception.code,
                    expected_code,
                )

        print("Проверка ошибок и доступа пройдена")

    def test_symbolic_link_protection(self):
        outside = Path(self.temp.name) / "outside.txt"
        outside.write_bytes(b"secret")

        link = self.root / "read_only" / "link.txt"
        link.symlink_to(outside)

        sock = self.new_client()

        sock.sendto(
            self.make_request(1, "read_only/link.txt"),
            (SERVER_HOST, self.port),
        )

        with self.assertRaises(TFTPError) as context:
            self.receive(sock)

        self.assertEqual(context.exception.code, 2)

        print("Защита от символьных ссылок пройдена")

    def test_parallel_clients(self):
        content = b"Parallel transfer test" * 100

        for number in range(4):
            filename = f"read_write/client_{number}.txt"
            (self.root / filename).write_bytes(content)

        def download(number):
            return self.rrq(f"read_write/client_{number}.txt")

        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(download, range(4)))

        for result in results:
            self.assertEqual(result, content)

        print("Проверка четырёх одновременных клиентов пройдена")

    def test_unknown_transfer_id(self):
        content = b"TID test"
        (self.root / "read_write" / "tid.txt").write_bytes(content)

        first_client = self.new_client()

        first_client.sendto(
            self.make_request(1, "read_write/tid.txt"),
            (SERVER_HOST, self.port),
        )

        packet, transfer_id = self.receive(first_client)

        self.assertEqual(struct.unpack("!H", packet[:2])[0], 3)

        second_client = self.new_client()

        second_client.sendto(
            struct.pack("!HH", 4, 1),
            transfer_id,
        )

        error_packet, error_address = self.receive(
            second_client,
            allow_error=True,
        )

        self.assertEqual(error_address, transfer_id)
        self.assertEqual(struct.unpack("!H", error_packet[:2])[0], 5)
        self.assertEqual(struct.unpack("!H", error_packet[2:4])[0], 5)

        first_client.sendto(
            struct.pack("!HH", 4, 1),
            transfer_id,
        )

        print("Проверка неизвестного TID пройдена")


if __name__ == "__main__":
    unittest.main(verbosity=2)
