#!/usr/bin/env python3
"""Total download size of an Ubuntu release's packages, per pocket.

Example (Ubuntu 24.04 "noble", main, amd64):

    python ubuntu_release_size.py

Sizes come from the release index (dists/<suite>/<component>/binary-<arch>/
Packages.gz), which lists every package of that release with an exact byte
size and its pool path.  The pool itself cannot answer this question: it
holds every release ever published in one flat tree, with no marker saying
which release a file belongs to.

The same package often appears in several pockets (release, updates,
security).  Sizes are therefore deduplicated by pool path, so the TOTAL is
what you would actually download, not the sum of the per-pocket rows.
"""

import argparse
import gzip
import lzma
import re
import sys
import urllib.error
from urllib.parse import urljoin

from ubuntu_pool_download import fetch, human

POCKET_SUFFIX = {"release": "", "updates": "-updates",
                 "security": "-security", "backports": "-backports"}


def packages_index(mirror, suite, component, arch, retries):
    """Return the decompressed Packages index, or None if the pocket is absent."""
    base = urljoin(mirror, f"dists/{suite}/{component}/binary-{arch}/")
    for name, decompress in (("Packages.gz", gzip.decompress),
                             ("Packages.xz", lzma.decompress)):
        try:
            with fetch(base + name, retries) as response:
                return decompress(response.read()).decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
    return None


def parse_sizes(text):
    """Map each package's pool path to its size in bytes."""
    sizes = {}
    filename = None
    for line in text.splitlines():
        if line.startswith("Filename: "):
            filename = line[10:].strip()
        elif line.startswith("Size: ") and filename:
            sizes[filename] = int(line[6:].strip())
            filename = None
    return sizes


def main():
    parser = argparse.ArgumentParser(
        description="Total download size of an Ubuntu release's packages.")
    parser.add_argument("--mirror",
                        default="http://us.archive.ubuntu.com/ubuntu/",
                        help="archive root (default: %(default)s)")
    parser.add_argument("--suite", default="noble",
                        help="release codename; 24.04 is noble (default: "
                             "%(default)s)")
    parser.add_argument("--components", default="main",
                        help="comma-separated, e.g. main,universe "
                             "(default: %(default)s)")
    parser.add_argument("--arch", default="amd64",
                        help="architecture (default: %(default)s). Packages "
                             "marked 'all' are included by the archive itself")
    parser.add_argument("--pockets", default="release,updates,security,backports",
                        help="comma-separated (default: %(default)s)")
    parser.add_argument("--exclude", metavar="REGEX",
                        help="drop packages whose filename matches this "
                             r"regex, e.g. '^linux-' for kernel packages")
    parser.add_argument("--retries", type=int, default=3,
                        help="retries per request (default: 3)")
    args = parser.parse_args()

    mirror = args.mirror if args.mirror.endswith("/") else args.mirror + "/"
    components = [c.strip() for c in args.components.split(",") if c.strip()]
    pockets = [p.strip() for p in args.pockets.split(",") if p.strip()]
    for pocket in pockets:
        if pocket not in POCKET_SUFFIX:
            sys.exit(f"error: unknown pocket {pocket!r}; choose from "
                     f"{', '.join(POCKET_SUFFIX)}")

    exclude = re.compile(args.exclude) if args.exclude else None

    print(f"{args.suite} {args.arch}, components: {', '.join(components)}")
    if exclude:
        print(f"excluding filenames matching {args.exclude!r}")
    print(f"\n{'pocket/component':<34}{'packages':>10}{'size':>12}")
    print("-" * 56)

    unique, dropped = {}, {}
    for pocket in pockets:
        suite = args.suite + POCKET_SUFFIX[pocket]
        for component in components:
            index = packages_index(mirror, suite, component, args.arch,
                                   args.retries)
            if index is None:
                print(f"{suite + '/' + component:<34}{'-':>10}{'not found':>12}")
                continue
            sizes = parse_sizes(index)
            if exclude:
                for path in [p for p in sizes
                             if exclude.search(p.rsplit("/", 1)[1])]:
                    dropped[path] = sizes.pop(path)
            unique.update(sizes)
            print(f"{suite + '/' + component:<34}{len(sizes):>10}"
                  f"{human(sum(sizes.values())):>12}")

    total = sum(unique.values())
    print("-" * 56)
    if exclude:
        print(f"{'excluded (deduplicated)':<34}{len(dropped):>10}"
              f"{human(sum(dropped.values())):>12}")
    print(f"{'TOTAL (deduplicated)':<34}{len(unique):>10}{human(total):>12}")
    print(f"{total} bytes")


if __name__ == "__main__":
    main()
