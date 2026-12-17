#!/usr/bin/env python3
"""Patch the Bedrock LoginScreen native offline flow for V9."""
from __future__ import annotations
import argparse, hashlib, pathlib, shutil, zipfile

LIB_PATH = "lib/armeabi-v7a/libminecraftpe.so"
PATCHES = {
    0x04D606F6: bytes.fromhex("02e0"),             # navOffline -> getOfflineStep
    0x04D606FE: bytes.fromhex("84f01fbe"),         # getOfflineStep -> offline trampoline
    0x04D60706: bytes.fromhex("84f033be"),         # getOfflinePanelShow -> auto-start wrapper
    0x04DE5340: bytes.fromhex(
        "70b50546296e002910d184b001ac2046fbf736ee039828b1012129660268"
        "d2f8d02590472046e4f772ed04b0012070bd10b50446fff7e4ff002010bd"
    ),
}
EXPECTED = {
    0x04D606F6: bytes.fromhex("7047"),
    0x04D606F8: bytes.fromhex("012101667047"),
    0x04D606FE: bytes.fromhex("01207047"),
    0x04D60702: bytes.fromhex("00207047"),
    0x04D60706: bytes.fromhex("00207047"),
}
CAVE_SIZE = 0x10C


def patch_native(data: bytes) -> bytes:
    if len(data) < 0x04DE544C or data[:4] != b"\x7fELF":
        raise ValueError("libminecraftpe.so has an unexpected ELF header/size")
    if data[4] != 1 or data[5] != 1 or data[18:20] != b"(\x00":
        raise ValueError("Expected a 32-bit little-endian ARM library")

    already = all(data[o:o+len(p)] == p for o, p in PATCHES.items())
    if already:
        return data

    for off, sig in EXPECTED.items():
        if data[off:off+len(sig)] != sig:
            raise ValueError(f"Unexpected native function bytes at 0x{off:08x}: "
                             f"{data[off:off+len(sig)].hex()}")
    if data[0x04DE0FC0:0x04DE0FC8] != bytes.fromhex("00c09fe50cf08fe0"):
        raise ValueError("AppPlatform service-reference getter thunk changed")
    if data[0x04DC9E4C:0x04DC9E54] != bytes.fromhex("00c09fe50cf08fe0"):
        raise ValueError("AppPlatform service-reference destructor thunk changed")
    if any(data[0x04DE5340:0x04DE5340+CAVE_SIZE]):
        raise ValueError("Native trampoline code cave is not empty")

    out = bytearray(data)
    for off, payload in PATCHES.items():
        out[off:off+len(payload)] = payload

    # Keep the original Cancel handler intact; the short branch ends before doCancel().
    if out[0x04D606F8:0x04D606FE] != EXPECTED[0x04D606F8]:
        raise ValueError("doCancel() was unexpectedly modified")
    verify_native(bytes(out), announce=False)
    return bytes(out)


def verify_native(data: bytes, announce: bool = True) -> None:
    for off, payload in PATCHES.items():
        if data[off:off+len(payload)] != payload:
            raise ValueError(f"V9 native patch verification failed at 0x{off:08x}")
    if data[0x04D606F8:0x04D606FE] != EXPECTED[0x04D606F8]:
        raise ValueError("doCancel() integrity check failed")
    if data[0x04D60702:0x04D60706] != EXPECTED[0x04D60702]:
        raise ValueError("getBlockPanelShow() was unexpectedly changed")
    if data[0x04DE5370:0x04DE537C] != bytes.fromhex("10b50446fff7e4ff002010bd"):
        raise ValueError("Offline getter wrapper bytes do not match the verified trampoline")
    if announce:
        print("NATIVE_NAV_OFFLINE_TO_LOCAL_OFFLINE_ENTRY=verified")
        print("NATIVE_GET_OFFLINE_PANEL_SHOW_AUTOSTART=verified")
        print("PLATFORM_SERVICELOCATOR_GET_AND_RELEASE=verified")
        print("APPPLATFORM_ANDROID_START_OFFLINE_MODE_SLOT=0x5d0")
        print("OFFLINE_START_ONE_SHOT_GUARD=verified")


def rebuild(src: pathlib.Path, dst: pathlib.Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", allowZip64=True) as zout:
        if LIB_PATH not in zin.namelist():
            raise ValueError(f"APK is missing {LIB_PATH}")
        zout.comment = zin.comment
        for info in zin.infolist():
            upper = info.filename.upper()
            if upper == "META-INF/MANIFEST.MF" or (upper.startswith("META-INF/") and upper.endswith((".SF", ".RSA", ".DSA", ".EC"))):
                continue
            zi = zipfile.ZipInfo(info.filename, info.date_time)
            zi.compress_type = info.compress_type
            zi.comment = info.comment
            zi.extra = info.extra
            zi.internal_attr = info.internal_attr
            zi.external_attr = info.external_attr
            zi.create_system = info.create_system
            if info.filename == LIB_PATH:
                old = zin.read(info)
                new = patch_native(old)
                zout.writestr(zi, new, compress_type=info.compress_type)
            else:
                with zin.open(info) as inp, zout.open(zi, "w") as out:
                    shutil.copyfileobj(inp, out, 1024 * 1024)

    with zipfile.ZipFile(dst, "r") as z:
        bad = z.testzip()
        if bad:
            raise ValueError("Corrupt APK entry: " + bad)
        verify_native(z.read(LIB_PATH))
        bundle = z.read("assets/rn/index.bundle")
        if b"InitOfflinePlayer" not in bundle or b"setNickName" not in bundle:
            raise ValueError("V8 offline nickname flow was not retained")
        if b"forceUpdatePackage" not in bundle:
            raise ValueError("V8 client-version fallback marker was not retained")

    h = hashlib.sha256()
    with dst.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    print("APK_ZIP_INTEGRITY=ok")
    print("APK_SIZE=" + str(dst.stat().st_size))
    print("APK_SHA256=" + h.hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    rebuild(pathlib.Path(args.input), pathlib.Path(args.output))
