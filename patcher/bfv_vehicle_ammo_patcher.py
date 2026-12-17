"""
Reversible Frostbite Manifest & EBX v2 patcher for Battlefield V offline TONGA:
Infinite magazine + zero reload/overheat/cannon-cooldown for all vehicle weapons.

Design guarantees:
  - In-place fixed-size EBX v2 patching only (zero EBX size/offset shift).
  - Never touches original game Data\\ files: breaks any symlink/hardlink in ModData before writing.
  - Coexists cleanly with bfv_32v32_patcher.py:
      * Zero bundle overlap with Fjell / Panzerstorm 32v32 bundles.
      * Allocates fresh dedicated cas_XX.cas per touched package (never collides with existing CASs).
      * Surgically appends only its own SHA1 entries to cas.cat on --apply, and strips only its own
        (sha1, wcas_num) entries on --restore without touching other patchers' entries.
  - Strictly preserves all vehicle equipment/gadgets (equipmentdata/* and defensive/utility launchers
    like tigeri_smoke_launcher, pziv_smine_launcher, supercharger, spawnbeacondrop) at their original
    cooldowns (e.g. 5s).
  - Bot AI safe:
      * Aircraft bombs/rockets use MagazineCapacity=999 + AutoReplenishDelay=4.0s (> Flying.lua
        BOMB_CHECK=3.0s) + ReloadTime=0.0s so AI pilots still detect bomb slots while players get
        999 continuous drops with zero reload wait.
      * Tank main cannons use MagazineCapacity=-1 + RateOfFire=240.0 (0.25s/shot) + SingleFire
        preserved (TankGun.lua maintains its own 2-3s AI fireTimer).
      * BurstFire (flt=3) and SingleFireWithAutomatic (flt=1) weapons use MagazineCapacity=999 +
        ReloadTime=0.0s + AutoReplenishDelay=0.0s (safe against Frostbite signed burst checks).

Note on patch order with bfv_32v32_patcher.py:
  If you later re-run bfv_32v32_patcher.py --apply or --restore (which rebuilds cas.cat in
  day14installpkg / mp_installpkg / patch70installpkg from its own package baseline), or rebuild
  ModData via FrostyModManager, simply re-run this script with --apply afterwards.

Usage:
  python bfv_vehicle_ammo_patcher.py --dry-run
  python bfv_vehicle_ammo_patcher.py --apply
  python bfv_vehicle_ammo_patcher.py --verify
  python bfv_vehicle_ammo_patcher.py --restore
"""

import argparse
import ctypes
import hashlib
import json
import os
import pathlib
import re
import struct
import sys
import zlib

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import bfv_32v32_patcher as P

DEFAULT_MOD_PACK = "TONGA"

# Non-weapon assets under gameplay/vehicles/ to skip immediately
SKIP_PATH_SUBSTRINGS = (
    "equipmentdata/",
    "/textures/",
    "/meshes/",
    "_mesh",
    "/variations/",
    "/animations/",
    "/camo/",
)

# Defensive / utility gadgets that happen to live under weapondata/ (all have DeployTime=2.0)
SKIP_GADGET_KEYWORDS = (
    "vehicle_equipment_",
    "spawnbeacondrop",
    "smoke_launcher",
    "smine_launcher",
)

AIR_ORDNANCE_KEYWORDS = (
    "bomb",
    "rocket",
    "minefield",
    "torpedo",
    "asmn2_bat",
)

# --- Extended CAS Codec (ZSTD + LZ4 + ZLIB + Raw) ---
_lz4_dll = None


def _get_lz4_dll(lz4_path: pathlib.Path):
    global _lz4_dll
    if _lz4_dll is None:
        if lz4_path is None or not lz4_path.exists():
            raise FileNotFoundError(f"liblz4 DLL not found: {lz4_path}")
        d = ctypes.CDLL(str(lz4_path))
        d.LZ4_decompress_safe.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        d.LZ4_decompress_safe.restype = ctypes.c_int
        _lz4_dll = d
    return _lz4_dll


def decompress_cas_any(raw: bytes, zstd_path: pathlib.Path, lz4_path: pathlib.Path) -> bytes:
    zdll = P._get_zdll(zstd_path)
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
        elif ctype == 0x09:
            lz4 = _get_lz4_dll(lz4_path)
            buf = ctypes.create_string_buffer(decomp_sz)
            res = lz4.LZ4_decompress_safe(raw[pos : pos + comp_sz], buf, comp_sz, decomp_sz)
            if res != decomp_sz:
                raise RuntimeError(f"LZ4 decompress failed: res={res}, expected={decomp_sz}")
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


# --- Safe ModData File Mutation (Never Touch Original Data/) ---
def ensure_independent_mod_file(mod_file: pathlib.Path, mod_data: pathlib.Path, orig_data: pathlib.Path):
    """Ensure mod_file is a standalone regular file (not symlink / hardlink to orig_data)."""
    rel = mod_file.relative_to(mod_data)
    orig_file = orig_data / rel
    if not mod_file.exists():
        raise FileNotFoundError(f"Expected ModData file missing: {mod_file}")
    st = os.stat(mod_file)
    is_same = orig_file.exists() and os.path.samefile(mod_file, orig_file)
    if mod_file.is_symlink() or st.st_nlink > 1 or is_same:
        data = mod_file.read_bytes()
        mod_file.unlink()
        mod_file.write_bytes(data)
        st2 = os.stat(mod_file)
        assert not mod_file.is_symlink() and st2.st_nlink == 1, f"Failed to break link on {mod_file}"
        if orig_file.exists():
            assert not os.path.samefile(mod_file, orig_file), f"Still linked to orig {orig_file}"


def atomic_write_bytes(target: pathlib.Path, data: bytes):
    tmp = target.with_suffix(target.suffix + ".tmp_vamm")
    tmp.write_bytes(data)
    os.replace(tmp, target)


# --- Weapon Filtering, Classification & In-Place EBX Patching ---
def is_candidate_weapon_name(name: str) -> bool:
    if not name.startswith("gameplay/vehicles/"):
        return False
    nl = name.lower()
    if any(s in nl for s in SKIP_PATH_SUBSTRINGS):
        return False
    if any(k in nl for k in SKIP_GADGET_KEYWORDS):
        return False
    return True


def classify_weapon(ebx_name: str, orig_flt: int, orig_rof: float) -> str:
    nl = ebx_name.lower()
    is_air = ("/aircraft/" in nl) or ("veh_airplane_" in nl)
    if is_air and any(k in nl for k in AIR_ORDNANCE_KEYWORDS):
        return "AIR_ORDNANCE"
    if "rocket" not in nl:
        if (
            orig_rof <= 80.0
            or (orig_flt in (0, 1) and orig_rof <= 120.0)
            or (orig_flt == 0 and "shell" in nl)
            or "stt_90mm_grenade_launcher" in nl
        ):
            return "HEAVY_CANNON"
    return "AUTO_WEAPON"


