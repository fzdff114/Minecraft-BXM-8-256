#!/usr/bin/env python3
"""Re-enable the version-too-old fallback while preserving V6 online endpoints."""
import argparse, hashlib, pathlib, shutil, sys, zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from build_offline_distribution import patch_rn_login_version_gate, verify_rn_login_version_gate
from restore_native_splash_click import verify_dex
from restore_network_remove_uc_route import module_ranges, LOGIN_MODULE, ACCOUNT_RECOVERY_MODULE

def verify_recovery_route(bundle):
    text=bundle.decode("utf-8")
    matches=module_ranges(text,ACCOUNT_RECOVERY_MODULE)
    if len(matches)!=1:
        raise ValueError("NetEase account-recovery module missing or duplicated")
    segment=matches[0][2]
    if "Linking.openURL(i.url)" not in segment:
        raise ValueError("NetEase account-recovery HTTPS open call missing")
    if "https://qaaccount.netease.com:20001/api/get_url/get_url" not in segment:
        raise ValueError("NetEase account-recovery endpoint missing")
    if "&channel=" in segment or "get_app_channel" in segment:
        raise ValueError("UC channel parameter was reintroduced into account recovery")
    return True

def rebuild(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(src,"r") as zin, zipfile.ZipFile(dst,"w",allowZip64=True) as zout:
        names=set(zin.namelist())
        required={"classes.dex","AndroidManifest.xml","assets/rn/index.bundle",
                  "assets/ucgamesdk/modules/cn.uc.gamesdk.loader.apk",
                  "assets/ucgamesdk/config/route.json","assets/UCPaySDK/jars/ugpsdk-plugin-loader.apk",
                  "assets/channel_infos_data"}
        missing=required-names
        if missing: raise ValueError("Required V6 assets missing: "+repr(sorted(missing)))
        zout.comment=zin.comment
        for info in zin.infolist():
            upper=info.filename.upper()
            if upper=="META-INF/MANIFEST.MF" or (upper.startswith("META-INF/") and upper.endswith((".SF",".RSA",".DSA",".EC"))):
                continue
            zi=zipfile.ZipInfo(info.filename,info.date_time)
            zi.compress_type=info.compress_type; zi.comment=info.comment; zi.extra=info.extra
            zi.internal_attr=info.internal_attr; zi.external_attr=info.external_attr; zi.create_system=info.create_system
            if info.filename=="assets/rn/index.bundle":
                payload=patch_rn_login_version_gate(zin.read(info))
                verify_rn_login_version_gate(payload)
                verify_recovery_route(payload)
                zout.writestr(zi,payload,compress_type=info.compress_type)
            else:
                with zin.open(info) as inp,zout.open(zi,"w") as out:
                    shutil.copyfileobj(inp,out,1024*1024)
    with zipfile.ZipFile(dst,"r") as check:
        bad=check.testzip()
        if bad: raise ValueError("Corrupt APK entry: "+bad)
        verify_dex(check.read("classes.dex"))
        rn=check.read("assets/rn/index.bundle")
        verify_rn_login_version_gate(rn)
        verify_recovery_route(rn)
        route=__import__("json").loads(check.read("assets/ucgamesdk/config/route.json"))
        if route.get("route")!=[]: raise ValueError("UC telemetry route unexpectedly active")
    data=dst.read_bytes()
    print("CLIENT_VERSION_TOO_OLD_FALLBACK=restored")
    print("FORCED_UPDATE_PROMPT=client_side_fallback_enabled")
    print("NORMAL_ONLINE_LOGIN=preserved")
    print("NETEASE_ACCOUNT_RECOVERY=https_preserved_uc_channel_query_removed")
    print("NATIVE_SPLASH_STEP3_LOADING=verified")
    print("UC_FLOAT_WINDOW=disabled")
    print("UC_TELEMETRY_ROUTE=disabled")
    print("APK_ZIP_INTEGRITY=ok")
    print("APK_SIZE="+str(len(data)))
    print("APK_SHA256="+hashlib.sha256(data).hexdigest())

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--input",required=True);p.add_argument("--output",required=True)
    a=p.parse_args();rebuild(pathlib.Path(a.input),pathlib.Path(a.output))
