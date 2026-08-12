#!/usr/bin/env python3
"""Serve a downloaded mirror over HTTP, the way archive.ubuntu.com does.

    python ubuntu_mirror_server.py            # serves ./ubuntu on port 8000

Points apt at the mirror built by ubuntu_release_download.py and
ubuntu_metadata_download.py.  The sources.list lines to use are printed at
startup.

Beyond plain file serving this adds what apt actually relies on:

  * HTTP/1.1 keep-alive, so apt reuses one connection for thousands of
    files instead of reconnecting per package
  * Range requests (206 responses), which apt uses to resume a partial
    download; without them a resumed fetch is silently restarted or fails
  * threading, so apt's parallel connections do not queue behind each other
  * directory listings, so the tree stays browsable like the real archive
"""

import argparse
import os
import re
import socket
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

RANGE = re.compile(r"bytes=(\d+)-(\d*)$")


class Slice:
    """A file restricted to the byte range that was requested."""

    def __init__(self, handle, length):
        self.handle = handle
        self.remaining = length

    def read(self, size=-1):
        if self.remaining <= 0:
            return b""
        if size < 0 or size > self.remaining:
            size = self.remaining
        chunk = self.handle.read(size)
        self.remaining -= len(chunk)
        return chunk

    def close(self):
        self.handle.close()


class MirrorHandler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ubuntu-mirror"

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        super().end_headers()

    def send_head(self):
        """Serve a byte range when asked for one, otherwise the whole file."""
        header = self.headers.get("Range")
        path = self.translate_path(self.path)
        if not header or os.path.isdir(path):
            return super().send_head()

        match = RANGE.match(header.strip())
        if not match:
            self.send_error(400, "Malformed Range header")
            return None
        try:
            handle = open(path, "rb")
        except OSError:
            self.send_error(404, "File not found")
            return None

        stat = os.fstat(handle.fileno())
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else stat.st_size - 1
        if start >= stat.st_size:
            handle.close()
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{stat.st_size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None

        end = min(end, stat.st_size - 1)
        length = end - start + 1
        handle.seek(start)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range",
                         f"bytes {start}-{end}/{stat.st_size}")
        self.send_header("Content-Length", str(length))
        self.send_header("Last-Modified",
                         self.date_time_string(stat.st_mtime))
        self.end_headers()
        return Slice(handle, length)


def local_address():
    """Best guess at the address other machines can reach this host on."""
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        with probe:
            probe.connect(("192.0.2.1", 80))  # reserved, no traffic is sent
            return probe.getsockname()[0]
    except OSError:
        return socket.gethostbyname(socket.gethostname())


def main():
    parser = argparse.ArgumentParser(description="Serve a downloaded mirror.")
    parser.add_argument("--root", default="./ubuntu",
                        help="mirror directory holding dists\\ and pool\\ "
                             "(default: %(default)s)")
    parser.add_argument("--port", type=int, default=8000,
                        help="port to listen on (default: %(default)s)")
    parser.add_argument("--bind", default="0.0.0.0",
                        help="address to listen on (default: %(default)s, "
                             "all interfaces)")
    args = parser.parse_args()

    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        sys.exit(f"error: {root} does not exist")

    dists = os.path.join(root, "dists")
    suites = sorted(os.listdir(dists)) if os.path.isdir(dists) else []
    print(f"serving {root} on port {args.port}")
    if not suites:
        print("warning: no dists\\ directory here, apt will have no metadata")
    if not os.path.isdir(os.path.join(root, "pool")):
        print("warning: no pool\\ directory here, there are no packages to serve")

    if suites:
        url = f"http://{local_address()}:{args.port}/"
        print("\nsources.list:")
        for suite in suites:
            components = sorted(
                name for name in os.listdir(os.path.join(dists, suite))
                if os.path.isdir(os.path.join(dists, suite, name)))
            print(f"  deb [trusted=yes] {url} {suite} {' '.join(components)}")
    print("\nctrl-c to stop\n")

    handler = partial(MirrorHandler, directory=root)
    with ThreadingHTTPServer((args.bind, args.port), handler) as httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped")


if __name__ == "__main__":
    main()
