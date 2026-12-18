#!/usr/bin/env python3
"""V11: unconditional Android splash click; roll back V9/V10 native detours."""
from __future__ import annotations
import argparse, hashlib, pathlib, shutil, struct, zipfile, zlib

LIB_PATH = "lib/armeabi-v7a/libminecraftpe.so"
CLICK_TARGET = ("Lcom/mojang/minecraftpe/MainActivity$8;", "onClick", "(Landroid/view/View;)V")
GET_INSTANCE = ("Lcom/mojang/minecraftpe/MainActivity;", "getInstance", "()Lcom/mojang/minecraftpe/MainActivity;")
SET_LOGO_STEP = ("Lcom/mojang/minecraftpe/MainActivity;", "access$702", "(I)I")
SHOW_LOADING = ("Lcom/mojang/minecraftpe/MainActivity;", "showLoadingAni", "()V")

def thumb_b(src: int, dst: int) -> bytes:
    off = dst - (src + 4)
    if off & 1 or not -0x1000000 <= off <= 0xFFFFFE:
        raise ValueError("invalid Thumb-2 branch displacement")
    imm = off & 0x1FFFFFF
    s=(imm>>24)&1; i1=(imm>>23)&1; i2=(imm>>22)&1
    j1=(~(i1^s))&1; j2=(~(i2^s))&1
    h1=0xF000|(s<<10)|((imm>>12)&0x3FF)
    h2=0x9000|(j1<<13)|(1<<12)|(j2<<11)|((imm>>1)&0x7FF)
    return struct.pack("<HH",h1,h2)

V10_HELPER = bytes.fromhex(
    "70b505460021002910d184b001ac2046fbf736ee039828b1"
    "00bf00bf0268d2f8d02590472046e4f772ed04b0012070bd"
)

def parse_dex(dex: bytes):
    if not dex.startswith(b"dex\n"):
        raise ValueError("classes.dex is not DEX")
    u16=lambda o:struct.unpack_from("<H",dex,o)[0]
    u32=lambda o:struct.unpack_from("<I",dex,o)[0]
    def uleb(pos):
        value=shift=0
        while True:
            if pos>=len(dex): raise ValueError("truncated DEX ULEB128")
            b=dex[pos];pos+=1;value|=(b&0x7f)<<shift
            if not (b&0x80): return value,pos
            shift+=7
            if shift>35: raise ValueError("invalid DEX ULEB128")
    sc,so=u32(56),u32(60);tc,to=u32(64),u32(68)
    pc,po=u32(72),u32(76);mc,mo=u32(88),u32(92)
    cc,co=u32(96),u32(100)
    strings=[]
    for i in range(sc):
        off=u32(so+4*i);_,p=uleb(off);end=dex.find(b"\0",p)
        if end<0:raise ValueError("unterminated DEX string")
        strings.append(dex[p:end].decode("utf-8","replace"))
    types=[strings[u32(to+4*i)] for i in range(tc)]
    protos=[]
    for i in range(pc):
        off=po+12*i;ret=u32(off+4);params=u32(off+8);args=[]
        if params:
            n=u32(params);args=[types[u16(params+4+j*2)] for j in range(n)]
        protos.append("("+ "".join(args)+")"+types[ret])
    methods=[]
    for i in range(mc):
        off=mo+8*i
        methods.append((types[u16(off)],strings[u32(off+4)],protos[u16(off+2)]))
    class_methods={}
    for i in range(cc):
        off=co+32*i;cl=types[u32(off)];p=u32(off+24)
        if not p:continue
        sf,p=uleb(p);inf,p=uleb(p);dm,p=uleb(p);vm,p=uleb(p)
        for count in (sf,inf):
            idx=0
            for _ in range(count):
                diff,p=uleb(p);_,p=uleb(p);idx+=diff
        for count in (dm,vm):
            idx=0
            for _ in range(count):
                diff,p=uleb(p);flags,p=uleb(p);code,p=uleb(p);idx+=diff
                class_methods[(cl,idx)]=(flags,code)
    return methods,class_methods

