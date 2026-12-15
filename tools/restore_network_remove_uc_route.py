#!/usr/bin/env python3
"""Remove the forced-offline branch and UC channel query from V5's RN bundle."""
import argparse, hashlib, io, json, pathlib, re, shutil, zipfile

LOGIN_MODULE = 924
ACCOUNT_RECOVERY_MODULE = 2112

VERSION_MARKER = (
    "case 25:if(this.setState({enableOffLine:o}),"
    "e!==E.default.REQ_SERVER_LIST||!o||-1===t){i.next=28;break}"
)
VERSION_INSERT = (
    "case 25:"
    "var versionGateText=[r,a,n&&typeof n==='object'?JSON.stringify(n):n].join(' ');"
    "if(c&&/\\u5ba2\\u6237\\u7aef\\u7248\\u672c\\u8fc7\\u4f4e|\\u8bf7\\u5347\\u7ea7\\u5ba2\\u6237\\u7aef/.test(versionGateText)){"
    "this.setState({enableOffLine:!0});"
    "L();"
    "(0,T.resetRouter)({routeName:'Home'});"
    "return i.abrupt('return')"
    "}"
    "if(this.setState({enableOffLine:o}),"
    "e!==E.default.REQ_SERVER_LIST||!o||-1===t){i.next=28;break}"
)
CHANNEL_LOOKUP = (
    "case 0:return e=_this.props.config.get('loginChannel'),"
    "r.prev=1,r.next=4,regeneratorRuntime.awrap((0,_rnBridge.callPython)('record',!1,'get_app_channel'));"
    "case 4:e=r.sent,r.next=9;break;case 7:r.prev=7,r.t0=r.catch(1);case 9:"
)

def module_ranges(text, module_id):
    starts=[m.start() for m in re.finditer(r"__d\\(",text)]
    matches=[]
    for i,start in enumerate(starts):
        end=starts[i+1] if i+1<len(starts) else len(text)
        segment=text[start:end]
        if re.search(r",\\s*"+str(module_id)+r"\\s*,\\s*\\[",segment[-500:]):
            matches.append((start,end,segment))
    return matches

def patch_bundle(data):
    if not data.startswith(b"var __DEV__"):
        raise ValueError("Unexpected React Native bundle header")
    text=data.decode("utf-8")

    # Revert the V3 forced offline-login shortcut so the real online login
    # state machine and network calls remain in control.
    login=module_ranges(text,LOGIN_MODULE)
    if len(login)!=1:
        raise ValueError("RN login failure module 924 is missing or duplicated")
    start,end,segment=login[0]
    if segment.count(VERSION_INSERT)==1:
        segment=segment.replace(VERSION_INSERT,VERSION_MARKER,1)
    elif segment.count(VERSION_MARKER)==1 and "versionGateText=" not in segment:
        pass
    else:
        raise ValueError("Unexpected RN version-gate patch; refusing to change it")
    if "versionGateText=" in segment:
        raise ValueError("Forced offline fallback was not removed")
    text=text[:start]+segment+text[end:]

    # The account-recovery URL is a NetEase endpoint. Remove the explicit
    # channel query appended by the UC build, while keeping the HTTPS request.
    recovery=module_ranges(text,ACCOUNT_RECOVERY_MODULE)
    if len(recovery)!=1:
        raise ValueError("RN login screen module 2112 is missing or duplicated")
    start,end,segment=recovery[0]
    target='i.url+"&channel="+e'
    if segment.count(target)==1:
        segment=segment.replace(target,"i.url",1)
    elif segment.count("Linking.openURL(i.url)")==1 and "&channel=" not in segment:
        pass
    else:
        raise ValueError("Unexpected account-recovery URL construction")
    if CHANNEL_LOOKUP in segment:
        segment=segment.replace(CHANNEL_LOOKUP,"case 0:",1)
    if "get_app_channel" in segment:
        raise ValueError("Account recovery still reads the channel ID")
    if 'Linking.openURL(i.url)' not in segment or "https://qaaccount.netease.com:20001/api/get_url/get_url" not in segment:
        raise ValueError("NetEase account-recovery network request was not preserved")
    text=text[:start]+segment+text[end:]

    # Verify the original online failure handler remains, and the account
    # recovery request no longer appends channel=uc_platform.
    login=module_ranges(text,LOGIN_MODULE)
    recovery=module_ranges(text,ACCOUNT_RECOVERY_MODULE)
    if len(login)!=1 or len(recovery)!=1:
        raise ValueError("RN module layout changed after patch")
    if "versionGateText=" in login[0][2]:
        raise ValueError("Unexpected forced-offline code remains")
    if "Linking.openURL(i.url)" not in recovery[0][2] or "&channel=" in recovery[0][2]:
        raise ValueError("Account recovery channel routing remains")
    print("ONLINE_LOGIN_STATE_MACHINE=restored")
    print("NETEASE_ACCOUNT_RECOVERY=HTTPS_preserved_channel_query_removed")
    return text.encode("utf-8")

def rebuild(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True)
    removed=0
    with zipfile.ZipFile(src,"r") as zin, zipfile.ZipFile(dst,"w",allowZip64=True) as zout:
        if "assets/rn/index.bundle" not in zin.namelist():
            raise ValueError("RN bundle missing")
        zout.comment=zin.comment
        for info in zin.infolist():
            upper=info.filename.upper()
            if upper=="META-INF/MANIFEST.MF" or (upper.startswith("META-INF/") and upper.endswith((".SF",".RSA",".DSA",".EC"))):
                removed+=1
                continue
            zi=zipfile.ZipInfo(info.filename,info.date_time)
            zi.compress_type=info.compress_type
            zi.comment=info.comment;zi.extra=info.extra
            zi.internal_attr=info.internal_attr;zi.external_attr=info.external_attr
            zi.create_system=info.create_system
            if info.filename=="assets/rn/index.bundle":
                payload=patch_bundle(zin.read(info))
                zout.writestr(zi,payload,compress_type=info.compress_type)
            else:
                with zin.open(info) as inp,zout.open(zi,"w") as out:
                    shutil.copyfileobj(inp,out,1024*1024)
    with zipfile.ZipFile(dst,"r") as check:
        bad=check.testzip()
        if bad: raise ValueError("Corrupt APK entry: "+bad)
        _=patch_bundle(check.read("assets/rn/index.bundle"))
    data=dst.read_bytes()
    print("APK_ZIP_INTEGRITY=ok")
    print("STALE_APK_SIGNATURE_ENTRIES_REMOVED="+str(removed))
    print("APK_SIZE="+str(len(data)))
    print("APK_SHA256="+hashlib.sha256(data).hexdigest())

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--input",required=True);p.add_argument("--output",required=True)
    a=p.parse_args();rebuild(pathlib.Path(a.input),pathlib.Path(a.output))
