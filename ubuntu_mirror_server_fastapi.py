#!/usr/bin/env python3
"""Serve a downloaded mirror over HTTP with FastAPI, the way an archive does.

    python ubuntu_mirror_server_fastapi.py       # serves ./ubuntu on port 8000

Same job as ubuntu_mirror_server.py, on uvicorn instead of http.server:
async keep-alive connections, Range support for resumed downloads (handled
by Starlette's FileResponse), and Apache-style directory listings so the
tree stays browsable and crawlable.

Needs fastapi and uvicorn:  pip install fastapi uvicorn
"""

import argparse
import html
import os
import sys
from pathlib import Path
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from ubuntu_mirror_server import local_address


def render_listing(directory, url_path):
    """An index page in the shape apt mirrors and crawlers expect."""
    entries = sorted(directory.iterdir(),
                     key=lambda entry: (entry.is_file(), entry.name))
    rows = ['<a href="../">../</a>'] if url_path != "/" else []
    for entry in entries:
        name = entry.name + ("/" if entry.is_dir() else "")
        size = "-" if entry.is_dir() else str(entry.stat().st_size)
        rows.append(f'<a href="{quote(name)}">{html.escape(name)}</a>'
                    f'{" " * max(1, 60 - len(name))}{size:>14}')
    title = f"Index of {html.escape(url_path)}"
    return (f"<!DOCTYPE html><html><head><title>{title}</title></head>"
            f"<body><h1>{title}</h1><hr><pre>\n" + "\n".join(rows) +
            "\n</pre><hr></body></html>")


def create_app(root):
    app = FastAPI(title="ubuntu-mirror", docs_url=None, redoc_url=None,
                  openapi_url=None)

    @app.api_route("/{path:path}", methods=["GET", "HEAD"])
    def serve(path: str, request: Request):
        # resolve() collapses any ".." before the containment check, so a
        # crafted path cannot escape the mirror directory
        target = (root / path).resolve()
        if target != root and root not in target.parents:
            raise HTTPException(status_code=404, detail="Not found")

        if target.is_dir():
            if not request.url.path.endswith("/"):
                return RedirectResponse(request.url.path + "/", status_code=301)
            return HTMLResponse(render_listing(target, request.url.path))
        if target.is_file():
            return FileResponse(target)
        raise HTTPException(status_code=404, detail="Not found")

    return app


def main():
    parser = argparse.ArgumentParser(
        description="Serve a downloaded mirror with FastAPI.")
    parser.add_argument("--root", default="./ubuntu",
                        help="mirror directory holding dists\\ and pool\\ "
                             "(default: %(default)s)")
    parser.add_argument("--port", type=int, default=8000,
                        help="port to listen on (default: %(default)s)")
    parser.add_argument("--bind", default="0.0.0.0",
                        help="address to listen on (default: %(default)s, "
                             "all interfaces)")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    if not root.is_dir():
        sys.exit(f"error: {root} does not exist")

    dists = root / "dists"
    suites = sorted(entry.name for entry in dists.iterdir()
                    if entry.is_dir()) if dists.is_dir() else []
    print(f"serving {root} on port {args.port}")
    if not suites:
        print("warning: no dists\\ directory here, apt will have no metadata")
    if not (root / "pool").is_dir():
        print("warning: no pool\\ directory here, there are no packages to serve")

    if suites:
        url = f"http://{local_address()}:{args.port}/"
        print("\nsources.list:")
        for suite in suites:
            components = sorted(entry.name for entry in (dists / suite).iterdir()
                                if entry.is_dir())
            print(f"  deb [trusted=yes] {url} {suite} {' '.join(components)}")
    print("\nctrl-c to stop\n")

    uvicorn.run(create_app(root), host=args.bind, port=args.port,
                log_level="info")


if __name__ == "__main__":
    main()
