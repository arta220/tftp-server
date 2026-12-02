
import os
import struct


# Коды операций TFTP
OP_RRQ = 1
OP_WRQ = 2
OP_DATA = 3
OP_ACK = 4
OP_ERROR = 5


# Коды ошибок TFTP
ERROR_UNDEFINED = 0
ERROR_FILE_NOT_FOUND = 1
ERROR_ACCESS_VIOLATION = 2
ERROR_DISK_FULL = 3
ERROR_ILLEGAL_OPERATION = 4
ERROR_UNKNOWN_TID = 5
ERROR_FILE_EXISTS = 6


# Стандартные сообщения об ошибках
ERROR_MESSAGES = {
    ERROR_UNDEFINED: "Not defined",
    ERROR_FILE_NOT_FOUND: "File not found",
    ERROR_ACCESS_VIOLATION: "Access violation",
    ERROR_DISK_FULL: "Disk full or allocation exceeded",
    ERROR_ILLEGAL_OPERATION: "Illegal TFTP operation",
    ERROR_UNKNOWN_TID: "Unknown transfer ID",
    ERROR_FILE_EXISTS: "File already exists",
}


class TFTPProtocolError(Exception):
    def __init__(self, message, error_code=ERROR_ILLEGAL_OPERATION):
        super().__init__(message)
        self.error_code = error_code


def parse_opcode(packet):
    if len(packet) < 2:
        raise TFTPProtocolError("Packet is too short")

    return struct.unpack("!H", packet[:2])[0]


def parse_request(packet):
    opcode = parse_opcode(packet)

    if opcode not in (OP_RRQ, OP_WRQ):
        raise TFTPProtocolError("Expected RRQ or WRQ")

    try:
        filename_end = packet.index(b"\0", 2)
        mode_end = packet.index(b"\0", filename_end + 1)
    except ValueError:
        raise TFTPProtocolError("Invalid request format")

    if mode_end != len(packet) - 1:
        raise TFTPProtocolError("TFTP options are not supported")

    filename_bytes = packet[2:filename_end]
    mode_bytes = packet[filename_end + 1:mode_end]

    if not filename_bytes or not mode_bytes:
        raise TFTPProtocolError("Empty filename or mode")

    try:
        mode = mode_bytes.decode("ascii").lower()
    except UnicodeDecodeError:
        raise TFTPProtocolError("Invalid transfer mode")

    if mode != "octet":
        raise TFTPProtocolError("Only octet mode is supported")

    filename = os.fsdecode(filename_bytes)

    return opcode, filename


def build_data(block_number, data):
    if not 1 <= block_number <= 65535:
        raise ValueError("Invalid DATA block number")

    data = bytes(data)

    if len(data) > 512:
        raise ValueError("DATA payload cannot exceed 512 bytes")

    return struct.pack("!HH", OP_DATA, block_number) + data


def parse_data(packet):
    if len(packet) < 4 or len(packet) > 516:
        raise TFTPProtocolError("Invalid DATA packet size")

    opcode = parse_opcode(packet)

    if opcode != OP_DATA:
        raise TFTPProtocolError("Expected DATA packet")

    block_number = struct.unpack("!H", packet[2:4])[0]

    if block_number == 0:
        raise TFTPProtocolError("Invalid DATA block number")

    return block_number, packet[4:]


def build_ack(block_number):
    if not 0 <= block_number <= 65535:
        raise ValueError("Invalid ACK block number")

    return struct.pack("!HH", OP_ACK, block_number)


def parse_ack(packet):
    if len(packet) != 4:
        raise TFTPProtocolError("Invalid ACK packet size")

    opcode = parse_opcode(packet)

    if opcode != OP_ACK:
        raise TFTPProtocolError("Expected ACK packet")

    block_number = struct.unpack("!H", packet[2:4])[0]

    return block_number


def build_error(error_code, message=None):
    if error_code not in ERROR_MESSAGES:
        raise ValueError("Invalid TFTP error code")

    if message is None:
        message = ERROR_MESSAGES[error_code]

    message = str(message).replace("\0", " ")
    message_bytes = message.encode("ascii", errors="replace")

    return (
        struct.pack("!HH", OP_ERROR, error_code)
        + message_bytes
        + b"\0"
    )


def parse_error(packet):
    if len(packet) < 5:
        raise TFTPProtocolError("Invalid ERROR packet size")

    opcode = parse_opcode(packet)

    if opcode != OP_ERROR:
        raise TFTPProtocolError("Expected ERROR packet")

    if packet[-1] != 0:
        raise TFTPProtocolError("ERROR message is not terminated")

    message_bytes = packet[4:-1]

    if b"\0" in message_bytes:
        raise TFTPProtocolError("Invalid ERROR message")

    error_code = struct.unpack("!H", packet[2:4])[0]
    message = message_bytes.decode("ascii", errors="replace")

    return error_code, message