def inspect_and_patch_weapon_ebx(raw_ebx: bytes, ebx_name: str, cfg: dict):
    """
    Parse raw_ebx; if it contains FiringFunctionData, patch all weapon cooldown/ammo fields in-place.
    Returns (patched_bytes, meta_dict) or (None, None) if not a FiringFunctionData EBX.
    """
    if len(raw_ebx) < 4 or struct.unpack_from("<I", raw_ebx, 0)[0] != 0x0FB2D1CE:
        return None, None
    info = P.EbxInfo(raw_ebx)
    ffd_indices = [
        idx for idx, (_, _, _, cr, _) in enumerate(info.instance_spans)
        if info.class_names[cr] == "FiringFunctionData"
    ]
    if not ffd_indices:
        return None, None

    buf = bytearray(raw_ebx)
    expected_ffds = []
    category_main = None

    for idx in ffd_indices:
        _, base, _, cr, _ = info.instance_spans[idx]
        fm = info.class_fields(cr)
        _, fs, fc_, _, _, _, _ = info.classes[cr]
        sub = {info.hash_to_name.get(info.fields[fs + k][0], ""): info.fields[fs + k][2] for k in range(fc_)}

        fl_off = base + fm["FireLogic"]
        am_off = base + fm["Ammo"]
        oh_off = base + fm["OverHeat"]
        fl_f = info.class_fields(sub["FireLogic"])
        am_f = info.class_fields(sub["Ammo"])
        oh_f = info.class_fields(sub["OverHeat"])

        orig_flt = struct.unpack_from("<i", buf, fl_off + fl_f["FireLogicType"])[0]
        orig_rof = struct.unpack_from("<f", buf, fl_off + fl_f["RateOfFire"])[0]
        has_rof_s = "RateOfFireForSingleFire" in fl_f
        orig_rof_s = struct.unpack_from("<f", buf, fl_off + fl_f["RateOfFireForSingleFire"])[0] if has_rof_s else 0.0
        orig_mag = struct.unpack_from("<i", buf, am_off + am_f["MagazineCapacity"])[0]

        cat = classify_weapon(ebx_name, orig_flt, orig_rof)
        if category_main is None:
            category_main = cat

        if cat == "AIR_ORDNANCE":
            new_mag = int(cfg["bomb_mag"])
            new_ard = float(cfg["bomb_replenish_delay"])
            if orig_rof < 120.0:
                new_rof = 180.0
            elif orig_flt == 0 and orig_rof > 240.0:
                new_rof = 180.0
            else:
                new_rof = orig_rof
            new_rof_s = 240.0 if (has_rof_s and 0.0 < orig_rof_s < 240.0) else orig_rof_s
        elif cat == "HEAVY_CANNON":
            new_mag = int(cfg["burst_mag"]) if orig_flt in (1, 3) else -1
            new_ard = 0.0
            new_rof = float(cfg["tank_rof"])
            new_rof_s = float(cfg["tank_rof"]) if (has_rof_s and 0.0 < orig_rof_s < float(cfg["tank_rof"])) else orig_rof_s
        else:  # AUTO_WEAPON
            new_mag = int(cfg["burst_mag"]) if orig_flt in (1, 3) else -1
            new_ard = 0.0
            new_rof = 180.0 if orig_rof < 120.0 else orig_rof
            new_rof_s = 240.0 if (has_rof_s and 0.0 < orig_rof_s < 240.0) else orig_rof_s

        # 1. Ammo fields
        struct.pack_into("<i", buf, am_off + am_f["MagazineCapacity"], new_mag)
        struct.pack_into("<i", buf, am_off + am_f["NumberOfMagazines"], -1)
        struct.pack_into("<f", buf, am_off + am_f["AutoReplenishDelay"], new_ard)
        struct.pack_into("<B", buf, am_off + am_f["AutoReplenishMagazine"], 1)
        struct.pack_into("<B", buf, am_off + am_f["AutoReplenishWhenInactive"], 1)

        # 2. OverHeat field
        struct.pack_into("<f", buf, oh_off + oh_f["HeatPerBullet"], 0.0)

        # 3. FireLogic ROF fields (keep FireLogicType unchanged!)
        struct.pack_into("<f", buf, fl_off + fl_f["RateOfFire"], new_rof)
        if has_rof_s:
            struct.pack_into("<f", buf, fl_off + fl_f["RateOfFireForSingleFire"], new_rof_s)

        # 4. ReloadInfoArray: zero all reload timers/delays
        r_arr_idx = struct.unpack_from("<I", buf, fl_off + fl_f["ReloadInfoArray"])[0]
        reload_count = 0
        if r_arr_idx < len(info.arrays):
            aoff, acnt, acref = info.arrays[r_arr_idx]
            reload_count = acnt
            if acnt > 0:
                afcr = info.fields[info.classes[acref][1]][2]
                asz = info.classes[afcr][5]
                rf = info.class_fields(afcr)
                for k in range(acnt):
                    eo = info.arrays_offset + aoff + k * asz
                    struct.pack_into("<f", buf, eo + rf["ReloadDelay"], 0.0)
                    struct.pack_into("<f", buf, eo + rf["ReloadTime"], 0.0)
                    rtbl = struct.unpack_from("<f", buf, eo + rf["ReloadTimeBulletsLeft"])[0]
                    if rtbl > 0.0:
                        struct.pack_into("<f", buf, eo + rf["ReloadTimeBulletsLeft"], 0.0)
                    struct.pack_into("<f", buf, eo + rf["PostReloadDelay"], 0.0)

        expected_ffds.append({
            "inst_idx": idx,
            "category": cat,
            "orig_mag": orig_mag,
            "orig_flt": orig_flt,
            "orig_rof": round(orig_rof, 2),
            "mag": new_mag,
            "nmag": -1,
            "ard": new_ard,
            "hpb": 0.0,
            "flt": orig_flt,
            "rof": round(new_rof, 2),
            "rof_s": round(new_rof_s, 2),
            "reload_count": reload_count,
        })

    # 5. WeaponFiringData: zero ReactivateCooldownTime if non-zero
    for idx, (_, base, _, cr, _) in enumerate(info.instance_spans):
        if info.class_names[cr] == "WeaponFiringData":
            wfm = info.class_fields(cr)
            if "ReactivateCooldownTime" in wfm:
                rc = struct.unpack_from("<f", buf, base + wfm["ReactivateCooldownTime"])[0]
                if rc > 0.0:
                    struct.pack_into("<f", buf, base + wfm["ReactivateCooldownTime"], 0.0)

    out = bytes(buf)
    assert len(out) == len(raw_ebx), "In-place EBX patch changed file length!"
    P.EbxInfo(out)  # Structural sanity check
    return out, {"category": category_main, "ffds": expected_ffds}


