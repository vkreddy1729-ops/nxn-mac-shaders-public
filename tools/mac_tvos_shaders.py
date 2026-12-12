#!/usr/bin/env python3
"""
mac_tvos_shaders.py - the TV app's shader library compiled on a Mac: every tvOS MSL source in it becomes a tvOS metallib.

  python3 -I tools/mac_tvos_shaders.py <b-<chain>.img or b-<chain> folder> <out>/b-<chain> [--jobs N] [--cache DIR] [--dry-run]

Our Linux builds ship MSL sources ("// NXNATIVE_TV_MSL_V1\\n" + source, or tools/msl_lz4_image.py's LZ4 form) that the TV compiles itself (nvn_mtl.m
lib_from_map). A compiled metallib takes lib_from_map's other branch (newLibraryWithData): no compile on the TV, and these are the libraries an offline
pipeline archive (runtime/dm/gfx/tools/pso_offline.py --platform tvos) refers to by content. The compile is the iPhone's (runtime/dm/ios/tools/ios_metal.py)
with the tvOS SDK: -O1, relaxed math, preserved invariance, -fwrapv, MSL 4.0 only for a source using vertex_value (the TV's own compile picks 3.2 or 4.0 the same way).

Writes the out folder (every .metallib, .json and .tsv the app reads; sources compiled, the rest copied) and <out folder>.img beside it, and prints the rate.
--cache DIR keeps each compiled library by the SHA-256 of its flags and source, so a rerun compiles only what changed.
--dry-run (any OS): decodes and copies the sources unchanged, to check the plumbing without a compiler.
"""
import argparse
import concurrent.futures
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "runtime" / "dm" / "tools"))
import romfs  # noqa: E402
import shader_lib  # noqa: E402

V1 = b"// NXNATIVE_TV_MSL_V1\n"
LZ4 = b"// NXNATIVE_TV_MSL_LZ4\n"
TVOS_MIN = "-mtvos-version-min=18.0"   # as ios_metal.py's -mios-version-min=18.0: MSL 3.2 by default, what the TV's own compile asks for
FLAGS = ["-c", "-O1", TVOS_MIN, "-fmetal-math-mode=relaxed", "-fpreserve-invariance", "-fwrapv", "-fbracket-depth=1024"]
METAL4, METAL4_FLAG = b"vertex_value<", "-std=metal4.0"


def source_of(b: bytes):
    """The MSL text of a TV source entry, or None for a library already compiled."""
    if b.startswith(V1):
        return b[len(V1):]
    if b.startswith(LZ4):
        import lz4.block
        n = struct.unpack_from("<I", b, len(LZ4))[0]
        return lz4.block.decompress(b[len(LZ4) + 4:], uncompressed_size=n)
    return None


