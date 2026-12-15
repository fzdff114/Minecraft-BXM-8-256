#!/usr/bin/env python3
import argparse, hashlib, io, json, pathlib, shutil, struct, zipfile, zlib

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
    # No matching analytics metadata is valid during post-build verification.
    out, cursor = bytearray(), 0
    for a, b in ranges:
        out.extend(data[cursor:a]); cursor = b
    out.extend(data[cursor:])
    struct.pack_into("<I", out, 4, len(out))
    return bytes(out), len(removed), internet_count


def read_uleb128(data, offset):
    value, shift = 0, 0
    while True:
        if offset >= len(data):
            raise ValueError("truncated DEX ULEB128")
        byte = data[offset]; offset += 1
        value |= (byte & 0x7f) << shift
        if not (byte & 0x80):
            return value, offset
        shift += 7
        if shift > 35:
            raise ValueError("invalid DEX ULEB128")


def find_dex_method_code(dex, target):
    if dex[:4] != b"dex\n":
        raise ValueError("UC loader classes.dex is not DEX")
    u32 = lambda o: struct.unpack_from("<I", dex, o)[0]
    u16 = lambda o: struct.unpack_from("<H", dex, o)[0]
    string_count, string_off = u32(56), u32(60)
    type_count, type_off = u32(64), u32(68)
    proto_count, proto_off = u32(72), u32(76)
    method_count, method_off = u32(88), u32(92)
    class_count, class_off = u32(96), u32(100)

    strings = []
    for i in range(string_count):
        off = u32(string_off + i * 4)
        _, pos = read_uleb128(dex, off)
        end = dex.find(b"\0", pos)
        if end < 0:
            raise ValueError("unterminated DEX string")
        strings.append(dex[pos:end].decode("utf-8", "replace"))
    types = [strings[u32(type_off + i * 4)] for i in range(type_count)]

    protos = []
    for i in range(proto_count):
        off = proto_off + i * 12
        return_type, params_off = u32(off + 4), u32(off + 8)
        params = []
        if params_off:
            count = u32(params_off)
            params = [types[u16(params_off + 4 + j * 2)] for j in range(count)]
        protos.append("(" + "".join(params) + ")" + types[return_type])

    methods = []
    for i in range(method_count):
        off = method_off + i * 8
        methods.append((types[u16(off)], strings[u32(off + 4)], protos[u16(off + 2)]))

    for i in range(class_count):
        off = class_off + i * 32
        class_desc = types[u32(off)]
        if class_desc != target[0]:
            continue
        data_off = u32(off + 24)
        if not data_off:
            continue
        pos = data_off
        static_fields, pos = read_uleb128(dex, pos)
        instance_fields, pos = read_uleb128(dex, pos)
        direct_methods, pos = read_uleb128(dex, pos)
        virtual_methods, pos = read_uleb128(dex, pos)
        for count in (static_fields, instance_fields):
            field_index = 0
            for _ in range(count):
                diff, pos = read_uleb128(dex, pos)
                _, pos = read_uleb128(dex, pos)
                field_index += diff
        for count in (direct_methods, virtual_methods):
            method_index = 0
            for _ in range(count):
                diff, pos = read_uleb128(dex, pos)
                _, pos = read_uleb128(dex, pos)
                code_off, pos = read_uleb128(dex, pos)
                method_index += diff
                if methods[method_index] == target:
                    if not code_off:
                        raise ValueError("UC floater method has no DEX code")
                    return code_off
    raise ValueError("UC floater target method not found: " + repr(target))