def verify_weapon_ebx_fields(raw_ebx: bytes, expected_ffds: list, ebx_name: str):
    info = P.EbxInfo(raw_ebx)
    for exp in expected_ffds:
        _, base, _, cr, _ = info.instance_spans[exp["inst_idx"]]
        assert info.class_names[cr] == "FiringFunctionData", f"{ebx_name}: class mismatch"
        fm = info.class_fields(cr)
        _, fs, fc_, _, _, _, _ = info.classes[cr]
        sub = {info.hash_to_name.get(info.fields[fs + k][0], ""): info.fields[fs + k][2] for k in range(fc_)}
        fl_off = base + fm["FireLogic"]
        am_off = base + fm["Ammo"]
        oh_off = base + fm["OverHeat"]
        fl_f = info.class_fields(sub["FireLogic"])
        am_f = info.class_fields(sub["Ammo"])
        oh_f = info.class_fields(sub["OverHeat"])

        mag = struct.unpack_from("<i", raw_ebx, am_off + am_f["MagazineCapacity"])[0]
        nmag = struct.unpack_from("<i", raw_ebx, am_off + am_f["NumberOfMagazines"])[0]
        ard = struct.unpack_from("<f", raw_ebx, am_off + am_f["AutoReplenishDelay"])[0]
        arm = struct.unpack_from("<B", raw_ebx, am_off + am_f["AutoReplenishMagazine"])[0]
        ari = struct.unpack_from("<B", raw_ebx, am_off + am_f["AutoReplenishWhenInactive"])[0]
        hpb = struct.unpack_from("<f", raw_ebx, oh_off + oh_f["HeatPerBullet"])[0]
        flt = struct.unpack_from("<i", raw_ebx, fl_off + fl_f["FireLogicType"])[0]
        rof = struct.unpack_from("<f", raw_ebx, fl_off + fl_f["RateOfFire"])[0]

        assert mag == exp["mag"], f"{ebx_name}: mag {mag} != {exp['mag']}"
        assert nmag == -1, f"{ebx_name}: nmag {nmag} != -1"
        assert abs(ard - exp["ard"]) < 1e-4, f"{ebx_name}: ard {ard} != {exp['ard']}"
        assert arm == 1 and ari == 1, f"{ebx_name}: autoReplenish flags ({arm}, {ari})"
        assert abs(hpb) < 1e-6, f"{ebx_name}: hpb {hpb} != 0"
        assert flt == exp["flt"], f"{ebx_name}: flt {flt} != {exp['flt']}"
        assert abs(rof - exp["rof"]) < 0.05, f"{ebx_name}: rof {rof} != {exp['rof']}"

        r_arr_idx = struct.unpack_from("<I", raw_ebx, fl_off + fl_f["ReloadInfoArray"])[0]
        if r_arr_idx < len(info.arrays):
            aoff, acnt, acref = info.arrays[r_arr_idx]
            if acnt > 0:
                afcr = info.fields[info.classes[acref][1]][2]
                asz = info.classes[afcr][5]
                rf = info.class_fields(afcr)
                for k in range(acnt):
                    eo = info.arrays_offset + aoff + k * asz
                    rd = struct.unpack_from("<f", raw_ebx, eo + rf["ReloadDelay"])[0]
                    rt = struct.unpack_from("<f", raw_ebx, eo + rf["ReloadTime"])[0]
                    rtbl = struct.unpack_from("<f", raw_ebx, eo + rf["ReloadTimeBulletsLeft"])[0]
                    prd = struct.unpack_from("<f", raw_ebx, eo + rf["PostReloadDelay"])[0]
                    assert rd == 0.0 and rt == 0.0 and prd == 0.0 and rtbl <= 0.0, (
                        f"{ebx_name}: reload[{k}] not zero: {(rd, rt, rtbl, prd)}"
                    )


