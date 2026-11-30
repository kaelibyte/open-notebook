"""Test-only raw TCP forwarder for Docker Desktop's internal-network port gap."""

import select
import socket
import socketserver
import sys
import threading


class Forwarder(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def relay(source: socket.socket, destination: socket.socket) -> None:
    sockets = [source, destination]
    try:
        while True:
            readable, _, exceptional = select.select(sockets, [], sockets, 300)
            if exceptional or not readable:
                break
            for incoming in readable:
                outgoing = destination if incoming is source else source
                data = incoming.recv(65536)
                if not data:
                    outgoing.shutdown(socket.SHUT_WR)
                    return
                outgoing.sendall(data)
    except (ConnectionError, OSError):
        pass
    finally:
        for item in sockets:
            try:
                item.close()
            except OSError:
                pass


def serve(listen_port: int, target_host: str, target_port: int) -> None:
    class Handler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            try:
                upstream = socket.create_connection(
                    (target_host, target_port), timeout=5
                )
            except OSError:
                self.request.close()
                return
            with upstream:
                relay(self.request, upstream)

    with Forwarder(("0.0.0.0", listen_port), Handler) as server:
        server.serve_forever()


def main() -> None:
    listeners = []
    for argument in sys.argv[1:]:
        listen_port, target_host, target_port = argument.split(":", 2)
        thread = threading.Thread(
            target=serve,
            args=(int(listen_port), target_host, int(target_port)),
            daemon=True,
        )
        thread.start()
        listeners.append(thread)
    for thread in listeners:
        thread.join()


if __name__ == "__main__":
    main()