def patch_uc_loader_dex(dex):
    data = bytearray(dex)
    targets = [
        ("Lcn/uc/gamesdk/lib/ui/view/floater/FloatWindowView;", "onEnterHome", "()V"),
        ("Lcn/uc/gamesdk/lib/ui/view/floater/FloatWindowView;", "showOnTopActivity",
         "(Landroid/view/WindowManager$LayoutParams;)Z"),
    ]
    for target in targets:
        code_off = find_dex_method_code(bytes(data), target)
        registers, ins, outs, tries = struct.unpack_from("<HHHH", data, code_off)
        insns_size = struct.unpack_from("<I", data, code_off + 12)[0]
        insns_off = code_off + 16
        if tries != 0:
            raise ValueError("unexpected try/catch layout in UC floater method")
        if target[1] == "onEnterHome":
            if registers < 1 or ins < 1 or insns_size != 4:
                raise ValueError("unexpected UC floater onEnterHome code layout")
            units = [0x000e, 0x0000, 0x0000, 0x0000]  # return-void; no-op tail
        else:
            if registers < 1 or ins < 2 or insns_size != 10:
                raise ValueError("unexpected UC floater showOnTopActivity code layout")
            units = [0x0012, 0x000f] + [0x0000] * 8  # return false; no-op tail
        for index, unit in enumerate(units):
            struct.pack_into("<H", data, insns_off + index * 2, unit)
        struct.pack_into("<I", data, code_off + 8, 0)  # drop stale debug line table

    # Recalculate the DEX SHA-1 signature and Adler-32 checksum.
    data[12:32] = hashlib.sha1(data[32:]).digest()
    struct.pack_into("<I", data, 8, zlib.adler32(data[12:]) & 0xffffffff)
    patched = bytes(data)

    # Verify both methods now suppress the floating window.
    for target in targets:
        code_off = find_dex_method_code(patched, target)
        size = struct.unpack_from("<I", patched, code_off + 12)[0]
        off = code_off + 16
        actual = [struct.unpack_from("<H", patched, off + j * 2)[0] for j in range(size)]
        expected = [0x000e, 0, 0, 0] if target[1] == "onEnterHome" else [0x0012, 0x000f] + [0] * 8
        if actual != expected:
            raise ValueError("UC floater DEX patch verification failed")
    if hashlib.sha1(patched[32:]).digest() != patched[12:32]:
        raise ValueError("UC loader DEX SHA-1 verification failed")
    if zlib.adler32(patched[12:]) & 0xffffffff != struct.unpack_from("<I", patched, 8)[0]:
        raise ValueError("UC loader DEX Adler-32 verification failed")
    return patched



def verify_uc_loader_apk(apk_bytes):
    with zipfile.ZipFile(io.BytesIO(apk_bytes), "r") as inner:
        bad = inner.testzip()
        if bad:
            raise ValueError("embedded UC loader APK has corrupt entry: " + bad)
        dex = inner.read("classes.dex")
    targets = [
        ("Lcn/uc/gamesdk/lib/ui/view/floater/FloatWindowView;", "onEnterHome", "()V"),
        ("Lcn/uc/gamesdk/lib/ui/view/floater/FloatWindowView;", "showOnTopActivity",
         "(Landroid/view/WindowManager$LayoutParams;)Z"),
    ]
    expected_by_name = {
        "onEnterHome": [0x000e, 0, 0, 0],
        "showOnTopActivity": [0x0012, 0x000f] + [0] * 8,
    }
    for target in targets:
        code_off = find_dex_method_code(dex, target)
        size = struct.unpack_from("<I", dex, code_off + 12)[0]
        insns_off = code_off + 16
        actual = [struct.unpack_from("<H", dex, insns_off + j * 2)[0] for j in range(size)]
        expected = expected_by_name[target[1]]
        if actual != expected:
            raise ValueError("UC float-window method is not disabled: " + target[1])
    if hashlib.sha1(dex[32:]).digest() != dex[12:32]:
        raise ValueError("UC loader DEX SHA-1 signature mismatch")
    if zlib.adler32(dex[12:]) & 0xffffffff != struct.unpack_from("<I", dex, 8)[0]:
        raise ValueError("UC loader DEX Adler-32 checksum mismatch")
    return True



def patch_rn_login_version_gate(bundle):
    if not bundle.startswith(b"var __DEV__"):
        raise ValueError("unexpected React Native bundle header")
    text = bundle.decode("utf-8")
    starts = [m.start() for m in re.finditer(r"__d\\(", text)]
    target_start = None
    target_end = None
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(text)
        segment = text[start:end]
        if re.search(r",\\s*924\\s*,\\s*\\[", segment[-500:]):
            if target_start is not None:
                raise ValueError("duplicate React Native login failure module 924")
            target_start, target_end = start, end
    if target_start is None:
        raise ValueError("React Native login failure module 924 was not found")

    segment = text[target_start:target_end]
    marker = (
        "case 25:if(this.setState({enableOffLine:o}),"
        "e!==E.default.REQ_SERVER_LIST||!o||-1===t){i.next=28;break}"
    )
    insert = (
        "case 25:"
        "var versionGateText=[r,a,n&&typeof n==='object'?JSON.stringify(n):n].join(' ');"
        "if(/\\u5ba2\\u6237\\u7aef\\u7248\\u672c\\u8fc7\\u4f4e|\\u8bf7\\u5347\\u7ea7\\u5ba2\\u6237\\u7aef/.test(versionGateText)){"
        "this.setState({enableOffLine:!0});"
        "L();"
        "(0,T.resetRouter)({routeName:'Home'});"
        "return i.abrupt('return')"
        "}"
        "if(this.setState({enableOffLine:o}),"
        "e!==E.default.REQ_SERVER_LIST||!o||-1===t){i.next=28;break}"
    )
    if segment.count(marker) != 1:
        raise ValueError("login version-gate insertion point is not unique")
    segment = segment.replace(marker, insert, 1)
    required = [
        "var versionGateText=[r,a,n&&typeof n==='object'?JSON.stringify(n):n].join(' ')",
        "L();",
        "(0,T.resetRouter)({routeName:'Home'});",
        r"/\\u5ba2\\u6237\\u7aef\\u7248\\u672c\\u8fc7\\u4f4e|\\u8bf7\\u5347\\u7ea7\\u5ba2\\u6237\\u7aef/",
    ]
    if not all(part in segment for part in required):
        raise ValueError("React Native offline fallback patch did not verify")
    patched = (text[:target_start] + segment + text[target_end:]).encode("utf-8")

    # Parse module 924 again and check that the specific fallback occurs once.
    check = patched.decode("utf-8")
    positions = [m.start() for m in re.finditer(r"__d\\(", check)]
    matches = 0
    for index, start in enumerate(positions):
        end = positions[index + 1] if index + 1 < len(positions) else len(check)
        segment = check[start:end]
        if re.search(r",\\s*924\\s*,\\s*\\[", segment[-500:]):
            matches += segment.count("var versionGateText=")
    if matches != 1:
        raise ValueError("React Native offline fallback verification failed")
    print("Patched RN login failure: client-version rejection now enters the existing offline Home route.", flush=True)
    return patched


