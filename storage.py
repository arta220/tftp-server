
import errno
import os
import secrets
import stat

from config import (
    SERVER_FILES_DIR,
    READABLE_DIRECTORIES,
    WRITABLE_DIRECTORIES,
    TEMP_FILE_PREFIX,
)

from protocol import (
    ERROR_UNDEFINED,
    ERROR_FILE_NOT_FOUND,
    ERROR_ACCESS_VIOLATION,
    ERROR_DISK_FULL,
    ERROR_FILE_EXISTS,
    ERROR_MESSAGES,
)


class StorageError(Exception):
    def __init__(self, error_code):
        self.error_code = error_code
        self.message = ERROR_MESSAGES[error_code]
        super().__init__(self.message)


def get_os_error_code(error):
    if error.errno in (
        errno.ENOSPC,
        errno.EDQUOT,
        errno.EFBIG,
    ):
        return ERROR_DISK_FULL

    if error.errno in (
        errno.EACCES,
        errno.EPERM,
        errno.ELOOP,
        errno.ENOTDIR,
        errno.EROFS,
    ):
        return ERROR_ACCESS_VIOLATION

    return ERROR_UNDEFINED


class UploadFile:
    def __init__(self, directory_fd, file_fd, temp_name, final_name):
        self.directory_fd = directory_fd
        self.file_fd = file_fd
        self.temp_name = temp_name
        self.final_name = final_name
        self.published = False

    def write(self, data):
        data = memoryview(data)

        try:
            while data:
                written = os.write(self.file_fd, data)

                if written == 0:
                    raise OSError(errno.EIO, "Write failed")

                data = data[written:]

        except OSError as error:
            raise StorageError(get_os_error_code(error)) from error

    def publish(self):
        try:
            os.fsync(self.file_fd)
            os.close(self.file_fd)
            self.file_fd = None

            # Создание конечного файла без перезаписи
            os.link(
                self.temp_name,
                self.final_name,
                src_dir_fd=self.directory_fd,
                dst_dir_fd=self.directory_fd,
                follow_symlinks=False,
            )

            self.published = True

            return

        except FileExistsError:
            raise StorageError(ERROR_FILE_EXISTS)

        except OSError as error:
            raise StorageError(get_os_error_code(error)) from error

    def cleanup(self):
        if self.file_fd is not None:
            try:
                os.close(self.file_fd)
            except OSError:
                pass

            self.file_fd = None

        if self.temp_name is not None and self.directory_fd is not None:
            try:
                os.unlink(self.temp_name, dir_fd=self.directory_fd)
            except OSError:
                pass

            self.temp_name = None

        if self.directory_fd is not None:
            try:
                os.close(self.directory_fd)
            except OSError:
                pass

            self.directory_fd = None


class Storage:
    def __init__(self, root_dir=SERVER_FILES_DIR):
        self.root_dir = os.fspath(root_dir)

   
    def validate_path(self, path):
        if not isinstance(path, str):
            raise StorageError(ERROR_ACCESS_VIOLATION)

        if not path or "\0" in path or "\\" in path:
            raise StorageError(ERROR_ACCESS_VIOLATION)

        if os.path.isabs(path):
            raise StorageError(ERROR_ACCESS_VIOLATION)

        parts = path.split("/")

        if len(parts) != 2:
            raise StorageError(ERROR_ACCESS_VIOLATION)

        directory, filename = parts

        # Проверяем разрешённый каталог
        if directory not in READABLE_DIRECTORIES + WRITABLE_DIRECTORIES:
            raise StorageError(ERROR_ACCESS_VIOLATION)

        if not filename:
            raise StorageError(ERROR_ACCESS_VIOLATION)

        if filename in (".", ".."):
            raise StorageError(ERROR_ACCESS_VIOLATION)

        if filename.startswith(TEMP_FILE_PREFIX):
            raise StorageError(ERROR_ACCESS_VIOLATION)

        return directory, filename


   
    def open_directory(self, directory):
        root_fd = None
        directory_fd = None

        try:
            root_fd = os.open(
                self.root_dir,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            )

            directory_fd = os.open(
                directory,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=root_fd,
            )

            if not stat.S_ISDIR(os.fstat(directory_fd).st_mode):
                raise StorageError(ERROR_ACCESS_VIOLATION)

            result = directory_fd
            directory_fd = None

            return result

        except StorageError:
            raise

        except OSError as error:
            raise StorageError(ERROR_ACCESS_VIOLATION) from error

        finally:
            if directory_fd is not None:
                os.close(directory_fd)

            if root_fd is not None:
                os.close(root_fd)


    def open_read_file(self, path):
        directory, filename = self.validate_path(path)

        if directory not in READABLE_DIRECTORIES:
            raise StorageError(ERROR_ACCESS_VIOLATION)

        directory_fd = self.open_directory(directory)
        file_fd = None

        try:
            file_fd = os.open(
                filename,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=directory_fd,
            )

            if not stat.S_ISREG(os.fstat(file_fd).st_mode):
                raise StorageError(ERROR_ACCESS_VIOLATION)

            file = os.fdopen(file_fd, "rb")
            file_fd = None

            return file

        except FileNotFoundError as error:
            raise StorageError(ERROR_FILE_NOT_FOUND) from error

        except StorageError:
            raise

        except OSError as error:
            raise StorageError(get_os_error_code(error)) from error

        finally:
            if file_fd is not None:
                os.close(file_fd)

            os.close(directory_fd)

    def begin_upload(self, path):
        directory, filename = self.validate_path(path)

        if directory not in WRITABLE_DIRECTORIES:
            raise StorageError(ERROR_ACCESS_VIOLATION)

        directory_fd = self.open_directory(directory)

        try:
            # Проверка существования конечного файла
            try:
                os.stat(
                    filename,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )

                raise StorageError(ERROR_FILE_EXISTS)

            except FileNotFoundError:
                pass

            # Создание уникального временного файла
            for _ in range(100):
                temp_name = TEMP_FILE_PREFIX + secrets.token_hex(16)

                try:
                    file_fd = os.open(
                        temp_name,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o600,
                        dir_fd=directory_fd,
                    )

                    return UploadFile(
                        directory_fd,
                        file_fd,
                        temp_name,
                        filename,
                    )

                except FileExistsError:
                    continue

            raise StorageError(ERROR_UNDEFINED)

        except StorageError:
            os.close(directory_fd)
            raise

        except OSError as error:
            os.close(directory_fd)
            raise StorageError(get_os_error_code(error)) from error
