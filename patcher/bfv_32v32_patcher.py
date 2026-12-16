"""
Unified dynamic Frostbite Manifest & EBX v2 patcher for Battlefield V offline TONGA 32v32 battles.

Supported maps:
  - fjell          : Fjell 652 Conquest (32v32 pure aircraft; 35 Base + 1 C-flag = 36 per team,
                     all-cap HQ lock disabled, 3 hot-spare slots so humans always have an instant plane)
  - panzerstorm    : Panzerstorm Conquest UK vs GER (32v32 pure tanks; 32 Base + 2 flags = 34 per team)
  - panzerstorm-us : Panzerstorm Conquest US vs GER (32v32 pure tanks; 32 Base + 2 flags = 34 per team)
  - all            : All three bundles above (fully composable & independently restorable)

Key properties:
  - Zero hardcoded game paths, CAS numbers, or bundle offsets: discovers everything dynamically
    from ModData/<Pack>/Data/layout.toc and the active Manifest CAS.
  - Works on both vanilla Frosty ModData and ModData with Universal Vehicles (or other Frosty mods).
  - Never mutates existing game/MOD CAS files: writes each patched map into its own dedicated
    new cas_XX.cas so multiple maps in the same install package never clobber each other.
  - Maintains a clean package-level cas.cat baseline and rebuilds cas.cat from all active maps
    on every --apply / --restore, making per-map apply and restore safe even within the same package.

Usage:
  python bfv_32v32_patcher.py --game-dir "C:\\Games\\Battlefield V" --zstd-dll "C:\\Frosty\\ThirdParty\\libzstd.1.3.4.dll" --map all --apply
  python bfv_32v32_patcher.py --game-dir "C:\\Games\\Battlefield V" --zstd-dll "C:\\Frosty\\ThirdParty\\libzstd.1.3.4.dll" --map all --verify
  python bfv_32v32_patcher.py --game-dir "C:\\Games\\Battlefield V" --map panzerstorm --restore
"""

import argparse
import ctypes
import hashlib
import json
import math
import os
import pathlib
import re
import struct
import uuid
import zlib

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
DEFAULT_PANZERSTORM_COORDS = SCRIPT_DIR / "panzerstorm_calibrated_pads.json"

TARGET_BUNDLES = {
    "fjell": "levels/mp/mp_arcticfjell/conquest0",
    "panzerstorm": "season1/levels/mp/mp_hannut/conquest0",
    "panzerstorm-us": "live/factionswap/mp_hannut_us/conquest0",
}

PILOT_FLYINGSTART_GUIDS = {
    uuid.UUID("3cc30ca9-8a91-4b1a-983c-06d96109d189"),  # gameplay/vehiclespawnerprefabs/spawnerprefab_pilot_flyingstart
}
TANKER_GUIDS = {
    uuid.UUID("603db7d3-9dd1-40d3-9e63-c19482bd1e25"),  # gameplay/vehiclespawnerprefabs/spawnerprefab_tanker (vanilla)
    uuid.UUID("6fe6c824-1f1a-5dd9-b930-f2846a130271"),  # gameplay/tonga33/tanker (Universal Vehicles 03)
}

# Field hash constants (DJB2 XOR)
HASH_TEAM = 2089309528                     # 0x7c885558 Team
HASH_ENABLED = 2662400                     # 0x0028a000 Enabled
HASH_TOTAL_TEAM1 = 795655605               # 0x2f6cbdb5 TotalCountSimultaneouslyOfTypeTeam1
HASH_TOTAL_TEAM2 = 795655606               # 0x2f6cbdb6 TotalCountSimultaneouslyOfTypeTeam2

# Fjell 652 vanilla plane positions (for clearance checks)
FJELL_EXISTING_T1 = [
    (31.19902, 1012.84491, 1311.59717),
    (139.77090, 1012.84473, 1334.10864),
    (395.17862, 1047.01685, 1251.40588),
    (455.34143, 1012.84491, 1233.67664),
    (1126.73523, 1012.84448, 758.64136),
    (668.56567, 1047.01685, 1135.52673),
]
FJELL_EXISTING_T2 = [
    (-766.68921, 1054.90637, -1138.92200),
    (-569.88367, 1054.90686, -1172.92175),
    (-212.25578, 1054.90759, -1284.42407),
    (-96.42030, 1034.68396, -1273.09644),
    (164.13795, 1034.68481, -1278.79529),
    (-580.31622, 1054.90674, -1209.58264),
]

# Panzerstorm vanilla base tank positions (for clearance checks)
PANZERSTORM_VANILLA_T1 = [
    (472.84, 175.26, -363.74),
    (495.76, 177.35, -377.52),
    (325.24, 182.49, -424.63),
    (310.96, 182.66, -427.15),
    (466.54, 149.57, -34.53),
    (480.57, 148.69, -21.43),
]
PANZERSTORM_VANILLA_T2 = [
    (-864.70, 126.67, 462.72),
    (-861.38, 124.90, 472.02),
    (-940.47, 129.91, 312.90),
    (-940.31, 129.73, 331.67),
    (-814.59, 137.54, 13.51),
    (-832.75, 136.90, 17.14),
]


# --- ZSTD / ZLIB CAS Codec ---
_zdll = None


def _get_zdll(zstd_path: pathlib.Path):
    global _zdll
    if _zdll is None:
        if zstd_path is None or not zstd_path.exists():
            raise FileNotFoundError(
                f"libzstd DLL not found: {zstd_path}. Pass --zstd-dll or --frosty-dir pointing to FrostyModManager."
            )
        d = ctypes.CDLL(str(zstd_path))
        d.ZSTD_compress.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
        d.ZSTD_compress.restype = ctypes.c_size_t
        d.ZSTD_decompress.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
        d.ZSTD_decompress.restype = ctypes.c_size_t
        d.ZSTD_compressBound.argtypes = [ctypes.c_size_t]
        d.ZSTD_compressBound.restype = ctypes.c_size_t
        d.ZSTD_isError.argtypes = [ctypes.c_size_t]
        d.ZSTD_isError.restype = ctypes.c_uint
        _zdll = d
    return _zdll


def decompress_cas(raw: bytes, zstd_path: pathlib.Path) -> bytes:
    zdll = _get_zdll(zstd_path)
    out = bytearray()
    pos = 0
    while pos < len(raw):
        decomp_sz, flags, comp_sz = struct.unpack_from(">IHH", raw, pos)
        pos += 8
        ctype = (flags >> 8) & 0x7F
        if ctype == 0x0F:
            buf = ctypes.create_string_buffer(decomp_sz)
            res = zdll.ZSTD_decompress(buf, decomp_sz, raw[pos : pos + comp_sz], comp_sz)
            if zdll.ZSTD_isError(res) or res != decomp_sz:
                raise RuntimeError(f"ZSTD decompress failed: res={res}, expected={decomp_sz}")
            out.extend(buf.raw)
            pos += comp_sz
        elif ctype == 0x02:
            out.extend(zlib.decompress(raw[pos : pos + comp_sz]))
            pos += comp_sz
        elif ctype == 0x00:
            out.extend(raw[pos : pos + decomp_sz])
            pos += decomp_sz
        else:
            raise ValueError(f"Unsupported CAS compression type 0x{ctype:02x}")
    return bytes(out)


def compress_cas(data: bytes, zstd_path: pathlib.Path, level: int = 6) -> bytes:
    zdll = _get_zdll(zstd_path)
    out = bytearray()
    chunk_size = 0x10000
    for off in range(0, len(data), chunk_size):
        chunk = data[off : off + chunk_size]
        bound = zdll.ZSTD_compressBound(len(chunk))
        dst = ctypes.create_string_buffer(bound)
        csz = zdll.ZSTD_compress(dst, bound, chunk, len(chunk), level)
        if zdll.ZSTD_isError(csz):
            raise RuntimeError(f"ZSTD compress failed: {csz}")
        if csz < len(chunk) and csz <= 0xFFFF:
            out.extend(struct.pack(">IHH", len(chunk), 0x0F70, csz))
            out.extend(dst.raw[:csz])
        else:
            out.extend(struct.pack(">IHH", len(chunk), 0x0070, len(chunk)))
            out.extend(chunk)
    res = bytes(out)
    assert decompress_cas(res, zstd_path) == data, "CAS ZSTD round-trip mismatch!"
    return res


