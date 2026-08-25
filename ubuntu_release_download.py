#!/usr/bin/env python3
"""Download an Ubuntu release's packages, using the release index as the list.

Example (Ubuntu 24.04 amd64, everything except kernels):

    python ubuntu_release_download.py -o E:\\mirror ^
        --components main,restricted,universe,multiverse --exclude "^linux-"

Several architectures can be fetched in one run (--arch amd64,i386); a
package shared between them is downloaded once.

The file list comes from dists/<suite>/<component>/binary-<arch>/Packages.gz,
so only the packages of that release are downloaded -- unlike crawling the
pool, which holds every release ever published in one tree.

Files land under <out> at their real pool path, e.g.
<out>\\pool\\main\\a\\aalib\\libaa1_1.4p5-51.1_amd64.deb, so the result has
the same layout as the archive itself.

The index also gives each package's exact size, which is used to skip files
that are already complete and to reject truncated downloads.  Take the same
options as ubuntu_release_size.py to see the total before starting.
"""

import argparse
import os
import re
import sys

from ubuntu_pool_download import download, human, local_path, log
from ubuntu_release_size import POCKET_SUFFIX, packages_index, parse_sizes
from concurrent.futures import ThreadPoolExecutor, as_completed


def collect(mirror, suite, components, arches, pockets, exclude, retries):
    """Return {pool path: expected size} for every selected package.

    Keying by pool path deduplicates naturally: an architecture-independent
    _all.deb listed under both amd64 and i386 is one file on disk, so it is
    downloaded once.
    """
    selected = {}
    for pocket in pockets:
        release = suite + POCKET_SUFFIX[pocket]
        for component in components:
            for arch in arches:
                index = packages_index(mirror, release, component, arch,
                                       retries)
                if index is None:
                    log(f"  ! no index for {release}/{component}/{arch}")
                    continue
                for path, size in parse_sizes(index).items():
                    if exclude and exclude.search(path.rsplit("/", 1)[1]):
                        continue
                    selected[path] = size
    return selected


def fetch_package(path, expected, mirror, out, retries):
    """Download one package, replacing any local copy of the wrong size."""
    dest = local_path(mirror, mirror + path, out)
    if os.path.exists(dest):
        if os.path.getsize(dest) == expected:
            return "skip", 0
        os.remove(dest)  # truncated or superseded, fetch it again

    status, size = download(mirror + path, mirror, out, retries)
    if size != expected:
        os.remove(dest)
        raise ValueError(f"got {size} bytes, index says {expected}")
    return status, size


def main():
    parser = argparse.ArgumentParser(
        description="Download the packages of one Ubuntu release.")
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
                        help="comma-separated architectures, e.g. amd64,i386 "
                             "(default: %(default)s)")
    parser.add_argument("--pockets", default="release,updates,security,backports",
                        help="comma-separated (default: %(default)s)")
    parser.add_argument("--exclude", metavar="REGEX",
                        help="drop packages whose filename matches this "
                             r"regex, e.g. '^linux-' for kernel packages")
    parser.add_argument("-o", "--out", default="./ubuntu",
                        help="output directory (default: %(default)s)")
    parser.add_argument("-j", "--jobs", type=int, default=4,
                        help="parallel connections (default: 4)")
    parser.add_argument("--retries", type=int, default=3,
                        help="retries per request (default: 3)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report what would be downloaded, then exit")
    args = parser.parse_args()

    mirror = args.mirror if args.mirror.endswith("/") else args.mirror + "/"
    components = [c.strip() for c in args.components.split(",") if c.strip()]
    pockets = [p.strip() for p in args.pockets.split(",") if p.strip()]
    arches = [a.strip() for a in args.arch.split(",") if a.strip()]
    for pocket in pockets:
        if pocket not in POCKET_SUFFIX:
            sys.exit(f"error: unknown pocket {pocket!r}; choose from "
                     f"{', '.join(POCKET_SUFFIX)}")
    exclude = re.compile(args.exclude) if args.exclude else None

    log(f"{args.suite} {' '.join(arches)}, components: "
        f"{', '.join(components)}")
    packages = collect(mirror, args.suite, components, arches, pockets,
                       exclude, args.retries)
    total = sum(packages.values())
    log(f"{len(packages)} packages, {human(total)} total")

    if args.dry_run:
        for path in sorted(packages)[:20]:
            print(path)
        if len(packages) > 20:
            print(f"... and {len(packages) - 20} more")
        return

    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    log(f"downloading into {out} with {args.jobs} connections\n")

    done = ok = skipped = failed = 0
    fetched_bytes = 0
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(fetch_package, path, size, mirror, out,
                               args.retries): path
                   for path, size in packages.items()}
        try:
            for future in as_completed(futures):
                name = futures[future].rsplit("/", 1)[1]
                done += 1
                try:
                    status, size = future.result()
                except Exception as exc:
                    failed += 1
                    log(f"[{done}/{len(packages)}] FAIL {name} ({exc})")
                    continue
                if status == "skip":
                    skipped += 1
                else:
                    ok += 1
                    fetched_bytes += size
                log(f"[{done}/{len(packages)}] {status:4} {name}"
                    + (f"  {human(size)}" if size else ""))
        except KeyboardInterrupt:
            log("\ninterrupted - rerun the same command to continue")
            pool.shutdown(wait=False, cancel_futures=True)
            raise SystemExit(130)

    log(f"\ndownloaded {ok}, skipped {skipped}, failed {failed}, "
        f"{human(fetched_bytes)} transferred")
    if failed:
        log("rerun the same command to retry the failed packages")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
