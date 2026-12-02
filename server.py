
import socket

from config import (
    HOST,
    PORT,
    SOCKET_POLL_INTERVAL,
    RECV_BUFFER_SIZE,
)

from protocol import (
    OP_RRQ,
    OP_WRQ,
    OP_DATA,
    OP_ACK,
    OP_ERROR,
    ERROR_ILLEGAL_OPERATION,
    ERROR_UNKNOWN_TID,
    TFTPProtocolError,
    parse_opcode,
    parse_request,
    build_error,
)

from transfer import TransferManager


class TFTPServer:
    def __init__(self):
        self.manager = TransferManager()
        self.sock = None
        self.stopping = False

    def send_error(self, client_addr, error_code, message=None):
        if self.sock is None:
            return

        try:
            self.sock.sendto(
                build_error(error_code, message),
                client_addr,
            )

        except OSError as error:
            print(
                f"[ERROR] Не удалось отправить ответ "
                f"{client_addr[0]}:{client_addr[1]}: {error}",
                flush=True,
            )

    def handle_packet(self, packet, client_addr):
        client_ip, client_port = client_addr

        try:
            opcode = parse_opcode(packet)

        except TFTPProtocolError:
            print(
                f"[ERROR] Некорректный пакет от "
                f"{client_ip}:{client_port}",
                flush=True,
            )

            self.send_error(
                client_addr,
                ERROR_ILLEGAL_OPERATION,
            )
            return

        # DATA, ACK и ERROR не являются первоначальными запросами.
        # На основном порту они означают обращение к неправильному TID.
        if opcode in (OP_DATA, OP_ACK, OP_ERROR):
            print(
                f"[ERROR] Неизвестный TID от "
                f"{client_ip}:{client_port}",
                flush=True,
            )

            self.send_error(
                client_addr,
                ERROR_UNKNOWN_TID,
            )
            return

        if opcode not in (OP_RRQ, OP_WRQ):
            print(
                f"[ERROR] Неизвестная операция от "
                f"{client_ip}:{client_port}: {opcode}",
                flush=True,
            )

            self.send_error(
                client_addr,
                ERROR_ILLEGAL_OPERATION,
            )
            return

        try:
            request_opcode, filename = parse_request(packet)

        except TFTPProtocolError as error:
            print(
                f"[ERROR] Некорректный запрос от "
                f"{client_ip}:{client_port}: {error}",
                flush=True,
            )

            self.send_error(
                client_addr,
                ERROR_ILLEGAL_OPERATION,
                str(error),
            )
            return

        operation = "RRQ" if request_opcode == OP_RRQ else "WRQ"

        print(
            f"[INFO] Получен запрос {operation} от "
            f"{client_ip}:{client_port}: {filename}",
            flush=True,
        )

        self.manager.handle_request(
            self.sock,
            client_addr,
            request_opcode,
            filename,
            packet,
        )

    def start(self):
        self.sock = socket.socket(
            socket.AF_INET,
            socket.SOCK_DGRAM,
        )

        self.sock.setsockopt(
            socket.SOL_SOCKET,
            socket.SO_REUSEADDR,
            1,
        )

        self.sock.bind((HOST, PORT))
        self.sock.settimeout(SOCKET_POLL_INTERVAL)

        print(
            f"[INFO] TFTP-сервер запущен на UDP {HOST}:{PORT}",
            flush=True,
        )

   
    def run(self):
        try:
            self.start()

            while not self.stopping:

                try:
                    packet, client_addr = self.sock.recvfrom(
                        RECV_BUFFER_SIZE
                    )

                except socket.timeout:
                    continue

                except OSError as error:
                    if self.stopping:
                        break

                    print(
                        f"[ERROR] Ошибка UDP-сокета: {error}",
                        flush=True,
                    )
                    continue

                try:
                    self.handle_packet(packet, client_addr)

                except Exception as error:
                    print(
                        f"[ERROR] Ошибка обработки запроса: {error}",
                        flush=True,
                    )

        finally:
            self.stop()


    def stop(self):
        if self.stopping:
            return

        self.stopping = True

        # Завершаем все активные передачи
        self.manager.shutdown()

        # Закрываем основной UDP-сокет
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass

            self.sock = None

        print(
            "[INFO] TFTP-сервер остановлен",
            flush=True,
        )