# --- Minimal Self-Contained EBX v2 Parser ---
class EbxInfo:
    def __init__(self, data: bytes):
        self.data = data
        magic = struct.unpack_from("<I", data, 0)[0]
        assert magic == 0x0FB2D1CE, f"Bad EBX magic 0x{magic:08x}"
        (
            self.strings_offset, self.strings_and_data_len, self.guid_count,
            self.instance_count, self.exported_count, self.unique_class_count,
            self.class_type_count, self.field_type_count, self.type_names_len,
            self.strings_len, self.array_count, self.data_len,
        ) = struct.unpack_from("<IIIHHHHHHIII", data, 4)
        assert self.strings_offset + self.strings_and_data_len == len(data), (
            f"EBX size mismatch: {self.strings_offset} + {self.strings_and_data_len} != {len(data)}"
        )
        self.file_guid = uuid.UUID(bytes_le=data[0x28:0x38])
        self.boxed_count, self.boxed_offset = struct.unpack_from("<II", data, 0x38)

        pos = 0x40
        self.imports_offset = pos
        self.imports = []
        for _ in range(self.guid_count):
            fg = uuid.UUID(bytes_le=data[pos : pos + 16])
            ig = uuid.UUID(bytes_le=data[pos + 16 : pos + 32])
            self.imports.append((fg, ig))
            pos += 32

        self.type_names_offset = pos
        pos += self.type_names_len
        self.fields_offset = pos
        self.fields = []
        for _ in range(self.field_type_count):
            self.fields.append(struct.unpack_from("<IHHII", data, pos))
            pos += 16

        self.classes_offset = pos
        self.classes = []
        for _ in range(self.class_type_count):
            self.classes.append(struct.unpack_from("<IiBBHHH", data, pos))
            pos += 16

        self.instance_descs_offset = pos
        self.instance_descs = []
        for _ in range(self.instance_count):
            self.instance_descs.append(struct.unpack_from("<HH", data, pos))
            pos += 4
        pos = (pos + 15) & ~15

        self.arrays_desc_offset = pos
        self.arrays = []
        for _ in range(self.array_count):
            self.arrays.append(struct.unpack_from("<IIi", data, pos))
            pos += 12
        pos = (pos + 15) & ~15
        assert pos == self.strings_offset, f"Header end {pos} != strings_offset {self.strings_offset}"

        self.payload_offset = self.strings_offset + self.strings_len
        self.arrays_offset = self.payload_offset + self.data_len

        self.hash_to_name = {}
        tpos = self.type_names_offset
        tend = tpos + self.type_names_len
        while tpos < tend:
            end = data.find(b"\x00", tpos, tend)
            if end <= tpos:
                break
            s = data[tpos:end].decode("ascii", "replace")
            h = 5381
            for ch in s.encode("ascii"):
                h = ((h * 33) ^ ch) & 0xFFFFFFFF
            self.hash_to_name[h] = s
            tpos = end + 1
        self.class_names = [self.hash_to_name.get(c[0], f"0x{c[0]:08x}") for c in self.classes]

        self.instance_spans = []
        cur = self.payload_offset
        for di, (cr, cnt) in enumerate(self.instance_descs):
            _, _, _, align, _, sz, _ = self.classes[cr]
            align = max(align, 1)
            is_exp = di < self.exported_count
            for _ in range(cnt):
                rel = cur - self.payload_offset
                if rel % align != 0:
                    cur += align - (rel % align)
                start_raw = cur
                ig = None
                if is_exp:
                    ig = uuid.UUID(bytes_le=data[cur : cur + 16])
                    cur += 16
                if align != 4:
                    cur += 8
                base_off = cur - 8
                cur = base_off + sz
                self.instance_spans.append((start_raw, base_off, cur, cr, ig))
        self.payload_end = cur
        expected_ao = cur + (16 - (cur % 16))
        assert self.arrays_offset == expected_ao, (
            f"Payload end {cur} -> expected arrays_offset {expected_ao}, got {self.arrays_offset}"
        )
        assert data[cur : self.arrays_offset] == b"\x00" * (self.arrays_offset - cur), (
            "Non-zero bytes in payload tail padding"
        )

    def class_fields(self, cr: int) -> dict:
        out = {}

        def collect(c_idx, base=0):
            _, fs, fc, _, _, _, _ = self.classes[c_idx]
            for i in range(fc):
                fnh, fft, fcr, fdoff, _ = self.fields[fs + i]
                fname = self.hash_to_name.get(fnh, f"0x{fnh:08x}")
                if fname == "$":
                    collect(fcr, base + fdoff - 8)
                else:
                    out[fname] = base + fdoff

        collect(cr, 0)
        return out

    def cstr(self, off: int) -> str:
        if off == 0xFFFFFFFF:
            return ""
        s = self.strings_offset + off
        end = self.data.index(b"\x00", s)
        return self.data[s:end].decode("ascii", "replace")


# --- Spawner Geometry Generators ---
def make_fjell_plane_specs():
    """Generate 30 T1 Base + 30 T2 Base flying-start plane spawners in 3 altitude tiers.

    Combined with 5 vanilla base + 1 C-flag spawners per team, this gives 35 Base + 1 C-flag = 36
    spawners per team so even at full 32v32 (31 bot + 1 human), 3+ hot-spare slots stay immediately
    deployable on respawn with zero cooldown wait.
    """
    def arc_points(angles_deg, radii, altitudes, existing_pts):
        pts = []
        for tier_i, (r, y) in enumerate(zip(radii, altitudes)):
            shift = 2.0 if (tier_i % 2 == 1) else 0.0
            for a_deg in angles_deg:
                ang = math.radians(a_deg + shift)
                x = r * math.sin(ang)
                z = r * math.cos(ang)
                dist = math.hypot(x, z)
                fx, fz = -x / dist, -z / dist
                rx, rz = fz, -fx
                pts.append((x, y, z, fx, fz, rx, rz))
        all_pts = list(existing_pts) + [(p[0], p[1], p[2]) for p in pts]
        min_d = 1e9
        for i in range(len(all_pts)):
            for j in range(i + 1, len(all_pts)):
                d = math.sqrt(
                    (all_pts[i][0] - all_pts[j][0]) ** 2
                    + (all_pts[i][1] - all_pts[j][1]) ** 2
                    + (all_pts[i][2] - all_pts[j][2]) ** 2
                )
                if d < min_d:
                    min_d = d
        assert min_d >= 30.0, f"Fjell plane spawners too close: {min_d:.2f} m"
        return pts, min_d

    t1_angles = [2.0, 7.5, 13.0, 18.5, 24.0, 29.5, 35.0, 40.5, 46.0, 51.5]
    t1_pts, t1_min_d = arc_points(t1_angles, [1295.0, 1260.0, 1295.0], [1085.0, 1125.0, 1165.0], FJELL_EXISTING_T1)

    t2_angles = [-147.0, -151.2, -155.4, -159.6, -163.8, -168.0, -172.2, -176.4, -180.6, -184.8]
    t2_pts, t2_min_d = arc_points(t2_angles, [1275.0, 1240.0, 1275.0], [1095.0, 1135.0, 1175.0], FJELL_EXISTING_T2)

    t1_specs, t2_specs = [], []
    for i, pt in enumerate(t1_pts):
        d1 = 0xFA010000 | ((i + 1) << 8) | 0xFA
        g = uuid.UUID(bytes_le=struct.pack("<IHH8s", d1, 0x3201, 0x4F32, b"\x9A\x32\xF1\x10\x00\x01\x00" + bytes([i + 1])))
        t1_specs.append((g, (d1 & 0x01FFFFFF) | 0x1E000000, pt))
    for i, pt in enumerate(t2_pts):
        d1 = 0xFB020000 | ((i + 1) << 8) | 0xFB
        g = uuid.UUID(bytes_le=struct.pack("<IHH8s", d1, 0x3202, 0x4F32, b"\x9A\x32\xF2\x20\x00\x02\x00" + bytes([i + 1])))
        t2_specs.append((g, (d1 & 0x01FFFFFF) | 0x1E000000, pt))
    return t1_specs, t2_specs, t1_min_d, t2_min_d


def make_panzerstorm_tank_specs(coords_json: pathlib.Path):
    """Load 26 T1 Base + 26 T2 Base Frostbite-calibrated ground tank coordinates."""
    cfg = json.loads(coords_json.read_text(encoding="utf-8"))
    cx, cz = cfg.get("map_center_xz", [-200.0, 50.0])
    t1_xyz = [tuple(p) for p in cfg["team1"]]
    t2_xyz = [tuple(p) for p in cfg["team2"]]
    assert len(t1_xyz) == 26 and len(t2_xyz) == 26, "Expected 26 team1 and 26 team2 coordinates"

    def orient(x, y, z):
        dx, dz = cx - x, cz - z
        dist = math.hypot(dx, dz) or 1.0
        fx, fz = dx / dist, dz / dist
        return (x, y, z, fx, fz, fz, -fx)

    def min_clear(pts, anchors):
        md = 1e9
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                md = min(md, math.hypot(pts[i][0] - pts[j][0], pts[i][2] - pts[j][2]))
            for ax, _, az in anchors:
                md = min(md, math.hypot(pts[i][0] - ax, pts[i][2] - az))
        return md

    t1_min_d = min_clear(t1_xyz, PANZERSTORM_VANILLA_T1)
    t2_min_d = min_clear(t2_xyz, PANZERSTORM_VANILLA_T2)
    assert t1_min_d >= 12.0 and t2_min_d >= 12.0, f"Tank pads too close: T1={t1_min_d:.1f}m T2={t2_min_d:.1f}m"

    t1_specs, t2_specs = [], []
    for i, (x, y, z) in enumerate(t1_xyz):
        d1 = 0xFE010000 | ((i + 1) << 8) | 0xFE
        g = uuid.UUID(bytes_le=struct.pack("<IHH8s", d1, 0x3211, 0x4A32, b"\xA5\x32\x71\x10\x00\x01\x00" + bytes([i + 1])))
        t1_specs.append((g, (d1 & 0x01FFFFFF) | 0x1E000000, orient(x, y, z)))
    for i, (x, y, z) in enumerate(t2_xyz):
        d1 = 0xFF020000 | ((i + 1) << 8) | 0xFF
        g = uuid.UUID(bytes_le=struct.pack("<IHH8s", d1, 0x3212, 0x4A32, b"\xA5\x32\x72\x20\x00\x02\x00" + bytes([i + 1])))
        t2_specs.append((g, (d1 & 0x01FFFFFF) | 0x1E000000, orient(x, y, z)))
    return t1_specs, t2_specs, t1_min_d, t2_min_d


