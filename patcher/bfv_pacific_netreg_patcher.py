"""
Reversible Frostbite Manifest & EBX v2 patcher for Battlefield V offline TONGA:
Fixes mid-match BitStream desync / freeze-CTD / silent disconnect on all 4 Pacific maps
(MP_IwoJima, MP_TropicIslands, MP_WakeIsland, MP_Jungle) when Universal Vehicles MOD is enabled.

Root cause:
  On all 18 European/North African maps, vanilla BFV registers the German Hanomag Pakwagen
  (Vehicle_Halftrack_Hanomag_AT) customization asset and its 2 unlock assets in each level's
  `mp_*_networkregistry_win32` (because unlike M3_AT/Sturmtiger/Crocodile, DICE omitted them
  from `vehicle_halftrack_hanomag_at_networkregistry_win32`).
  When `01_Universal_Vehicles_V1.1` ported all vehicles to the 4 Pacific maps, it added the
  3 Pakwagen EBX files into each Pacific level bundle and exposed `Vehicle_Halftrack_Hanomag_AT`
  on tank spawners, but forgot to register those 3 GUIDs in the 4 Pacific `mp_*_networkregistry_win32`
  assets:
    1. gameplay/vehicles/common/unlocks/reinforcements/veh_hanomag_at_customization_asset
    2. gameplay/vehicles/common/unlocks/reinforcements/u_veh_halftrack_pakwagen
    3. gameplay/vehicles/common/unlocks/ger/u_veh_halftrack_pakwagen_pa_pak40
  Whenever any human or bot spawned in `Vehicle_Halftrack_Hanomag_AT` on a Pacific map,
  `SvPlayer_SB0_bit5_writeUnlocks` (0x1418584a0) filtered out the 2 unregistered unlocks
  (M = N - 2) yet iterated the unfiltered count N, corrupting the Ghost BitStream with
  `0 + 0xDEADBEEF` -> immediate OOB crash (`RDI=0x3dde, factoryId=0x16`) or silent disconnect.

Design guarantees:
  - Never touches original game Data\\ files: breaks any symlink/hardlink in ModData before writing.
  - Coexists cleanly with both `bfv_32v32_patcher.py` and `bfv_vehicle_ammo_patcher.py`:
      * Zero bundle overlap with Fjell/Panzerstorm 32v32 bundles and zero overlap with the
        109 vehicle-weapon bundles patched by `bfv_vehicle_ammo_patcher.py`.
      * Allocates a fresh dedicated `cas_XX.cas` per touched package (`patch50installpkg`,
        `patch52installpkg`, `patch60installpkg`).
      * Surgically appends only its own SHA1 entries to `cas.cat` on `--apply`, and strips
        only its own `(sha1, wcas_num)` entries on `--restore`.
  - Updates both EBX SHA1 and `orig_size` in each patched bundle header, updates Manifest slots,
    and updates the full Manifest SHA1 chain (`manifest_cas` -> `initialexperience/cas.cat` -> `layout.toc`).

Usage:
  python bfv_pacific_netreg_patcher.py --dry-run
  python bfv_pacific_netreg_patcher.py --apply
  python bfv_pacific_netreg_patcher.py --verify
  python bfv_pacific_netreg_patcher.py --restore
"""

import argparse
import hashlib
import json
import os
import pathlib
import struct
import sys
import uuid

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import bfv_32v32_patcher as P
import bfv_vehicle_ammo_patcher as VA

DEFAULT_MOD_PACK = VA.DEFAULT_MOD_PACK

PACIFIC_MAPS = (
    "mp_iwojima",
    "mp_tropicislands",
    "mp_wakeisland",
    "mp_jungle",
)