# --- Manifest Scanner ---
def scan_target_weapons(mod_data: pathlib.Path, orig_data: pathlib.Path, chunks: list, mdata: bytes, zstd_dll: pathlib.Path, lz4_dll: pathlib.Path, cfg: dict):
    """
    Scan all Manifest bundles (excluding sp_* unless include_sp) and collect every target vehicle weapon EBX.
    Returns:
      - bundles_plan: list of dicts per bundle that contains >= 1 target weapon EBX
      - patched_by_orig_sha: dict[orig_sha_hex] -> {ebx_name, raw_patched, comp_patched, new_sha, orig_size, meta}
      - skipped_gadgets: set of skipped gadget EBX names encountered
    """
    # Build SHA1 -> (pkg_rel, off, sz, cas_num) lookup across cas.cat so we can safely inspect
    # candidate EBXs even in unexpanded vanilla bundles before asserting 1:1 Manifest layout.
    cat_sha = {}
    for rel in chunks:
        cp = mod_data / "win32" / rel / "cas.cat"
        if not cp.exists():
            cp = orig_data / "Win32" / rel / "cas.cat"
        if not cp.exists():
            continue
        raw_cat = cp.read_bytes()
        cnt = struct.unpack_from("<I", raw_cat, 572)[0]
        for i in range(cnt):
            o = 596 + i * 36
            sha_b = raw_cat[o : o + 20]
            if sha_b not in cat_sha:
                off, sz, _, cnum = struct.unpack_from("<IIII", raw_cat, o + 20)
                cat_sha[sha_b] = (rel, off, sz, cnum)

    fc, bc, _ = struct.unpack_from("<III", mdata, 0)
    boff = 12 + fc * 16

    patched_by_orig_sha = {}
    not_weapon_shas = set()
    skipped_gadgets = set()
    bundles_plan = []

    for bi in range(bc):
        _, b_start, b_count, _, _ = struct.unpack_from("<5I", mdata, boff + bi * 20)
        bf, bo, bsz = struct.unpack_from("<IIq", mdata, 12 + b_start * 16)
        cat_idx = (bf >> 12) & 0xFF
        pkg_rel = chunks[cat_idx]
        if (not cfg["include_sp"]) and pkg_rel.startswith("installation/sp_"):
            continue

        bp = P.resolve_cas_path(mod_data, orig_data, chunks, bf)
        with bp.open("rb") as f:
            f.seek(bo)
            bdata = f.read(bsz)
        if len(bdata) < 36:
            continue
        meta_sz, magic, total_cnt, ebx_cnt, res_cnt, chunk_cnt, str_off, cm_off, cm_sz = struct.unpack_from(">9I", bdata, 0)
        if magic not in (0x9D798ED5, 0x8C6E84DD) or ebx_cnt > total_cnt or 36 + total_cnt * 20 > len(bdata):
            continue

        ebx_meta_off = 36 + total_cnt * 20
        str_base = 4 + str_off
        hits = []  # (eidx, name, orig_sha_hex, orig_osz, fi, ef, eo, esz)

        for eidx in range(ebx_cnt):
            name_off, osz = struct.unpack_from(">II", bdata, ebx_meta_off + eidx * 8)
            end = bdata.index(b"\x00", str_base + name_off)
            name = bdata[str_base + name_off : end].decode("ascii", "replace")
            if not name.startswith("gameplay/vehicles/"):
                continue
            nl = name.lower()
            if "equipmentdata/" in nl or any(k in nl for k in SKIP_GADGET_KEYWORDS):
                skipped_gadgets.add(name)
                continue
            if not is_candidate_weapon_name(name):
                continue

            orig_sha_bytes = bdata[36 + eidx * 20 : 36 + (eidx + 1) * 20]
            orig_sha_hex = orig_sha_bytes.hex()
            if orig_sha_hex in not_weapon_shas:
                continue

            if orig_sha_hex not in patched_by_orig_sha:
                # Inspect via cas.cat first to verify whether this EBX actually contains FiringFunctionData
                if orig_sha_bytes not in cat_sha:
                    not_weapon_shas.add(orig_sha_hex)
                    continue
                c_rel, c_off, c_sz, c_num = cat_sha[orig_sha_bytes]
                cp = mod_data / "win32" / c_rel / f"cas_{c_num:02d}.cas"
                if not cp.exists():
                    cp = orig_data / "Win32" / c_rel / f"cas_{c_num:02d}.cas"
                with cp.open("rb") as f:
                    f.seek(c_off)
                    comp_orig = f.read(c_sz)
                assert hashlib.sha1(comp_orig).hexdigest() == orig_sha_hex, (
                    f"cas.cat SHA mismatch for {name} ({orig_sha_hex})"
                )
                try:
                    raw_orig = decompress_cas_any(comp_orig, zstd_dll, lz4_dll)
                except Exception as exc:
                    raise RuntimeError(f"Failed decompressing {name} in {c_rel}: {exc}") from exc

                raw_patched, meta = inspect_and_patch_weapon_ebx(raw_orig, name, cfg)
                if raw_patched is None:
                    not_weapon_shas.add(orig_sha_hex)
                    continue
                patched_by_orig_sha[orig_sha_hex] = {
                    "ebx_name": name,
                    "orig_size": len(raw_orig),
                    "raw_patched": raw_patched,
                    "meta": meta,
                }

            # Confirmed target vehicle weapon EBX: now enforce 1:1 Manifest slot & SHA1 match!
            assert b_count == 1 + total_cnt, (
                f"Weapon bundle {bi} ({pkg_rel}) has b_count={b_count} != 1+total_cnt={1+total_cnt} for {name}"
            )
            fi = b_start + 1 + eidx
            ef, eo, esz = struct.unpack_from("<IIq", mdata, 12 + fi * 16)
            ep = P.resolve_cas_path(mod_data, orig_data, chunks, ef)
            with ep.open("rb") as f:
                f.seek(eo)
                comp_slot = f.read(esz)
            actual_slot_sha = hashlib.sha1(comp_slot).hexdigest()
            assert actual_slot_sha == orig_sha_hex, (
                f"Manifest slot SHA mismatch in bundle {bi} eidx={eidx} ({name}): "
                f"manifest={actual_slot_sha} != bhdr={orig_sha_hex}"
            )

            hits.append((eidx, name, orig_sha_hex, osz, fi, ef, eo, esz))

        if hits:
            bundles_plan.append({
                "bundle_index": bi,
                "b_start": b_start,
                "b_count": b_count,
                "cat_idx": cat_idx,
                "pkg_rel": pkg_rel,
                "orig_hdr_slot": [bf, bo, bsz],
                "orig_bdata": bdata,
                "hits": hits,
            })

    return bundles_plan, patched_by_orig_sha, skipped_gadgets


def allocate_fresh_cas(mod_data: pathlib.Path, orig_data: pathlib.Path, pkg_rel: str, cat_idx: int):
    mod_pkg = mod_data / "win32" / pkg_rel
    orig_pkg = orig_data / "Win32" / pkg_rel
    used = set()
    for d in (mod_pkg, orig_pkg):
        if d.exists():
            for p in d.glob("cas_*.cas"):
                m = re.match(r"cas_(\d+)\.cas$", p.name, re.IGNORECASE)
                if m:
                    used.add(int(m.group(1)))
    next_num = (max(used) + 1) if used else 1
    assert 1 <= next_num <= 256, f"CAS number overflow ({next_num}) in {pkg_rel}"
    wcas_path = mod_pkg / f"cas_{next_num:02d}.cas"
    wcas_ff = (cat_idx << 12) | (next_num - 1)
    return wcas_path, wcas_ff, next_num


def parse_cas_cat(raw: bytes):
    assert len(raw) >= 596, f"cas.cat too small: {len(raw)}"
    cnt = struct.unpack_from("<I", raw, 572)[0]
    assert 596 + cnt * 36 == len(raw), f"cas.cat count/size mismatch: cnt={cnt}, len={len(raw)}"
    entries = []
    for i in range(cnt):
        o = 596 + i * 36
        sha = raw[o : o + 20]
        off, sz, unk, cnum = struct.unpack_from("<IIII", raw, o + 20)
        entries.append((sha, off, sz, unk, cnum))
    return bytearray(raw[:596]), entries


def build_cas_cat(header596: bytes, entries: list) -> bytes:
    out = bytearray(header596)
    struct.pack_into("<I", out, 572, len(entries))
    for sha, off, sz, unk, cnum in entries:
        out.extend(sha)
        out.extend(struct.pack("<IIII", off, sz, unk, cnum))
    assert 596 + len(entries) * 36 == len(out)
    return bytes(out)


