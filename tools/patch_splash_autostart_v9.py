#!/usr/bin/env python3
"""V9: make the native splash action deterministic and start loading without a stage gate."""
import argparse, hashlib, pathlib, shutil, struct, zipfile, zlib, json, io
from restore_native_splash_click import (
    dex_tables, method_index, code_offset, read_uleb128
)

CLICK = ("Lcom/mojang/minecraftpe/MainActivity$8;", "onClick", "(Landroid/view/View;)V")
SHOWLOGO = ("Lcom/mojang/minecraftpe/MainActivity;", "showlogoview", "()V")
ACCESSOR = ("Lcom/mojang/minecraftpe/MainActivity;", "access$702", "(I)I")
LOADING = ("Lcom/mojang/minecraftpe/MainActivity;", "showLoadingAni", "()V")
OUTER_FIELD = (
    "Lcom/mojang/minecraftpe/MainActivity$8;",
    "Lcom/mojang/minecraftpe/MainActivity;",
    "this$0",
)
SET_CLICK = ("Landroid/widget/ImageView;", "setOnClickListener",
             "(Landroid/view/View$OnClickListener;)V")

def field_index(dex, target):
    u16=lambda o: struct.unpack_from("<H",dex,o)[0]
    u32=lambda o: struct.unpack_from("<I",dex,o)[0]
    sc,so=u32(56),u32(60)
    strings=[]
    for i in range(sc):
        off=u32(so+i*4); _,p=read_uleb128(dex,off); end=dex.find(b"\\0",p)
        strings.append(dex[p:end].decode("utf-8","replace"))
    types=[strings[u32(u32(68)+i*4)] for i in range(u32(64))]
    count,off=u32(80),u32(84)
    for i in range(count):
        q=off+i*8
        item=(types[u16(q)],types[u16(q+2)],strings[u32(q+4)])
        if item==target: return i
    raise ValueError("DEX field missing: "+repr(target))

def method_invokes(dex, target):
    """Return all method IDs referenced by invoke instructions in one code item."""
    off=code_offset(dex,target)
    n=struct.unpack_from("<I",dex,off+12)[0]
    units=struct.unpack_from("<%dH"%(n),dex,off+16)
    sizes={0x00:1,0x01:1,0x02:2,0x03:3,0x04:1,0x05:2,0x06:3,0x07:1,0x08:2,0x09:3,
           0x0a:1,0x0b:1,0x0c:1,0x0d:1,0x0e:1,0x0f:1,0x10:1,0x11:1,0x12:1,0x13:2,
           0x14:3,0x15:2,0x16:2,0x17:3,0x18:5,0x19:2,0x1a:2,0x1b:3,0x1c:2,0x1d:1,
           0x1e:1,0x1f:2,0x20:2,0x21:1,0x22:2,0x23:2,0x24:3,0x25:3,0x26:3,0x27:1,
           0x28:1,0x29:2,0x2a:3,0x2b:3,0x2c:3}
    for op in range(0x2d,0x3e): sizes[op]=2
    for op in range(0x44,0x6e): sizes[op]=2
    for op in list(range(0x6e,0x73))+list(range(0x74,0x79)): sizes[op]=3
    for op in range(0x7b,0x90): sizes[op]=1
    for op in range(0x90,0xb0): sizes[op]=2
    for op in range(0xb0,0xd0): sizes[op]=1
    for op in range(0xd0,0xe3): sizes[op]=2
    for op in range(0xfa,0xfe): sizes[op]=4
    for op in (0xfe,0xff): sizes[op]=2
    found=[]; pc=0
    while pc<n:
        w=units[pc]; op=w&0xff; size=sizes.get(op,1)
        if op in (0x6e,0x6f,0x70,0x71,0x72,0x74,0x75,0x76,0x77,0x78):
            found.append(units[pc+1])
        pc += size
    return found

