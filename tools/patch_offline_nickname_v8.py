#!/usr/bin/env python3
"""V8: start the built-in local offline player and open the first-run name picker.

This deliberately does not mint account credentials or call online account-create APIs.
"""
import argparse, hashlib, json, os, pathlib, re, shutil, sys, zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from build_offline_distribution import verify_rn_login_version_gate, verify_uc_loader_apk
from restore_native_splash_click import verify_dex

OFFLINE_ORIGINAL = (
    "a.offLineLogin=function(){var e=p.store.getState().getIn(['user','uid']),"
    "t=p.store.getState().getIn(['user','nickname']);"
    "(0,u.callPython)('application',!0,'InitOfflinePlayer',[e,t]).then(function(){"
    "(0,u.callPython)('resource_management',!0,'init_skin',[null]).then(function(){"
    "(0,u.callPython)('engine_notify_handler',!0,'set_offline_start',['1']),"
    "(0,u.callPython)('rngl',!1,'skin_beforeSetVipComp')})})}"
)
OFFLINE_PATCHED = (
    "a.offLineLogin=function(){"
    "var e=p.store.getState().getIn(['user','uid']),"
    "t=p.store.getState().getIn(['user','nickname']);"
    "return (0,u.callPython)('application',!0,'InitOfflinePlayer',[e,t]).then(function(){"
    "return (0,u.callPython)('resource_management',!0,'init_skin',[null]).then(function(){"
    "return (0,u.callPython)('engine_notify_handler',!0,'set_offline_start',['1']).then(function(){"
    "return (0,u.callPython)('rngl',!1,'skin_beforeSetVipComp')})})})}"
)

LOGIN_MOUNT_ORIGINAL = 'case 32:case"end":return p.stop()}},null,_this2)},_this.onLogout='
LOGIN_MOUNT_PATCHED = (
    "case 32:return p.next=35,regeneratorRuntime.awrap("
    "(0,_require3(_dependencyMap[25]).offLineLogin)());"
    "case 35:(0,_router.resetRouter)({routeName:'Home'});"
    'case 36:case"end":return p.stop()}},null,_this2)},_this.onLogout='
)

NICKNAME_SUBMIT_ORIGINAL = (
    "i.submitNickname=function(){var e,t,r,n;return regeneratorRuntime.async(function(a){for(;;)switch(a.prev=a.next){"
    "case 0:if(e=i.state.nickname,!i.state.isSubmitting){a.next=3;break}return a.abrupt(\"return\");"
    "case 3:if(!i.state.nicknameError){a.next=5;break}return a.abrupt(\"return\");"
    "case 5:if(e){a.next=8;break}return i.setState({nicknameError:'\\u6635\\u79f0\\u4e3a\\u7a7a'}),a.abrupt(\"return\");"
    "case 8:return a.next=10,regeneratorRuntime.awrap((0,w.isSensitiveName)(e));"
    "case 10:if(a.sent){a.next=13;break}return i.setState({nicknameError:'\\u5305\\u542b\\u654f\\u611f\\u8bcd'}),a.abrupt(\"return\");"
    "case 13:return i.setState({isSubmitting:!0}),a.next=16,regeneratorRuntime.awrap(b.store.dispatch((0,h.initUserNickname)(e)));"
    "case 16:if(t=a.sent,r=t.response,n=t.error,i.setState({isSubmitting:!1}),!(0,w.handleRequestError)(n)){a.next=25;break}"
    "if(20!==n.get('code')){a.next=24;break}return i.onHide(),a.abrupt(\"return\");"
    "case 24:return a.abrupt(\"return\");"
    "case 25:return i.state.NicknameReview&&(e=r.getIn(['entity','name']),(0,v.alert)('\\u6635\\u79f0\\u5df2\\u63d0\\u4ea4\\u81f3\\u5ba1\\u6838\\uff0c\\u5ba1\\u6838\\u901a\\u8fc7\\u4e0e\\u5426\\u4f1a\\u901a\\u8fc7\\u6e38\\u620f\\u5185\\u90ae\\u4ef6\\u901a\\u77e5')),"
    "b.store.dispatch((0,g.setUserInfo)((0,m.Map)({nickname:e,headImage:''}))),"
    "a.next=29,regeneratorRuntime.awrap((0,k.callPython)('application',!0,'setNickName',[e]));"
    "case 29:b.store.dispatch((0,h.getPEUserExtend)()).then(function(e){e.response&&b.store.dispatch((0,g.setUserInfo)((0,m.Map)({moment_id:e.response.getIn(['entity','moment_id'])})))}),"
    "i.setState({nickname:e,step:2});case 31:case\"end\":return a.stop()}},null,a)},"
)
NICKNAME_SUBMIT_PATCHED = (
    "i.submitNickname=function(){"
    "var e=i.state.nickname;"
    "if(i.state.isSubmitting||i.state.nicknameError)return;"
    "if(!e){i.setState({nicknameError:'\\u6635\\u79f0\\u4e3a\\u7a7a'});return}"
    "i.setState({isSubmitting:!0});"
    "(0,k.callPython)('application',!0,'setNickName',[e]).then(function(){"
    "b.store.dispatch((0,g.setUserInfo)((0,m.Map)({nickname:e,headImage:''})));"
    "i.setState({isSubmitting:!1});i.onHide()"
    "}).catch(function(){"
    "i.setState({isSubmitting:!1,nicknameError:'\\u4fdd\\u5b58\\u5931\\u8d25\\uff0c\\u8bf7\\u91cd\\u8bd5'})"
    "})},"
)
NICKNAME_INIT_ORIGINAL = "i.getRandomNickname(),i.getAvatarSrc(),(0,_.initIntro)(),i}return"
NICKNAME_INIT_PATCHED = "i.getRandomNickname(),i}return"