def verify_rn_login_version_gate(bundle):
    text = bundle.decode("utf-8")
    positions = [m.start() for m in re.finditer(r"__d\\(", text)]
    found = 0
    for index, start in enumerate(positions):
        end = positions[index + 1] if index + 1 < len(positions) else len(text)
        segment = text[start:end]
        if re.search(r",\\s*924\\s*,\\s*\\[", segment[-500:]):
            found += segment.count("var versionGateText=")
            if "L();" not in segment or "(0,T.resetRouter)({routeName:'Home'});" not in segment:
                raise ValueError("offline fallback route is incomplete")
    if found != 1:
        raise ValueError("React Native startup version fallback is missing or duplicated")
    return True


def patch_uc_loader_apk(apk_bytes):
    source = zipfile.ZipFile(io.BytesIO(apk_bytes), "r")
    if "classes.dex" not in source.namelist():
        raise ValueError("UC loader APK classes.dex is missing")
    patched_dex = patch_uc_loader_dex(source.read("classes.dex"))
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", allowZip64=True) as destination:
        destination.comment = source.comment
        for info in source.infolist():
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
            payload = patched_dex if info.filename == "classes.dex" else source.read(info.filename)
            destination.writestr(zi, payload, compress_type=info.compress_type)
    result = output.getvalue()
    with zipfile.ZipFile(io.BytesIO(result), "r") as check:
        bad = check.testzip()
        if bad:
            raise ValueError("patched UC loader APK has corrupt entry: " + bad)
    print("Disabled UC float-window lifecycle and display methods in the embedded loader.", flush=True)
    print("Removed stale embedded-loader APK signing files; outer APK will be re-signed.", flush=True)
    return result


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
                elif info.filename == "assets/ucgamesdk/modules/cn.uc.gamesdk.loader.apk":
                    zout.writestr(zi, patch_uc_loader_apk(zin.read(info)))
                elif info.filename == "assets/rn/index.bundle":
                    zout.writestr(zi, patch_rn_login_version_gate(zin.read(info)))
                else:
                    with zin.open(info) as inp, zout.open(zi, "w") as out:
                        shutil.copyfileobj(inp, out, 1024 * 1024)
                if i % 2000 == 0 or i == len(infos): print(f"copied {i}/{len(infos)} entries", flush=True)
    if removed < 1: raise RuntimeError("Baidu analytics metadata removal was not confirmed")
    if internet_count < 1: raise RuntimeError("INTERNET permission was not preserved")
    if not route_changed: raise RuntimeError("UC SDK route config was not found")
    print(f"Preserved INTERNET permission declarations: {internet_count}", flush=True)
    print(f"Removed optional Baidu analytics metadata: {removed}", flush=True)
    print("Cleared UC SDK log-upload route.", flush=True)
    print("UC floating ball disabled by patching FloatWindowView.showOnTopActivity and onEnterHome.", flush=True)
    print("React Native client-version startup rejection now falls back to the existing offline Home route.", flush=True)
    print("UC SDK account/payment classes remain present; authorization flows are not bypassed.", flush=True)

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--input", required=True); p.add_argument("--output", required=True)
    a = p.parse_args(); rebuild(pathlib.Path(a.input), pathlib.Path(a.output))
