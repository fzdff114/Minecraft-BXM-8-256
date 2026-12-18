#!/usr/bin/env python3
"""V12: correct the invoke-static argument-word count in the splash click handler."""
from __future__ import annotations
import argparse, hashlib, pathlib, shutil, struct, zipfile, zlib

LIB_PATH="lib/armeabi-v7a/libminecraftpe.so"
CLICK=("Lcom/mojang/minecraftpe/MainActivity$8;","onClick","(Landroid/view/View;)V")
SET_STEP=("Lcom/mojang/minecraftpe/MainActivity;","access$702","(I)I")
GET_INSTANCE=("Lcom/mojang/minecraftpe/MainActivity;","getInstance","()Lcom/mojang/minecraftpe/MainActivity;")
SHOW_LOADING=("Lcom/mojang/minecraftpe/MainActivity;","showLoadingAni","()V")
V11_INVOKE_STATIC_ONE_ARG=0x0171
V12_INVOKE_STATIC_ONE_ARG=0x1071

def parse_dex(dex):
    if not dex.startswith(b"dex\n"): raise ValueError("not a DEX file")
    u16=lambda o:struct.unpack_from("<H",dex,o)[0]
    u32=lambda o:struct.unpack_from("<I",dex,o)[0]
    def ul(p):
        v=s=0
        while True:
            if p>=len(dex):raise ValueError("truncated ULEB128")
            b=dex[p];p+=1;v|=(b&0x7f)<<s
            if not b&0x80:return v,p
            s+=7
            if s>35:raise ValueError("invalid ULEB128")
    sc,so=u32(56),u32(60);tc,to=u32(64),u32(68)
    pc,po=u32(72),u32(76);mc,mo=u32(88),u32(92)
    cc,co=u32(96),u32(100)
    strings=[]
    for i in range(sc):
        off=u32(so+4*i);_,p=ul(off);end=dex.find(b"\0",p)
        if end<0:raise ValueError("unterminated DEX string")
        strings.append(dex[p:end].decode("utf-8","replace"))
    types=[strings[u32(to+4*i)] for i in range(tc)]
    protos=[]
    for i in range(pc):
        off=po+12*i;ret=u32(off+4);params=u32(off+8);args=[]
        if params:
            args=[types[u16(params+4+j*2)] for j in range(u32(params))]
        protos.append("("+ "".join(args)+")"+types[ret])
    methods=[]
    for i in range(mc):
        off=mo+8*i
        methods.append((types[u16(off)],strings[u32(off+4)],protos[u16(off+2)]))
    class_methods={}
    for i in range(cc):
        off=co+32*i;cl=types[u32(off)];p=u32(off+24)
        if not p:continue
        sf,p=ul(p);inf,p=ul(p);dm,p=ul(p);vm,p=ul(p)
        for count in (sf,inf):
            idx=0
            for _ in range(count):
                d,p=ul(p);_,p=ul(p);idx+=d
        for count in (dm,vm):
            idx=0
            for _ in range(count):
                d,p=ul(p);flags,p=ul(p);code,p=ul(p);idx+=d
                class_methods[(cl,idx)]=(flags,code)
    return methods,class_methods

def mid(methods,target):
    try:return methods.index(target)
    except ValueError:raise ValueError("method missing: "+repr(target))

def info(dex,target):
    methods,cm=parse_dex(dex);idx=mid(methods,target)
    try:flags,code=cm[(target[0],idx)]
    except KeyError:raise ValueError("class_data missing for "+repr(target))
    return methods,flags,code