def module_ranges(text, module_id):
    starts=[m.start() for m in re.finditer(r"__d\\(",text)]
    out=[]
    for j,start in enumerate(starts):
        end=starts[j+1] if j+1<len(starts) else len(text)
        seg=text[start:end]
        if re.search(r"\\},"+str(module_id)+r",\\[",seg[-500:]):
            out.append((start,end,seg))
    return out

def replace_once(segment, old, new, label):
    n=segment.count(old)
    if n!=1:
        raise ValueError(f"{label}: expected exactly one original marker, found {n}")
    return segment.replace(old,new,1)

def patch_bundle(bundle):
    text=bundle.decode("utf-8")
    if not text.startswith("var __DEV__"):
        raise ValueError("Unexpected RN bundle header")

    # 1. Make the native offline-player initializer awaitable.
    m=module_ranges(text,924)
    if len(m)!=1: raise ValueError("Login failure/offline module 924 missing or duplicated")
    start,end,seg=m[0]
    if OFFLINE_ORIGINAL in seg:
        seg=replace_once(seg,OFFLINE_ORIGINAL,OFFLINE_PATCHED,"offline initializer")
    elif OFFLINE_PATCHED not in seg:
        raise ValueError("Unexpected offLineLogin implementation")
    text=text[:start]+seg+text[end:]

    # 2. Bypass the login screen and enter Home only after native offline init finishes.
    m=module_ranges(text,2112)
    if len(m)!=1: raise ValueError("Login screen module 2112 missing or duplicated")
    start,end,seg=m[0]
    if LOGIN_MOUNT_ORIGINAL in seg:
        seg=replace_once(seg,LOGIN_MOUNT_ORIGINAL,LOGIN_MOUNT_PATCHED,"Login componentDidMount")
    elif LOGIN_MOUNT_PATCHED not in seg:
        raise ValueError("Unexpected Login componentDidMount ending")
    text=text[:start]+seg+text[end:]

    # 3. Keep the existing first-run nickname picker, but save locally rather than
    #    attempting the server-only account nickname creation API.
    m=module_ranges(text,1699)
    if len(m)!=1: raise ValueError("First-run nickname picker module 1699 missing or duplicated")
    start,end,seg=m[0]
    if NICKNAME_SUBMIT_ORIGINAL in seg:
        seg=replace_once(seg,NICKNAME_SUBMIT_ORIGINAL,NICKNAME_SUBMIT_PATCHED,"nickname submit")
    elif NICKNAME_SUBMIT_PATCHED not in seg:
        raise ValueError("Unexpected nickname submit method")
    if NICKNAME_INIT_ORIGINAL in seg:
        seg=replace_once(seg,NICKNAME_INIT_ORIGINAL,NICKNAME_INIT_PATCHED,"nickname picker init")
    elif NICKNAME_INIT_PATCHED not in seg:
        raise ValueError("Unexpected nickname picker constructor")
    text=text[:start]+seg+text[end:]

    # 4. Home already opens the first-run name picker when nickname is empty.
    m=module_ranges(text,2144)
    if len(m)!=1 or "this.props.user.get('nickname')||ee.default.show()" not in m[0][2]:
        raise ValueError("Home first-run nickname modal trigger missing")

    # Ensure no server-side name creation method remains in the picker submit routine.
    m=module_ranges(text,1699); seg=m[0][2]
    p=seg[seg.index(NICKNAME_SUBMIT_PATCHED):]
    if "initUserNickname" in p[:1000] or "getPEUserExtend" in p[:1000] or "isSensitiveName" in p[:1000]:
        raise ValueError("Online nickname creation still exists in offline submit path")

    verify_rn_login_version_gate(text.encode("utf-8"))
    print("AUTO_OFFLINE_PLAYER_INIT=verified")
    print("LOGIN_SCREEN_BYPASS=verified")
    print("HOME_FIRST_RUN_NAME_PICKER=verified")
    print("NICKNAME_SAVE=local_native_setNickName_only")
    print("ONLINE_ACCOUNT_CREATE_API=not_called_for_offline_nickname")
    return text.encode("utf-8")