# Exact 3 Hanomag Pakwagen EBXs present in all 4 Pacific level bundles that are registered in
# European/North African level NetworkRegistryAssets (and absent from Bundle 1091's own NR).
REQUIRED_UNLOCK_ASSETS = (
    "gameplay/vehicles/common/unlocks/reinforcements/veh_hanomag_at_customization_asset",
    "gameplay/vehicles/common/unlocks/reinforcements/u_veh_halftrack_pakwagen",
    "gameplay/vehicles/common/unlocks/ger/u_veh_halftrack_pakwagen_pa_pak40",
)


def append_imports_to_networkregistry(orig: bytes, extra_pairs: list) -> bytes:
    """Append external (PartitionGuid, InstanceGuid) pairs to a NetworkRegistryAsset EBX v2.

    extra_pairs: list of (file_guid: uuid.UUID, inst_guid: uuid.UUID) not yet in orig.
    Returns new EBX v2 bytes validated via P.EbxInfo.
    """
    info = P.EbxInfo(orig)
    assert info.boxed_count == 0, f"Unexpected boxed_count={info.boxed_count}"
    assert info.instance_count == 1 and info.exported_count == 1, (
        f"Unexpected NetworkRegistry instance counts: inst={info.instance_count}, exp={info.exported_count}"
    )
    root_cr = info.instance_spans[0][3]
    assert info.class_names[root_cr] == "NetworkRegistryAsset", (
        f"Unexpected root class: {info.class_names[root_cr]}"
    )

    existing = set(info.imports)
    to_add = [pair for pair in extra_pairs if pair not in existing]
    if not to_add:
        return orig

    n_add = len(to_add)
    imp_insert_off = info.imports_offset + info.guid_count * 32
    new_imp_bytes = bytearray()
    new_ptrs = bytearray()
    next_imp = info.guid_count
    for fg, ig in to_add:
        new_imp_bytes.extend(fg.bytes_le)
        new_imp_bytes.extend(ig.bytes_le)
        new_ptrs.extend(struct.pack("<I", 0x80000000 | next_imp))
        next_imp += 1

    shift_hdr = len(new_imp_bytes)
    assert shift_hdr == n_add * 32 and (shift_hdr % 16) == 0

    header_part = (
        bytearray(orig[:imp_insert_off])
        + new_imp_bytes
        + bytearray(orig[imp_insert_off : info.strings_offset])
    )
    new_strings_offset = info.strings_offset + shift_hdr
    strings_part = orig[info.strings_offset : info.payload_offset]
    payload_part = orig[info.payload_offset : info.arrays_offset]

    nr_fmap = info.class_fields(root_cr)
    obj_arr_idx = struct.unpack_from("<I", orig, info.instance_spans[0][1] + nr_fmap["Objects"])[0]
    aoff, acnt, acref = info.arrays[obj_arr_idx]
    old_ptrs = orig[info.arrays_offset + aoff : info.arrays_offset + aoff + acnt * 4]
    new_acnt = acnt + n_add

    arrays_part = bytearray(orig[info.arrays_offset :])
    arr_end_rel = aoff + acnt * 4
    tail_bytes = bytes(arrays_part[arr_end_rel:])
    no_later_arrays = all(
        (ao + ac * 4 <= aoff) for idx, (ao, ac, _) in enumerate(info.arrays) if idx != obj_arr_idx
    )

    if no_later_arrays and len(tail_bytes) < 16 and tail_bytes == b"\x00" * len(tail_bytes):
        # Extend Objects array cleanly in-place (strip only 16-byte alignment padding)
        del arrays_part[arr_end_rel:]
        assert struct.unpack_from("<I", arrays_part, aoff - 4)[0] == acnt, "Objects array prefix count mismatch"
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

    # Full structural round-trip verification
    v = P.EbxInfo(out)
    assert v.guid_count == info.guid_count + n_add
    assert v.arrays[obj_arr_idx] == (new_aoff, new_acnt, acref)
    v_objs_raw = out[v.arrays_offset + new_aoff : v.arrays_offset + new_aoff + new_acnt * 4]
    assert v_objs_raw[: acnt * 4] == old_ptrs, "Existing Objects pointers were altered!"
    for k, pair in enumerate(to_add):
        imp_idx = info.guid_count + k
        assert v.imports[imp_idx] == pair
        ptr = struct.unpack_from("<I", v_objs_raw, (acnt + k) * 4)[0]
        assert ptr == (0x80000000 | imp_idx)
    return out