# --- Commands ---
def do_dry_run(game_root: pathlib.Path, mod_pack: str, zstd_dll: pathlib.Path, lz4_dll: pathlib.Path, cfg: dict):
    orig_data = game_root / "Data"
    mod_data = game_root / "ModData" / mod_pack / "Data"
    ltoc = (mod_data / "layout.toc").read_bytes()
    chunks = P.load_install_chunks(ltoc)
    mcas, _, _, _ = P.locate_manifest_cas(mod_data, ltoc)
    mdata = mcas.read_bytes()

    bundles_plan, patched_by_sha, skipped_gadgets = scan_target_weapons(
        mod_data, orig_data, chunks, mdata, zstd_dll, lz4_dll, cfg
    )
    by_cat = {"AIR_ORDNANCE": [], "HEAVY_CANNON": [], "AUTO_WEAPON": []}
    for info in patched_by_sha.values():
        cat = info["meta"]["category"]
        by_cat[cat].append((info["ebx_name"], info["meta"]["ffds"][0]))

    pkgs = sorted({b["pkg_rel"] for b in bundles_plan})
    print(f"=== DRY RUN SUMMARY (ModData/{mod_pack}) ===")
    print(f"Target bundles   : {len(bundles_plan)} across {len(pkgs)} packages")
    print(f"Unique weapons   : {len(patched_by_sha)}")
    print(f"  AIR_ORDNANCE   : {len(by_cat['AIR_ORDNANCE'])}  (mag={cfg['bomb_mag']}, ard={cfg['bomb_replenish_delay']}s, rt=0s)")
    print(f"  HEAVY_CANNON   : {len(by_cat['HEAVY_CANNON'])}  (mag=-1/999, rof={cfg['tank_rof']}, rt=0s)")
    print(f"  AUTO_WEAPON    : {len(by_cat['AUTO_WEAPON'])}  (mag=-1/999, rt=0s, hpb=0)")
    print(f"Skipped gadgets  : {len(skipped_gadgets)} (preserved untouched)")
    print("\nTouched packages & allocated CAS preview:")
    for rel in pkgs:
        b_cnt = sum(1 for b in bundles_plan if b["pkg_rel"] == rel)
        cidx = next(b["cat_idx"] for b in bundles_plan if b["pkg_rel"] == rel)
        wcas, _, wnum = allocate_fresh_cas(mod_data, orig_data, rel, cidx)
        print(f"  {rel:36s} bundles={b_cnt:3d} -> new {wcas.name}")

    print("\n--- Sample AIR_ORDNANCE ---")
    for n, f in sorted(by_cat["AIR_ORDNANCE"])[:12]:
        print(f"  {n:66s} mag:{f['orig_mag']:3d}->{f['mag']:3d} flt:{f['flt']} rof:{f['orig_rof']:5.1f}->{f['rof']:5.1f} ard:{f['ard']}")
    print("\n--- Sample HEAVY_CANNON ---")
    for n, f in sorted(by_cat["HEAVY_CANNON"])[:12]:
        print(f"  {n:66s} mag:{f['orig_mag']:3d}->{f['mag']:3d} flt:{f['flt']} rof:{f['orig_rof']:5.1f}->{f['rof']:5.1f} ard:{f['ard']}")
    print("\n--- Sample AUTO_WEAPON (including BurstFire flt=3) ---")
    bursts = [(n, f) for n, f in sorted(by_cat["AUTO_WEAPON"]) if f["flt"] in (1, 3)]
    others = [(n, f) for n, f in sorted(by_cat["AUTO_WEAPON"]) if f["flt"] not in (1, 3)][:8]
    for n, f in bursts + others:
        print(f"  {n:66s} mag:{f['orig_mag']:3d}->{f['mag']:3d} flt:{f['flt']} rof:{f['orig_rof']:5.1f}->{f['rof']:5.1f} ard:{f['ard']}")
    print("\n--- Sample Skipped Gadgets (untouched) ---")
    for n in sorted(skipped_gadgets):
        if "equipmentdata/" not in n.lower():
            print(f"  [weapondata-gadget] {n}")
    eq_cnt = sum(1 for n in skipped_gadgets if "equipmentdata/" in n.lower())
    print(f"  [equipmentdata/*]   {eq_cnt} equipment EBXs skipped")


def do_restore(game_root: pathlib.Path, mod_pack: str, backup_root: pathlib.Path):
    orig_data = game_root / "Data"
    mod_data = game_root / "ModData" / mod_pack / "Data"
    state_path = backup_root / "state.json"
    if not state_path.exists():
        print(f"[restore] No state file at {state_path}; nothing to restore.")
        return False
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if not state.get("active"):
        print("[restore] Vehicle ammo patch is already inactive.")
        return False

    ltoc_path = mod_data / "layout.toc"
    ensure_independent_mod_file(ltoc_path, mod_data, orig_data)
    ltoc = bytearray(ltoc_path.read_bytes())
    manifest_cas, ie_cat_path, ie_cat_pos, ltoc_sha_pos = P.locate_manifest_cas(mod_data, bytes(ltoc))
    ensure_independent_mod_file(manifest_cas, mod_data, orig_data)
    ensure_independent_mod_file(ie_cat_path, mod_data, orig_data)
    mdata = bytearray(manifest_cas.read_bytes())

    # 1. Restore ONLY our Manifest slots (bundle headers + modified weapon EBX slots)
    restored_slots = 0
    for b in state["bundles"]:
        h_fi = b["b_start"]
        h_ff, h_fo, h_fs = b["orig_hdr_slot"]
        struct.pack_into("<IIq", mdata, 12 + h_fi * 16, h_ff, h_fo, h_fs)
        restored_slots += 1
        for fi_str, (ef, eo, esz) in b["orig_ebx_slots"].items():
            fi = int(fi_str)
            struct.pack_into("<IIq", mdata, 12 + fi * 16, ef, eo, esz)
            restored_slots += 1

    # 2. Surgically strip ONLY our (sha, wcas_num) entries from each package's cas.cat & remove dedicated CAS
    for pkg_rel, pinfo in state["packages"].items():
        pkg_dir = mod_data / "win32" / pkg_rel
        cat_path = pkg_dir / "cas.cat"
        ensure_independent_mod_file(cat_path, mod_data, orig_data)
        hdr596, entries = parse_cas_cat(cat_path.read_bytes())
        target_shas = set(pinfo["added_shas"])
        wcas_num = int(pinfo["wcas_num"])
        kept = [e for e in entries if not (e[0].hex() in target_shas and e[4] == wcas_num)]
        removed = len(entries) - len(kept)
        atomic_write_bytes(cat_path, build_cas_cat(hdr596, kept))

        wcas_path = pkg_dir / pinfo["wcas_name"]
        if wcas_path.exists():
            wcas_path.unlink()
        print(f"[restore] {pkg_rel:36s} removed {pinfo['wcas_name']} and {removed} cas.cat entries (kept {len(kept)})")

    # 3. Update Manifest SHA1 chain (manifest CAS -> initialexperience/cas.cat -> layout.toc)
    new_msha = hashlib.sha1(mdata).hexdigest()
    atomic_write_bytes(manifest_cas, bytes(mdata))
    ie_cat = bytearray(ie_cat_path.read_bytes())
    ie_cat[ie_cat_pos : ie_cat_pos + 20] = bytes.fromhex(new_msha)
    atomic_write_bytes(ie_cat_path, bytes(ie_cat))
    ltoc[ltoc_sha_pos : ltoc_sha_pos + 20] = bytes.fromhex(new_msha)
    atomic_write_bytes(ltoc_path, bytes(ltoc))

    state["active"] = False
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(f"[restore] Restored {restored_slots} Manifest slots; Manifest SHA1 -> {new_msha}")
    return True