def method_id(methods,target):
    try:return methods.index(target)
    except ValueError:raise ValueError("DEX method missing: "+repr(target))

def patch_dex(dex: bytes) -> bytes:
    methods,cm=parse_dex(dex)
    click_idx=method_id(methods,CLICK_TARGET);get_idx=method_id(methods,GET_INSTANCE)
    set_idx=method_id(methods,SET_LOGO_STEP);load_idx=method_id(methods,SHOW_LOADING)
    if max(get_idx,set_idx,load_idx)>=65536:
        raise ValueError("method index too large for compact 35c invocation")
    _,code=cm[(CLICK_TARGET[0],click_idx)]
    if code==0:raise ValueError("splash click handler has no DEX code")
    regs,ins,outs,tries=struct.unpack_from("<HHHH",dex,code)
    count=struct.unpack_from("<I",dex,code+12)[0]
    if (regs,ins,tries,count)!=(5,2,0,204) or outs<1:
        raise ValueError(f"unexpected splash click code layout: {(regs,ins,outs,tries,count)}")
    for target,required_static in ((GET_INSTANCE,True),(SET_LOGO_STEP,True),(SHOW_LOADING,False)):
        flags,_=cm[(target[0],method_id(methods,target))]
        if bool(flags&0x8)!=required_static:
            raise ValueError("unexpected static/instance method flags for "+target[1])
    insns=[
        0x4112,                         # const/4 v1, #4
        0x0171,set_idx,0x0001,          # invoke-static {v1}, access$702(I)I
        0x0071,get_idx,0x0000,          # invoke-static {}, getInstance()
        0x000c,                         # move-result-object v0
        0x106e,load_idx,0x0000,         # invoke-virtual {v0}, showLoadingAni()
        0x000e,                         # return-void
    ]
    if len(insns)>count:raise ValueError("replacement exceeds splash click code capacity")
    insns.extend([0]*(count-len(insns)))
    out=bytearray(dex)
    struct.pack_into("<"+"H"*count,out,code+16,*insns)
    out[12:32]=hashlib.sha1(out[32:]).digest()
    struct.pack_into("<I",out,8,zlib.adler32(out[12:])&0xffffffff)
    verify_dex(bytes(out))
    return bytes(out)

def verify_dex(dex: bytes) -> None:
    if hashlib.sha1(dex[32:]).digest()!=dex[12:32]:raise ValueError("DEX SHA-1 mismatch")
    if zlib.adler32(dex[12:])&0xffffffff!=struct.unpack_from("<I",dex,8)[0]:raise ValueError("DEX Adler-32 mismatch")
    methods,cm=parse_dex(dex);idx=method_id(methods,CLICK_TARGET);code=cm[(CLICK_TARGET[0],idx)][1]
    n=struct.unpack_from("<I",dex,code+12)[0]
    w=struct.unpack_from("<"+"H"*n,dex,code+16)
    expected=(0x4112,0x0171,method_id(methods,SET_LOGO_STEP),0x0001,
              0x0071,method_id(methods,GET_INSTANCE),0x0000,0x000c,
              0x106e,method_id(methods,SHOW_LOADING),0x0000,0x000e)
    if tuple(w[:12])!=expected:
        raise ValueError("unconditional splash click handler verification failed")
    print("SPLASH_CLICK=unconditional_set_step4_and_showLoadingAni")
    print("SPLASH_CLICK_HANDLER_REGISTER_COUNT=5")
    print("DEX_SHA1_ADLER32=ok")