# --- Generic EBX v2 Builders ---
def find_spawners_by_bp(info: EbxInfo, bp_guids: set) -> list:
    hits = []
    for ii, s in enumerate(info.instance_spans):
        if info.class_names[s[3]] == "SpatialPrefabReferenceObjectData":
            fmap = info.class_fields(s[3])
            bp_ptr = struct.unpack_from("<I", info.data, s[1] + fmap["Blueprint"])[0]
            if bp_ptr & 0x80000000:
                fg, _ = info.imports[bp_ptr & 0x7FFFFFFF]
                if fg in bp_guids:
                    hits.append((ii, s, bp_ptr))
    return hits


def append_spawners_to_layer(orig: bytes, bp_guids: set, specs: list) -> bytes:
    info = EbxInfo(orig)
    assert info.boxed_count == 0, f"Unexpected boxed_count={info.boxed_count}"
    hits = find_spawners_by_bp(info, bp_guids)
    assert hits, "No matching template spawner found in layer"
    _, tmpl_span, _ = hits[0]
    tmpl_raw = orig[tmpl_span[0] : tmpl_span[2]]
    assert len(tmpl_raw) == 192
    tmpl_body = tmpl_raw[16:]

    max_b0 = max(s[4].bytes_le[0] for s in info.instance_spans[1:] if s[4] is not None)
    min_new_b0 = min(g.bytes_le[0] for g, _, _ in specs)
    assert min_new_b0 > max_b0, f"New GUID bytes_le[0] 0x{min_new_b0:02x} <= existing max 0x{max_b0:02x}"

    assert info.exported_count == info.instance_count, "Expected all instance_descs exported in layer"
    last_cr, last_cnt = info.instance_descs[-1]
    assert last_cr == tmpl_span[3], "Last instance_desc class mismatch"
    assert info.classes[last_cr][3] == 16 and info.classes[last_cr][5] == 176

    n_add = len(specs)
    new_inst_blob = bytearray()
    for g, flags, (tx, ty, tz, fx, fz, rx, rz) in specs:
        body = bytearray(tmpl_body)
        struct.pack_into("<I", body, 8, flags)
        struct.pack_into("<ffff", body, 16, rx, 0.0, rz, 0.0)
        struct.pack_into("<ffff", body, 32, 0.0, 1.0, 0.0, 0.0)
        struct.pack_into("<ffff", body, 48, fx, 0.0, fz, 0.0)
        struct.pack_into("<ffff", body, 64, tx, ty, tz, 0.0)
        new_inst_blob.extend(g.bytes_le)
        new_inst_blob.extend(body)

    header_part = bytearray(orig[: info.strings_offset])
    last_desc_off = info.instance_descs_offset + (info.instance_count - 1) * 4
    struct.pack_into("<HH", header_part, last_desc_off, last_cr, last_cnt + n_add)

    strings_part = orig[info.strings_offset : info.payload_offset]
    payload_instances = orig[info.payload_offset : info.payload_end]
    new_payload_end = info.payload_offset + len(payload_instances) + len(new_inst_blob)
    tail_pad_len = 16 - (new_payload_end % 16)
    new_payload_part = payload_instances + bytes(new_inst_blob) + (b"\x00" * tail_pad_len)

    wp_fmap = info.class_fields(info.instance_spans[0][3])
    obj_arr_idx = struct.unpack_from("<I", orig, info.instance_spans[0][1] + wp_fmap["Objects"])[0]
    aoff, acnt, acref = info.arrays[obj_arr_idx]
    old_objs = orig[info.arrays_offset + aoff : info.arrays_offset + aoff + acnt * 4]
    first_new_int = len(info.instance_spans) + 1
    new_objs = bytearray(old_objs)
    for k in range(n_add):
        new_objs.extend(struct.pack("<I", first_new_int + k))
    new_acnt = acnt + n_add

    arrays_part = bytearray(orig[info.arrays_offset :])
    while len(arrays_part) % 4 != 0:
        arrays_part.append(0)
    arrays_part.extend(struct.pack("<I", new_acnt))
    new_aoff = len(arrays_part)
    arrays_part.extend(new_objs)
    while (len(header_part) + len(strings_part) + len(new_payload_part) + len(arrays_part)) % 16 != 0:
        arrays_part.append(0)

    struct.pack_into("<IIi", header_part, info.arrays_desc_offset + obj_arr_idx * 12, new_aoff, new_acnt, acref)
    struct.pack_into("<I", header_part, 0x08, len(strings_part) + len(new_payload_part) + len(arrays_part))
    struct.pack_into("<I", header_part, 0x24, len(new_payload_part))

    out = bytes(header_part) + strings_part + new_payload_part + bytes(arrays_part)
    v = EbxInfo(out)
    assert len(v.instance_spans) == len(info.instance_spans) + n_add
    assert v.arrays[obj_arr_idx][1] == new_acnt
    return out