def do_apply(
    game_root: pathlib.Path,
    mod_pack: str,
    backup_root: pathlib.Path,
    zstd_dll: pathlib.Path,
    lz4_dll: pathlib.Path,
    cfg: dict,
):
    state_path = backup_root / "state.json"
    if state_path.exists():
        prev = json.loads(state_path.read_text(encoding="utf-8"))
        if prev.get("active"):
            print("[apply] Existing active patch detected; restoring cleanly first for idempotent re-apply...")
            do_restore(game_root, mod_pack, backup_root)

    orig_data = game_root / "Data"
    mod_data = game_root / "ModData" / mod_pack / "Data"
    ltoc_path = mod_data / "layout.toc"
    ensure_independent_mod_file(ltoc_path, mod_data, orig_data)
    ltoc = bytearray(ltoc_path.read_bytes())
    chunks = P.load_install_chunks(bytes(ltoc))
    manifest_cas, ie_cat_path, ie_cat_pos, ltoc_sha_pos = P.locate_manifest_cas(mod_data, bytes(ltoc))
    ensure_independent_mod_file(manifest_cas, mod_data, orig_data)
    ensure_independent_mod_file(ie_cat_path, mod_data, orig_data)
    mdata = bytearray(manifest_cas.read_bytes())

    bundles_plan, patched_by_orig_sha, skipped_gadgets = scan_target_weapons(
        mod_data, orig_data, chunks, bytes(mdata), zstd_dll, lz4_dll, cfg
    )
    assert bundles_plan, "No target vehicle weapon bundles found!"

    # Compress every unique patched weapon EBX once
    for orig_sha, entry in patched_by_orig_sha.items():
        comp = P.compress_cas(entry["raw_patched"], zstd_dll)
        entry["comp_patched"] = comp
        entry["new_sha"] = hashlib.sha1(comp).hexdigest()

    # Group bundles by install package
    by_pkg = {}
    for b in bundles_plan:
        by_pkg.setdefault(b["pkg_rel"], []).append(b)

    state_packages = {}
    state_bundles = []

    for pkg_rel in sorted(by_pkg.keys()):
        pkg_bundles = by_pkg[pkg_rel]
        cat_idx = pkg_bundles[0]["cat_idx"]
        pkg_dir = mod_data / "win32" / pkg_rel
        cat_path = pkg_dir / "cas.cat"
        ensure_independent_mod_file(cat_path, mod_data, orig_data)

        wcas_path, wcas_ff, wcas_num = allocate_fresh_cas(mod_data, orig_data, pkg_rel, cat_idx)
        assert not wcas_path.exists(), f"Dedicated CAS already exists: {wcas_path}"

        hdr596, cat_entries = parse_cas_cat(cat_path.read_bytes())
        existing_shas = {e[0].hex() for e in cat_entries}
        added_shas = []
        written_blobs = {}  # sha_hex -> (off, sz)

        with wcas_path.open("wb") as cas_f:
            # 1. Write unique patched EBXs needed by this package
            for b in pkg_bundles:
                for _, _, orig_sha_hex, *_ in b["hits"]:
                    ent = patched_by_orig_sha[orig_sha_hex]
                    nsha = ent["new_sha"]
                    if nsha not in written_blobs:
                        off = cas_f.tell()
                        comp = ent["comp_patched"]
                        cas_f.write(comp)
                        written_blobs[nsha] = (off, len(comp))
                        if nsha not in existing_shas:
                            cat_entries.append((bytes.fromhex(nsha), off, len(comp), 0, wcas_num))
                            existing_shas.add(nsha)
                            added_shas.append(nsha)

            # 2. Build & write patched bundle headers and update Manifest slots
            for b in pkg_bundles:
                bhdr = bytearray(b["orig_bdata"])
                _, _, total_cnt, *_ = struct.unpack_from(">9I", bhdr, 0)
                ebx_meta_off = 36 + total_cnt * 20
                orig_ebx_slots = {}
                patched_ebx_records = {}

                for eidx, ename, orig_sha_hex, orig_osz, fi, ef, eo, esz in b["hits"]:
                    ent = patched_by_orig_sha[orig_sha_hex]
                    nsha = ent["new_sha"]
                    noff, nsz = written_blobs[nsha]
                    bhdr[36 + eidx * 20 : 36 + (eidx + 1) * 20] = bytes.fromhex(nsha)
                    name_off, _ = struct.unpack_from(">II", bhdr, ebx_meta_off + eidx * 8)
                    struct.pack_into(">II", bhdr, ebx_meta_off + eidx * 8, name_off, ent["orig_size"])

                    # Update Manifest EBX slot
                    struct.pack_into("<IIq", mdata, 12 + fi * 16, wcas_ff, noff, nsz)
                    orig_ebx_slots[str(fi)] = [ef, eo, esz]
                    patched_ebx_records[str(eidx)] = {
                        "name": ename,
                        "fi": fi,
                        "new_sha": nsha,
                        "off": noff,
                        "sz": nsz,
                    }

                bhdr_bytes = bytes(bhdr)
                bhdr_sha = hashlib.sha1(bhdr_bytes).hexdigest()
                if bhdr_sha not in written_blobs:
                    hoff = cas_f.tell()
                    cas_f.write(bhdr_bytes)
                    written_blobs[bhdr_sha] = (hoff, len(bhdr_bytes))
                    if bhdr_sha not in existing_shas:
                        cat_entries.append((bytes.fromhex(bhdr_sha), hoff, len(bhdr_bytes), 0, wcas_num))
                        existing_shas.add(bhdr_sha)
                        added_shas.append(bhdr_sha)
                else:
                    hoff, _ = written_blobs[bhdr_sha]

                # Update Manifest bundle header slot
                struct.pack_into("<IIq", mdata, 12 + b["b_start"] * 16, wcas_ff, hoff, len(bhdr_bytes))

                state_bundles.append({
                    "bundle_index": b["bundle_index"],
                    "b_start": b["b_start"],
                    "pkg_rel": pkg_rel,
                    "wcas_ff": wcas_ff,
                    "orig_hdr_slot": b["orig_hdr_slot"],
                    "new_hdr_sha": bhdr_sha,
                    "new_hdr_off": hoff,
                    "new_hdr_sz": len(bhdr_bytes),
                    "orig_ebx_slots": orig_ebx_slots,
                    "patched_ebxs": patched_ebx_records,
                })

        atomic_write_bytes(cat_path, build_cas_cat(hdr596, cat_entries))
        state_packages[pkg_rel] = {
            "cat_idx": cat_idx,
            "wcas_num": wcas_num,
            "wcas_name": wcas_path.name,
            "wcas_ff": wcas_ff,
            "added_shas": added_shas,
        }
        print(
            f"[apply] {pkg_rel:36s} -> {wcas_path.name} "
            f"({wcas_path.stat().st_size / 1024:.1f} KB, +{len(added_shas)} cas.cat entries, {len(pkg_bundles)} bundles)"
        )

    # Update Manifest SHA1 chain
    new_msha = hashlib.sha1(mdata).hexdigest()
    atomic_write_bytes(manifest_cas, bytes(mdata))
    ie_cat = bytearray(ie_cat_path.read_bytes())
    ie_cat[ie_cat_pos : ie_cat_pos + 20] = bytes.fromhex(new_msha)
    atomic_write_bytes(ie_cat_path, bytes(ie_cat))
    ltoc[ltoc_sha_pos : ltoc_sha_pos + 20] = bytes.fromhex(new_msha)
    atomic_write_bytes(ltoc_path, bytes(ltoc))

    weapons_meta = {
        ent["new_sha"]: {
            "name": ent["ebx_name"],
            "orig_sha": orig_sha,
            "category": ent["meta"]["category"],
            "ffds": ent["meta"]["ffds"],
        }
        for orig_sha, ent in patched_by_orig_sha.items()
    }
    backup_root.mkdir(parents=True, exist_ok=True)
    state = {
        "version": 1,
        "active": True,
        "params": cfg,
        "manifest_sha": new_msha,
        "skipped_gadget_count": len(skipped_gadgets),
        "packages": state_packages,
        "bundles": state_bundles,
        "weapons": weapons_meta,
    }
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(f"[apply] Updated Manifest chain (sha1={new_msha}); saved state to {state_path}\n")
    do_verify(game_root, mod_pack, backup_root, zstd_dll, lz4_dll)


