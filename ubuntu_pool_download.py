#!/usr/bin/env python3
"""Recursively download an Apache-style Ubuntu archive directory.

Example:
    python ubuntu_pool_download.py http://us.archive.ubuntu.com/ubuntu/pool/main/a/ -o E:\\mirror

Every file under the root URL is downloaded, recreating the directory
structure relative to that root:

    <root>/aalib/aalib_1.4p5.orig.tar.gz  ->  <out>\\aalib\\aalib_1.4p5.orig.tar.gz

Pass --arch to keep only the binaries for one or more architectures:

    python ubuntu_pool_download.py <root> -o E:\\mirror --arch amd64,arm64

Standard library only.  Already-downloaded files are skipped, so an
interrupted run is resumed simply by running the same command again.

Path segments are used exactly as they appear in the URL, without percent
decoding, so a name can never expand into a character Windows forbids in a
filename (":", "*", "?", ...).  Ubuntu pool listings are not percent encoded
in practice, so names land on disk unchanged.
"""

import argparse
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

USER_AGENT = "ubuntu-pool-download/1.0 (python-urllib)"
TIMEOUT = 30
CHUNK = 1 << 20

print_lock = threading.Lock()


def log(message):
    with print_lock:
        print(message, flush=True)


def human(size):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


class LinkParser(HTMLParser):
    """Collects the href of every <a> tag."""

    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for name, value in attrs:
                if name == "href" and value:
                    self.hrefs.append(value)


def fetch(url, retries, range_start=0):
    """Open url and return the response, retrying transient failures."""
    headers = {"User-Agent": USER_AGENT}
    if range_start:
        headers["Range"] = f"bytes={range_start}-"
    request = urllib.request.Request(url, headers=headers)
    for attempt in range(retries + 1):
        try:
            return urllib.request.urlopen(request, timeout=TIMEOUT)
        except urllib.error.HTTPError as exc:
            # Client errors will not fix themselves; let the caller handle them.
            if exc.code < 500 or attempt == retries:
                raise
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == retries:
                raise
        time.sleep(2 ** attempt)


def list_dir(url, retries):
    """Return (subdirectory urls, file urls) listed on one index page."""
    with fetch(url, retries) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        body = response.read().decode(charset, errors="replace")

    parser = LinkParser()
    parser.feed(body)

    dirs, files = [], []
    for href in parser.hrefs:
        if href.startswith(("?", "#", "mailto:")):
            continue
        target = urljoin(url, href).split("#")[0].split("?")[0]
        # Keeps the crawl inside the root: drops "../", "/ubuntu/pool/" and
        # any link pointing at another host.
        if not target.startswith(url) or target == url:
            continue
        (dirs if target.endswith("/") else files).append(target)
    return dirs, files


def crawl(root, jobs, retries):
    """Breadth-first walk of the tree below root, returning every file url."""
    files = []
    seen = {root}
    level = [root]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        while level:
            log(f"scanning {len(level)} director{'y' if len(level) == 1 else 'ies'} "
                f"({len(files)} files so far)")
            futures = {pool.submit(list_dir, url, retries): url for url in level}
            level = []
            for future in as_completed(futures):
                try:
                    subdirs, found = future.result()
                except Exception as exc:
                    log(f"  ! listing failed: {futures[future]} ({exc})")
                    continue
                files.extend(found)
                for subdir in subdirs:
                    if subdir not in seen:
                        seen.add(subdir)
                        level.append(subdir)
    return sorted(files)


def filter_arch(files, archs):
    """Keep only binaries built for archs, plus the arch-independent ones.

    Matching is on the exact "_<arch>.deb" suffix, so "amd64" does not also
    match "amd64v3".  Source files (.dsc, .orig.tar.*, ...) are dropped.
    """
    suffixes = tuple(f"_{arch}.{kind}"
                     for arch in list(archs) + ["all"]
                     for kind in ("deb", "udeb"))
    return [url for url in files if url.endswith(suffixes)]


def local_path(root, url, out):
    segments = url[len(root):].split("/")
    return os.path.join(out, *segments)


def download(url, root, out, retries):
    """Fetch one file. Returns (status, bytes written)."""
    dest = local_path(root, url, out)
    if os.path.exists(dest):
        return "skip", 0

    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0

    try:
        response = fetch(url, retries, range_start=have)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and have:  # partial file is stale, start over
            os.remove(part)
            have = 0
            response = fetch(url, retries)
        else:
            raise

    resuming = have and response.status == 206
    written = 0
    with response, open(part, "ab" if resuming else "wb") as handle:
        while True:
            chunk = response.read(CHUNK)
            if not chunk:
                break
            handle.write(chunk)
            written += len(chunk)

    os.replace(part, dest)
    return "ok", written + (have if resuming else 0)


def main():
    parser = argparse.ArgumentParser(
        description="Recursively download an Ubuntu archive directory, "
                    "preserving the folder structure.")
    parser.add_argument("url", help="root URL, e.g. "
                        "http://us.archive.ubuntu.com/ubuntu/pool/main/a/")
    parser.add_argument("-o", "--out", default="./ubuntu",
                        help="output directory (default: %(default)s)")
    parser.add_argument("-j", "--jobs", type=int, default=4,
                        help="parallel connections (default: 4)")
    parser.add_argument("--arch",
                        help="comma-separated architectures to keep, e.g. "
                             "amd64,arm64. Keeps *_<arch>.deb/.udeb plus the "
                             "arch-independent *_all.deb; source files and "
                             "other architectures are skipped")
    parser.add_argument("--retries", type=int, default=3,
                        help="retries per request (default: 3)")
    parser.add_argument("--dry-run", action="store_true",
                        help="list what would be downloaded, then exit")
    args = parser.parse_args()

    root = args.url if args.url.endswith("/") else args.url + "/"
    if urlsplit(root).scheme not in ("http", "https"):
        sys.exit("error: url must be http:// or https://")

    log(f"root: {root}")
    files = crawl(root, args.jobs, args.retries)
    log(f"found {len(files)} files")

    if args.arch:
        archs = [a.strip() for a in args.arch.split(",") if a.strip()]
        kept = filter_arch(files, archs)
        log(f"arch filter {','.join(archs)} (+all): keeping {len(kept)}, "
            f"skipping {len(files) - len(kept)}")
        files = kept

    if args.dry_run:
        for url in files:
            print(url[len(root):])
        return

    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    log(f"downloading into {out} with {args.jobs} connections\n")

    done = ok = skipped = failed = 0
    total_bytes = 0
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(download, url, root, out, args.retries): url
                   for url in files}
        try:
            for future in as_completed(futures):
                url = futures[future]
                name = url[len(root):]
                done += 1
                try:
                    status, size = future.result()
                except Exception as exc:
                    failed += 1
                    log(f"[{done}/{len(files)}] FAIL {name} ({exc})")
                    continue
                if status == "skip":
                    skipped += 1
                else:
                    ok += 1
                    total_bytes += size
                log(f"[{done}/{len(files)}] {status:4} {name}"
                    + (f"  {human(size)}" if size else ""))
        except KeyboardInterrupt:
            log("\ninterrupted - rerun the same command to continue")
            pool.shutdown(wait=False, cancel_futures=True)
            raise SystemExit(130)

    log(f"\ndownloaded {ok}, skipped {skipped}, failed {failed}, "
        f"{human(total_bytes)} transferred")
    if failed:
        log("rerun the same command to retry the failed files")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