def build_conquest0_with_spawners(
    orig: bytes,
    t1_layer_guid: uuid.UUID,
    t2_layer_guid: uuid.UUID,
    t1_template_guids: set,
    t2_template_guids: set,
    t1_specs: list,
    t2_specs: list,
    lift_total_cap_to: int = None,
    strip_base_enabled_gate: bool = False,
) -> bytes:
    """Wire PropertyConnections & LinkConnections for new base spawners; optionally lift TotalCount cap.

    When strip_base_enabled_gate=True (used for Fjell 652), removes the vanilla Enabled (0x0028a000)
    PropertyConnections targeting HQ base spawners (those with 2 HQ LinkConnections). On Fjell 652
    vanilla wires HQ plane Enabled to NOT(All5FlagsOwnedByTeam), which disables ALL base plane
    spawners whenever a team holds all 5 flags — leaving players with 0 deployable planes!
    Leaving Enabled unconnected falls back to the prefab default (Boolean True), matching Panzerstorm
    HQ tank spawners while preserving pre-round lock and C-flag plane ownership.
    """
    info = EbxInfo(orig)
    assert info.boxed_count == 0
    root_fmap = info.class_fields(info.instance_spans[0][3])
    pc_arr_idx = struct.unpack_from("<I", orig, info.instance_spans[0][1] + root_fmap["PropertyConnections"])[0]
    lc_arr_idx = struct.unpack_from("<I", orig, info.instance_spans[0][1] + root_fmap["LinkConnections"])[0]
    aoff_pc, acnt_pc, acref_pc = info.arrays[pc_arr_idx]
    aoff_lc, acnt_lc, acref_lc = info.arrays[lc_arr_idx]

    # Collect existing PropertyConnections & LinkConnections per (file_guid, inst_guid)
    pc_by_key, lc_by_key = {}, {}
    for k in range(acnt_pc):
        src, dst, sf, tf, fl = struct.unpack_from("<IIiiI", orig, info.arrays_offset + aoff_pc + k * 20)
        if dst & 0x80000000:
            pc_by_key.setdefault(info.imports[dst & 0x7FFFFFFF], []).append((src, sf, tf, fl))
    for k in range(acnt_lc):
        src, dst, sf, tf = struct.unpack_from("<IIii", orig, info.arrays_offset + aoff_lc + k * 16)
        if dst & 0x80000000:
            lc_by_key.setdefault(info.imports[dst & 0x7FFFFFFF], []).append((src, sf, tf))

    def learn_base_template(layer_guid: uuid.UUID, candidate_guids: set, want_team2: bool = None):
        # Base spawners always have 2 LinkConnections (to the two HQ vehicle hubs).
        # If both teams share one layer (Fjell), distinguish Team 2 by presence of HASH_TEAM PropertyConnection.
        for ig in sorted(candidate_guids, key=lambda g: g.bytes_le):
            key = (layer_guid, ig)
            lcs = lc_by_key.get(key, [])
            pcs = pc_by_key.get(key, [])
            if len(lcs) != 2:
                continue
            has_team_pc = any(tf == HASH_TEAM for _, _, tf, _ in pcs)
            if want_team2 is not None and has_team_pc != want_team2:
                continue
            return pcs, lcs
        raise RuntimeError(f"Could not find base spawner connection template (layer={layer_guid}, team2={want_team2})")

    same_layer = (t1_layer_guid == t2_layer_guid)
    t1_pc_tmpl, t1_lc_tmpl = learn_base_template(t1_layer_guid, t1_template_guids, want_team2=False if same_layer else None)
    t2_pc_tmpl, t2_lc_tmpl = learn_base_template(t2_layer_guid, t2_template_guids, want_team2=True if same_layer else None)

    base_keys_to_unblock = set()
    if strip_base_enabled_gate:
        for layer_guid, cand_guids in ((t1_layer_guid, t1_template_guids), (t2_layer_guid, t2_template_guids)):
            for ig in cand_guids:
                key = (layer_guid, ig)
                if len(lc_by_key.get(key, [])) == 2:
                    base_keys_to_unblock.add(key)
        t1_pc_tmpl = [c for c in t1_pc_tmpl if c[2] != HASH_ENABLED]
        t2_pc_tmpl = [c for c in t2_pc_tmpl if c[2] != HASH_ENABLED]

    n_add = len(t1_specs) + len(t2_specs)
    imp_insert_off = info.imports_offset + info.guid_count * 32
    new_imp_bytes = bytearray()
    t1_ptrs, t2_ptrs = [], []
    next_imp = info.guid_count
    for g, _, _ in t1_specs:
        new_imp_bytes.extend(t1_layer_guid.bytes_le)
        new_imp_bytes.extend(g.bytes_le)
        t1_ptrs.append(0x80000000 | next_imp)
        next_imp += 1
    for g, _, _ in t2_specs:
        new_imp_bytes.extend(t2_layer_guid.bytes_le)
        new_imp_bytes.extend(g.bytes_le)
        t2_ptrs.append(0x80000000 | next_imp)
        next_imp += 1

    shift_hdr = len(new_imp_bytes)
    assert shift_hdr == n_add * 32 and (shift_hdr % 16) == 0
    header_part = bytearray(orig[:imp_insert_off]) + new_imp_bytes + bytearray(orig[imp_insert_off : info.strings_offset])
    new_strings_offset = info.strings_offset + shift_hdr

    strings_part = bytearray(orig[info.strings_offset : info.payload_offset])
    payload_part = orig[info.payload_offset : info.arrays_offset]
    arrays_part = bytearray(orig[info.arrays_offset :])

    # Optionally update InterfaceDescriptorData cap string (e.g. Fjell "Int32 6" -> "Int32 32")
    if lift_total_cap_to is not None:
        cap_sfids = {
            (src, sf)
            for src, sf, tf, _ in (t1_pc_tmpl + t2_pc_tmpl)
            if tf in (HASH_TOTAL_TEAM1, HASH_TOTAL_TEAM2) and not (src & 0x80000000)
        }
        assert cap_sfids, "Requested lift_total_cap_to but no TotalCountSimultaneously PropertyConnection found"
        new_cap_str = f"Int32 {lift_total_cap_to}".encode("ascii") + b"\x00"
        new_str_off = len(strings_part)
        strings_part.extend(new_cap_str)
        while len(strings_part) % 16 != 0:
            strings_part.append(0)
        patched_fields = 0
        for src_inst_idx, sfid in cap_sfids:
            _, bo, _, cr, _ = info.instance_spans[src_inst_idx - 1]
            assert info.class_names[cr] == "InterfaceDescriptorData"
            if_fmap = info.class_fields(cr)
            f_arr_idx = struct.unpack_from("<I", orig, bo + if_fmap["Fields"])[0]
            faoff, facnt, _ = info.arrays[f_arr_idx]
            for k in range(facnt):
                foff = faoff + k * 16
                vo, vr, fid, acc = struct.unpack_from("<IIiI", arrays_part, foff)
                if fid == sfid:
                    struct.pack_into("<I", arrays_part, foff, new_str_off)
                    patched_fields += 1
        assert patched_fields > 0, "Failed to locate InterfaceDescriptorData field for TotalCount cap"

    pc_bytes = bytearray()
    kept_orig_pc = 0
    stripped_enabled_pc = 0
    for k in range(acnt_pc):
        off = aoff_pc + k * 20
        src, dst, sf, tf, fl = struct.unpack_from("<IIiiI", arrays_part, off)
        if (
            strip_base_enabled_gate
            and tf == HASH_ENABLED
            and (dst & 0x80000000)
            and info.imports[dst & 0x7FFFFFFF] in base_keys_to_unblock
        ):
            stripped_enabled_pc += 1
            continue
        pc_bytes.extend(arrays_part[off : off + 20])
        kept_orig_pc += 1
    if strip_base_enabled_gate:
        assert stripped_enabled_pc == len(base_keys_to_unblock) and stripped_enabled_pc > 0, (
            f"Expected to strip {len(base_keys_to_unblock)} base Enabled gates, stripped {stripped_enabled_pc}"
        )
    for dst in t1_ptrs:
        for src, sf, tf, fl in t1_pc_tmpl:
            pc_bytes.extend(struct.pack("<IIiiI", src, dst, sf, tf, fl))
    for dst in t2_ptrs:
        for src, sf, tf, fl in t2_pc_tmpl:
            pc_bytes.extend(struct.pack("<IIiiI", src, dst, sf, tf, fl))
    new_acnt_pc = kept_orig_pc + len(t1_ptrs) * len(t1_pc_tmpl) + len(t2_ptrs) * len(t2_pc_tmpl)
    while len(arrays_part) % 4 != 0:
        arrays_part.append(0)
    arrays_part.extend(struct.pack("<I", new_acnt_pc))
    new_aoff_pc = len(arrays_part)
    arrays_part.extend(pc_bytes)

    lc_bytes = bytearray(arrays_part[aoff_lc : aoff_lc + acnt_lc * 16])
    for dst in t1_ptrs:
        for src, sf, tf in t1_lc_tmpl:
            lc_bytes.extend(struct.pack("<IIii", src, dst, sf, tf))
    for dst in t2_ptrs:
        for src, sf, tf in t2_lc_tmpl:
            lc_bytes.extend(struct.pack("<IIii", src, dst, sf, tf))
    new_acnt_lc = acnt_lc + len(t1_ptrs) * len(t1_lc_tmpl) + len(t2_ptrs) * len(t2_lc_tmpl)
    while len(arrays_part) % 4 != 0:
        arrays_part.append(0)
    arrays_part.extend(struct.pack("<I", new_acnt_lc))
    new_aoff_lc = len(arrays_part)
    arrays_part.extend(lc_bytes)

    while (len(header_part) + len(strings_part) + len(payload_part) + len(arrays_part)) % 16 != 0:
        arrays_part.append(0)

    new_arrays_desc_off = info.arrays_desc_offset + shift_hdr
    struct.pack_into("<IIi", header_part, new_arrays_desc_off + pc_arr_idx * 12, new_aoff_pc, new_acnt_pc, acref_pc)
    struct.pack_into("<IIi", header_part, new_arrays_desc_off + lc_arr_idx * 12, new_aoff_lc, new_acnt_lc, acref_lc)
    struct.pack_into("<I", header_part, 0x04, new_strings_offset)
    struct.pack_into("<I", header_part, 0x08, len(strings_part) + len(payload_part) + len(arrays_part))
    struct.pack_into("<I", header_part, 0x0C, info.guid_count + n_add)
    struct.pack_into("<I", header_part, 0x1C, len(strings_part))

    out = bytes(header_part) + bytes(strings_part) + payload_part + bytes(arrays_part)
    v = EbxInfo(out)
    assert v.guid_count == info.guid_count + n_add
    assert v.arrays[pc_arr_idx][1] == new_acnt_pc
    assert v.arrays[lc_arr_idx][1] == new_acnt_lc
    return out


def build_networkregistry(
    orig: bytes,
    t1_layer_guid: uuid.UUID,
    t2_layer_guid: uuid.UUID,
    t1_specs: list,
    t2_specs: list,
) -> bytes:
    info = EbxInfo(orig)
    n_add = len(t1_specs) + len(t2_specs)
    imp_insert_off = info.imports_offset + info.guid_count * 32
    new_imp_bytes = bytearray()
    new_ptrs = bytearray()
    next_imp = info.guid_count
    for g, _, _ in t1_specs:
        new_imp_bytes.extend(t1_layer_guid.bytes_le)
        new_imp_bytes.extend(g.bytes_le)
        new_ptrs.extend(struct.pack("<I", 0x80000000 | next_imp))
        next_imp += 1
    for g, _, _ in t2_specs:
        new_imp_bytes.extend(t2_layer_guid.bytes_le)
        new_imp_bytes.extend(g.bytes_le)
        new_ptrs.extend(struct.pack("<I", 0x80000000 | next_imp))
        next_imp += 1

    shift_hdr = len(new_imp_bytes)
    assert shift_hdr == n_add * 32 and (shift_hdr % 16) == 0
    header_part = bytearray(orig[:imp_insert_off]) + new_imp_bytes + bytearray(orig[imp_insert_off : info.strings_offset])
    new_strings_offset = info.strings_offset + shift_hdr
    strings_part = orig[info.strings_offset : info.payload_offset]
    payload_part = orig[info.payload_offset : info.arrays_offset]

    nr_fmap = info.class_fields(info.instance_spans[0][3])
    obj_arr_idx = struct.unpack_from("<I", orig, info.instance_spans[0][1] + nr_fmap["Objects"])[0]
    aoff, acnt, acref = info.arrays[obj_arr_idx]
    old_ptrs = orig[info.arrays_offset + aoff : info.arrays_offset + aoff + acnt * 4]
    new_acnt = acnt + n_add
    arrays_part = bytearray(orig[info.arrays_offset :])
    if info.arrays_offset + aoff + acnt * 4 == len(orig):
        struct.pack_into("<I", arrays_part, aoff - 4, new_acnt)
        arrays_part.extend(new_ptrs)
        new_aoff = aoff
    else:
        while len(arrays_part) % 4 != 0:
            arrays_part.append(0)
        arrays_part.extend(struct.pack("<I", new_acnt))
        new_aoff = len(arrays_part)
        arrays_part.extend(old_ptrs)
        arrays_part.extend(new_ptrs)
    while (len(header_part) + len(strings_part) + len(payload_part) + len(arrays_part)) % 16 != 0:
        arrays_part.append(0)

    new_arrays_desc_off = info.arrays_desc_offset + shift_hdr
    struct.pack_into("<IIi", header_part, new_arrays_desc_off + obj_arr_idx * 12, new_aoff, new_acnt, acref)
    struct.pack_into("<I", header_part, 0x04, new_strings_offset)
    struct.pack_into("<I", header_part, 0x08, len(strings_part) + len(payload_part) + len(arrays_part))
    struct.pack_into("<I", header_part, 0x0C, info.guid_count + n_add)

    out = bytes(header_part) + strings_part + payload_part + bytes(arrays_part)
    v = EbxInfo(out)
    assert v.guid_count == info.guid_count + n_add
    assert v.arrays[obj_arr_idx][1] == new_acnt
    return out