def restore_native(native: bytes) -> bytes:
    if len(native)<0x04DE544C or native[:4]!=b"\x7fELF":raise ValueError("unexpected libminecraftpe.so")
    if native[4]!=1 or native[5]!=1 or native[18:20]!=b"(\0":raise ValueError("expected ARM32 little-endian library")
    checks={
        0x04D606F6:bytes.fromhex("7047"),
        0x04D606FE:bytes.fromhex("01207047"),
        0x04D60706:bytes.fromhex("00207047"),
        0x04D41714:thumb_b(0x04D41714,0x04DE5340),
        0x04D417E0:thumb_b(0x04D417E0,0x04DE5340),
        0x04DE5340:V10_HELPER,
        0x04DE5370:bytes(12),
    }
    for off,sig in checks.items():
        if native[off:off+len(sig)]!=sig:
            raise ValueError(f"V10 native source signature mismatch at {off:#x}")
    out=bytearray(native)
    out[0x04D41714:0x04D41718]=bytes.fromhex("10b51849")
    out[0x04D417E0:0x04D417E4]=bytes.fromhex("034900f5")
    out[0x04DE5340:0x04DE537C]=bytes(0x3c)
    out[0x04D606F6:0x04D606F8]=bytes.fromhex("7047")
    out[0x04D606FE:0x04D60702]=bytes.fromhex("01207047")
    out[0x04D60706:0x04D6070A]=bytes.fromhex("00207047")
    verify_native(bytes(out))
    return bytes(out)

def verify_native(native: bytes) -> None:
    expected={
        0x04D41714:bytes.fromhex("10b51849"),
        0x04D417E0:bytes.fromhex("034900f5"),
        0x04DE5340:bytes(0x3c),
        0x04D606F6:bytes.fromhex("7047"),
        0x04D606FE:bytes.fromhex("01207047"),
        0x04D60706:bytes.fromhex("00207047"),
    }
    for off,sig in expected.items():
        if native[off:off+len(sig)]!=sig:raise ValueError(f"native rollback verification failed at {off:#x}")
    print("V9_V10_NATIVE_LOGIN_PATCHES=rolled_back")
    print("NATIVE_LOGINSCREEN_FUNCTIONS=original_prologues_restored")
    print("NATIVE_TRAMPOLINE_CAVE=cleared")

def rebuild(src: pathlib.Path,dst: pathlib.Path) -> None:
    dst.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(src,"r") as zin,zipfile.ZipFile(dst,"w",allowZip64=True) as zout:
        names=set(zin.namelist())
        for required in ("classes.dex","AndroidManifest.xml","assets/rn/index.bundle",LIB_PATH):
            if required not in names:raise ValueError("missing APK entry "+required)
        zout.comment=zin.comment
        for info in zin.infolist():
            u=info.filename.upper()
            if u=="META-INF/MANIFEST.MF" or (u.startswith("META-INF/") and u.endswith((".SF",".RSA",".DSA",".EC"))):continue
            zi=zipfile.ZipInfo(info.filename,info.date_time);zi.compress_type=info.compress_type
            zi.comment=info.comment;zi.extra=info.extra;zi.internal_attr=info.internal_attr;zi.external_attr=info.external_attr;zi.create_system=info.create_system
            if info.filename=="classes.dex":payload=patch_dex(zin.read(info))
            elif info.filename==LIB_PATH:payload=restore_native(zin.read(info))
            else:
                with zin.open(info) as inp,zout.open(zi,"w") as out:shutil.copyfileobj(inp,out,1024*1024)
                continue
            zout.writestr(zi,payload,compress_type=info.compress_type)
    with zipfile.ZipFile(dst,"r") as z:
        bad=z.testzip()
        if bad:raise ValueError("APK ZIP integrity failure at "+bad)
        verify_dex(z.read("classes.dex"));verify_native(z.read(LIB_PATH))
        rn=z.read("assets/rn/index.bundle")
        for marker in (b"InitOfflinePlayer",b"setNickName",b"forceUpdatePackage"):
            if marker not in rn:raise ValueError("V8 offline/update feature missing: "+repr(marker))
    h=hashlib.sha256()
    with dst.open("rb") as f:
        for b in iter(lambda:f.read(4*1024*1024),b""):h.update(b)
    print("APK_ZIP_INTEGRITY=ok");print("APK_SIZE="+str(dst.stat().st_size));print("APK_SHA256="+h.hexdigest())

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--input",required=True);p.add_argument("--output",required=True);a=p.parse_args()
    rebuild(pathlib.Path(a.input),pathlib.Path(a.output))

# V11 CI trigger commit: keep this file scoped to the splash click and native rollback patch.
