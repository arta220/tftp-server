
import socket
import struct
import tempfile
import threading
import time
import unittest

from pathlib import Path
from unittest.mock import patch

from server import TFTPServer
from storage import Storage


HOST = "127.0.0.1"


class TFTPError(Exception):
    def __init__(self, code, message):
        self.code = code
        self.message = message
        super().__init__(f"TFTP ERROR {code}: {message}")


class TFTPReliabilityTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "server_files"
        self.root.mkdir()

        self.clients = []

        for directory in ("read_write", "read_only", "write_only"):
            (self.root / directory).mkdir()

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind((HOST, 0))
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
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((HOST, 0))

        # Клиент должен ждать дольше серверного тайм-аута
        sock.settimeout(7)

        self.clients.append(sock)
        return sock

    def request(self, opcode, filename):
        return (
            struct.pack("!H", opcode)
            + filename.encode()
            + b"\0octet\0"
        )

    def receive(self, sock):
        packet, address = sock.recvfrom(2048)

        if len(packet) < 2:
            raise AssertionError("Слишком короткий пакет")

        opcode = struct.unpack("!H", packet[:2])[0]

        if opcode == 5:
            if len(packet) < 5 or packet[-1] != 0:
                raise AssertionError("Некорректный ERROR-пакет")

            code = struct.unpack("!H", packet[2:4])[0]
            message = packet[4:-1].decode("ascii", errors="replace")

            raise TFTPError(code, message)

        return packet, address

    def test_duplicate_data(self):
        client = self.new_client()

        content = b"A" * 512
        final_data = b"final"

        client.sendto(
            self.request(2, "write_only/duplicate.txt"),
            (HOST, self.port),
        )

        packet, tid = self.receive(client)

        self.assertEqual(struct.unpack("!HH", packet), (4, 0))

        data1 = struct.pack("!HH", 3, 1) + content

        # Отправляем первый блок
        client.sendto(data1, tid)

        packet, address = self.receive(client)

        self.assertEqual(address, tid)
        self.assertEqual(struct.unpack("!HH", packet), (4, 1))

        # Повторно отправляем уже принятый блок
        client.sendto(data1, tid)

        packet, address = self.receive(client)

        self.assertEqual(address, tid)
        self.assertEqual(struct.unpack("!HH", packet), (4, 1))

        # Передаём следующий блок
        data2 = struct.pack("!HH", 3, 2) + final_data

        client.sendto(data2, tid)

        packet, address = self.receive(client)

        self.assertEqual(address, tid)
        self.assertEqual(struct.unpack("!HH", packet), (4, 2))

        saved = (
            self.root / "write_only" / "duplicate.txt"
        ).read_bytes()

        self.assertEqual(saved, content + final_data)

        print("Повторный DATA обработан корректно")

    def test_simultaneous_write_same_filename(self):
        client1 = self.new_client()
        client2 = self.new_client()

        filename = "write_only/shared.txt"

        # Два клиента начинают запись одного файла
        for client in (client1, client2):
            client.sendto(
                self.request(2, filename),
                (HOST, self.port),
            )

        packet1, tid1 = self.receive(client1)
        packet2, tid2 = self.receive(client2)

        self.assertEqual(struct.unpack("!HH", packet1), (4, 0))
        self.assertEqual(struct.unpack("!HH", packet2), (4, 0))

        content1 = b"First client"
        content2 = b"Second client"

        # Оба клиента отправляют последний DATA
        client1.sendto(struct.pack("!HH", 3, 1) + content1, tid1)
        client2.sendto(struct.pack("!HH", 3, 1) + content2, tid2)

        results = []

        for client in (client1, client2):
            try:
                packet, address = self.receive(client)

                self.assertEqual(struct.unpack("!HH", packet), (4, 1))
                results.append(("success", 0))

            except TFTPError as error:
                results.append(("error", error.code))

        self.assertEqual(
            sorted(result[0] for result in results),
            ["error", "success"],
        )

        errors = [
            code for result, code in results
            if result == "error"
        ]

        self.assertEqual(errors, [6])

        saved = (
            self.root / "write_only" / "shared.txt"
        ).read_bytes()

        self.assertIn(saved, (content1, content2))

        print("Защита от одновременной записи одного файла пройдена")

    def test_second_request_same_endpoint(self):
        (self.root / "read_write" / "first.txt").write_bytes(b"first")
        (self.root / "read_write" / "second.txt").write_bytes(b"second")

        client = self.new_client()

        # Первый запрос
        client.sendto(
            self.request(1, "read_write/first.txt"),
            (HOST, self.port),
        )

        packet, tid = self.receive(client)

        self.assertEqual(struct.unpack("!HH", packet[:4]), (3, 1))

        # Второй запрос с того же IP и исходного порта
        client.sendto(
            self.request(1, "read_write/second.txt"),
            (HOST, self.port),
        )

        with self.assertRaises(TFTPError) as context:
            self.receive(client)

        self.assertEqual(context.exception.code, 4)

        # Завершаем первую передачу
        client.sendto(struct.pack("!HH", 4, 1), tid)

        print("Запрет второй передачи от занятого endpoint пройден")

    def test_repeated_initial_request(self):
        content = b"Repeated request test"

        (self.root / "read_write" / "repeat.txt").write_bytes(content)

        client = self.new_client()
        request = self.request(1, "read_write/repeat.txt")

        # Первоначальный запрос
        client.sendto(request, (HOST, self.port))

        packet1, tid1 = self.receive(client)

        self.assertEqual(struct.unpack("!HH", packet1[:4]), (3, 1))

        # Повтор первоначального запроса
        client.sendto(request, (HOST, self.port))

        packet2, tid2 = self.receive(client)

        self.assertEqual(tid1, tid2)
        self.assertEqual(packet1, packet2)

        # Подтверждаем первый блок
        client.sendto(struct.pack("!HH", 4, 1), tid1)

        print("Повтор первоначального RRQ обработан корректно")

    def test_rrq_retransmission_after_lost_ack(self):
        content = b"Retry RRQ test"

        (self.root / "read_write" / "retry.txt").write_bytes(content)

        client = self.new_client()

        client.sendto(
            self.request(1, "read_write/retry.txt"),
            (HOST, self.port),
        )

        # Получаем первый DATA, но намеренно не отправляем ACK
        packet1, tid1 = self.receive(client)

        self.assertEqual(struct.unpack("!HH", packet1[:4]), (3, 1))
        self.assertEqual(packet1[4:], content)

        # Ждём повторную отправку DATA после тайм-аута
        packet2, tid2 = self.receive(client)

        self.assertEqual(tid1, tid2)
        self.assertEqual(packet1, packet2)

        # Подтверждаем повторно полученный DATA
        client.sendto(struct.pack("!HH", 4, 1), tid1)

        print("Повторная отправка DATA после потери ACK пройдена")

    def test_wrq_retransmission_after_lost_ack0(self):
        client = self.new_client()

        client.sendto(
            self.request(2, "write_only/retry.txt"),
            (HOST, self.port),
        )

        # Получаем ACK0, но считаем его потерянным
        packet1, tid1 = self.receive(client)

        self.assertEqual(struct.unpack("!HH", packet1), (4, 0))

        # Ждём повторный ACK0
        packet2, tid2 = self.receive(client)

        self.assertEqual(tid1, tid2)
        self.assertEqual(packet1, packet2)

        # Продолжаем передачу
        content = b"WRQ retry test"

        client.sendto(
            struct.pack("!HH", 3, 1) + content,
            tid1,
        )

        packet, address = self.receive(client)

        self.assertEqual(address, tid1)
        self.assertEqual(struct.unpack("!HH", packet), (4, 1))

        saved = (
            self.root / "write_only" / "retry.txt"
        ).read_bytes()

        self.assertEqual(saved, content)

        print("Повторная отправка ACK0 после потери подтверждена")

    def test_shutdown_removes_temporary_upload(self):
        client = self.new_client()

        client.sendto(
            self.request(2, "write_only/interrupted.txt"),
            (HOST, self.port),
        )

        packet, tid = self.receive(client)

        self.assertEqual(struct.unpack("!HH", packet), (4, 0))

        # Проверяем появление временного файла
        temp_files = list(
            (self.root / "write_only").glob(".tftp-upload-*")
        )

        self.assertEqual(len(temp_files), 1)

        # Останавливаем сервер во время незавершённой передачи
        self.server.stop()
        self.server_thread.join(timeout=3)

        self.assertFalse(self.server_thread.is_alive())

        # Проверяем уведомление клиента
        packet, address = client.recvfrom(2048)

        self.assertEqual(address, tid)
        self.assertEqual(struct.unpack("!HH", packet[:4])[0], 5)
        self.assertEqual(struct.unpack("!H", packet[2:4])[0], 0)

        # Временный файл должен быть удалён
        temp_files = list(
            (self.root / "write_only").glob(".tftp-upload-*")
        )

        self.assertEqual(temp_files, [])

        self.assertFalse(
            (self.root / "write_only" / "interrupted.txt").exists()
        )

        print("Остановка сервера и очистка временного файла пройдены")


if __name__ == "__main__":
    unittest.main(verbosity=2)
