
import os
import socket
import threading
import time

from config import (
    HOST,
    BLOCK_SIZE,
    MAX_BLOCK_NUMBER,
    MAX_FILE_SIZE,
    TRANSFER_TIMEOUT,
    MAX_RETRIES,
    SOCKET_POLL_INTERVAL,
    RECV_BUFFER_SIZE,
)

from protocol import (
    OP_RRQ,
    OP_WRQ,
    OP_DATA,
    OP_ACK,
    OP_ERROR,
    ERROR_UNDEFINED,
    ERROR_ILLEGAL_OPERATION,
    ERROR_UNKNOWN_TID,
    TFTPProtocolError,
    parse_opcode,
    parse_ack,
    parse_data,
    parse_error,
    build_data,
    build_ack,
    build_error,
)

from storage import Storage, StorageError


class TransferSession:
    def __init__(
        self,
        manager,
        transfer_socket,
        client_addr,
        opcode,
        filename,
        request_packet,
        resource,
        initial_packet,
        first_data=b"",
    ):
        self.manager = manager
        self.sock = transfer_socket
        self.client_addr = client_addr
        self.opcode = opcode
        self.filename = filename
        self.request_packet = request_packet
        self.resource = resource
        self.initial_packet = initial_packet
        self.first_data = first_data

        self.direction = "RRQ" if opcode == OP_RRQ else "WRQ"

        self.stop_event = threading.Event()
        self.thread = None

        self.send_lock = threading.Lock()
        self.state_lock = threading.Lock()

        self.initial_pending = True
        self.finished = False
        self.failure_reason = None

        self.sock.settimeout(SOCKET_POLL_INTERVAL)

    def send_packet(self, packet, address=None):
        if address is None:
            address = self.client_addr

        try:
            with self.send_lock:
                self.sock.sendto(packet, address)

            return True

        except OSError as error:
            self.failure_reason = str(error)
            return False

    def send_error(self, error_code, message=None, address=None):
        return self.send_packet(
            build_error(error_code, message),
            address,
        )

    def resend_initial(self):
        with self.state_lock:
            if self.finished or not self.initial_pending:
                return

            packet = self.initial_packet

        self.send_packet(packet)

    def stop(self):
        self.stop_event.set()

        with self.state_lock:
            if self.finished:
                return

        self.send_error(
            ERROR_UNDEFINED,
            "Server shutting down",
        )

    def wait_for_packet(
        self,
        outgoing_packet,
        expected_opcode,
        expected_block,
        duplicate_block,
    ):
        attempts = 1

        if not self.send_packet(outgoing_packet):
            return None

        deadline = time.monotonic() + TRANSFER_TIMEOUT

        while not self.stop_event.is_set():

            if time.monotonic() >= deadline:

                if attempts >= MAX_RETRIES + 1:
                    self.failure_reason = "Transfer timeout"
                    return None

                attempts += 1

                if not self.send_packet(outgoing_packet):
                    return None

                deadline = time.monotonic() + TRANSFER_TIMEOUT

            try:
                packet, address = self.sock.recvfrom(RECV_BUFFER_SIZE)

            except socket.timeout:
                continue

            except OSError:
                return None

            # Проверка IP-адреса и исходного порта
            if address != self.client_addr:
                self.send_error(
                    ERROR_UNKNOWN_TID,
                    address=address,
                )
                continue

            try:
                opcode = parse_opcode(packet)

            except TFTPProtocolError:
                self.send_error(ERROR_ILLEGAL_OPERATION)
                self.failure_reason = "Invalid packet"
                return None

            if opcode == OP_ERROR:
                try:
                    parse_error(packet)
                except TFTPProtocolError:
                    self.send_error(ERROR_ILLEGAL_OPERATION)
                    self.failure_reason = "Invalid ERROR packet"
                    return None

                self.failure_reason = "Client sent ERROR"
                return None

            if opcode != expected_opcode:
                self.send_error(ERROR_ILLEGAL_OPERATION)
                self.failure_reason = "Unexpected operation"
                return None

            try:
                if expected_opcode == OP_ACK:
                    block_number = parse_ack(packet)
                    data = None
                else:
                    block_number, data = parse_data(packet)

            except TFTPProtocolError:
                self.send_error(ERROR_ILLEGAL_OPERATION)
                self.failure_reason = "Invalid TFTP packet"
                return None

            # Получено ожидаемое подтверждение или блок
            if block_number == expected_block:
                with self.state_lock:
                    self.initial_pending = False

                return block_number, data

            # Повтор предыдущего блока
            if block_number == duplicate_block:
                if attempts < MAX_RETRIES + 1:
                    attempts += 1

                    if not self.send_packet(outgoing_packet):
                        return None

                    deadline = time.monotonic() + TRANSFER_TIMEOUT

        return None

    def run_rrq(self):
        file = self.resource
        block_number = 1
        data = self.first_data

        while not self.stop_event.is_set():

            # Проверка ограничения нумерации TFTP
            if (
                block_number == MAX_BLOCK_NUMBER
                and len(data) == BLOCK_SIZE
            ):
                self.send_error(
                    ERROR_ILLEGAL_OPERATION,
                    "File is too large for standard TFTP",
                )
                self.failure_reason = "File exceeds TFTP block limit"
                return False

            packet = build_data(block_number, data)

            result = self.wait_for_packet(
                packet,
                OP_ACK,
                block_number,
                block_number - 1,
            )

            if result is None:
                return False

            # Получен ACK последнего блока
            if len(data) < BLOCK_SIZE:
                return True

            block_number += 1
            data = file.read(BLOCK_SIZE)

        return False

    def dally_after_upload(self, block_number, last_data):
        ack_packet = build_ack(block_number)
        ack_attempts = 1

        if not self.send_packet(ack_packet):
            return False

        # Ожидание повторного последнего DATA после потери ACK
        deadline = time.monotonic() + TRANSFER_TIMEOUT * (MAX_RETRIES + 1)

        while not self.stop_event.is_set():

            if time.monotonic() >= deadline:
                break

            try:
                packet, address = self.sock.recvfrom(RECV_BUFFER_SIZE)

            except socket.timeout:
                continue

            except OSError:
                break

            if address != self.client_addr:
                self.send_error(
                    ERROR_UNKNOWN_TID,
                    address=address,
                )
                continue

            try:
                opcode = parse_opcode(packet)

            except TFTPProtocolError:
                continue

            if opcode == OP_ERROR:
                break

            if opcode != OP_DATA:
                continue

            try:
                received_block, received_data = parse_data(packet)

            except TFTPProtocolError:
                continue

            # Повторно подтверждаем последний DATA
            if (
                received_block == block_number
                and received_data == last_data
                and ack_attempts < MAX_RETRIES + 1
            ):
                ack_attempts += 1
                self.send_packet(ack_packet)

        return True

    def run_wrq(self):
        upload = self.resource
        block_number = 0
        response_packet = build_ack(0)

        while not self.stop_event.is_set():

            result = self.wait_for_packet(
                response_packet,
                OP_DATA,
                block_number + 1,
                block_number,
            )

            if result is None:
                return False

            received_block, data = result

            # Проверка ограничения нумерации TFTP
            if (
                received_block == MAX_BLOCK_NUMBER
                and len(data) == BLOCK_SIZE
            ):
                self.send_error(
                    ERROR_ILLEGAL_OPERATION,
                    "File is too large for standard TFTP",
                )
                self.failure_reason = "File exceeds TFTP block limit"
                return False

            # Сохраняем данные во временный файл
            upload.write(data)

            block_number = received_block

            # Последний блок содержит меньше 512 байт
            if len(data) < BLOCK_SIZE:
                upload.publish()

                return self.dally_after_upload(
                    block_number,
                    data,
                )

            response_packet = build_ack(block_number)

        return False

    def run(self):
        try:
            if self.opcode == OP_RRQ:
                success = self.run_rrq()
            else:
                success = self.run_wrq()

            if success:
                print(
                    f"[INFO] {self.direction} завершён: "
                    f"{self.client_addr[0]}:{self.client_addr[1]} "
                    f"{self.filename}",
                    flush=True,
                )

            elif not self.stop_event.is_set():
                print(
                    f"[ERROR] Ошибка передачи {self.direction}: "
                    f"{self.client_addr[0]}:{self.client_addr[1]} "
                    f"{self.filename}. {self.failure_reason}",
                    flush=True,
                )

        except StorageError as error:
            self.send_error(error.error_code, error.message)

            print(
                f"[ERROR] Ошибка файловой системы: "
                f"{self.filename}: {error.message}",
                flush=True,
            )

        except OSError as error:
            self.send_error(ERROR_UNDEFINED)

            print(
                f"[ERROR] Системная ошибка передачи "
                f"{self.filename}: {error}",
                flush=True,
            )

        except Exception as error:
            self.send_error(ERROR_UNDEFINED)

            print(
                f"[ERROR] Непредвиденная ошибка передачи "
                f"{self.filename}: {error}",
                flush=True,
            )

        finally:
            with self.state_lock:
                self.finished = True

            try:
                if self.direction == "RRQ":
                    self.resource.close()
                else:
                    self.resource.cleanup()

            except OSError:
                pass

            try:
                self.sock.close()
            except OSError:
                pass

            self.manager.remove_session(self)


