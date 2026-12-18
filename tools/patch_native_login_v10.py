#!/usr/bin/env python3
"""V10: route the visible LoginScreen confirm/offline events to native offline start."""
from __future__ import annotations
import argparse, hashlib, pathlib, shutil, zipfile

LIB_PATH = "lib/armeabi-v7a/libminecraftpe.so"

# These offsets/signatures are from the 32-bit ARM build used by this APK.
V9_EXPECTED = {
    0x04D606F6: bytes.fromhex("02e0"),       # navOffline -> getOfflineStep trampoline
    0x04D606FE: bytes.fromhex("84f01fbe"),   # getOfflineStep -> V9 helper
    0x04D60706: bytes.fromhex("84f033be"),   # getOfflinePanelShow -> V9 getter wrapper
    0x04DE5340: bytes.fromhex(
        "70b50546296e002910d184b001ac2046fbf736ee039828b101212966"
        "0268d2f8d02590472046e4f772ed04b0012070bd10b50446fff7e4ff002010bd"
    ),
}
ONCLICK_OK_ORIGINAL = bytes.fromhex("10b51849")
ONCLICK_OFFLINE_ORIGINAL = bytes.fromhex("034900f5")
SERVICE_GET_THUNK = bytes.fromhex("00c09fe50cf08fe0")
SERVICE_RELEASE_THUNK = bytes.fromhex("00c09fe50cf08fe0")

# AppPlatform_android::startOfflineMode is the AppPlatform vtable entry at +0x5D0.
# This reuses the same service-locator acquire/release convention as navSolution().
OFFLINE_HELPER = bytes.fromhex(
    "70b505460021002910d184b001ac2046fbf736ee039828b1"
    "00bf00bf0268d2f8d02590472046e4f772ed04b0012070bd"
)
assert len(OFFLINE_HELPER) == 48

def thumb_branch_w(src: int, dst: int, link: bool = False) -> bytes:
    pc = src + 4
    offset = dst - pc
    if offset & 1 or offset < -0x1000000 or offset > 0xFFFFFE:
        raise ValueError(f"Thumb-2 branch out of range/alignment: {src:#x}->{dst:#x}")
    imm = offset & 0x1FFFFFF
    s = (imm >> 24) & 1
    i1 = (imm >> 23) & 1
    i2 = (imm >> 22) & 1
    imm10 = (imm >> 12) & 0x3FF
    imm11 = (imm >> 1) & 0x7FF
    j1 = (~(i1 ^ s)) & 1
    j2 = (~(i2 ^ s)) & 1
    h1 = 0xF000 | (s << 10) | imm10
    h2 = (0xD000 if link else 0x9000) | (j1 << 13) | (1 << 12) | (j2 << 11) | imm11
    return h1.to_bytes(2, "little") + h2.to_bytes(2, "little")

def verify_v9_source(data: bytes) -> None:
    for off, sig in V9_EXPECTED.items():
        if data[off:off+len(sig)] != sig:
            raise ValueError(f"V9 source signature mismatch at {off:#x}")
    if data[0x04D41714:0x04D41718] != ONCLICK_OK_ORIGINAL:
        raise ValueError("LoginScreenController::onClickOK entry has changed")
    if data[0x04D417E0:0x04D417E4] != ONCLICK_OFFLINE_ORIGINAL:
        raise ValueError("LoginScreenController::onClickOffline entry has changed")
    if data[0x04DE0FC0:0x04DE0FC8] != SERVICE_GET_THUNK:
        raise ValueError("AppPlatform service-locator getter thunk changed")
    if data[0x04DC9E4C:0x04DC9E54] != SERVICE_RELEASE_THUNK:
        raise ValueError("AppPlatform service-reference release thunk changed")

