#!/usr/bin/env python3
import argparse, hashlib, json, pathlib, shutil, struct, zipfile

def patch_axml(data):
    if len(data) < 8 or struct.unpack_from("<H", data, 0)[0] != 3:
        raise ValueError("not binary Android XML")
    chunks, strings, off = [], [], 8
    while off < len(data):
        typ, hs, size = struct.unpack_from("<HHI", data, off)
        if size < 8 or off + size > len(data):
            raise ValueError("invalid AXML chunk")
        if typ == 1:
            count, styles, flags, start, style_start = struct.unpack_from("<IIIII", data, off + 8)
            for i in range(count):
                p = off + struct.unpack_from("<I", data, off + hs + i * 4)[0] + start
                if flags & 0x100:
                    def len8(q):
                        n = data[q]; q += 1
                        if n & 0x80:
                            n = ((n & 0x7f) << 8) | data[q]; q += 1
                        return n, q
                    _, p = len8(p); n, p = len8(p)
                    value = data[p:p+n].decode("utf-8")
                else:
                    n = struct.unpack_from("<H", data, p)[0]; p += 2
                    if n & 0x8000:
                        n = ((n & 0x7fff) << 16) | struct.unpack_from("<H", data, p)[0]; p += 2
                    value = data[p:p+n*2].decode("utf-16le")
                strings.append(value)
        chunks.append((off, typ, size)); off += size
    if off != len(data): raise ValueError("AXML size mismatch")

    ranges, removed, internet_count = [], [], 0
    for index, (pos, typ, size) in enumerate(chunks):
        if typ != 0x0102: continue
        name_i = struct.unpack_from("<I", data, pos + 20)[0]
        tag = strings[name_i] if name_i < len(strings) else ""
        attr_start, attr_size, attr_count = struct.unpack_from("<HHH", data, pos + 24)
        base = pos + 16 + attr_start
        attrs = {}
        for j in range(attr_count):
            a = base + j * attr_size
            name_idx = struct.unpack_from("<I", data, a + 4)[0]
            raw_idx = struct.unpack_from("<I", data, a + 8)[0]
            vtype, vdata = data[a + 15], struct.unpack_from("<I", data, a + 16)[0]
            aname = strings[name_idx] if name_idx < len(strings) else ""
            value = strings[raw_idx] if raw_idx != 0xffffffff and raw_idx < len(strings) else (
                strings[vdata] if vtype == 3 and vdata < len(strings) else None)
            attrs[aname] = value

        if tag == "uses-permission" and attrs.get("name") == "android.permission.INTERNET":
            internet_count += 1
        if tag == "meta-data" and (attrs.get("name") or "").startswith("BaiduMobAd_"):
            if index + 1 >= len(chunks) or chunks[index + 1][1] != 0x0103:
                raise ValueError("Baidu metadata end element missing")
            end = chunks[index + 1]
            end_name_i = struct.unpack_from("<I", data, end[0] + 20)[0]
            if end_name_i >= len(strings) or strings[end_name_i] != "meta-data":
                raise ValueError("Baidu metadata end element mismatch")
            ranges.append((pos, end[0] + end[2]))
            removed.append(attrs["name"])

    if internet_count < 1:
        raise ValueError("INTERNET permission missing; refusing to build compatibility repair")
    if not ranges:
        raise ValueError("No Baidu analytics metadata found; refusing an unverified patch")
    out, cursor = bytearray(), 0
    for a, b in ranges:
        out.extend(data[cursor:a]); cursor = b
    out.extend(data[cursor:])
    struct.pack_into("<I", out, 4, len(out))
    return bytes(out), len(removed), internet_count

def rebuild(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists(): dst.unlink()
    removed = 0
    internet_count = 0
    route_changed = False
    with zipfile.ZipFile(src, "r") as zin:
        infos = zin.infolist()
        with zipfile.ZipFile(dst, "w", allowZip64=True) as zout:
            zout.comment = zin.comment
            for i, info in enumerate(infos, 1):
                u = info.filename.upper()
                if u == "META-INF/MANIFEST.MF" or (u.startswith("META-INF/") and u.endswith((".SF",".RSA",".DSA",".EC"))):
                    continue
                zi = zipfile.ZipInfo(info.filename, info.date_time)
                zi.compress_type, zi.comment, zi.extra = info.compress_type, info.comment, info.extra
                zi.internal_attr, zi.external_attr, zi.create_system = info.internal_attr, info.external_attr, info.create_system
                zi._compresslevel = 6
                if info.filename == "AndroidManifest.xml":
                    data, count, internet_count = patch_axml(zin.read(info)); removed += count; zout.writestr(zi, data)
                elif info.filename == "assets/ucgamesdk/config/route.json":
                    route = json.loads(zin.read(info).decode("utf-8"))
                    route["route"] = []
                    zout.writestr(zi, json.dumps(route, separators=(",", ":")).encode("utf-8"))
                    route_changed = True
                else:
                    with zin.open(info) as inp, zout.open(zi, "w") as out:
                        shutil.copyfileobj(inp, out, 1024 * 1024)
                if i % 2000 == 0 or i == len(infos): print(f"copied {i}/{len(infos)} entries", flush=True)
    if removed < 1: raise RuntimeError("Baidu analytics metadata removal was not confirmed")
    if internet_count < 1: raise RuntimeError("INTERNET permission was not preserved")
    if not route_changed: raise RuntimeError("UC SDK route config was not found")
    print(f"Preserved INTERNET permission declarations: {internet_count}", flush=True)
    print(f"Removed optional Baidu analytics metadata: {removed}", flush=True)
    print("Cleared UC SDK log-upload route; UC login/payment components remain intact.", flush=True)

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--input", required=True); p.add_argument("--output", required=True)
    a = p.parse_args(); rebuild(pathlib.Path(a.input), pathlib.Path(a.output))