class TransferManager:
    def __init__(self):
        self.storage = Storage()

        self.sessions = {}
        self.lock = threading.Lock()
        self.stopping = threading.Event()

    def send_request_error(
        self,
        server_socket,
        client_addr,
        error_code,
        message=None,
    ):
        try:
            server_socket.sendto(
                build_error(error_code, message),
                client_addr,
            )

        except OSError as error:
            print(
                f"[ERROR] Не удалось отправить ERROR клиенту "
                f"{client_addr}: {error}",
                flush=True,
            )

    def handle_request(
        self,
        server_socket,
        client_addr,
        opcode,
        filename,
        request_packet,
    ):
        if self.stopping.is_set():
            return

        key = (client_addr[0], client_addr[1])

        with self.lock:

            # Повторно проверяем остановку внутри блокировки
            if self.stopping.is_set():
                return

            # Проверка активной передачи от этого endpoint
            existing = self.sessions.get(key)

            if existing is not None:

                # Повтор первоначального запроса
                if existing.request_packet == request_packet:
                    existing.resend_initial()
                    return

                self.send_request_error(
                    server_socket,
                    client_addr,
                    ERROR_ILLEGAL_OPERATION,
                    "Another transfer is already active",
                )
                return

            resource = None
            transfer_socket = None
            session = None

            try:
                first_data = b""

                if opcode == OP_RRQ:
                    resource = self.storage.open_read_file(filename)

                    file_size = os.fstat(resource.fileno()).st_size

                    if file_size > MAX_FILE_SIZE:
                        raise StorageError(ERROR_ILLEGAL_OPERATION)

                    first_data = resource.read(BLOCK_SIZE)
                    initial_packet = build_data(1, first_data)

                elif opcode == OP_WRQ:
                    resource = self.storage.begin_upload(filename)
                    initial_packet = build_ack(0)

                else:
                    raise StorageError(ERROR_ILLEGAL_OPERATION)

                # Отдельный UDP-сокет с временным TID
                transfer_socket = socket.socket(
                    socket.AF_INET,
                    socket.SOCK_DGRAM,
                )

                transfer_socket.bind((HOST, 0))

                local_port = transfer_socket.getsockname()[1]

                session = TransferSession(
                    manager=self,
                    transfer_socket=transfer_socket,
                    client_addr=client_addr,
                    opcode=opcode,
                    filename=filename,
                    request_packet=request_packet,
                    resource=resource,
                    initial_packet=initial_packet,
                    first_data=first_data,
                )

                self.sessions[key] = session

                session.thread = threading.Thread(
                    target=session.run,
                    name=f"TFTP-{client_addr[0]}-{client_addr[1]}",
                )

                print(
                    f"[INFO] Начало {session.direction}: "
                    f"{client_addr[0]}:{client_addr[1]} "
                    f"{filename}, TID={local_port}",
                    flush=True,
                )

                session.thread.start()

            except StorageError as error:
                if session is not None and self.sessions.get(key) is session:
                    self.sessions.pop(key)

                if resource is not None:
                    try:
                        if opcode == OP_RRQ:
                            resource.close()
                        else:
                            resource.cleanup()
                    except OSError:
                        pass

                if transfer_socket is not None:
                    transfer_socket.close()

                self.send_request_error(
                    server_socket,
                    client_addr,
                    error.error_code,
                    error.message,
                )

            except Exception as error:
                if session is not None and self.sessions.get(key) is session:
                    self.sessions.pop(key)

                if resource is not None:
                    try:
                        if opcode == OP_RRQ:
                            resource.close()
                        else:
                            resource.cleanup()
                    except OSError:
                        pass

                if transfer_socket is not None:
                    transfer_socket.close()

                self.send_request_error(
                    server_socket,
                    client_addr,
                    ERROR_UNDEFINED,
                )

                print(
                    f"[ERROR] Не удалось создать передачу: {error}",
                    flush=True,
                )

    def remove_session(self, session):
        key = (session.client_addr[0], session.client_addr[1])

        with self.lock:
            if self.sessions.get(key) is session:
                del self.sessions[key]

    def shutdown(self):
        self.stopping.set()

        with self.lock:
            sessions = list(self.sessions.values())

        # Отправляем клиентам уведомление об остановке
        for session in sessions:
            session.stop()

        # Дожидаемся завершения всех рабочих потоков
        for session in sessions:
            if session.thread is not None:
                session.thread.join()