def do_verify(
    game_root: pathlib.Path,
    mod_pack: str,
    backup_root: pathlib.Path,
    zstd_dll: pathlib.Path,
    lz4_dll: pathlib.Path,
):
    orig_data = game_root / "Data"
    mod_data = game_root / "ModData" / mod_pack / "Data"
    state_path = backup_root / "state.json"
    assert state_path.exists(), f"Missing state file: {state_path}"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state.get("active"), "Vehicle ammo patch state is inactive!"

    ltoc = (mod_data / "layout.toc").read_bytes()
    chunks = P.load_install_chunks(ltoc)
    manifest_cas, ie_cat_path, ie_cat_pos, ltoc_sha_pos = P.locate_manifest_cas(mod_data, ltoc)
    mdata = manifest_cas.read_bytes()
    actual_msha = hashlib.sha1(mdata).hexdigest()
    assert ltoc[ltoc_sha_pos : ltoc_sha_pos + 20].hex() == actual_msha, "layout.toc Manifest SHA1 mismatch!"
    assert ie_cat_path.read_bytes()[ie_cat_pos : ie_cat_pos + 20].hex() == actual_msha, "ie cas.cat Manifest SHA1 mismatch!"
    print(f"[verify] Manifest chain OK ({manifest_cas.name}, sha1={actual_msha})")

    # 1. Verify every package's cas.cat & dedicated CAS blob hashes
    pkg_cat_index = {}
    for pkg_rel, pinfo in state["packages"].items():
        pkg_dir = mod_data / "win32" / pkg_rel
        cat_path = pkg_dir / "cas.cat"
        wcas_path = pkg_dir / pinfo["wcas_name"]
        assert wcas_path.exists(), f"Missing dedicated CAS: {wcas_path}"
        wcas_num = int(pinfo["wcas_num"])
        _, entries = parse_cas_cat(cat_path.read_bytes())
        by_sha = {e[0].hex(): (e[1], e[2], e[4]) for e in entries}
        pkg_cat_index[pkg_rel] = by_sha
        wcas_bytes = wcas_path.read_bytes()
        for sha_hex in pinfo["added_shas"]:
            assert sha_hex in by_sha, f"{pkg_rel}/cas.cat missing added SHA {sha_hex}"
            off, sz, cnum = by_sha[sha_hex]
            assert cnum == wcas_num, f"{pkg_rel}/cas.cat wrong cas_num for {sha_hex}: {cnum} != {wcas_num}"
            assert hashlib.sha1(wcas_bytes[off : off + sz]).hexdigest() == sha_hex, (
                f"{pkg_rel}/{pinfo['wcas_name']} blob hash mismatch for {sha_hex}"
            )
    print(f"[verify] All {len(state['packages'])} packages' cas.cat & dedicated CAS blobs verified OK")

    # 2. Verify every patched bundle & every unique patched weapon EBX
    checked_weapon_shas = set()
    weapons_meta = state["weapons"]
    total_ebx_slots = 0

    for b in state["bundles"]:
        pkg_rel = b["pkg_rel"]
        wcas_ff = b["wcas_ff"]
        bf, bo, bsz = struct.unpack_from("<IIq", mdata, 12 + b["b_start"] * 16)
        assert (bf, bo, bsz) == (wcas_ff, b["new_hdr_off"], b["new_hdr_sz"]), (
            f"Bundle {b['bundle_index']} header Manifest slot mismatch"
        )
        bp = P.resolve_cas_path(mod_data, orig_data, chunks, bf)
        with bp.open("rb") as f:
            f.seek(bo)
            bhdr = f.read(bsz)
        assert hashlib.sha1(bhdr).hexdigest() == b["new_hdr_sha"], f"Bundle {b['bundle_index']} header SHA1 mismatch"
        assert b["new_hdr_sha"] in pkg_cat_index[pkg_rel], f"Bundle {b['bundle_index']} header missing from cas.cat"

        for eidx_str, rec in b["patched_ebxs"].items():
            eidx = int(eidx_str)
            fi = rec["fi"]
            nsha = rec["new_sha"]
            assert bhdr[36 + eidx * 20 : 36 + (eidx + 1) * 20].hex() == nsha, (
                f"Bundle {b['bundle_index']} bhdr SHA mismatch at eidx={eidx}"
            )
            ef, eo, esz = struct.unpack_from("<IIq", mdata, 12 + fi * 16)
            assert (ef, eo, esz) == (wcas_ff, rec["off"], rec["sz"]), (
                f"Bundle {b['bundle_index']} EBX Manifest slot mismatch at fi={fi}"
            )
            assert nsha in pkg_cat_index[pkg_rel], f"EBX {rec['name']} SHA missing from {pkg_rel}/cas.cat"
            total_ebx_slots += 1

            if nsha not in checked_weapon_shas:
                ep = P.resolve_cas_path(mod_data, orig_data, chunks, ef)
                with ep.open("rb") as f:
                    f.seek(eo)
                    comp = f.read(esz)
                assert hashlib.sha1(comp).hexdigest() == nsha
                raw = decompress_cas_any(comp, zstd_dll, lz4_dll)
                wmeta = weapons_meta[nsha]
                verify_weapon_ebx_fields(raw, wmeta["ffds"], wmeta["name"])
                checked_weapon_shas.add(nsha)

    print(
        f"[verify] All {len(state['bundles'])} bundles, {total_ebx_slots} EBX Manifest slots, "
        f"and {len(checked_weapon_shas)} unique vehicle weapon EBXs verified OK"
    )

    # 3. Negative safety check: verify equipmentdata/* & skipped gadgets were NOT touched
    patched_shas = set(weapons_meta.keys())
    fc, bc, _ = struct.unpack_from("<III", mdata, 0)
    boff = 12 + fc * 16
    gadgets_checked = set()
    for bi in range(bc):
        _, bs, bcnt, _, _ = struct.unpack_from("<5I", mdata, boff + bi * 20)
        bf, bo, bsz = struct.unpack_from("<IIq", mdata, 12 + bs * 16)
        bp = P.resolve_cas_path(mod_data, orig_data, chunks, bf)
        with bp.open("rb") as f:
            f.seek(bo)
            bdata = f.read(bsz)
        ebx_list = P.parse_bundle_ebx_list(bdata)
        if not ebx_list:
            continue
        for eidx, name, _ in ebx_list:
            nl = name.lower()
            if name.startswith("gameplay/vehicles/") and (
                "equipmentdata/" in nl or any(k in nl for k in SKIP_GADGET_KEYWORDS)
            ):
                sha_hex = bdata[36 + eidx * 20 : 36 + (eidx + 1) * 20].hex()
                assert sha_hex not in patched_shas, f"Gadget {name} was unexpectedly patched!"
                gadgets_checked.add(name)
    print(f"[verify] Negative safety check OK: {len(gadgets_checked)} vehicle gadgets/equipment remain untouched")
    print("[verify] ALL CHECKS PASSED.")