def verify_dex(dex):
    off=code_offset(dex,CLICK)
    regs,ins,outs,tries=struct.unpack_from("<HHHH",dex,off)
    n=struct.unpack_from("<I",dex,off+12)[0]
    if (regs,ins,outs,tries,n)!=(5,2,4,0,204):
        raise ValueError("unexpected native splash click method layout")
    base=off+16
    words=struct.unpack_from("<10H",dex,base)
    acc=method_index(dex,ACCESSOR)
    load=method_index(dex,LOADING)
    outer=field_index(dex,OUTER_FIELD)
    expected=(0x4012,0x1071,acc,0x0000,0x3054,outer,0x106e,load,0x0000,0x000e)
    if words!=expected:
        raise ValueError("native splash click handler is not unconditional")
    if hashlib.sha1(dex[32:]).digest()!=dex[12:32]:
        raise ValueError("DEX SHA-1 mismatch")
    if zlib.adler32(dex[12:])&0xffffffff != struct.unpack_from("<I",dex,8)[0]:
        raise ValueError("DEX Adler-32 mismatch")
    # Keep the original full-screen ImageView click listener attached.
    inv=method_invokes(dex,SHOWLOGO)
    if method_index(dex,SET_CLICK) not in inv:
        raise ValueError("splash ImageView OnClickListener binding is missing")
    return True

def patch_dex(dex):
    if hashlib.sha1(dex[32:]).digest()!=dex[12:32]:
        raise ValueError("input DEX SHA-1 mismatch")
    if zlib.adler32(dex[12:])&0xffffffff != struct.unpack_from("<I",dex,8)[0]:
        raise ValueError("input DEX Adler-32 mismatch")
    try:
        verify_dex(dex)
        return dex
    except ValueError:
        pass
    data=bytearray(dex)
    off=code_offset(bytes(data),CLICK)
    regs,ins,outs,tries=struct.unpack_from("<HHHH",data,off)
    n=struct.unpack_from("<I",data,off+12)[0]
    if (regs,ins,outs,tries,n)!=(5,2,4,0,204):
        raise ValueError("unexpected native splash click method layout; refusing patch")
    acc=method_index(bytes(data),ACCESSOR)
    load=method_index(bytes(data),LOADING)
    outer=field_index(bytes(data),OUTER_FIELD)
    words=(0x4012,0x1071,acc,0x0000,0x3054,outer,0x106e,load,0x0000,0x000e)
    base=off+16
    for i,w in enumerate(words):
        struct.pack_into("<H",data,base+i*2,w)
    for i in range(len(words),n):
        struct.pack_into("<H",data,base+i*2,0)
    # The old line map no longer matches the replaced method body.
    struct.pack_into("<I",data,off+8,0)
    data[12:32]=hashlib.sha1(data[32:]).digest()
    struct.pack_into("<I",data,8,zlib.adler32(data[12:])&0xffffffff)
    result=bytes(data)
    verify_dex(result)
    return result

def rebuild(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(src,"r") as zin, zipfile.ZipFile(dst,"w",allowZip64=True) as zout:
        if "classes.dex" not in zin.namelist(): raise ValueError("classes.dex missing")
        zout.comment=zin.comment
        for info in zin.infolist():
            upper=info.filename.upper()
            if upper=="META-INF/MANIFEST.MF" or (upper.startswith("META-INF/") and upper.endswith((".SF",".RSA",".DSA",".EC"))):
                continue
            zi=zipfile.ZipInfo(info.filename,info.date_time)
            zi.compress_type=info.compress_type;zi.comment=info.comment;zi.extra=info.extra
            zi.internal_attr=info.internal_attr;zi.external_attr=info.external_attr;zi.create_system=info.create_system
            payload=patch_dex(zin.read(info.filename)) if info.filename=="classes.dex" else zin.read(info.filename)
            zout.writestr(zi,payload,compress_type=info.compress_type)
    with zipfile.ZipFile(dst,"r") as check:
        bad=check.testzip()
        if bad: raise ValueError("corrupt APK entry: "+bad)
        verify_dex(check.read("classes.dex"))
    digest=hashlib.sha256(dst.read_bytes()).hexdigest()
    print("SPLASH_CLICK=unconditional_step4_then_showLoadingAni")
    print("SPLASH_CLICK_LISTENER=retained")
    print("APK_ZIP_INTEGRITY=ok")
    print("APK_SIZE="+str(dst.stat().st_size))
    print("APK_SHA256="+digest)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--input",required=True);p.add_argument("--output",required=True)
    a=p.parse_args();rebuild(pathlib.Path(a.input),pathlib.Path(a.output))
