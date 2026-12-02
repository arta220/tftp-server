from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SERVER_FILES_DIR = BASE_DIR / "server_files"

HOST = "0.0.0.0"
PORT = 6767

BLOCK_SIZE = 512
MAX_BLOCK_NUMBER = 65535

# Максимальный размер файла без перехода номера блока через 65535
MAX_FILE_SIZE = MAX_BLOCK_NUMBER * BLOCK_SIZE - 1

TRANSFER_TIMEOUT = 3.0
MAX_RETRIES = 2

SOCKET_POLL_INTERVAL = 0.2
TRANSFER_DALLY_TIME = TRANSFER_TIMEOUT * MAX_RETRIES

RECV_BUFFER_SIZE = 65535

TEMP_FILE_PREFIX = ".tftp-upload-"

READABLE_DIRECTORIES = (
    "read_write",
    "read_only",
)

WRITABLE_DIRECTORIES = (
    "read_write",
    "write_only",
)