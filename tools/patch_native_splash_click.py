#!/usr/bin/env python3
"""Repair the native splash-screen tap handler in a previously patched APK."""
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
    if not dex.startswith(b"dex\n"): raise ValueError("classes.dex is not a DEX file")
    u16=lambda o: struct.unpack_from("<H",dex,o)[0]
    u32=lambda o: struct.unpack_from("<I",dex,o)[0]
    sc,so=u32(56),u32(60); tc,to=u32(64),u32(68); pc,po=u32(72),u32(76); mc,mo=u32(88),u32(92)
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
    return strings,types,methods

def method_index(dex,target):
    for i,m in enumerate(dex_tables(dex)[2]):
        if m==target: return i
    raise ValueError("DEX method reference not found: "+repr(target))

def code_offset(dex,target):
    u16=lambda o: struct.unpack_from("<H",dex,o)[0]
    u32=lambda o: struct.unpack_from("<I",dex,o)[0]
    strings,types,_=dex_tables(dex)
    _,_,wanted=target[0],target[1],method_index(dex,target)
    cc,co=u32(96),u32(100)
    for i in range(cc):
        off=co+i*32
        if types[u32(off)]!=target[0]: continue
        pos=u32(off+24)
        if not pos: break
        sf,pos=read_uleb128(dex,pos); inf,pos=read_uleb128(dex,pos)
        dm,pos=read_uleb128(dex,pos); vm,pos=read_uleb128(dex,pos)
        for count in (sf,inf):
            idx=0
            for _ in range(count):
                diff,pos=read_uleb128(dex,pos); _,pos=read_uleb128(dex,pos); idx+=diff
        for count in (dm,vm):
            idx=0
            for _ in range(count):
                diff,pos=read_uleb128(dex,pos); _,pos=read_uleb128(dex,pos); code,pos=read_uleb128(dex,pos); idx+=diff
                if idx==wanted:
                    if not code: raise ValueError("target method has no code")
                    return code
        break
    raise ValueError("encoded method not found: "+repr(target))

CLICK=("Lcom/mojang/minecraftpe/MainActivity$8;","onClick","(Landroid/view/View;)V")
HIDE=("Lcom/mojang/minecraftpe/MainActivity;","hideLogo","()V")
LOADING=("Lcom/mojang/minecraftpe/MainActivity;","showLoadingAni","()V")

def verify_dex(dex):
    off=code_offset(dex,CLICK); base=off+16
    u16=lambda i: struct.unpack_from("<H",dex,base+i*2)[0]
    hide_id=method_index(dex,HIDE)
    if u16(0x8a)!=0x4012 or u16(0xc9)!=hide_id:
        raise ValueError("native splash tap-to-enter patch missing")
    if u16(0xc8)&0xff!=0x6e or u16(0xca)!=4:
        raise ValueError("splash hideLogo invocation malformed")
    if hashlib.sha1(dex[32:]).digest()!=dex[12:32]: raise ValueError("DEX SHA-1 mismatch")
    if zlib.adler32(dex[12:])&0xffffffff!=struct.unpack_from("<I",dex,8)[0]: raise ValueError("DEX Adler-32 mismatch")
    return True

def patch_dex(dex):
    data=bytearray(dex); off=code_offset(bytes(data),CLICK)
    regs,ins,outs,tries=struct.unpack_from("<HHHH",data,off)
    count=struct.unpack_from("<I",data,off+12)[0]
    if regs!=5 or ins!=2 or tries!=0 or count!=204:
        raise ValueError("unexpected MainActivity$8.onClick layout; refusing edit")
    base=off+16; u=lambda i: struct.unpack_from("<H",data,base+i*2)[0]
    hide_id=method_index(bytes(data),HIDE); loading_id=method_index(bytes(data),LOADING)
    if u(0x8a)==0x3012 and u(0xc9)==loading_id:
        if u(0x8b)&0xff!=0x33 or u(0x8c)!=0x40 or u(0xc8)&0xff!=0x6e or u(0xca)!=4:
            raise ValueError("unexpected final splash click branch")
        struct.pack_into("<H",data,base+0x8a*2,0x4012) # recognize _logoStep == 4
        struct.pack_into("<H",data,base+0xc9*2,hide_id) # remove the splash overlay on tap
    elif u(0x8a)==0x4012 and u(0xc9)==hide_id:
        pass
    else:
        raise ValueError("handler is neither stock nor already patched")
    data[12:32]=hashlib.sha1(data[32:]).digest()
    struct.pack_into("<I",data,8,zlib.adler32(data[12:])&0xffffffff)
    result=bytes(data); verify_dex(result); return result

def patch_apk(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst,"w",allowZip64=True) as zout:
        names=zin.namelist()
        if "classes.dex" not in names: raise ValueError("classes.dex missing")
        zout.comment=zin.comment
        for info in zin.infolist():
            up=info.filename.upper()
            if up=="META-INF/MANIFEST.MF" or (up.startswith("META-INF/") and up.endswith((".SF",".RSA",".DSA",".EC"))): continue
            zi=zipfile.ZipInfo(info.filename,info.date_time)
            zi.compress_type=info.compress_type; zi.comment=info.comment; zi.extra=info.extra
            zi.internal_attr=info.internal_attr; zi.external_attr=info.external_attr; zi.create_system=info.create_system
            payload=zin.read(info.filename)
            if info.filename=="classes.dex": payload=patch_dex(payload)
            zout.writestr(zi,payload,compress_type=info.compress_type)
    with zipfile.ZipFile(dst) as chk:
        bad=chk.testzip()
        if bad: raise ValueError("corrupt APK entry: "+bad)
        verify_dex(chk.read("classes.dex"))
    sha=hashlib.sha256(dst.read_bytes()).hexdigest()
    print("NATIVE_SPLASH_STEP4_CLICK=hideLogo")
    print("ZIP_INTEGRITY=ok")
    print("APK_SIZE="+str(dst.stat().st_size))
    print("APK_SHA256="+sha)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--input",required=True); p.add_argument("--output",required=True)
    a=p.parse_args(); patch_apk(pathlib.Path(a.input),pathlib.Path(a.output))
