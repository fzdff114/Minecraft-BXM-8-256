#!/usr/bin/env python3
"""Restore the original native splash-screen click transition in a V4 APK."""
import argparse, hashlib, pathlib, struct, zipfile, zlib

def read_uleb128(data, offset):
    value = shift = 0
    while True:
        if offset >= len(data): raise ValueError("truncated DEX ULEB128")
        byte = data[offset]; offset += 1
        value |= (byte & 0x7f) << shift
        if not byte & 0x80: return value, offset
        shift += 7
        if shift > 35: raise ValueError("invalid DEX ULEB128")

def dex_tables(dex):
    if not dex.startswith(b"dex\n"): raise ValueError("classes.dex is not DEX")
    u16=lambda o: struct.unpack_from("<H",dex,o)[0]
    u32=lambda o: struct.unpack_from("<I",dex,o)[0]
    sc,so=u32(56),u32(60); tc,to=u32(64),u32(68)
    pc,po=u32(72),u32(76); mc,mo=u32(88),u32(92)
    strings=[]
    for i in range(sc):
        off=u32(so+i*4); _,pos=read_uleb128(dex,off); end=dex.find(b"\0",pos)
        if end<0: raise ValueError("unterminated DEX string")
        strings.append(dex[pos:end].decode("utf-8","replace"))
    types=[strings[u32(to+i*4)] for i in range(tc)]
    protos=[]
    for i in range(pc):
        off=po+i*12; ret,params=u32(off+4),u32(off+8); args=[]
        if params:
            count=u32(params); args=[types[u16(params+4+j*2)] for j in range(count)]
        protos.append("("+ "".join(args)+")"+types[ret])
    methods=[]
    for i in range(mc):
        off=mo+i*8; methods.append((types[u16(off)],strings[u32(off+4)],protos[u16(off+2)]))
    return types,methods

def method_index(dex,target):
    methods=dex_tables(dex)[1]
    try: return methods.index(target)
    except ValueError: raise ValueError("DEX method missing: "+repr(target))

def code_offset(dex,target):
    u16=lambda o: struct.unpack_from("<H",dex,o)[0]
    u32=lambda o: struct.unpack_from("<I",dex,o)[0]
    types,_=dex_tables(dex); wanted=method_index(dex,target)
    class_count,class_off=u32(96),u32(100)
    for i in range(class_count):
        off=class_off+i*32
        if types[u32(off)] != target[0]: continue
        pos=u32(off+24)
        if not pos: break
        static_fields,pos=read_uleb128(dex,pos); instance_fields,pos=read_uleb128(dex,pos)
        direct_methods,pos=read_uleb128(dex,pos); virtual_methods,pos=read_uleb128(dex,pos)
        for count in (static_fields,instance_fields):
            idx=0
            for _ in range(count):
                diff,pos=read_uleb128(dex,pos); _,pos=read_uleb128(dex,pos); idx+=diff
        for count in (direct_methods,virtual_methods):
            idx=0
            for _ in range(count):
                diff,pos=read_uleb128(dex,pos); _,pos=read_uleb128(dex,pos)
                code,pos=read_uleb128(dex,pos); idx+=diff
                if idx==wanted:
                    if not code: raise ValueError("splash handler has no code")
                    return code
        break
    raise ValueError("splash handler code item missing")

CLICK=("Lcom/mojang/minecraftpe/MainActivity$8;","onClick","(Landroid/view/View;)V")
LOADING=("Lcom/mojang/minecraftpe/MainActivity;","showLoadingAni","()V")

def verify_dex(dex):
    off=code_offset(dex,CLICK); base=off+16
    u16=lambda i: struct.unpack_from("<H",dex,base+i*2)[0]
    loading_id=method_index(dex,LOADING)
    regs,ins,outs,tries=struct.unpack_from("<HHHH",dex,off)
    count=struct.unpack_from("<I",dex,off+12)[0]
    if (regs,ins,tries,count)!=(5,2,0,204):
        raise ValueError("unexpected native splash handler layout")
    if u16(0x8a)!=0x3012 or u16(0x8b)!=0x0433 or u16(0x8c)!=0x0040:
        raise ValueError("original splash state-3 gate not restored")
    if u16(0xc8)&0xff != 0x6e or u16(0xc9)!=loading_id or u16(0xca)!=4:
        raise ValueError("original showLoadingAni call not restored")
    if hashlib.sha1(dex[32:]).digest()!=dex[12:32]: raise ValueError("DEX SHA-1 mismatch")
    if zlib.adler32(dex[12:])&0xffffffff != struct.unpack_from("<I",dex,8)[0]:
        raise ValueError("DEX Adler-32 mismatch")
    return True

def patch_dex(dex):
    data=bytearray(dex); off=code_offset(bytes(data),CLICK); base=off+16
    regs,ins,outs,tries=struct.unpack_from("<HHHH",data,off)
    count=struct.unpack_from("<I",data,off+12)[0]
    if (regs,ins,tries,count)!=(5,2,0,204):
        raise ValueError("unexpected native splash handler layout; refusing patch")
    loading_id=method_index(bytes(data),LOADING)
    u16=lambda i: struct.unpack_from("<H",data,base+i*2)[0]
    # Only accept the known V4 state-4/hideLogo form or an already-restored form.
    if u16(0x8a)==0x4012 and u16(0x8b)==0x0433 and u16(0x8c)==0x0040:
        struct.pack_into("<H",data,base+0x8a*2,0x3012)
        struct.pack_into("<H",data,base+0xc9*2,loading_id)
    elif u16(0x8a)==0x3012 and u16(0xc9)==loading_id:
        pass
    else:
        raise ValueError("splash handler does not match expected V4 or restored pattern")
    data[12:32]=hashlib.sha1(data[32:]).digest()
    struct.pack_into("<I",data,8,zlib.adler32(data[12:])&0xffffffff)
    result=bytes(data); verify_dex(result); return result

def patch_apk(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(src,"r") as zin, zipfile.ZipFile(dst,"w",allowZip64=True) as zout:
        if "classes.dex" not in zin.namelist(): raise ValueError("classes.dex missing")
        zout.comment=zin.comment
        for info in zin.infolist():
            upper=info.filename.upper()
            if upper=="META-INF/MANIFEST.MF" or (upper.startswith("META-INF/") and upper.endswith((".SF",".RSA",".DSA",".EC"))):
                continue
            zi=zipfile.ZipInfo(info.filename,info.date_time)
            zi.compress_type=info.compress_type; zi.comment=info.comment; zi.extra=info.extra
            zi.internal_attr=info.internal_attr; zi.external_attr=info.external_attr; zi.create_system=info.create_system
            payload=zin.read(info.filename)
            if info.filename=="classes.dex": payload=patch_dex(payload)
            zout.writestr(zi,payload,compress_type=info.compress_type)
    with zipfile.ZipFile(dst,"r") as chk:
        bad=chk.testzip()
        if bad: raise ValueError("corrupt APK entry: "+bad)
        verify_dex(chk.read("classes.dex"))
    data=dst.read_bytes()
    print("NATIVE_SPLASH_CLICK=original_step3_to_showLoadingAni")
    print("ZIP_INTEGRITY=ok")
    print("APK_SIZE="+str(len(data)))
    print("APK_SHA256="+hashlib.sha256(data).hexdigest())

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--input",required=True); p.add_argument("--output",required=True)
    a=p.parse_args(); patch_apk(pathlib.Path(a.input),pathlib.Path(a.output))