def tools():
    def f(name):
        return subprocess.run(["xcrun", "-sdk", "appletvos", "-f", name], capture_output=True, text=True, check=True).stdout.strip()
    sdk = subprocess.run(["xcrun", "-sdk", "appletvos", "--show-sdk-path"], capture_output=True, text=True, check=True).stdout.strip()
    return f("metal"), f("metallib"), sdk


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lib", help="the TV library: b-<chain>.img or the b-<chain> folder")
    ap.add_argument("out", help="the compiled library folder, named b-<chain> (its .img is written beside it)")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 2)
    ap.add_argument("--cache", help="compiled libraries by SHA-256 of flags + source, kept across runs")
    ap.add_argument("--dry-run", action="store_true", help="no compiler: copy sources unchanged")
    a = ap.parse_args()

    out = Path(a.out)
    if not shader_lib.name_of(out).startswith("b-"):
        sys.exit(f"[RED] mac_tvos_shaders: {out} must be named b-<chain> (pso_offline.py reads the chain version from it)")
    files = shader_lib.app_files(a.lib)
    if not files:
        sys.exit(f"[RED] mac_tvos_shaders: no library files in {a.lib}")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    cache = Path(a.cache) if a.cache else None
    if cache:
        cache.mkdir(parents=True, exist_ok=True)
    metal = metallib = sdk = None
    if not a.dry_run:
        metal, metallib, sdk = tools()
        version = subprocess.run([metal, "--version"], capture_output=True, text=True).stdout.strip().splitlines()[:1]
        print(f"[tvos-msl] {metal} ({' '.join(version)}), sdk {sdk}", flush=True)
    tmp = Path(tempfile.mkdtemp(prefix="tvos-msl-"))
    stats = {"compiled": 0, "cached": 0, "copied": 0, "failed": 0, "src": 0, "out": 0, "ns": 0}

    def one(name, path):
        with romfs.open(path, "rb") as f:
            b = f.read()
        src = source_of(b) if name.endswith(".metallib") else None
        dst = out / name
        if src is None or a.dry_run:
            dst.write_bytes(b if src is None else V1 + src)
            return "copied", 0, len(b), 0
        flags = FLAGS + ([METAL4_FLAG] if METAL4 in src else [])
        key = hashlib.sha256("\0".join(flags).encode() + b"\0" + src).hexdigest()
        hit = cache / key[:2] / (key + ".metallib") if cache else None
        if hit and hit.is_file():
            shutil.copyfile(hit, dst)
            return "cached", len(src), dst.stat().st_size, 0
        stem = tmp / name[:-len(".metallib")]
        msl, air = stem.with_suffix(".metal"), stem.with_suffix(".air")
        msl.write_bytes(src)
        t0 = time.monotonic_ns()
        r = subprocess.run([metal, "-isysroot", sdk, *flags, str(msl), "-o", str(air)], capture_output=True, text=True)
        if r.returncode == 0:
            r = subprocess.run([metallib, str(air), "-o", str(dst)], capture_output=True, text=True)
        ns = time.monotonic_ns() - t0
        for p in (msl, air):
            p.unlink(missing_ok=True)
        if r.returncode:
            print(f"[RED] tvos-msl: {name}: {(r.stderr or r.stdout).strip()[-600:]}", flush=True)
            dst.write_bytes(V1 + src)   # the TV compiles this one itself, as before
            return "failed", len(src), len(V1) + len(src), ns
        if hit:
            hit.parent.mkdir(exist_ok=True)
            shutil.copyfile(dst, hit)
        return "compiled", len(src), dst.stat().st_size, ns

    t0 = time.time()
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max(1, a.jobs)) as ex:
        futs = [ex.submit(one, n, p) for n, p in sorted(files.items())]
        for fut in concurrent.futures.as_completed(futs):
            kind, s, o, ns = fut.result()
            stats[kind] += 1; stats["src"] += s; stats["out"] += o; stats["ns"] += ns
            done += 1
            if done % 500 == 0 or done == len(futs):
                el = time.time() - t0
                print(f"[tvos-msl] {done}/{len(futs)} files, {stats['compiled']} compiled, {stats['cached']} cached, {stats['failed']} failed, {el:.0f} s", flush=True)
    shutil.rmtree(tmp, ignore_errors=True)
    wall = time.time() - t0
    img = str(out) + ".img"
    shader_lib.write({n: str(out / n) for n in sorted(os.listdir(out))}, img)
    rate = stats["compiled"] / wall if wall else 0
    print(f"[tvos-msl] done: {len(files)} files, {stats['compiled']} compiled ({rate:.1f}/s wall, "
          f"{stats['ns'] / max(1, stats['compiled']) / 1e6:.0f} ms each, {a.jobs} jobs), {stats['cached']} cached, {stats['copied']} copied, "
          f"{stats['failed']} failed (left as TV sources); sources {stats['src'] / 2**20:.1f} MiB -> {stats['out'] / 2**20:.1f} MiB; "
          f"image {os.path.getsize(img) / 2**20:.1f} MiB in {wall:.0f} s -> {img}", flush=True)
    if stats["failed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
