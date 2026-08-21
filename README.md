# Ubuntu mirror toolkit

Python scripts to download Ubuntu packages from an archive mirror, generate
apt metadata that matches what was actually downloaded, and serve the result
as a local package server.

Tested with Python 3.12 on Windows 11. Everything is standard library only,
except `ubuntu_mirror_server_fastapi.py` which needs `fastapi` and `uvicorn`.

## Quick start

Ubuntu 24.04's codename is `noble`, and it is the default everywhere.
`--suite jammy` gives you 22.04, and any release still in the archive works.

```
python ubuntu_release_size.py     --components main,restricted,universe,multiverse --exclude "^linux-"
python ubuntu_release_download.py --components main,restricted,universe,multiverse --exclude "^linux-" -j 8
python ubuntu_metadata_download.py --components main,restricted,universe,multiverse
python ubuntu_mirror_server.py --port 8080
```

Run all of them from the same directory: they default to `./ubuntu`, and the
metadata step filters against the packages the download step put on disk.

Then on the client:

```
deb [trusted=yes] http://<server-ip>:8080/ noble main restricted universe multiverse
deb [trusted=yes] http://<server-ip>:8080/ noble-updates main restricted universe multiverse
```

The exact lines are printed when the server starts.

## The scripts

| Script | What it does |
| --- | --- |
| `ubuntu_release_size.py` | Reports download size per pocket, from the release index. Downloads nothing. |
| `ubuntu_release_download.py` | Downloads a release's packages into `ubuntu\pool\`. |
| `ubuntu_metadata_download.py` | Writes `ubuntu\dists\` metadata matching what is on disk. |
| `ubuntu_mirror_server.py` | Serves the mirror over HTTP (standard library). |
| `ubuntu_mirror_server_fastapi.py` | Same, on FastAPI + uvicorn. |
| `ubuntu_pool_download.py` | General recursive downloader for any archive directory URL. |

### Why `dists/` and not `pool/`

`pool/main/a/` holds every Ubuntu release ever published in one flat tree —
trusty, xenial, bionic, focal, jammy, noble — with nothing marking which
release a file belongs to. A single package directory can hold builds from
2012 through 2024.

Release-specific work therefore reads `dists/<suite>/<component>/binary-<arch>/Packages.gz`,
which lists exactly the packages of one release, each with an exact byte size
and its pool path. That is what the size, download, and metadata scripts use.
`ubuntu_pool_download.py` is the odd one out: it crawls a directory tree by
URL and is for when you genuinely want a whole pool branch.

## ubuntu_release_size.py

```
python ubuntu_release_size.py --components main,restricted,universe,multiverse --exclude "^linux-"
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--mirror` | `http://us.archive.ubuntu.com/ubuntu/` | Archive root |
| `--suite` | `noble` | Release codename; 24.04 is noble |
| `--components` | `main` | Comma-separated |
| `--arch` | `amd64` | Architecture |
| `--pockets` | `release,updates,security,backports` | Comma-separated |
| `--exclude` | *(none)* | Regex on the package filename |
| `--retries` | `3` | Retries per request |

Per-pocket rows do not sum to the total: the same `.deb` is published to
several pockets, so sizes are deduplicated by pool path. The total is what
you would actually download.

### Measured, Ubuntu 24.04 amd64

All four pockets, deduplicated:

| Selection | Packages | Size |
| --- | ---: | ---: |
| main only | 12,673 | 74.3 GB |
| main only, excluding `^linux-` | 8,880 | 11.9 GB |
| all four components, excluding `^linux-` | 84,100 | 197.0 GB |
| kernel packages excluded from the above | 13,157 | 205.0 GB |

Kernels are just over half the archive by size: every kernel ABI bump stays
published as distinct package names. That 205.0 GB is main 62.3 GB,
restricted 141.1 GB, universe 1.5 GB, multiverse ~0.

`^linux-` also drops `linux-firmware`, `linux-libc-dev` and the
`linux-image-generic` meta packages, which are not ABI churn and are needed
on real hardware. To drop only the ABI-versioned builds — 198.6 GB, just
1.6 GB and ten packages more:

```
python ubuntu_release_size.py --components main,restricted,universe,multiverse --exclude "^linux-.*\d+\.\d+\.\d+-\d+"
```

Sizes drift: the archive is live and gains packages between runs.

## ubuntu_release_download.py

Same selection options as above, plus:

| Option | Default | Meaning |
| --- | --- | --- |
| `-o`, `--out` | `./ubuntu` | Output directory |
| `-j`, `--jobs` | `4` | Parallel connections |
| `--dry-run` | off | Report what would be downloaded, then exit |

Files land at their real archive path, e.g.
`ubuntu\pool\main\a\aalib\libaa1_1.4p5-51.1_amd64.deb`.

Because the index gives exact sizes, a file already on disk at the right size
is skipped, one at the wrong size is re-fetched, and a download whose byte
count does not match the index is deleted and reported as a failure rather
than left looking complete. Re-running retries only what is missing.