def verify_dex(dex, require_fixed=True):
    if hashlib.sha1(dex[32:]).digest()!=dex[12:32]:raise ValueError("DEX SHA-1 checksum mismatch")
    if zlib.adler32(dex[12:])&0xffffffff!=struct.unpack_from("<I",dex,8)[0]:raise ValueError("DEX Adler-32 checksum mismatch")
    methods,flags,code=info(dex,CLICK)
    if code==0:raise ValueError("onClick has no code")
    regs,ins,outs,tries=struct.unpack_from("<HHHH",dex,code)
    count=struct.unpack_from("<I",dex,code+12)[0]
    if (regs,ins,tries,count)!=(5,2,0,204) or outs<1:
        raise ValueError(f"unexpected onClick code header {(regs,ins,outs,tries,count)}")
    sidx=mid(methods,SET_STEP);gidx=mid(methods,GET_INSTANCE);lidx=mid(methods,SHOW_LOADING)
    sflags,_=info(dex,SET_STEP)[1:]
    gflags,_=info(dex,GET_INSTANCE)[1:]
    lflags,_=info(dex,SHOW_LOADING)[1:]
    if not sflags&0x8 or not gflags&0x8 or lflags&0x8:
        raise ValueError("unexpected static/instance method access flags")
    # The method prototype requires one 32-bit argument; 35c A must equal one.
    w=struct.unpack_from("<12H",dex,code+16)
    expected=(0x4112, V12_INVOKE_STATIC_ONE_ARG, sidx, 0x0001,
              0x0071, gidx, 0x0000, 0x000c,
              0x106e, lidx, 0x0000, 0x000e)
    if tuple(w)!=expected:
        raise ValueError("splash click instruction sequence or invoke argument count is incorrect")
    invoke_word=w[1]
    arg_words=(invoke_word>>12)&0xf
    reg_c=w[3]&0xf
    if arg_words!=1 or reg_c!=1:
        raise ValueError(f"invoke-static arguments invalid: count={arg_words}, C=v{reg_c}")
    if outs<arg_words:raise ValueError("outs_size too small for invoke-static")
    print("SPLASH_CLICK_INVOKE_STATIC_ARG_WORDS=1")
    print("SPLASH_CLICK_INVOKE_STATIC_REGISTER=v1")
    print("SPLASH_CLICK_STEP4_AND_SHOW_LOADING=verified")
    print("DEX_SHA1_ADLER32=ok")

def patch_dex(dex):
    methods,flags,code=info(dex,CLICK)
    if code==0:raise ValueError("onClick has no code")
    if methods[mid(methods,SET_STEP)]!=SET_STEP:
        raise ValueError("unexpected set-logo-step target")
    # Exact expected V11 signature: only the argument-count nibble is wrong.
    pos=code+16+2
    current=struct.unpack_from("<H",dex,pos)[0]
    if current==V12_INVOKE_STATIC_ONE_ARG:
        verify_dex(dex)
        return dex
    if current!=V11_INVOKE_STATIC_ONE_ARG:
        raise ValueError(f"unexpected V11 invoke-static opcode {current:#06x}")
    out=bytearray(dex)
    struct.pack_into("<H",out,pos,V12_INVOKE_STATIC_ONE_ARG)
    out[12:32]=hashlib.sha1(out[32:]).digest()
    struct.pack_into("<I",out,8,zlib.adler32(out[12:])&0xffffffff)
    result=bytes(out)
    verify_dex(result)
    return result

def rebuild(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(src,"r") as zin,zipfile.ZipFile(dst,"w",allowZip64=True) as zout:
        names=set(zin.namelist())
        for n in ("classes.dex","AndroidManifest.xml","assets/rn/index.bundle",LIB_PATH):
            if n not in names:raise ValueError("missing APK entry "+n)
        zout.comment=zin.comment
        for info0 in zin.infolist():
            up=info0.filename.upper()
            if up=="META-INF/MANIFEST.MF" or (up.startswith("META-INF/") and up.endswith((".SF",".RSA",".DSA",".EC"))):continue
            zi=zipfile.ZipInfo(info0.filename,info0.date_time)
            zi.compress_type=info0.compress_type;zi.comment=info0.comment;zi.extra=info0.extra
            zi.internal_attr=info0.internal_attr;zi.external_attr=info0.external_attr;zi.create_system=info0.create_system
            if info0.filename=="classes.dex":
                payload=patch_dex(zin.read(info0));zout.writestr(zi,payload,compress_type=info0.compress_type)
            else:
                with zin.open(info0) as inp,zout.open(zi,"w") as out:shutil.copyfileobj(inp,out,1024*1024)
    with zipfile.ZipFile(dst,"r") as z:
        bad=z.testzip()
        if bad:raise ValueError("corrupt APK entry "+bad)
        verify_dex(z.read("classes.dex"))
        rn=z.read("assets/rn/index.bundle")
        for marker in (b"InitOfflinePlayer",b"setNickName",b"forceUpdatePackage"):
            if marker not in rn:raise ValueError("V8 feature missing: "+repr(marker))
        if z.read(LIB_PATH)[:4]!=b"\x7fELF":raise ValueError("native library damaged")
    h=hashlib.sha256()
    with dst.open("rb") as f:
        for b in iter(lambda:f.read(4*1024*1024),b""):h.update(b)
    print("APK_ZIP_INTEGRITY=ok")
    print("APK_SIZE="+str(dst.stat().st_size))
    print("APK_SHA256="+h.hexdigest())

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--input",required=True);p.add_argument("--output",required=True);a=p.parse_args()
    rebuild(pathlib.Path(a.input),pathlib.Path(a.output))

# Trigger build after the V12 workflow definition has been added.
