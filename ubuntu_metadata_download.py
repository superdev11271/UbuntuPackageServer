#!/usr/bin/env python3
"""Build apt metadata that matches the packages actually downloaded.

Run this after ubuntu_release_download.py, with the same -o directory:

    python ubuntu_metadata_download.py -o E:\\mirror ^
        --components main,restricted,universe,multiverse

Every stanza of the upstream Packages index is kept only if the .deb it
points at is on disk with the expected size, so a partial mirror (kernels
excluded, an interrupted run, anything) gets metadata describing exactly
what it holds instead of advertising packages that would 404.

By default a package is listed in the first pocket that carries it: the
same .deb published to both -updates and -security appears once.  Use
--no-dedupe to keep every pocket's index complete.

Several architectures can be built in one run (--arch amd64,i386).  Each
architecture gets its own index and its own dedupe scope, because the
architecture-independent _all.deb packages belong in every architecture's
index; one Release per suite lists them all.

Because Packages is rewritten, the upstream Release checksums no longer
apply, so Release is regenerated here.  It cannot be signed with Ubuntu's
key, so the mirror is unsigned and apt needs [trusted=yes]; the exact
sources.list line is printed at the end.
"""

import argparse
import gzip
import hashlib
import os
import re
import sys

from ubuntu_pool_download import fetch, human, log
from ubuntu_release_size import POCKET_SUFFIX, packages_index

# Copied from the upstream Release. Valid-Until is deliberately dropped so
# apt does not declare the mirror expired, and Acquire-By-Hash with it: the
# by-hash directories it promises are not mirrored here.
RELEASE_FIELDS = ("Origin", "Label", "Suite", "Version", "Codename", "Date",
                  "Description")


def iter_stanzas(text):
    """Yield (stanza text, pool path, size) for each package in an index."""
    for block in text.split("\n\n"):
        block = block.strip("\n")
        if not block:
            continue
        path = size = None
        for line in block.splitlines():
            if line.startswith("Filename: "):
                path = line[10:].strip()
            elif line.startswith("Size: "):
                size = int(line[6:].strip())
        if path:
            yield block, path, size


def have_file(out, path, size):
    """Is this package on disk with the size the index promises?"""
    local = os.path.join(out, *path.split("/"))
    return os.path.exists(local) and os.path.getsize(local) == size


def write_index(out, suite, component, arch, stanzas):
    """Write Packages and Packages.gz, returning [(path in suite, bytes)]."""
    relative = f"{component}/binary-{arch}"
    directory = os.path.join(out, "dists", suite, component, f"binary-{arch}")
    os.makedirs(directory, exist_ok=True)

    body = ("\n\n".join(stanzas) + "\n\n").encode() if stanzas else b""
    written = [(f"{relative}/Packages", body),
               (f"{relative}/Packages.gz", gzip.compress(body, mtime=0))]
    for name, data in written:
        with open(os.path.join(out, "dists", suite, *name.split("/")),
                  "wb") as handle:
            handle.write(data)
    return written


def write_release(out, mirror, suite, components, arches, indexes, retries):
    """Regenerate Release with checksums for the indexes we just wrote."""
    with fetch(f"{mirror}dists/{suite}/Release", retries) as response:
        upstream = response.read().decode("utf-8", "replace")

    lines = [line for line in upstream.splitlines()
             if line.startswith(RELEASE_FIELDS) and ":" in line
             and line.split(":", 1)[0] in RELEASE_FIELDS]
    lines.append(f"Architectures: {' '.join(arches)}")
    lines.append(f"Components: {' '.join(components)}")

    for field, algorithm in (("MD5Sum", hashlib.md5), ("SHA256", hashlib.sha256)):
        lines.append(f"{field}:")
        for name, data in indexes:
            lines.append(f" {algorithm(data).hexdigest()} {len(data):>16} {name}")

    with open(os.path.join(out, "dists", suite, "Release"), "w",
              newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser(
        description="Generate apt metadata matching the downloaded packages.")
    parser.add_argument("--mirror",
                        default="http://us.archive.ubuntu.com/ubuntu/",
                        help="archive root (default: %(default)s)")
    parser.add_argument("--suite", default="jammy",
                        help="release codename; 22.04 is jammy (default: "
                             "%(default)s)")
    parser.add_argument("--components", default="main",
                        help="comma-separated (default: %(default)s)")
    parser.add_argument("--arch", default="amd64",
                        help="comma-separated architectures, e.g. amd64,i386 "
                             "(default: %(default)s)")
    parser.add_argument("--pockets", default="release,updates,security,backports",
                        help="comma-separated (default: %(default)s)")
    parser.add_argument("-o", "--out", default="./ubuntu",
                        help="mirror directory, the one holding pool\\ "
                             "(default: %(default)s)")
    parser.add_argument("--no-dedupe", action="store_true",
                        help="list a package in every pocket that carries it, "
                             "instead of only the first")
    parser.add_argument("--retries", type=int, default=3,
                        help="retries per request (default: 3)")
    args = parser.parse_args()

    mirror = args.mirror if args.mirror.endswith("/") else args.mirror + "/"
    components = [c.strip() for c in args.components.split(",") if c.strip()]
    pockets = [p.strip() for p in args.pockets.split(",") if p.strip()]
    arches = [a.strip() for a in args.arch.split(",") if a.strip()]
    for pocket in pockets:
        if pocket not in POCKET_SUFFIX:
            sys.exit(f"error: unknown pocket {pocket!r}; choose from "
                     f"{', '.join(POCKET_SUFFIX)}")
    out = os.path.abspath(args.out)

    log(f"{args.suite} {' '.join(arches)}, components: "
        f"{', '.join(components)}")
    log(f"mirror directory: {out}\n")
    log(f"{'pocket/component/arch':<44}{'listed':>10}{'dropped':>10}")
    log("-" * 64)

    # dedupe is per architecture: it collapses one .deb listed across
    # pockets, never the _all.deb packages shared between architectures
    seen = {arch: set() for arch in arches}
    kept_total = dropped_total = 0
    for pocket in pockets:
        suite = args.suite + POCKET_SUFFIX[pocket]
        indexes = []
        for component in components:
            for arch in arches:
                label = f"{suite}/{component}/{arch}"
                index = packages_index(mirror, suite, component, arch,
                                       args.retries)
                if index is None:
                    log(f"{label:<44}{'-':>10}{'no index':>10}")
                    continue
                kept, dropped = [], 0
                for stanza, path, size in iter_stanzas(index):
                    if path in seen[arch] or not have_file(out, path, size):
                        dropped += 1
                        continue
                    if not args.no_dedupe:
                        seen[arch].add(path)
                    kept.append(stanza)
                indexes.extend(write_index(out, suite, component, arch, kept))
                kept_total += len(kept)
                dropped_total += dropped
                log(f"{label:<44}{len(kept):>10}{dropped:>10}")
        if indexes:
            write_release(out, mirror, suite, components, arches, indexes,
                          args.retries)

    log("-" * 64)
    log(f"{'TOTAL':<44}{kept_total:>10}{dropped_total:>10}")
    if not kept_total:
        log("\nnothing listed - download the packages first, into this same "
            "directory")
        return

    url = "file:///" + out.replace("\\", "/").lstrip("/")
    log(f"\nunsigned mirror; add to sources.list as:\n"
        f"  deb [trusted=yes] {url} {args.suite} {' '.join(components)}")
    for pocket in pockets:
        if pocket != "release":
            log(f"  deb [trusted=yes] {url} "
                f"{args.suite + POCKET_SUFFIX[pocket]} {' '.join(components)}")


if __name__ == "__main__":
    main()