Interrupted runs resume: files are written as `name.part` and renamed only
when complete, and a partial `.part` resumes with an HTTP Range request.
Ctrl-C is safe.

`-j 8` is a reasonable ceiling. Higher is rude to the mirror and rarely
faster.

## ubuntu_metadata_download.py

```
python ubuntu_metadata_download.py --components main,restricted,universe,multiverse
```

Writes `ubuntu\dists\<suite>\<component>\binary-<arch>\Packages{,.gz}` and a
regenerated `Release` per pocket.

A stanza is kept only if its `.deb` is on disk **with the size the index
promises**. It checks the disk rather than re-applying `--exclude`, so
excluded kernels, interrupted runs, and corrupt files all self-correct
without keeping flags in sync between scripts.

**Dedupe** (default on): a package is listed in the first pocket that carries
it. Measured on jammy-updates + jammy-security main, 18,964 double listings
collapse to one, with the unique set unchanged at 20,828 — duplicates are
removed, nothing is lost. `--no-dedupe` keeps every pocket's index complete.

One consequence: enable all four pockets in `sources.list`, not just one. A
package deduped into `jammy-updates` is no longer listed under
`jammy-security`, so a client configured with security only would not see it.

### The mirror is unsigned

Rewriting `Packages` invalidates the upstream `Release` checksums, and its
GPG signature cannot be reproduced without Canonical's key, so `InRelease`
and `Release.gpg` are deliberately not written and apt needs `[trusted=yes]`.
The regenerated `Release` also drops `Valid-Until` (so apt will not call the
mirror expired) and `Acquire-By-Hash` (whose by-hash directories are not
mirrored).

Only `Packages` is mirrored — no `Translation-*` or `dep11`. apt will not
look for them because `Release` does not list them; you simply get no
translated descriptions or GNOME Software metadata.

## The servers

```
python ubuntu_mirror_server.py               # standard library
python ubuntu_mirror_server_fastapi.py       # FastAPI + uvicorn
```

| Option | Default |
| --- | --- |
| `--root` | `./ubuntu` |
| `--port` | `8000` |
| `--bind` | `0.0.0.0` (all interfaces) |

Both are interchangeable and provide what apt actually depends on: HTTP/1.1
keep-alive, Range requests (206) so a resumed download works, threaded or
async concurrency, and Apache-style directory listings that keep the tree
browsable and crawlable. `sources.list` lines are printed at startup.

## ubuntu_pool_download.py

Recursive downloader for an arbitrary archive directory URL, preserving the
folder structure relative to the URL you give it.

```
python ubuntu_pool_download.py http://us.archive.ubuntu.com/ubuntu/pool/main/a/ --arch amd64 -j 8
```

| Option | Default | Meaning |
| --- | --- | --- |
| `-o`, `--out` | `./ubuntu` | Output directory |
| `-j`, `--jobs` | `4` | Parallel connections |
| `--arch` | *(none)* | Comma-separated; keeps `*_<arch>.deb/.udeb` plus `*_all.deb` |
| `--retries` | `3` | Retries per request |
| `--dry-run` | off | List files and count, then exit |

`--arch` matches the exact `_<arch>.deb` suffix, so `amd64` does not also
match `amd64v3`; pass `--arch amd64,amd64v3` for both. Architecture-
independent `_all.deb` packages are always included, and source files are
dropped whenever `--arch` is used.

Use `--dry-run` first. `pool/main/a/` alone is one of 52 top-level pool
directories and holds thousands of package directories.

## Troubleshooting

**`[Errno 10048] only one usage of each socket address`** — something else
already holds the port. On this machine port 8000 was held by
`vmnat.exe` (VMware NAT Service). Check with:

```
Get-NetTCPConnection -LocalPort 8000 -State Listen | Select-Object OwningProcess
Get-Process -Id <pid>
```

Use another port (`--port 8080`) or stop the conflicting process. Note that
`ubuntu_mirror_server.py` sets `allow_reuse_address`, which on Windows lets
it bind on top of a port already in use — it prints "serving" and looks fine
while another process receives the connections. uvicorn refuses instead,
which is why the FastAPI version reports the conflict honestly.

**`ERR_CONNECTION_RESET` in the browser** — first rule out the port conflict
above, since connections may be reaching a different process entirely. Then
try `curl http://<ip>:<port>/` to bypass the browser: Chrome's HTTPS-First
mode may be sending TLS to a plain-HTTP port, which shows up in the uvicorn
log as `Invalid HTTP request received`.

**`Hash Sum mismatch` during `apt update`** — retry with
`-o Acquire::http::Pipeline-Depth=0`. apt pipelines requests by default and
simple servers sometimes mishandle it.

**apt refuses the repository** — the mirror is unsigned; `[trusted=yes]` is
required in `sources.list`.
