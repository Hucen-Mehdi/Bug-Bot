"""HTTPS CONNECT only, run in a separate disposable container."""
import ipaddress
import select
import socket
import socketserver
import time

HOSTS = {"pypi.org", "files.pythonhosted.org", "deb.debian.org", "security.debian.org"}


def destination(line):
    method, target, version = line.decode("ascii").split()
    host, port = target.split(":")
    if method != "CONNECT" or host not in HOSTS or port != "443" or version not in ("HTTP/1.1", "HTTP/1.0"):
        raise ValueError("package endpoints only")
    # Resolve once. Never let the connection resolve the name a second time.
    ips = [ipaddress.ip_address(row[4][0]) for row in
           socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)]
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
        raise ValueError("non-public address")
    return str(ips[0]), 443


class Tunnel(socketserver.StreamRequestHandler):
    rbufsize = 0
    timeout = 10

    def handle(self):
        try:
            addr = destination(self.rfile.readline(512))
            for _ in range(32):
                if self.rfile.readline(2048) == b"\r\n":
                    break
            else:
                raise ValueError("headers")
            peer = socket.create_connection(addr, 10)
        except (ValueError, OSError):
            self.wfile.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
            return
        with peer:
            self.wfile.write(b"HTTP/1.1 200 OK\r\n\r\n")
            ends = [self.connection, peer]
            deadline = time.monotonic()+120
            while time.monotonic() < deadline:
                ready, _, _ = select.select(ends, [], [], 15)
                if not ready:
                    return
                for origin in ready:
                    data = origin.recv(65536)
                    if not data:
                        return
                    ends[origin is ends[0]].sendall(data)


if __name__ == "__main__":
    with socketserver.ThreadingTCPServer(("0.0.0.0", 8080), Tunnel) as server:
        server.serve_forever()