def scan_pacific_targets(
    mod_data: pathlib.Path,
    orig_data: pathlib.Path,
    chunks: dict,
    mdata: bytes,
    zstd_dll: pathlib.Path,
    lz4_dll: pathlib.Path,
):
    fc, bc, _ = struct.unpack_from("<III", mdata, 0)
    boff = 12 + fc * 16
    targets_by_map = {}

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

        by_name = {name: (eidx, orig_sz) for eidx, name, orig_sz in ebx_list}
        matched_map = None
        nr_name = None
        for mname in PACIFIC_MAPS:
            cand = f"live/pacific/levels/mp/{mname}/{mname}_networkregistry_win32"
            if cand in by_name:
                matched_map = mname
                nr_name = cand
                break
        if matched_map is None:
            continue

        cat_idx = bf >> 12
        pkg_rel = chunks[cat_idx]

        # Read NetworkRegistry EBX
        nr_eidx, nr_orig_sz = by_name[nr_name]
        nr_fi = bs + 1 + nr_eidx
        ef, eo, esz = struct.unpack_from("<IIq", mdata, 12 + nr_fi * 16)
        ep = P.resolve_cas_path(mod_data, orig_data, chunks, ef)
        with ep.open("rb") as f:
            f.seek(eo)
            nr_comp = f.read(esz)
        nr_raw = VA.decompress_cas_any(nr_comp, zstd_dll, lz4_dll)
        nr_info = P.EbxInfo(nr_raw)
        existing_imps = set(nr_info.imports)

        # Resolve required Pakwagen asset (PartitionGuid, InstanceGuid) pairs from this bundle
        required_entries = []
        missing_pairs = []
        for req_name in REQUIRED_UNLOCK_ASSETS:
            if req_name not in by_name:
                raise RuntimeError(
                    f"Expected asset '{req_name}' not found in {matched_map} bundle (bi={bi}). "
                    "Is 01_Universal_Vehicles_V1.1 enabled in this ModData pack?"
                )
            reidx, _ = by_name[req_name]
            rfi = bs + 1 + reidx
            ref, reo, resz = struct.unpack_from("<IIq", mdata, 12 + rfi * 16)
            rep = P.resolve_cas_path(mod_data, orig_data, chunks, ref)
            with rep.open("rb") as f:
                f.seek(reo)
                rraw = VA.decompress_cas_any(f.read(resz), zstd_dll, lz4_dll)
            reb = P.EbxInfo(rraw)
            fg = reb.file_guid
            ig = reb.instance_spans[0][4]
            assert ig is not None, f"Root instance of {req_name} is not exported!"
            cls_name = reb.class_names[reb.instance_spans[0][3]]
            already = (fg, ig) in existing_imps
            required_entries.append({
                "name": req_name,
                "class": cls_name,
                "file_guid": fg.bytes_le.hex(),
                "inst_guid": ig.bytes_le.hex(),
                "already_registered": already,
            })
            if not already:
                missing_pairs.append((fg, ig))

        patched_raw = append_imports_to_networkregistry(nr_raw, missing_pairs) if missing_pairs else nr_raw
        targets_by_map[matched_map] = {
            "map": matched_map,
            "bundle_index": bi,
            "b_start": bs,
            "pkg_rel": pkg_rel,
            "cat_idx": cat_idx,
            "orig_hdr_slot": [bf, bo, bsz],
            "orig_bdata": bdata,
            "nr_name": nr_name,
            "nr_eidx": nr_eidx,
            "nr_fi": nr_fi,
            "nr_orig_slot": [ef, eo, esz],
            "nr_orig_sz": nr_orig_sz,
            "nr_orig_imps": nr_info.guid_count,
            "nr_raw_patched": patched_raw,
            "nr_new_sz": len(patched_raw),
            "nr_new_imps": nr_info.guid_count + len(missing_pairs),
            "required_entries": required_entries,
            "missing_count": len(missing_pairs),
        }

    missing_maps = [m for m in PACIFIC_MAPS if m not in targets_by_map]
    assert not missing_maps, f"Could not find Pacific level bundles for: {missing_maps}"
    return [targets_by_map[m] for m in PACIFIC_MAPS]