# --- Dynamic Layout / Manifest / CAS Engine ---
def find_layout_manifest_sha1_offset(ltoc: bytes) -> int:
    mpos = ltoc.index(b"manifest\x00")
    spos = ltoc.index(b"\x10sha1\x00", mpos)
    return spos + 6


def load_install_chunks(ltoc: bytes) -> list:
    names = re.findall(rb"installation/[a-zA-Z0-9_/]+", ltoc)
    return [n.decode("ascii") for n in dict.fromkeys(names)]


def locate_manifest_cas(mod_data: pathlib.Path, ltoc: bytes):
    sha_pos = find_layout_manifest_sha1_offset(ltoc)
    msha = ltoc[sha_pos : sha_pos + 20]
    ie_dir = mod_data / "win32" / "installation" / "initialexperience"
    ie_cat = (ie_dir / "cas.cat").read_bytes()
    pos = ie_cat.index(msha)
    e_off, e_sz, _, e_cas = struct.unpack_from("<IIII", ie_cat, pos + 20)
    cas_file = ie_dir / f"cas_{e_cas:02d}.cas"
    assert e_off == 0 and cas_file.stat().st_size == e_sz
    assert not cas_file.is_symlink(), f"Manifest CAS {cas_file} must not be a symlink"
    return cas_file, ie_dir / "cas.cat", pos, sha_pos


def resolve_cas_path(mod_data: pathlib.Path, orig_data: pathlib.Path, chunks: list, file_id: int) -> pathlib.Path:
    cat_idx = (file_id >> 12) & 0xFF
    cas_num = (file_id & 0xFF) + 1
    rel = chunks[cat_idx]
    p = mod_data / "win32" / rel / f"cas_{cas_num:02d}.cas"
    if not p.exists():
        p = orig_data / "Win32" / rel / f"cas_{cas_num:02d}.cas"
    return p


def parse_bundle_ebx_list(bdata: bytes):
    if len(bdata) < 36:
        return None
    meta_size, magic, total_cnt, ebx_cnt, res_cnt, chunk_cnt, str_off, cm_off, cm_size = struct.unpack_from(">9I", bdata, 0)
    if magic not in (0x9D798ED5, 0x8C6E84DD) or ebx_cnt > total_cnt or 36 + total_cnt * 20 > len(bdata):
        return None
    ebx_meta_off = 36 + total_cnt * 20
    str_base = 4 + str_off
    out = []
    for i in range(ebx_cnt):
        name_off, orig_sz = struct.unpack_from(">II", bdata, ebx_meta_off + i * 8)
        end = bdata.index(b"\x00", str_base + name_off)
        name = bdata[str_base + name_off : end].decode("ascii", "replace")
        out.append((i, name, orig_sz))
    return out


def discover_bundle(mod_data: pathlib.Path, orig_data: pathlib.Path, chunks: list, mdata: bytes, root_ebx_name: str):
    fc, bc, cc = struct.unpack_from("<III", mdata, 0)
    bundles_off = 12 + fc * 16
    for bi in range(bc):
        _, b_start, b_count, _, _ = struct.unpack_from("<5I", mdata, bundles_off + bi * 20)
        bf, bo, bs = struct.unpack_from("<IIq", mdata, 12 + b_start * 16)
        bp = resolve_cas_path(mod_data, orig_data, chunks, bf)
        with bp.open("rb") as f:
            f.seek(bo)
            bdata = f.read(bs)
        ebx_list = parse_bundle_ebx_list(bdata)
        if not ebx_list:
            continue
        by_name = {n: (i, osz) for i, n, osz in ebx_list}
        if root_ebx_name in by_name:
            cat_idx = (bf >> 12) & 0xFF
            return {
                "bundle_index": bi,
                "b_start": b_start,
                "b_count": b_count,
                "b_ff": bf,
                "b_off": bo,
                "b_size": bs,
                "b_cas_path": bp,
                "cat_idx": cat_idx,
                "pkg_rel": chunks[cat_idx],
                "ebx_by_name": by_name,
                "bdata": bdata,
            }
    raise RuntimeError(f"Bundle containing {root_ebx_name!r} not found in Manifest")


def pkg_rel_to_slug(pkg_rel: str) -> str:
    return pkg_rel.strip("/\\").replace("/", "__").replace("\\", "__")


def iter_map_metas(backup_root: pathlib.Path):
    if not backup_root.exists():
        return
    for child in sorted(backup_root.iterdir(), key=lambda p: p.name):
        if not child.is_dir() or child.name == "_packages":
            continue
        meta_path = child / "meta.json"
        if meta_path.exists():
            yield child.name, meta_path, json.loads(meta_path.read_text(encoding="utf-8"))


def check_v1_pkg_conflict(backup_root: pathlib.Path, map_key: str, pkg_rel: str):
    others = [
        k for k, _, m in iter_map_metas(backup_root)
        if k != map_key and m.get("pkg_rel") == pkg_rel
    ]
    if others:
        raise RuntimeError(
            f"Legacy v1 backup for '{map_key}' shares package '{pkg_rel}' with {others}. "
            "Restore all maps in this package first, remove the old backup folder, and re-apply to upgrade to v2."
        )


