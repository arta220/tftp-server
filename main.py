
#!/usr/bin/env python3

from server import TFTPServer


def main():
    server = TFTPServer()

    try:
        server.run()

    except KeyboardInterrupt:
        print("\n[INFO] Получен сигнал остановки", flush=True)

    except Exception as error:
        print(f"[ERROR] Ошибка сервера: {error}", flush=True)

    finally:
        server.stop()


if __name__ == "__main__":
    main()