def check_other_patcher_overlap(game_root: pathlib.Path, mod_pack: str, target_bis: set):
    ammo_state = game_root / "ModData" / mod_pack / "_vehicle_ammo_backups" / "state.json"
    if ammo_state.exists():
        st = json.loads(ammo_state.read_text(encoding="utf-8"))
        if st.get("active"):
            ammo_bis = {b["bundle_index"] for b in st.get("bundles", [])}
            overlap = sorted(ammo_bis & target_bis)
            if overlap:
                raise RuntimeError(
                    f"Bundle overlap with active bfv_vehicle_ammo_patcher.py on bundles {overlap}! "
                    "Restore bfv_vehicle_ammo_patcher first, apply this patcher, then re-apply vehicle ammo."
                )


def do_dry_run(game_root: pathlib.Path, mod_pack: str, zstd_dll: pathlib.Path, lz4_dll: pathlib.Path):
    orig_data = game_root / "Data"
    mod_data = game_root / "ModData" / mod_pack / "Data"
    ltoc = (mod_data / "layout.toc").read_bytes()
    chunks = P.load_install_chunks(ltoc)
    mcas, _, _, _ = P.locate_manifest_cas(mod_data, ltoc)
    mdata = mcas.read_bytes()

    plan = scan_pacific_targets(mod_data, orig_data, chunks, mdata, zstd_dll, lz4_dll)
    check_other_patcher_overlap(game_root, mod_pack, {t["bundle_index"] for t in plan})

    print(f"=== DRY RUN SUMMARY (ModData/{mod_pack}) ===")
    print(f"Pacific level bundles scanned: {len(plan)}")
    pkgs = sorted({t["pkg_rel"] for t in plan})
    for t in plan:
        print(
            f"  {t['map']:18s} bi={t['bundle_index']:4d} pkg={t['pkg_rel']:32s} "
            f"imps:{t['nr_orig_imps']}->{t['nr_new_imps']} (+{t['missing_count']}) "
            f"size:{t['nr_orig_sz']}->{t['nr_new_sz']}"
        )
        for req in t["required_entries"]:
            tag = "OK(already)" if req["already_registered"] else "ADD"
            print(
                f"    [{tag:11s}] {req['class']:32s} {req['name'].split('/')[-1]} "
                f"(fg={req['file_guid']}, ig={req['inst_guid']})"
            )
    print("\nAllocated CAS preview:")
    for rel in pkgs:
        cidx = next(t["cat_idx"] for t in plan if t["pkg_rel"] == rel)
        wcas, _, _ = VA.allocate_fresh_cas(mod_data, orig_data, rel, cidx)
        b_cnt = sum(1 for t in plan if t["pkg_rel"] == rel)
        print(f"  {rel:36s} bundles={b_cnt} -> new {wcas.name}")


