#!/usr/bin/env python3
import argparse, hashlib, io, json, pathlib, re, struct, zipfile

def u16(d,o): return struct.unpack_from("<H",d,o)[0]
def u32(d,o): return struct.unpack_from("<I",d,o)[0]
def uleb(d,o):
    v=s=0
    while True:
        b=d[o];o+=1;v|=(b&127)<<s
        if b<128:return v,o
        s+=7
        if s>35:raise ValueError("bad uleb")

def dex_info(data):
    if not data.startswith(b"dex\n"): return [],[],[]
    sc,so=u32(data,56),u32(data,60)
    tc,to=u32(data,64),u32(data,68)
    cc,co=u32(data,96),u32(data,100)
    strings=[]
    for i in range(sc):
        off=u32(data,so+i*4);_,p=uleb(data,off);end=data.find(b"\0",p)
        if end<0:continue
        strings.append(data[p:end].decode("utf-8","replace"))
    types=[strings[u32(data,to+i*4)] for i in range(tc)]
    classes=[]
    for i in range(cc):
        off=co+i*32;idx=u32(data,off)
        if idx<len(types):classes.append(types[idx])
    return strings,types,classes

def scan_zip(data,label,depth=0):
    strings=set(); classes=[]; nested=[]; entries=[]
    try:z=zipfile.ZipFile(io.BytesIO(data))
    except Exception:return strings,classes,nested,entries
    for name in z.namelist():
        if name.endswith((".dex",".odex")) and name.rsplit("/",1)[-1].startswith(("classes","classes")):
            ss,_,cc=dex_info(z.read(name));strings.update(ss);classes.extend((label+"!"+name,c) for c in cc)
        if name.endswith(".so") or name.endswith((".xml",".json",".properties",".txt",".cfg",".ini")):
            try:
                b=z.read(name)
                if len(b)<12_000_000:
                    txt=b.decode("utf-8","ignore")
                    for item in re.findall(r"[ -~]{5,}",txt):
                        if re.search(r"uc|netease|account|login|channel|pay|https?://|\.com",item,re.I):
                            strings.add(item[:500])
            except Exception:pass
        if name.lower().endswith(".apk") and depth<2:
            nested.append((name,z.read(name)))
        if any(k in name.lower() for k in ("ucgame","ucpay","login","account","channel","update","float")):
            entries.append(name)
    return strings,classes,nested,entries

def main():
    p=argparse.ArgumentParser();p.add_argument("--apk",required=True);p.add_argument("--out",required=True)
    a=p.parse_args();apk=pathlib.Path(a.apk);data=apk.read_bytes()
    s,c,n,e=scan_zip(data,"outer")
    all_s=set(s);all_c=list(c);all_e=["outer:"+x for x in e]
    queue=[(name,b,1) for name,b in n]
    while queue:
        name,b,depth=queue.pop(0)
        ss,cc,nn,ee=scan_zip(b,"nested:"+name,depth)
        all_s.update(ss);all_c.extend(cc);all_e.extend("nested:"+name+":"+x for x in ee)
        queue.extend((name+"/"+nnm,nb,depth+1) for nnm,nb in nn)
    terms=re.compile(r"(ucgamesdk|ucpay|cn[./]uc|com[./]uc|ali.?game|aligame|channel|account|login|update|floater|floatwindow|pay|netease|mojang|https?://)",re.I)
    filtered=sorted(x for x in all_s if terms.search(x))
    classes=sorted(set((origin,desc) for origin,desc in all_c if terms.search(desc)))
    urls=sorted(set(u for x in all_s for u in re.findall(r"https?://[^\\s\\\"'<>]+",x)))
    permissions=re.compile(r"uses-permission|android.permission",re.I)
    report=[]
    report += ["# Minecraft APK channel/network static scan","",
      f"- File: {apk.name}",f"- Size: {len(data)} bytes",f"- SHA-256: {hashlib.sha256(data).hexdigest()}",
      f"- Nested APKs: {len(n)}",f"- DEX classes indexed: {len(all_c)}",""]
    report += ["## Relevant embedded assets / filenames"] + ["- "+x for x in sorted(set(all_e))] + [""]
    report += ["## Relevant classes"] + ["- "+o+" :: "+d for o,d in classes[:1000]] + [""]
    report += ["## URLs / domains"] + ["- "+x for x in urls[:1000]] + [""]
    report += ["## Relevant strings"] + ["- "+x.replace("\n"," ") for x in filtered[:3000]] + [""]
    pathlib.Path(a.out).write_text("\n".join(report))
    print("\n".join(report[:1800]))
if __name__=="__main__":main()
