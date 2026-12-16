"""Extract Battlefield V map and game mode dropdown row numbers from TongaLauncher.exe.

`last_map` and `last_mode` in Tonga.cfg are 0-based dropdown row indices.
This tool scans the 64-bit PE string pointer tables inside TongaLauncher.exe
anchored on known rows (IWO JIMA = 17, CONQUEST = 1) and outputs a JSON catalog.

Usage:
  python extract_tonga_catalog.py --launcher "C:\\Path\\To\\TongaLauncher.exe" --out catalog.json
"""

import argparse
import json
import pathlib
import struct

KNOWN_MAP = ("IWO JIMA", 17)
KNOWN_MODE = ("CONQUEST", 1)


def load_pe(path: pathlib.Path):
    data = path.read_bytes()
    e = struct.unpack_from("<I", data, 0x3C)[0]
    if struct.unpack_from("<H", data, e + 24)[0] != 0x20B:
        raise SystemExit(f"{path.name} is not a 64-bit PE executable")
    nsec = struct.unpack_from("<H", data, e + 6)[0]
    opt = struct.unpack_from("<H", data, e + 20)[0]
    base = struct.unpack_from("<Q", data, e + 24 + 24)[0]
    secs = []
    off = e + 24 + opt
    for i in range(nsec):
        o = off + i * 40
        vsize, va, rawsize, raw = struct.unpack_from("<IIII", data, o + 8)
        secs.append((va, raw, rawsize, vsize))
    return data, base, secs


def va_to_off(va, base, secs):
    rva = va - base
    for sva, raw, rawsize, vsize in secs:
        if sva <= rva < sva + max(vsize, rawsize):
            return raw + (rva - sva)
    return None


def label_at(data, off):
    if off is None or not (0 <= off < len(data)):
        return None
    end = data.find(b"\x00", off, off + 64)
    if end <= off:
        return None
    try:
        text = data[off:end].decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text or any(ord(ch) < 32 for ch in text):
        return None
    return text


def runs_pointing_at(data, base, secs, file_off):
    va = None
    for sva, raw, rawsize, _ in secs:
        if raw <= file_off < raw + rawsize:
            va = base + sva + (file_off - raw)
            break
    if va is None:
        return []
    needle = struct.pack("<Q", va)
    found = []
    start = 0
    while True:
        at = data.find(needle, start)
        if at < 0:
            break
        if at % 8:
            start = at + 1
            continue
        labels = {}
        k = 0
        while True:
            pva = struct.unpack_from("<Q", data, at + k * 8)[0]
            name = label_at(data, va_to_off(pva, base, secs))
            if not name:
                break
            labels[k] = name
            k += 1
        k = -1
        while at + k * 8 >= 0:
            pva = struct.unpack_from("<Q", data, at + k * 8)[0]
            name = label_at(data, va_to_off(pva, base, secs))
            if not name:
                break
            labels[k] = name
            k -= 1
        if len(labels) >= 3:
            found.append(labels)
        start = at + 8
    return found


def first_segment(labels):
    ordered = [labels[k] for k in sorted(labels)]
    if "DON'T FILTER" in ordered:
        ordered = ordered[: ordered.index("DON'T FILTER")]
    if ordered and ordered.count(ordered[0]) > 1:
        ordered = ordered[: ordered.index(ordered[0], 1)]
    return ordered


def all_string_offs(data, text):
    needle = b"\x00" + text.encode() + b"\x00"
    offs = []
    start = 0
    while True:
        at = data.find(needle, start)
        if at < 0:
            break
        offs.append(at + 1)
        start = at + 1
    return offs


def choose(runs, anchor_name, anchor_index, also_contains):
    pinned = []
    for labels in runs:
        names = first_segment(labels)
        if anchor_name not in names or also_contains not in names:
            continue
        if len(names) <= anchor_index or names[anchor_index] != anchor_name:
            continue
        pinned.append([{"index": i, "name": name} for i, name in enumerate(names)])
    if not pinned:
        raise SystemExit(f"No dropdown table found with {anchor_name} at row {anchor_index}")
    pinned.sort(key=len, reverse=True)
    return pinned[0]


def main():
    ap = argparse.ArgumentParser(description="Extract BFV map/mode row indices from TongaLauncher.exe.")
    ap.add_argument("--launcher", type=pathlib.Path, required=True, help="Path to TongaLauncher.exe")
    ap.add_argument("--out", type=pathlib.Path, default=None, help="Optional JSON output path")
    args = ap.parse_args()

    data, base, secs = load_pe(args.launcher)
    map_runs = []
    for off in all_string_offs(data, KNOWN_MAP[0]):
        map_runs.extend(runs_pointing_at(data, base, secs, off))
    maps = choose(map_runs, *KNOWN_MAP, "WAKE ISLAND")

    mode_runs = []
    for off in all_string_offs(data, KNOWN_MODE[0]):
        mode_runs.extend(runs_pointing_at(data, base, secs, off))
    modes = choose(mode_runs, *KNOWN_MODE, "BREAKTHROUGH")

    catalog = {"launcher": args.launcher.name, "maps": maps, "modes": modes}
    if args.out:
        args.out.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Saved {len(maps)} maps and {len(modes)} modes to {args.out}")
    else:
        print(json.dumps(catalog, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