def do_restore(game_root: pathlib.Path, mod_pack: str, backup_root: pathlib.Path):
    orig_data = game_root / "Data"
    mod_data = game_root / "ModData" / mod_pack / "Data"
    state_path = backup_root / "state.json"
    if not state_path.exists():
        print(f"[restore] No state file at {state_path}; nothing to restore.")
        return False
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if not state.get("active"):
        print("[restore] Pacific NetworkRegistry patch is already inactive.")
        return False

    ltoc_path = mod_data / "layout.toc"
    VA.ensure_independent_mod_file(ltoc_path, mod_data, orig_data)
    ltoc = bytearray(ltoc_path.read_bytes())
    manifest_cas, ie_cat_path, ie_cat_pos, ltoc_sha_pos = P.locate_manifest_cas(mod_data, bytes(ltoc))
    VA.ensure_independent_mod_file(manifest_cas, mod_data, orig_data)
    VA.ensure_independent_mod_file(ie_cat_path, mod_data, orig_data)
    mdata = bytearray(manifest_cas.read_bytes())

    restored_slots = 0
    for b in state["bundles"]:
        h_fi = b["b_start"]
        h_ff, h_fo, h_fs = b["orig_hdr_slot"]
        struct.pack_into("<IIq", mdata, 12 + h_fi * 16, h_ff, h_fo, h_fs)
        restored_slots += 1
        ef, eo, esz = b["nr_orig_slot"]
        struct.pack_into("<IIq", mdata, 12 + b["nr_fi"] * 16, ef, eo, esz)
        restored_slots += 1

    for pkg_rel, pinfo in state["packages"].items():
        pkg_dir = mod_data / "win32" / pkg_rel
        cat_path = pkg_dir / "cas.cat"
        VA.ensure_independent_mod_file(cat_path, mod_data, orig_data)
        hdr596, entries = VA.parse_cas_cat(cat_path.read_bytes())
        target_shas = set(pinfo["added_shas"])
        wcas_num = int(pinfo["wcas_num"])
        kept = [e for e in entries if not (e[0].hex() in target_shas and e[4] == wcas_num)]
        removed = len(entries) - len(kept)
        VA.atomic_write_bytes(cat_path, VA.build_cas_cat(hdr596, kept))

        wcas_path = pkg_dir / pinfo["wcas_name"]
        if wcas_path.exists():
            wcas_path.unlink()
        print(f"[restore] {pkg_rel:36s} removed {pinfo['wcas_name']} and {removed} cas.cat entries (kept {len(kept)})")

    new_msha = hashlib.sha1(mdata).hexdigest()
    VA.atomic_write_bytes(manifest_cas, bytes(mdata))
    ie_cat = bytearray(ie_cat_path.read_bytes())
    ie_cat[ie_cat_pos : ie_cat_pos + 20] = bytes.fromhex(new_msha)
    VA.atomic_write_bytes(ie_cat_path, bytes(ie_cat))
    ltoc[ltoc_sha_pos : ltoc_sha_pos + 20] = bytes.fromhex(new_msha)
    VA.atomic_write_bytes(ltoc_path, bytes(ltoc))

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
    VA.ensure_independent_mod_file(ltoc_path, mod_data, orig_data)
    ltoc = bytearray(ltoc_path.read_bytes())
    chunks = P.load_install_chunks(bytes(ltoc))
    manifest_cas, ie_cat_path, ie_cat_pos, ltoc_sha_pos = P.locate_manifest_cas(mod_data, bytes(ltoc))
    VA.ensure_independent_mod_file(manifest_cas, mod_data, orig_data)
    VA.ensure_independent_mod_file(ie_cat_path, mod_data, orig_data)
    mdata = bytearray(manifest_cas.read_bytes())

    plan = scan_pacific_targets(mod_data, orig_data, chunks, bytes(mdata), zstd_dll, lz4_dll)
    check_other_patcher_overlap(game_root, mod_pack, {t["bundle_index"] for t in plan})

    to_patch = [t for t in plan if t["missing_count"] > 0]
    if not to_patch:
        print("[apply] All 4 Pacific NetworkRegistryAssets already contain all required Pakwagen entries.")
        return

    by_pkg = {}
    for t in to_patch:
        by_pkg.setdefault(t["pkg_rel"], []).append(t)

    state_packages = {}
    state_bundles = []

    for pkg_rel in sorted(by_pkg.keys()):
        pkg_targets = by_pkg[pkg_rel]
        cat_idx = pkg_targets[0]["cat_idx"]
        pkg_dir = mod_data / "win32" / pkg_rel
        cat_path = pkg_dir / "cas.cat"
        VA.ensure_independent_mod_file(cat_path, mod_data, orig_data)

        wcas_path, wcas_ff, wcas_num = VA.allocate_fresh_cas(mod_data, orig_data, pkg_rel, cat_idx)
        assert not wcas_path.exists(), f"Dedicated CAS already exists: {wcas_path}"

        hdr596, cat_entries = VA.parse_cas_cat(cat_path.read_bytes())
        existing_shas = {e[0].hex() for e in cat_entries}
        added_shas = []

        with wcas_path.open("wb") as cas_f:
            for t in pkg_targets:
                # 1. Compress & write patched NetworkRegistry EBX
                comp_nr = P.compress_cas(t["nr_raw_patched"], zstd_dll)
                nr_sha = hashlib.sha1(comp_nr).hexdigest()
                nr_off = cas_f.tell()
                cas_f.write(comp_nr)
                if nr_sha not in existing_shas:
                    cat_entries.append((bytes.fromhex(nr_sha), nr_off, len(comp_nr), 0, wcas_num))
                    existing_shas.add(nr_sha)
                    added_shas.append(nr_sha)

                # 2. Patch bundle header (EBX SHA1 + orig_size)
                bhdr = bytearray(t["orig_bdata"])
                _, _, total_cnt, *_ = struct.unpack_from(">9I", bhdr, 0)
                ebx_meta_off = 36 + total_cnt * 20
                eidx = t["nr_eidx"]
                bhdr[36 + eidx * 20 : 36 + (eidx + 1) * 20] = bytes.fromhex(nr_sha)
                name_off, _ = struct.unpack_from(">II", bhdr, ebx_meta_off + eidx * 8)
                struct.pack_into(">II", bhdr, ebx_meta_off + eidx * 8, name_off, t["nr_new_sz"])

                bhdr_bytes = bytes(bhdr)
                bhdr_sha = hashlib.sha1(bhdr_bytes).hexdigest()
                hdr_off = cas_f.tell()
                cas_f.write(bhdr_bytes)
                if bhdr_sha not in existing_shas:
                    cat_entries.append((bytes.fromhex(bhdr_sha), hdr_off, len(bhdr_bytes), 0, wcas_num))
                    existing_shas.add(bhdr_sha)
                    added_shas.append(bhdr_sha)

                # 3. Update Manifest slots (NR EBX slot + bundle header slot)
                struct.pack_into("<IIq", mdata, 12 + t["nr_fi"] * 16, wcas_ff, nr_off, len(comp_nr))
                struct.pack_into("<IIq", mdata, 12 + t["b_start"] * 16, wcas_ff, hdr_off, len(bhdr_bytes))

                state_bundles.append({
                    "map": t["map"],
                    "bundle_index": t["bundle_index"],
                    "b_start": t["b_start"],
                    "pkg_rel": pkg_rel,
                    "wcas_ff": wcas_ff,
                    "orig_hdr_slot": t["orig_hdr_slot"],
                    "new_hdr_sha": bhdr_sha,
                    "new_hdr_off": hdr_off,
                    "new_hdr_sz": len(bhdr_bytes),
                    "nr_name": t["nr_name"],
                    "nr_eidx": eidx,
                    "nr_fi": t["nr_fi"],
                    "nr_orig_slot": t["nr_orig_slot"],
                    "nr_new_sha": nr_sha,
                    "nr_new_off": nr_off,
                    "nr_new_comp_sz": len(comp_nr),
                    "nr_new_orig_sz": t["nr_new_sz"],
                    "nr_orig_imps": t["nr_orig_imps"],
                    "nr_new_imps": t["nr_new_imps"],
                    "added_assets": [r for r in t["required_entries"] if not r["already_registered"]],
                })

        VA.atomic_write_bytes(cat_path, VA.build_cas_cat(hdr596, cat_entries))
        state_packages[pkg_rel] = {
            "cat_idx": cat_idx,
            "wcas_num": wcas_num,
            "wcas_name": wcas_path.name,
            "wcas_ff": wcas_ff,
            "added_shas": added_shas,
        }
        print(
            f"[apply] {pkg_rel:36s} -> {wcas_path.name} "
            f"({wcas_path.stat().st_size / 1024:.1f} KB, +{len(added_shas)} cas.cat entries, {len(pkg_targets)} bundles)"
        )

    new_msha = hashlib.sha1(mdata).hexdigest()
    VA.atomic_write_bytes(manifest_cas, bytes(mdata))
    ie_cat = bytearray(ie_cat_path.read_bytes())
    ie_cat[ie_cat_pos : ie_cat_pos + 20] = bytes.fromhex(new_msha)
    VA.atomic_write_bytes(ie_cat_path, bytes(ie_cat))
    ltoc[ltoc_sha_pos : ltoc_sha_pos + 20] = bytes.fromhex(new_msha)
    VA.atomic_write_bytes(ltoc_path, bytes(ltoc))

    backup_root.mkdir(parents=True, exist_ok=True)
    state = {
        "version": 1,
        "active": True,
        "manifest_sha": new_msha,
        "packages": state_packages,
        "bundles": state_bundles,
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
    assert state.get("active"), "Pacific NetworkRegistry patch state is inactive!"

    ltoc = (mod_data / "layout.toc").read_bytes()
    chunks = P.load_install_chunks(ltoc)
    manifest_cas, ie_cat_path, ie_cat_pos, ltoc_sha_pos = P.locate_manifest_cas(mod_data, ltoc)
    mdata = manifest_cas.read_bytes()
    actual_msha = hashlib.sha1(mdata).hexdigest()
    assert ltoc[ltoc_sha_pos : ltoc_sha_pos + 20].hex() == actual_msha, "layout.toc Manifest SHA1 mismatch!"
    assert ie_cat_path.read_bytes()[ie_cat_pos : ie_cat_pos + 20].hex() == actual_msha, "ie cas.cat Manifest SHA1 mismatch!"
    print(f"[verify] Manifest chain OK ({manifest_cas.name}, sha1={actual_msha})")

    pkg_cat_index = {}
    for pkg_rel, pinfo in state["packages"].items():
        pkg_dir = mod_data / "win32" / pkg_rel
        cat_path = pkg_dir / "cas.cat"
        wcas_path = pkg_dir / pinfo["wcas_name"]
        assert wcas_path.exists(), f"Missing dedicated CAS: {wcas_path}"
        wcas_num = int(pinfo["wcas_num"])
        _, entries = VA.parse_cas_cat(cat_path.read_bytes())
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

    for b in state["bundles"]:
        pkg_rel = b["pkg_rel"]
        wcas_ff = b["wcas_ff"]
        bf, bo, bsz = struct.unpack_from("<IIq", mdata, 12 + b["b_start"] * 16)
        assert (bf, bo, bsz) == (wcas_ff, b["new_hdr_off"], b["new_hdr_sz"]), (
            f"{b['map']} bundle header Manifest slot mismatch"
        )
        bp = P.resolve_cas_path(mod_data, orig_data, chunks, bf)
        with bp.open("rb") as f:
            f.seek(bo)
            bhdr = f.read(bsz)
        assert hashlib.sha1(bhdr).hexdigest() == b["new_hdr_sha"]
        assert b["new_hdr_sha"] in pkg_cat_index[pkg_rel]

        eidx = b["nr_eidx"]
        _, _, total_cnt, *_ = struct.unpack_from(">9I", bhdr, 0)
        ebx_meta_off = 36 + total_cnt * 20
        assert bhdr[36 + eidx * 20 : 36 + (eidx + 1) * 20].hex() == b["nr_new_sha"]
        _, recorded_orig_sz = struct.unpack_from(">II", bhdr, ebx_meta_off + eidx * 8)
        assert recorded_orig_sz == b["nr_new_orig_sz"]

        ef, eo, esz = struct.unpack_from("<IIq", mdata, 12 + b["nr_fi"] * 16)
        assert (ef, eo, esz) == (wcas_ff, b["nr_new_off"], b["nr_new_comp_sz"])
        ep = P.resolve_cas_path(mod_data, orig_data, chunks, ef)
        with ep.open("rb") as f:
            f.seek(eo)
            comp = f.read(esz)
        assert hashlib.sha1(comp).hexdigest() == b["nr_new_sha"]
        raw = VA.decompress_cas_any(comp, zstd_dll, lz4_dll)
        assert len(raw) == b["nr_new_orig_sz"]

        eb = P.EbxInfo(raw)
        assert eb.guid_count == b["nr_new_imps"]
        root_fmap = eb.class_fields(eb.instance_spans[0][3])
        obj_arr_idx = struct.unpack_from("<I", raw, eb.instance_spans[0][1] + root_fmap["Objects"])[0]
        aoff, acnt, _ = eb.arrays[obj_arr_idx]
        assert acnt == eb.guid_count
        ptrs = set(struct.unpack_from(f"<{acnt}I", raw, eb.arrays_offset + aoff))
        imp_index = {pair: idx for idx, pair in enumerate(eb.imports)}
        for item in b["added_assets"]:
            pair = (
                uuid.UUID(bytes_le=bytes.fromhex(item["file_guid"])),
                uuid.UUID(bytes_le=bytes.fromhex(item["inst_guid"])),
            )
            assert pair in imp_index, f"{b['map']} NR missing import {item['name']}"
            assert (0x80000000 | imp_index[pair]) in ptrs, f"{b['map']} NR Objects array missing {item['name']}"
        print(
            f"[verify] {b['map']:18s} NR OK (imps={eb.guid_count}, size={len(raw)}, "
            f"added={len(b['added_assets'])} Pakwagen assets)"
        )

    # Re-scan all 4 Pacific maps to assert 0 remaining missing assets
    post = scan_pacific_targets(mod_data, orig_data, chunks, mdata, zstd_dll, lz4_dll)
    for t in post:
        assert t["missing_count"] == 0, f"{t['map']} still has {t['missing_count']} missing Pakwagen assets!"
    print("[verify] ALL CHECKS PASSED (0 missing Pakwagen NetworkRegistry entries across all 4 Pacific maps).")


def main():
    ap = argparse.ArgumentParser(
        description="BFV TONGA Pacific Maps NetworkRegistry Patcher (fixes Hanomag Pakwagen BitStream crash)"
    )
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

    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Inspect Pacific NetworkRegistry targets without modifying files")
    mode.add_argument("--apply", action="store_true", help="Register missing Pakwagen assets in all 4 Pacific maps and verify")
    mode.add_argument("--verify", action="store_true", help="Verify applied patch integrity")
    mode.add_argument("--restore", action="store_true", help="Cleanly restore original Pacific NetworkRegistry entries")
    args = ap.parse_args()

    if not args.game_dir:
        ap.error("--game-dir is required (or set BFV_GAME_DIR environment variable).")
    game_root = pathlib.Path(args.game_dir)
    backup_root = game_root / "ModData" / args.mod_pack / "_pacific_netreg_backups"
    zstd_dll, lz4_dll = VA.resolve_dlls(args)
    if not args.restore and (zstd_dll is None or lz4_dll is None):
        ap.error("--frosty-dir (or both --zstd-dll and --lz4-dll, or FROSTY_DIR env var) is required.")

    if args.dry_run:
        do_dry_run(game_root, args.mod_pack, zstd_dll, lz4_dll)
    elif args.apply:
        do_apply(game_root, args.mod_pack, backup_root, zstd_dll, lz4_dll)
    elif args.verify:
        do_verify(game_root, args.mod_pack, backup_root, zstd_dll, lz4_dll)
    elif args.restore:
        do_restore(game_root, args.mod_pack, backup_root)


if __name__ == "__main__":
    main()