def ensure_pkg_backup(backup_root: pathlib.Path, mod_data: pathlib.Path, pkg_rel: str, cat_idx: int) -> pathlib.Path:
    pkg_bdir = backup_root / "_packages" / pkg_rel_to_slug(pkg_rel)
    clean_cat = pkg_bdir / "cas.cat"
    if not clean_cat.exists():
        pkg_bdir.mkdir(parents=True, exist_ok=True)
        src_cat = mod_data / "win32" / pkg_rel / "cas.cat"
        raw = src_cat.read_bytes()
        cat_cnt = struct.unpack_from("<I", raw, 572)[0]
        assert 596 + cat_cnt * 36 == len(raw), f"Unexpected cas.cat size for {pkg_rel}"
        clean_cat.write_bytes(raw)
        (pkg_bdir / "pkg_meta.json").write_text(
            json.dumps({"pkg_rel": pkg_rel, "cat_idx": cat_idx}, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"[backup/pkg] Saved clean package cas.cat baseline for {pkg_rel}")
    return clean_cat


def allocate_dedicated_cas(pkg_dir: pathlib.Path, backup_root: pathlib.Path, pkg_rel: str, cat_idx: int):
    used = {
        int(m.group(1))
        for p in pkg_dir.glob("cas_*.cas")
        if (m := re.match(r"cas_(\d+)\.cas$", p.name))
    }
    for _, _, meta in iter_map_metas(backup_root):
        if meta.get("pkg_rel") == pkg_rel and "wcas_num" in meta:
            used.add(int(meta["wcas_num"]))
    next_num = (max(used) + 1) if used else 1
    assert 1 <= next_num <= 256, f"CAS number overflow ({next_num}) in {pkg_rel}"
    return pkg_dir / f"cas_{next_num:02d}.cas", (cat_idx << 12) | (next_num - 1), next_num


def rebuild_pkg_cat(backup_root: pathlib.Path, mod_data: pathlib.Path, pkg_rel: str) -> int:
    clean_cat_path = backup_root / "_packages" / pkg_rel_to_slug(pkg_rel) / "cas.cat"
    assert clean_cat_path.exists(), f"Missing clean package cas.cat baseline at {clean_cat_path}"
    pkg_cat = bytearray(clean_cat_path.read_bytes())
    cat_cnt = struct.unpack_from("<I", pkg_cat, 572)[0]
    assert 596 + cat_cnt * 36 == len(pkg_cat), f"Clean cas.cat corrupted for {pkg_rel}"

    seen_shas = {
        pkg_cat[596 + i * 36 : 596 + i * 36 + 20].hex()
        for i in range(cat_cnt)
    }
    for mkey, _, meta in iter_map_metas(backup_root):
        if meta.get("backup_version", 1) < 2 or meta.get("pkg_rel") != pkg_rel or not meta.get("active"):
            continue
        for sha_hex, off, sz, cas_num in meta.get("cat_entries", []):
            if sha_hex in seen_shas:
                raise RuntimeError(f"Duplicate SHA1 {sha_hex} while rebuilding cas.cat for {pkg_rel} (map={mkey})")
            pkg_cat.extend(bytes.fromhex(sha_hex))
            pkg_cat.extend(struct.pack("<IIII", off, sz, 0, cas_num))
            seen_shas.add(sha_hex)
            cat_cnt += 1

    struct.pack_into("<I", pkg_cat, 572, cat_cnt)
    assert 596 + cat_cnt * 36 == len(pkg_cat), f"Rebuilt cas.cat count/size mismatch for {pkg_rel}"
    (mod_data / "win32" / pkg_rel / "cas.cat").write_bytes(pkg_cat)
    return cat_cnt


def target_ebx_names(map_key: str) -> dict:
    root = TARGET_BUNDLES[map_key]
    if map_key == "fjell":
        return {
            "l0": f"{root}/layer0_conquest0_layer",
            "c0": root,
            "nr": f"{root}_networkregistry_win32",
        }
    return {
        "l1": f"{root}/layer1_conquest0_team1",
        "l2": f"{root}/layer2_conquest0_team2",
        "c0": root,
        "nr": f"{root}_networkregistry_win32",
    }


def ensure_map_backup(
    backup_root: pathlib.Path,
    map_key: str,
    mod_data: pathlib.Path,
    orig_data: pathlib.Path,
    chunks: list,
    mdata: bytes,
) -> dict:
    bdir = backup_root / map_key
    meta_path = bdir / "meta.json"
    if meta_path.exists():
        print(f"[backup/{map_key}] Existing clean backup preserved at {bdir}")
        return json.loads(meta_path.read_text(encoding="utf-8"))

    bdir.mkdir(parents=True, exist_ok=True)
    root_name = TARGET_BUNDLES[map_key]
    binfo = discover_bundle(mod_data, orig_data, chunks, mdata, root_name)
    pkg_dir = mod_data / "win32" / binfo["pkg_rel"]
    ensure_pkg_backup(backup_root, mod_data, binfo["pkg_rel"], binfo["cat_idx"])
    wcas, wff, wcas_num = allocate_dedicated_cas(pkg_dir, backup_root, binfo["pkg_rel"], binfo["cat_idx"])
    (bdir / "bundle_hdr.bin").write_bytes(binfo["bdata"])

    orig_fis = {"header": [binfo["b_start"], binfo["b_ff"], binfo["b_off"], binfo["b_size"]]}
    for tag, ename in target_ebx_names(map_key).items():
        eidx, _ = binfo["ebx_by_name"][ename]
        fi = binfo["b_start"] + 1 + eidx
        ff, fo, fs = struct.unpack_from("<IIq", mdata, 12 + fi * 16)
        orig_fis[tag] = [fi, ff, fo, fs, eidx, ename]

    meta = {
        "backup_version": 2,
        "map_key": map_key,
        "root_name": root_name,
        "bundle_index": binfo["bundle_index"],
        "b_start": binfo["b_start"],
        "b_count": binfo["b_count"],
        "cat_idx": binfo["cat_idx"],
        "pkg_rel": binfo["pkg_rel"],
        "b_ff": binfo["b_ff"],
        "b_off": binfo["b_off"],
        "b_size": binfo["b_size"],
        "b_sha1": hashlib.sha1(binfo["bdata"]).hexdigest(),
        "wcas_name": wcas.name,
        "wcas_num": wcas_num,
        "wcas_ff": wff,
        "wcas_existed": False,
        "wcas_orig_size": 0,
        "header_inplace": False,
        "active": False,
        "cat_entries": [],
        "orig_fis": orig_fis,
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"[backup/{map_key}] Saved clean pre-patch backup to {bdir} (dedicated {wcas.name})")
    return meta


def do_apply(
    game_root: pathlib.Path,
    mod_pack: str,
    backup_root: pathlib.Path,
    zstd_dll: pathlib.Path,
    map_keys: list,
    coords_json: pathlib.Path,
):
    orig_data = game_root / "Data"
    mod_data = game_root / "ModData" / mod_pack / "Data"
    ltoc = bytearray((mod_data / "layout.toc").read_bytes())
    chunks = load_install_chunks(bytes(ltoc))
    manifest_cas, ie_cat_path, ie_cat_pos, ltoc_sha_pos = locate_manifest_cas(mod_data, bytes(ltoc))
    mdata = bytearray(manifest_cas.read_bytes())

    for key in map_keys:
        tmeta = ensure_map_backup(backup_root, key, mod_data, orig_data, chunks, bytes(mdata))
        bdir = backup_root / key
        pkg_dir = mod_data / "win32" / tmeta["pkg_rel"]
        wcas_path = pkg_dir / tmeta["wcas_name"]
        assert not wcas_path.is_symlink(), f"Refusing to write to symlinked CAS {wcas_path}"

        def read_orig_ebx(tag: str) -> bytes:
            fi, ff, fo, fs, eidx, ename = tmeta["orig_fis"][tag]
            p = resolve_cas_path(mod_data, orig_data, chunks, ff)
            with p.open("rb") as f:
                f.seek(fo)
                raw = f.read(fs)
            return decompress_cas(raw, zstd_dll)

        new_ebxs = {}
        if key == "fjell":
            l0_orig = read_orig_ebx("l0")
            c0_orig = read_orig_ebx("c0")
            nr_orig = read_orig_ebx("nr")
            l0_info = EbxInfo(l0_orig)
            existing_plane_guids = {s[4] for _, s, _ in find_spawners_by_bp(l0_info, PILOT_FLYINGSTART_GUIDS)}
            t1_specs, t2_specs, d1, d2 = make_fjell_plane_specs()
            print(f"[fjell] 30 T1 + 30 T2 flying-start planes (35 base + 1 C-flag = 36/team; min clearance T1={d1:.1f}m, T2={d2:.1f}m)")
            new_ebxs["l0"] = append_spawners_to_layer(l0_orig, PILOT_FLYINGSTART_GUIDS, t1_specs + t2_specs)
            new_ebxs["c0"] = build_conquest0_with_spawners(
                c0_orig, l0_info.file_guid, l0_info.file_guid,
                existing_plane_guids, existing_plane_guids,
                t1_specs, t2_specs, lift_total_cap_to=36, strip_base_enabled_gate=True,
            )
            new_ebxs["nr"] = build_networkregistry(nr_orig, l0_info.file_guid, l0_info.file_guid, t1_specs, t2_specs)
        else:
            l1_orig = read_orig_ebx("l1")
            l2_orig = read_orig_ebx("l2")
            c0_orig = read_orig_ebx("c0")
            nr_orig = read_orig_ebx("nr")
            l1_info, l2_info = EbxInfo(l1_orig), EbxInfo(l2_orig)
            l1_tanks = {s[4] for _, s, _ in find_spawners_by_bp(l1_info, TANKER_GUIDS)}
            l2_tanks = {s[4] for _, s, _ in find_spawners_by_bp(l2_info, TANKER_GUIDS)}
            t1_specs, t2_specs, d1, d2 = make_panzerstorm_tank_specs(coords_json)
            print(f"[{key}] 26 T1 + 26 T2 calibrated ground tanks (min clearance T1={d1:.1f}m, T2={d2:.1f}m)")
            new_ebxs["l1"] = append_spawners_to_layer(l1_orig, TANKER_GUIDS, t1_specs)
            new_ebxs["l2"] = append_spawners_to_layer(l2_orig, TANKER_GUIDS, t2_specs)
            new_ebxs["c0"] = build_conquest0_with_spawners(
                c0_orig, l1_info.file_guid, l2_info.file_guid, l1_tanks, l2_tanks, t1_specs, t2_specs
            )
            new_ebxs["nr"] = build_networkregistry(nr_orig, l1_info.file_guid, l2_info.file_guid, t1_specs, t2_specs)

        blobs = {}
        for tag, dec in new_ebxs.items():
            comp = compress_cas(dec, zstd_dll)
            sha = hashlib.sha1(comp).hexdigest()
            blobs[tag] = (comp, len(dec), sha)
            print(f"  [{key}/{tag}] dec={len(dec)}, comp={len(comp)}, sha1={sha}")

        # 1. Update Bundle header
        bhdr = bytearray((bdir / "bundle_hdr.bin").read_bytes())
        _, _, total_cnt, *_ = struct.unpack_from(">9I", bhdr, 0)
        sha_table_off = 36
        ebx_meta_off = 36 + total_cnt * 20
        for tag, (_, orig_sz, sha_hex) in blobs.items():
            eidx = tmeta["orig_fis"][tag][4]
            bhdr[sha_table_off + eidx * 20 : sha_table_off + (eidx + 1) * 20] = bytes.fromhex(sha_hex)
            name_off, _ = struct.unpack_from(">II", bhdr, ebx_meta_off + eidx * 8)
            struct.pack_into(">II", bhdr, ebx_meta_off + eidx * 8, name_off, orig_sz)
        bhdr_sha = hashlib.sha1(bhdr).hexdigest()

        # 2. Write Bundle header & compressed EBXs to CAS and rebuild package cas.cat
        is_v2 = tmeta.get("backup_version", 1) >= 2
        if is_v2:
            written = {}
            with wcas_path.open("wb") as f:
                bhdr_off = 0
                f.write(bhdr)
                for tag, (comp, _, sha_hex) in blobs.items():
                    off = f.tell()
                    f.write(comp)
                    written[tag] = (off, len(comp), sha_hex)
            cat_entries = [[bhdr_sha, bhdr_off, len(bhdr), tmeta["wcas_num"]]]
            for _, (off, sz, sha_hex) in written.items():
                cat_entries.append([sha_hex, off, sz, tmeta["wcas_num"]])
            tmeta["active"] = True
            tmeta["cat_entries"] = cat_entries
            (bdir / "meta.json").write_text(json.dumps(tmeta, indent=2) + "\n", encoding="utf-8")
            cat_cnt = rebuild_pkg_cat(backup_root, mod_data, tmeta["pkg_rel"])
        else:
            check_v1_pkg_conflict(backup_root, key, tmeta["pkg_rel"])
            orig_sz = tmeta["wcas_orig_size"]
            mode = "r+b" if tmeta["wcas_existed"] else "wb"
            written = {}
            with wcas_path.open(mode) as f:
                if tmeta["header_inplace"]:
                    f.seek(tmeta["b_off"])
                    f.write(bhdr)
                    f.truncate(orig_sz)
                    f.seek(orig_sz)
                    bhdr_off = tmeta["b_off"]
                else:
                    if tmeta["wcas_existed"]:
                        f.truncate(orig_sz)
                        f.seek(orig_sz)
                    bhdr_off = f.tell()
                    f.write(bhdr)
                for tag, (comp, _, sha_hex) in blobs.items():
                    off = f.tell()
                    f.write(comp)
                    written[tag] = (off, len(comp), sha_hex)

            pkg_cat = bytearray((bdir / "cas.cat").read_bytes())
            cat_cnt = struct.unpack_from("<I", pkg_cat, 572)[0]
            assert 596 + cat_cnt * 36 == len(pkg_cat)
            if tmeta["header_inplace"]:
                bpos = pkg_cat.index(bytes.fromhex(tmeta["b_sha1"]))
                e_off, e_sz, _, e_cas = struct.unpack_from("<IIII", pkg_cat, bpos + 20)
                assert (e_off, e_sz, e_cas) == (tmeta["b_off"], tmeta["b_size"], tmeta["wcas_num"])
                pkg_cat[bpos : bpos + 20] = bytes.fromhex(bhdr_sha)
            else:
                pkg_cat.extend(bytes.fromhex(bhdr_sha))
                pkg_cat.extend(struct.pack("<IIII", bhdr_off, len(bhdr), 0, tmeta["wcas_num"]))
                cat_cnt += 1
            for tag, (off, sz, sha_hex) in written.items():
                pkg_cat.extend(bytes.fromhex(sha_hex))
                pkg_cat.extend(struct.pack("<IIII", off, sz, 0, tmeta["wcas_num"]))
                cat_cnt += 1
            struct.pack_into("<I", pkg_cat, 572, cat_cnt)
            assert 596 + cat_cnt * 36 == len(pkg_cat)
            (pkg_dir / "cas.cat").write_bytes(pkg_cat)

        # 3. Update ONLY this target's Manifest slots
        if not tmeta.get("header_inplace", False):
            h_fi = tmeta["orig_fis"]["header"][0]
            struct.pack_into("<IIq", mdata, 12 + h_fi * 16, tmeta["wcas_ff"], bhdr_off, len(bhdr))
        for tag, (off, sz, _) in written.items():
            fi = tmeta["orig_fis"][tag][0]
            struct.pack_into("<IIq", mdata, 12 + fi * 16, tmeta["wcas_ff"], off, sz)
        print(f"  [{key}] Updated {tmeta['pkg_rel']}/{tmeta['wcas_name']} + cas.cat (count={cat_cnt}) + Manifest")

    new_msha = hashlib.sha1(mdata).hexdigest()
    manifest_cas.write_bytes(mdata)
    ie_cat = bytearray(ie_cat_path.read_bytes())
    ie_cat[ie_cat_pos : ie_cat_pos + 20] = bytes.fromhex(new_msha)
    ie_cat_path.write_bytes(ie_cat)
    ltoc[ltoc_sha_pos : ltoc_sha_pos + 20] = bytes.fromhex(new_msha)
    (mod_data / "layout.toc").write_bytes(ltoc)
    print(f"[manifest] Updated {manifest_cas.name}, initialexperience/cas.cat, layout.toc (sha1={new_msha})\n")
    do_verify(game_root, mod_pack, zstd_dll, map_keys)


def do_restore(game_root: pathlib.Path, mod_pack: str, backup_root: pathlib.Path, map_keys: list):
    mod_data = game_root / "ModData" / mod_pack / "Data"
    ltoc = bytearray((mod_data / "layout.toc").read_bytes())
    manifest_cas, ie_cat_path, ie_cat_pos, ltoc_sha_pos = locate_manifest_cas(mod_data, bytes(ltoc))
    mdata = bytearray(manifest_cas.read_bytes())

    restored_any = False
    for key in map_keys:
        bdir = backup_root / key
        meta_path = bdir / "meta.json"
        if not meta_path.exists():
            print(f"[restore/{key}] No backup at {bdir}, skipping")
            continue
        tmeta = json.loads(meta_path.read_text(encoding="utf-8"))
        pkg_dir = mod_data / "win32" / tmeta["pkg_rel"]
        wcas_path = pkg_dir / tmeta["wcas_name"]

        if tmeta.get("backup_version", 1) >= 2:
            if wcas_path.exists():
                wcas_path.unlink()
            tmeta["active"] = False
            tmeta["cat_entries"] = []
            meta_path.write_text(json.dumps(tmeta, indent=2) + "\n", encoding="utf-8")
            cat_cnt = rebuild_pkg_cat(backup_root, mod_data, tmeta["pkg_rel"])
            print(f"[restore/{key}] Removed {tmeta['pkg_rel']}/{tmeta['wcas_name']} + rebuilt cas.cat (count={cat_cnt}) + restored Manifest")
        else:
            check_v1_pkg_conflict(backup_root, key, tmeta["pkg_rel"])
            (pkg_dir / "cas.cat").write_bytes((bdir / "cas.cat").read_bytes())
            if tmeta["wcas_existed"]:
                with wcas_path.open("r+b") as f:
                    if tmeta["header_inplace"]:
                        f.seek(tmeta["b_off"])
                        f.write((bdir / "bundle_hdr.bin").read_bytes())
                    f.truncate(tmeta["wcas_orig_size"])
            elif wcas_path.exists():
                wcas_path.unlink()
            print(f"[restore/{key}] Restored {tmeta['pkg_rel']}/{tmeta['wcas_name']} + cas.cat + Manifest entries")

        h_fi, h_ff, h_fo, h_fs = tmeta["orig_fis"]["header"]
        struct.pack_into("<IIq", mdata, 12 + h_fi * 16, h_ff, h_fo, h_fs)
        for tag, vals in tmeta["orig_fis"].items():
            if tag == "header":
                continue
            fi, ff, fo, fs = vals[:4]
            struct.pack_into("<IIq", mdata, 12 + fi * 16, ff, fo, fs)
        restored_any = True

    if restored_any:
        new_msha = hashlib.sha1(mdata).hexdigest()
        manifest_cas.write_bytes(mdata)
        ie_cat = bytearray(ie_cat_path.read_bytes())
        ie_cat[ie_cat_pos : ie_cat_pos + 20] = bytes.fromhex(new_msha)
        ie_cat_path.write_bytes(ie_cat)
        ltoc[ltoc_sha_pos : ltoc_sha_pos + 20] = bytes.fromhex(new_msha)
        (mod_data / "layout.toc").write_bytes(ltoc)
        print(f"[restore] Manifest SHA1 updated to {new_msha} (other patched maps preserved)")


def do_verify(game_root: pathlib.Path, mod_pack: str, zstd_dll: pathlib.Path, map_keys: list):
    orig_data = game_root / "Data"
    mod_data = game_root / "ModData" / mod_pack / "Data"
    ltoc = (mod_data / "layout.toc").read_bytes()
    chunks = load_install_chunks(ltoc)
    manifest_cas, ie_cat_path, ie_cat_pos, ltoc_sha_pos = locate_manifest_cas(mod_data, ltoc)
    mdata = manifest_cas.read_bytes()
    actual_msha = hashlib.sha1(mdata).hexdigest()
    assert ltoc[ltoc_sha_pos : ltoc_sha_pos + 20].hex() == actual_msha
    assert ie_cat_path.read_bytes()[ie_cat_pos : ie_cat_pos + 20].hex() == actual_msha
    print(f"[verify] Manifest chain OK ({manifest_cas.name}, sha1={actual_msha})")

    for key in map_keys:
        root_name = TARGET_BUNDLES[key]
        binfo = discover_bundle(mod_data, orig_data, chunks, mdata, root_name)
        pkg_dir = mod_data / "win32" / binfo["pkg_rel"]
        pkg_cat = (pkg_dir / "cas.cat").read_bytes()
        cat_cnt = struct.unpack_from("<I", pkg_cat, 572)[0]
        assert 596 + cat_cnt * 36 == len(pkg_cat), f"{key}: cas.cat count/size mismatch"
        cat_map = {
            pkg_cat[596 + i * 36 : 596 + i * 36 + 20].hex(): struct.unpack_from("<IIII", pkg_cat, 596 + i * 36 + 20)
            for i in range(cat_cnt)
        }
        bdata = binfo["bdata"]
        bsha = hashlib.sha1(bdata).hexdigest()
        b_cas_num = (binfo["b_ff"] & 0xFF) + 1
        assert bsha in cat_map and (cat_map[bsha][0], cat_map[bsha][1], cat_map[bsha][3]) == (
            binfo["b_off"], binfo["b_size"], b_cas_num
        )

        _, _, total_cnt, *_ = struct.unpack_from(">9I", bdata, 0)
        sha_table_off = 36
        ebx_meta_off = 36 + total_cnt * 20

        def check_ebx(ename: str) -> EbxInfo:
            idx, _ = binfo["ebx_by_name"][ename]
            b_ebx_sha = bdata[sha_table_off + idx * 20 : sha_table_off + (idx + 1) * 20].hex()
            _, orig_sz = struct.unpack_from(">II", bdata, ebx_meta_off + idx * 8)
            ff, fo, fs = struct.unpack_from("<IIq", mdata, 12 + (binfo["b_start"] + 1 + idx) * 16)
            ep = resolve_cas_path(mod_data, orig_data, chunks, ff)
            with ep.open("rb") as f:
                f.seek(fo)
                raw = f.read(fs)
            m_sha = hashlib.sha1(raw).hexdigest()
            e_cas_num = (ff & 0xFF) + 1
            assert m_sha == b_ebx_sha and b_ebx_sha in cat_map
            assert (cat_map[b_ebx_sha][0], cat_map[b_ebx_sha][1], cat_map[b_ebx_sha][3]) == (fo, fs, e_cas_num)
            dec = decompress_cas(raw, zstd_dll)
            assert len(dec) == orig_sz
            info = EbxInfo(dec)
            print(f"  [OK] {key} {ename.rsplit('/', 1)[-1]}: {ep.name}@{fo}({fs}), dec={len(dec)}")
            return info

        names = target_ebx_names(key)
        checked = {tag: check_ebx(ename) for tag, ename in names.items()}
        nr_set = set(checked["nr"].imports)

        if key == "fjell":
            l0, c0 = checked["l0"], checked["c0"]
            hits = find_spawners_by_bp(l0, PILOT_FLYINGSTART_GUIDS)
            assert len(hits) == 72, f"fjell: expected 72 plane spawners (35+1 per team), got {len(hits)}"
            plane_keys = {(l0.file_guid, s[4]) for _, s, _ in hits}
            for _, s, _ in hits:
                assert (l0.file_guid, s[4]) in nr_set
            # Confirm "Int32 36" string is present in conquest0
            assert b"Int32 36\x00" in c0.data[c0.strings_offset : c0.payload_offset]
            # Confirm only the 2 C-flag spawners keep Enabled PropertyConnections; all 70 HQ base spawners stay unblocked
            c0_rf = c0.class_fields(c0.instance_spans[0][3])
            pc_idx = struct.unpack_from("<I", c0.data, c0.instance_spans[0][1] + c0_rf["PropertyConnections"])[0]
            lc_idx = struct.unpack_from("<I", c0.data, c0.instance_spans[0][1] + c0_rf["LinkConnections"])[0]
            aoff_pc, acnt_pc, _ = c0.arrays[pc_idx]
            aoff_lc, acnt_lc, _ = c0.arrays[lc_idx]
            lc_cnt = {}
            for k in range(acnt_lc):
                _, dst, _, _ = struct.unpack_from("<IIii", c0.data, c0.arrays_offset + aoff_lc + k * 16)
                if dst & 0x80000000:
                    dk = c0.imports[dst & 0x7FFFFFFF]
                    if dk in plane_keys:
                        lc_cnt[dk] = lc_cnt.get(dk, 0) + 1
            enabled_base, enabled_flag = 0, 0
            for k in range(acnt_pc):
                _, dst, _, tf, _ = struct.unpack_from("<IIiiI", c0.data, c0.arrays_offset + aoff_pc + k * 20)
                if tf == HASH_ENABLED and (dst & 0x80000000):
                    dk = c0.imports[dst & 0x7FFFFFFF]
                    if dk in plane_keys:
                        if lc_cnt.get(dk, 0) == 2:
                            enabled_base += 1
                        else:
                            enabled_flag += 1
            assert enabled_base == 0 and enabled_flag == 2, (
                f"fjell: expected 0 base Enabled gates & 2 C-flag gates, got base={enabled_base}, flag={enabled_flag}"
            )
            print(f"[verify] FJELL PASSED! 72 plane spawners (35 base + 1 C-flag per team), cap=36, HQ all-cap lock removed, netreg={checked['nr'].guid_count}")
        else:
            l1, l2 = checked["l1"], checked["l2"]
            t1_hits = find_spawners_by_bp(l1, TANKER_GUIDS)
            t2_hits = find_spawners_by_bp(l2, TANKER_GUIDS)
            assert len(t1_hits) == 34 and len(t2_hits) == 34, f"{key}: got T1={len(t1_hits)}, T2={len(t2_hits)}"
            for layer, hits in [(l1, t1_hits), (l2, t2_hits)]:
                all_g = [s[4] for s in layer.instance_spans[1:]]
                assert [g.bytes_le[0] for g in all_g] == sorted(g.bytes_le[0] for g in all_g)
                for _, s, _ in hits:
                    assert (layer.file_guid, s[4]) in nr_set
            print(f"[verify] {key.upper()} PASSED! 68 tank spawners (34 vs 34), netreg={checked['nr'].guid_count}")


def resolve_zstd_dll(zstd_arg, frosty_arg) -> pathlib.Path:
    if zstd_arg:
        return pathlib.Path(zstd_arg)
    if frosty_arg:
        return pathlib.Path(frosty_arg) / "ThirdParty" / "libzstd.1.3.4.dll"
    return None


def main():
    ap = argparse.ArgumentParser(description="BFV offline TONGA 32v32 map patcher (Fjell 652 Planes & Panzerstorm Tanks).")
    act = ap.add_mutually_exclusive_group(required=True)
    act.add_argument("--apply", action="store_true", help="Apply 32v32 map patch and verify.")
    act.add_argument("--verify", action="store_true", help="Verify patched ModData integrity.")
    act.add_argument("--restore", action="store_true", help="Restore target map(s) from backup.")
    ap.add_argument("--game-dir", type=pathlib.Path, default=os.environ.get("BFV_GAME_DIR"), required=False,
                    help="Path to Battlefield V installation directory (or set BFV_GAME_DIR).")
    ap.add_argument("--mod-pack", default="TONGA", help="Frosty ModData pack folder name (default: TONGA).")
    ap.add_argument("--zstd-dll", type=pathlib.Path, default=None, help="Path to Frosty's ThirdParty/libzstd.1.3.4.dll.")
    ap.add_argument("--frosty-dir", type=pathlib.Path, default=None, help="Path to FrostyModManager directory.")
    ap.add_argument("--backup-dir", type=pathlib.Path, default=None, help="Backup directory (default: <ModData>/<Pack>/_32v32_backups).")
    ap.add_argument("--map", choices=["fjell", "panzerstorm", "panzerstorm-us", "all"], default="all")
    ap.add_argument("--coords-json", type=pathlib.Path, default=DEFAULT_PANZERSTORM_COORDS,
                    help="Calibrated Panzerstorm tank coordinates JSON.")
    args = ap.parse_args()

    if not args.game_dir:
        ap.error("--game-dir is required (or set BFV_GAME_DIR environment variable).")
    game_root = pathlib.Path(args.game_dir)
    backup_root = args.backup_dir or (game_root / "ModData" / args.mod_pack / "_32v32_backups")
    zstd_dll = resolve_zstd_dll(args.zstd_dll, args.frosty_dir)
    map_keys = ["fjell", "panzerstorm", "panzerstorm-us"] if args.map == "all" else [args.map]

    if args.apply:
        do_apply(game_root, args.mod_pack, backup_root, zstd_dll, map_keys, args.coords_json)
    elif args.verify:
        do_verify(game_root, args.mod_pack, zstd_dll, map_keys)
    elif args.restore:
        do_restore(game_root, args.mod_pack, backup_root, map_keys)


if __name__ == "__main__":
    main()