def resolve_dlls(args):
    frosty = pathlib.Path(args.frosty_dir) if args.frosty_dir else None
    zstd = pathlib.Path(args.zstd_dll) if args.zstd_dll else (frosty / "ThirdParty" / "libzstd.1.3.4.dll" if frosty else None)
    lz4 = pathlib.Path(args.lz4_dll) if args.lz4_dll else (frosty / "ThirdParty" / "liblz4.so.1.8.0.dll" if frosty else None)
    return zstd, lz4


def main():
    ap = argparse.ArgumentParser(description="BFV TONGA Vehicle Weapons Infinite Magazine & Zero Cooldown Patcher")
    ap.add_argument(
        "--game-dir",
        default=os.environ.get("BFV_GAME_DIR"),
        help="Path to Battlefield V installation directory (or set BFV_GAME_DIR)",
    )
    ap.add_argument("--mod-pack", default=DEFAULT_MOD_PACK, help="Frosty ModData pack name (default: TONGA)")
    ap.add_argument(
        "--frosty-dir",
        default=os.environ.get("FROSTY_DIR"),
        help="Path to FrostyModManager directory containing ThirdParty/libzstd & liblz4 (or set FROSTY_DIR)",
    )
    ap.add_argument("--zstd-dll", default=None, help="Explicit path to libzstd.1.3.4.dll")
    ap.add_argument("--lz4-dll", default=None, help="Explicit path to liblz4.so.1.8.0.dll")
    ap.add_argument("--tank-rof", type=float, default=240.0, help="RateOfFire for tank & heavy cannons (default: 240.0 = 0.25s/shot)")
    ap.add_argument("--bomb-mag", type=int, default=999, help="MagazineCapacity for aircraft bombs/rockets (default: 999)")
    ap.add_argument("--bomb-replenish-delay", type=float, default=4.0, help="AutoReplenishDelay for aircraft bombs/rockets (>3s for Flying.lua, default: 4.0)")
    ap.add_argument("--burst-mag", type=int, default=999, help="MagazineCapacity for BurstFire/SingleWithAuto weapons (default: 999)")
    ap.add_argument("--include-sp", action="store_true", help="Also patch War Stories sp_* packages (default: MP only)")

    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Inspect targets and preview changes without modifying files")
    mode.add_argument("--apply", action="store_true", help="Apply vehicle infinite ammo patch and verify")
    mode.add_argument("--verify", action="store_true", help="Verify applied patch integrity and gadget exclusion")
    mode.add_argument("--restore", action="store_true", help="Cleanly restore original vehicle weapon entries")
    args = ap.parse_args()

    if not args.game_dir:
        ap.error("--game-dir is required (or set BFV_GAME_DIR environment variable).")
    game_root = pathlib.Path(args.game_dir)
    backup_root = game_root / "ModData" / args.mod_pack / "_vehicle_ammo_backups"
    zstd_dll, lz4_dll = resolve_dlls(args)
    if not args.restore and (zstd_dll is None or lz4_dll is None):
        ap.error("--frosty-dir (or both --zstd-dll and --lz4-dll, or FROSTY_DIR env var) is required.")
    cfg = {
        "tank_rof": args.tank_rof,
        "bomb_mag": args.bomb_mag,
        "bomb_replenish_delay": args.bomb_replenish_delay,
        "burst_mag": args.burst_mag,
        "include_sp": args.include_sp,
    }

    if args.dry_run:
        do_dry_run(game_root, args.mod_pack, zstd_dll, lz4_dll, cfg)
    elif args.apply:
        do_apply(game_root, args.mod_pack, backup_root, zstd_dll, lz4_dll, cfg)
    elif args.verify:
        do_verify(game_root, args.mod_pack, backup_root, zstd_dll, lz4_dll)
    elif args.restore:
        do_restore(game_root, args.mod_pack, backup_root)


if __name__ == "__main__":
    main()