def patch_native(data: bytes) -> bytes:
    if len(data) < 0x04DE544C or data[:4] != b"\x7fELF":
        raise ValueError("Unexpected libminecraftpe.so ELF header/size")
    if data[4] != 1 or data[5] != 1 or data[18:20] != b"(\x00":
        raise ValueError("Expected a 32-bit little-endian ARM library")
    verify_v9_source(data)

    out = bytearray(data)

    # Stop triggering the offline action from a hidden visibility getter.
    # Keep both model methods at their original inert values; the visible
    # controller click events below now call the platform directly.
    out[0x04D606F6:0x04D606F8] = bytes.fromhex("7047")
    out[0x04D606FE:0x04D60702] = bytes.fromhex("01207047")
    out[0x04D60706:0x04D6070A] = bytes.fromhex("00207047")

    # Use a dedicated helper that acquires AppPlatform, invokes vtable +0x5D0,
    # and releases the service reference. It does NOT reuse LoginScreenModel
    # offset +0x60, which doCancel() owns.
    out[0x04DE5340:0x04DE5340+len(OFFLINE_HELPER)] = OFFLINE_HELPER
    out[0x04DE5370:0x04DE537C] = bytes(12)

    # The primary OK/enter event and the explicit offline event both enter the
    # same local-offline path rather than the original online LoginStateMachine.
    out[0x04D41714:0x04D41718] = thumb_branch_w(0x04D41714, 0x04DE5340)
    out[0x04D417E0:0x04D417E4] = thumb_branch_w(0x04D417E0, 0x04DE5340)

    verify_native(bytes(out))
    return bytes(out)

def verify_native(data: bytes) -> None:
    if data[0x04D606F6:0x04D606F8] != bytes.fromhex("7047"):
        raise ValueError("navOffline restore check failed")
    if data[0x04D606FE:0x04D60702] != bytes.fromhex("01207047"):
        raise ValueError("getOfflineStep restore check failed")
    if data[0x04D60706:0x04D6070A] != bytes.fromhex("00207047"):
        raise ValueError("getOfflinePanelShow restore check failed")
    if data[0x04D41714:0x04D41718] != thumb_branch_w(0x04D41714,0x04DE5340):
        raise ValueError("onClickOK does not branch to offline helper")
    if data[0x04D417E0:0x04D417E4] != thumb_branch_w(0x04D417E0,0x04DE5340):
        raise ValueError("onClickOffline does not branch to offline helper")
    if data[0x04DE5340:0x04DE5340+len(OFFLINE_HELPER)] != OFFLINE_HELPER:
        raise ValueError("native offline helper byte check failed")
    if data[0x04DE5370:0x04DE537C] != bytes(12):
        raise ValueError("unused V9 getter wrapper was not cleared")
    if data[0x04DE0FC0:0x04DE0FC8] != SERVICE_GET_THUNK:
        raise ValueError("AppPlatform service getter no longer matches")
    if data[0x04DC9E4C:0x04DC9E54] != SERVICE_RELEASE_THUNK:
        raise ValueError("AppPlatform service release no longer matches")
    print("PRIMARY_OK_CLICK_TO_OFFLINE_START=verified")
    print("OFFLINE_BUTTON_TO_OFFLINE_START=verified")
    print("APPPLATFORM_START_OFFLINE_MODE_SLOT=0x5d0")
    print("SERVICE_REFERENCE_ACQUIRE_RELEASE=verified")
    print("CANCEL_FLAG_PLUS_0x60=not_modified")
    print("OFFLINE_VISIBILITY_GETTER=side_effect_free")

def rebuild(src: pathlib.Path, dst: pathlib.Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", allowZip64=True) as zout:
        if LIB_PATH not in zin.namelist():
            raise ValueError(f"APK is missing {LIB_PATH}")
        zout.comment = zin.comment
        for info in zin.infolist():
            upper = info.filename.upper()
            if upper == "META-INF/MANIFEST.MF" or (
                upper.startswith("META-INF/") and upper.endswith((".SF", ".RSA", ".DSA", ".EC"))
            ):
                continue
            zi = zipfile.ZipInfo(info.filename, info.date_time)
            zi.compress_type = info.compress_type
            zi.comment = info.comment
            zi.extra = info.extra
            zi.internal_attr = info.internal_attr
            zi.external_attr = info.external_attr
            zi.create_system = info.create_system
            if info.filename == LIB_PATH:
                zout.writestr(zi, patch_native(zin.read(info)), compress_type=info.compress_type)
            else:
                with zin.open(info) as inp, zout.open(zi, "w") as out:
                    shutil.copyfileobj(inp, out, 1024 * 1024)

    with zipfile.ZipFile(dst, "r") as z:
        bad = z.testzip()
        if bad:
            raise ValueError("Corrupt APK entry: " + bad)
        lib = z.read(LIB_PATH)
        verify_native(lib)
        rn = z.read("assets/rn/index.bundle")
        if b"InitOfflinePlayer" not in rn or b"setNickName" not in rn or b"forceUpdatePackage" not in rn:
            raise ValueError("V8 offline nickname/version fallback features were not retained")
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