def rebuild(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(src,"r") as zin, zipfile.ZipFile(dst,"w",allowZip64=True) as zout:
        names=set(zin.namelist())
        required={"classes.dex","AndroidManifest.xml","assets/rn/index.bundle",
                  "assets/ucgamesdk/modules/cn.uc.gamesdk.loader.apk",
                  "assets/ucgamesdk/config/route.json"}
        missing=required-names
        if missing: raise ValueError("Required V7 APK entries missing: "+repr(sorted(missing)))
        zout.comment=zin.comment
        for info in zin.infolist():
            upper=info.filename.upper()
            if upper=="META-INF/MANIFEST.MF" or (upper.startswith("META-INF/") and upper.endswith((".SF",".RSA",".DSA",".EC"))):
                continue
            zi=zipfile.ZipInfo(info.filename,info.date_time)
            zi.compress_type=info.compress_type;zi.comment=info.comment;zi.extra=info.extra
            zi.internal_attr=info.internal_attr;zi.external_attr=info.external_attr;zi.create_system=info.create_system
            if info.filename=="assets/rn/index.bundle":
                payload=patch_bundle(zin.read(info))
                zout.writestr(zi,payload,compress_type=info.compress_type)
            else:
                with zin.open(info) as inp,zout.open(zi,"w") as out:
                    shutil.copyfileobj(inp,out,1024*1024)
    with zipfile.ZipFile(dst,"r") as check:
        bad=check.testzip()
        if bad: raise ValueError("Corrupt APK entry: "+bad)
        verify_dex(check.read("classes.dex"))
        verify_rn_login_version_gate(check.read("assets/rn/index.bundle"))
        verify_uc_loader_apk(check.read("assets/ucgamesdk/modules/cn.uc.gamesdk.loader.apk"))
        route=json.loads(check.read("assets/ucgamesdk/config/route.json"))
        if route.get("route")!=[]: raise ValueError("UC telemetry route was unexpectedly re-enabled")
        patch_bundle(check.read("assets/rn/index.bundle"))
    data=dst.read_bytes()
    print("APK_ZIP_INTEGRITY=ok")
    print("APK_SIZE="+str(len(data)))
    print("APK_SHA256="+hashlib.sha256(data).hexdigest())

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--input",required=True);p.add_argument("--output",required=True)
    a=p.parse_args();rebuild(pathlib.Path(a.input),pathlib.Path(a.output))
