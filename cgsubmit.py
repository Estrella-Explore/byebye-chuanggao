#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
创高体育 / 中国地质大学(北京) —— 跑步记录提交工具
================================================

用法
----
    # 0) 首次使用：把学号和姓名写进同级目录 config.json（也可以手写这个文件）
    python3 cgsubmit.py init

    # 1) 首次登录（走 CAS，需要短信验证码），token 存到 token.txt
    python3 cgsubmit.py login

    # 2) 提交一条 2 公里绕滨海田径场的记录（默认 2.07km / 配速 5'44"）
    python3 cgsubmit.py save              # 2.065km
    python3 cgsubmit.py save 3.0          # 3 公里
    python3 cgsubmit.py save 2.0 --pace 330   # 配速 5'30"
    python3 cgsubmit.py save 2.0 --name 张三 --xh 2025000000   # 临时换人

    # 3) 查 token 是否还有效
    # 若已有 JWT（比如从手机网页登录页扒到），直接录入
    python3 cgsubmit.py token "<5段JWT>"

    python3 cgsubmit.py check

    # 4) 查看自己最近的记录状态
    python3 cgsubmit.py detail <sportId>

身份信息（姓名/学号）从哪来
--------------------------
    学号：命令行 --xh  >  config.json 的 "xh"  >  token 里 JWT 的 sub  >  交互输入
    姓名：命令行 --name >  config.json 的 "name" >  交互输入
    换账号只需要改 config.json（或跑一次 init），不用动代码。

设备指纹（UA / phoneVersion / imei）从哪来
-----------------------------------------
    机型：devices.json 的池子里随机挑一条（每次启动都换）；
          想固定就写 config.json 的 "device": "<型号>"
    imei：每次随机 UUID（服务端语义就是 UUID，不是 15 位 IMEI 号）；
          想固定就写 config.json 的 "imei"
    这三样以前是按抓包那台真机写死的，等于把自己的机型漏给别人，已全部改为动态。
    断网重试：sportsId / 预检 / 提交 各自最多重试 2 次，
             第 1 次随机等 1~10 秒，第 2 次随机等 15~30 秒。

依赖
----
    pip install requests pycryptodomex 或 pycryptodome  (Crypto.Cipher.AES)
    pip install unicorn pyelftools                     (timestamp 头仿真用)
    libAMapSDK_Location_v6_6_0.so 必须与本脚本同目录（原生签名/时间戳）

说明
----
签到算法分两半：
  sign      = sha256(seed + canonical + u64be(ms) + seed[::-1]) 后在第 [12,28,36,38,58]
              位依次插入 "199st"  → 纯 Python 复刻，见 zju_api.raw_sign()
  timestamp = 原生 cgapiEnrypt 返回的第二个字段，纯算法未完全还原，
              用 unicorn 仿真 ARM32 的 libAMapSDK 得到（约 1~3 秒/次）
"""
import sys
import os
import json
import time
import base64
import random
import datetime
import warnings
from urllib.parse import quote

import requests
from Crypto.PublicKey import RSA
from Crypto.Cipher import PKCS1_v1_5

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import zju_api as zapi          # sign / v1 / client / jsonsports
import native_sign as ns         # timestamp（unicorn）
import cgtrack                   # 轨迹与 payload 构造
import device                    # 机型池 / UA / phoneVersion / imei

# ---------------------------------------------------------------- 常量
API = "https://tybpt.cugb.edu.cn:9943/cgapp-server"      # CUGB 后端
CAS = "https://cas.cugb.edu.cn"
SERVICE = API + "/cas/appLogin"
RSA_PUB = (
    "MFswDQYJKoZIhvcNAQEBBQADSgAwRwJAUpCfX4kq+mbPNcVHM9x1OIwk94OaU4Dwt0gS0VHDM52pG60Fmxjm47DP5EXIgrg1UlMSwJbBIdHyg1XS1E3OjQIDAQAB"
)
# 设备指纹不写死：机型池在 devices.json，每次启动随机挑一条；
# imei 每次随机 UUID。想固定就写 config.json 的 "device" / "imei"。见 device.py
TOKEN_FILE = os.path.join(HERE, "token.txt")
CONF_FILE = os.path.join(HERE, "config.json")

# 断网重试：第 1 次随机 1~10s，第 2 次随机 15~30s
RETRY_DELAYS = [(1.0, 10.0), (15.0, 30.0)]
NET_ERRORS = (
    requests.exceptions.ConnectionError,   # 含 DNS 失败 / 拒绝连接 / 断网
    requests.exceptions.Timeout,
    requests.exceptions.ChunkedEncodingError,
)


# ---------------------------------------------------------------- 配置
def load_conf():
    """读同级目录 config.json，没有就返回空 dict。"""
    if not os.path.exists(CONF_FILE):
        return {}
    try:
        with open(CONF_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        raise SystemExit("config.json 解析失败：%s" % e)


def save_conf(**kv):
    """把若干键写回 config.json（已有的其它键保留）。"""
    d = load_conf()
    d.update(kv)
    with open(CONF_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    return d


def ask(prompt, key, default=None):
    """交互取一个值；非交互环境直接提示去写 config.json。"""
    if not sys.stdin.isatty():
        raise SystemExit(
            "缺少「%s」，且当前不是交互终端。\n"
            "请在同级目录 config.json 里写：{\"%s\": \"<你的值>\"}\n"
            "文件路径：%s" % (key, key, CONF_FILE))
    v = input(prompt).strip()
    if not v and default is not None:
        return default
    if not v:
        raise SystemExit("「%s」不能为空" % key)
    return v


def xh_from_token(tok):
    """JWT 第 2 段是 base64url JSON，sub 就是学号。"""
    p = tok.split(".")
    if len(p) < 2:
        return None
    s = p[1] + "=" * (-len(p[1]) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(s)).get("sub")
    except Exception:
        return None


# ---------------------------------------------------------------- 会话
def load_token(path=TOKEN_FILE):
    """读 token.txt，返回 (完整 JWT 5 段, 3 段 cgAuthorization, SECRET, 过期秒)。"""
    tok = open(path).read().strip()
    p = tok.split(".")
    if len(p) != 5:
        raise SystemExit("token.txt 格式不对，应为 5 段 JWT")
    cg = ".".join(p[:3])
    secret = p[3]
    exp = int(p[4]) // 1000
    return tok, cg, secret, exp


class Client:
    def __init__(self, tok=None, conf=None, device_model=None):
        if tok is None:
            self.tok, self.cg, self.secret, self.exp = load_token()
        else:
            self.tok = tok
            p = tok.split(".")
            self.cg, self.secret, self.exp = ".".join(p[:3]), p[3], int(p[4]) // 1000
        # 设备指纹：机型从池子里随机挑，imei 现场随机（config.json 里写了就用写的）
        self.conf = load_conf() if conf is None else conf
        self.dev = device.pick(self.conf, model=device_model)
        self.imei = device.imei_of(self.conf)
        self.ua = device.user_agent(self.dev)
        self.phone_version = device.phone_version(self.dev)
        self.s = requests.Session()
        self.s.verify = False

    def _hdr(self, ms, sign, ts, form=False):
        h = {
            "app-key": "cgsoft",
            "v1": zapi.compute_v1(ms),
            "timestamp": str(ts),
            "imei": self.imei,
            "User-Agent": self.ua,
            "cgAuthorization": self.cg,
            "client": zapi.build_client(self.secret, ms),
            "sign": sign,
            "Accept": "*/*",
        }
        if form:
            h["Content-Type"] = "application/x-www-form-urlencoded"
        return h

    def get(self, path_q, quiet=False):
        url = API + path_q
        ms = int(time.time() * 1000)
        can = zapi.canonical_path(zapi.path_for_signing(url))
        sg = zapi.raw_sign(self.secret, can, ms)
        ts = ns.emu_timestamp(self.secret, ms)
        r = self.s.get(url, headers=self._hdr(ms, sg, ts), timeout=25)
        if not quiet:
            print("GET", path_q, r.status_code, r.text[:300].replace("\n", " "), flush=True)
        return r

    def post(self, path_q, pairs, quiet=False):
        url = API + path_q
        ms = int(time.time() * 1000)
        can = zapi.canonical_post(url, pairs)
        sg = zapi.raw_sign(self.secret, can, ms)
        ts = ns.emu_timestamp(self.secret, ms)
        body = "&".join("%s=%s" % (k, v) for k, v in pairs)
        r = self.s.post(url, headers=self._hdr(ms, sg, ts, True), data=body.encode(), timeout=90)
        if not quiet:
            print("POST", path_q, r.status_code, r.text[:800].replace("\n", " "), flush=True)
        return r


# ---------------------------------------------------------------- 登录
def rsa_enc(pub_b64, text):
    k = RSA.import_key(base64.b64decode(pub_b64))
    return base64.b64encode(PKCS1_v1_5.new(k).encrypt(text.encode())).decode()


def cas_login(username, password, code_provider=input, dev=None):
    """完整 CAS 双因子登录 → 返回 5 段 JWT。code_provider 用于取短信码。"""
    import re
    dev = dev or device.pick(load_conf())
    s = requests.Session()
    s.verify = False
    s.headers.update({
        "User-Agent": device.cas_user_agent(dev),
        "X-Requested-With": "XMLHttpRequest",
    })
    # 1) 拿 system 字段 + 提交密码
    r = s.get(CAS + "/login", params={"service": SERVICE}, timeout=20)
    system = re.search(r'name="system"\s+value="([^"]+)"', r.text).group(1)
    enc = rsa_enc(RSA_PUB, password)
    j = s.post(CAS + "/accountLogin/base",
               data={"username": username, "inputpassword": enc, "captcha": "", "system": system},
               timeout=20).json()
    print("step1:", j.get("code"), j.get("msg") or "")
    if j.get("code") != "1":
        raise SystemExit("账号或密码不对")
    hide_phone = j["data"].get("hidePhone")
    # 2) 发短信
    sr = s.post(CAS + "/phoneLogin/doubleSendSms", data={"phone": hide_phone}, timeout=20).json()
    print("短信:", sr.get("msg"), "→", hide_phone)
    if sr.get("code") != "1":
        raise SystemExit("短信发送失败（可能有流控，等 60 秒再来）")
    # 3) 读验证码
    code = code_provider("请输入收到的 6 位短信验证码: ").strip()
    v = s.post(CAS + "/accountLogin/phone", data={"mobileCaptcha": code}, timeout=20).json()
    print("verify:", v.get("code"), v.get("msg") or "")
    if v.get("code") != "1":
        raise SystemExit("验证码错误或过期")
    # 4) 正式登录
    r = s.get(CAS + "/login", params={"service": SERVICE}, timeout=20)
    ex = re.search(r'name="execution"\s+value="([^"]+)"', r.text).group(1)
    enc = rsa_enc(RSA_PUB, password)
    form = {
        "username": username, "password": enc, "execution": ex, "_eventId": "submit",
        "geolocation": "", "loginType": "doubletelphone",
        "doubleLoginStep": "2", "doublePhoneLoginType": "phoneHasConfirmLogin",
        "system": system, "enableCaptcha": "N", "mobileCaptcha": code,
        "telphone": "", "telphoneCaptcha": "",
    }
    r2 = s.post(CAS + "/login", params={"service": SERVICE}, data=form, timeout=25, allow_redirects=True)
    m = re.search(r"getUserName\('([^']*)',\s*'([^']+)'\)", r2.text)
    if not m:
        open(os.path.join(HERE, "cas_last.html"), "w").write(r2.text)
        raise SystemExit("登录页没吐出 JWT，原文存在 cas_last.html")
    tok = m.group(2)
    open(TOKEN_FILE, "w").write(tok)
    print("JWT 已保存 →", TOKEN_FILE)
    print("学号:", m.group(1))
    return tok


# ---------------------------------------------------------------- 提交
def retry_call(label, fn):
    """断网自动重试，最多 2 次：第 1 次随机 1~10s，第 2 次随机 15~30s。"""
    for i in range(len(RETRY_DELAYS) + 1):
        try:
            return fn()
        except NET_ERRORS as e:
            if i >= len(RETRY_DELAYS):
                print("✗ %s 重试 %d 次仍失败：%s: %s"
                      % (label, i, type(e).__name__, str(e)[:150]), flush=True)
                raise
            lo, hi = RETRY_DELAYS[i]
            w = random.uniform(lo, hi)
            print("⚠ %s 网络异常（%s），%.1f 秒后第 %d 次重试…"
                  % (label, type(e).__name__, w, i + 1), flush=True)
            time.sleep(w)


def resolve_identity(name=None, xh=None, tok=None, conf=None):
    """姓名/学号优先级：命令行 > config.json > token 里的学号 > 交互输入。"""
    conf = load_conf() if conf is None else conf
    xh = xh or conf.get("xh") or (xh_from_token(tok) if tok else None)
    if not xh:
        xh = ask("学号（可写进 config.json 的 \"xh\"）: ", "xh")
    name = name or conf.get("name")
    if not name:
        name = ask("姓名（可写进 config.json 的 \"name\"）: ", "name")
    return name, xh


def submit(target_km=2.065, pace=344.0, name=None, xh=None,
           route_id="91", route_name="滨海田径场", begin=None, client=None,
           dry_run=False):
    c = client or Client()
    name, xh = resolve_identity(name, xh, c.tok)
    print("身份: %s %s" % (xh, name))
    print("设备: %s" % device.describe(c.dev, c.imei))
    print("UA:   %s" % c.ua)

    r = retry_call("sportsId", lambda: c.get("/api/l/v7/sportsId?", quiet=True))
    if r.json().get("code") != 200:
        raise SystemExit("sportsId 取不到，token 可能已失效 → 重新 login: " + r.text[:200])
    sid = r.json()["data"]
    print("sportsId:", sid)

    begin = begin or datetime.datetime.now()
    js, total_m, dur, lap_m, steps = cgtrack.build(
        xh, name, sid, begin, target_m=target_km * 1000.0, pace=pace,
        rng=random.Random(), route_name=route_name, route_id=route_id, sample_s=2,
        phone_version=c.phone_version)
    print("里程 %.2fkm（%.2f 圈 × %.1fm） 时长 %.0fs=%.1fmin 步数 %d 步频 %.1f/min "
          "均速 %s 配速 %s 采样点 %d"
          % (total_m / 1000, total_m / lap_m, lap_m, dur, dur / 60, steps,
             steps / (dur / 60), js["avgSpeed"], js["avgPace"], len(js["coordinate"])))

    if dry_run:
        out = os.path.join(HERE, "payload_dry.json")
        json.dump(js, open(out, "w"), ensure_ascii=False, indent=1)
        print("dry-run：payload 写到", out)
        return None

    # 服务端会校验"运动时长是否真的过去了"，必须先等够时间
    need = dur + 15
    print("等待 %.0f 秒（模拟真实运动耗时）..." % need, flush=True)
    t0 = time.time()
    tty = sys.stdout.isatty()
    while True:
        left = need - (time.time() - t0)
        if left <= 0:
            break
        time.sleep(min(30.0, left))
        if tty:
            print("  剩余 %.0f 秒" % max(0.0, need - (time.time() - t0)), flush=True)
    print("等待结束，开始提交", flush=True)

    jsp = {k: v for k, v in js.items() if k != "coordinate"}
    vp = zapi.encrypt_jsonsports(json.dumps(jsp, ensure_ascii=False, separators=(",", ":")), c.secret)
    vs = zapi.encrypt_jsonsports(json.dumps(js, ensure_ascii=False, separators=(",", ":")), c.secret)

    # 加密后的密文一次性算好；重试只重发同一份，避免重复等待
    r1 = retry_call("预检", lambda: c.post("/api/l/v6.1/prejudgment?", [("jsonsports", vp)], quiet=True))
    print("预检:", r1.status_code, r1.text[:600])
    r2 = retry_call("提交", lambda: c.post("/api/l/v7/savesports?", [("jsonsports", vs)], quiet=True))
    print("提交:", r2.status_code, r2.text[:900])
    json.dump(js, open(os.path.join(HERE, "last_payload.json"), "w"), ensure_ascii=False)
    return r2


# ---------------------------------------------------------------- CLI
def main():
    argv = sys.argv[1:]
    cmd = argv[0] if argv else "check"

    if cmd == "login":
        conf = load_conf()
        u = conf.get("xh") or input("学号/手机号: ").strip()
        p = input("密码: ").strip()
        tok = cas_login(u, p)
        # 登录后把学号和姓名顺手记进 config.json（学号来自 JWT，姓名靠 CAS 页或交互补）
        kv = {"xh": xh_from_token(tok) or u}
        if not conf.get("name"):
            keep = input("姓名（用于 payload，直接回车跳过）: ").strip()
            if keep:
                kv["name"] = keep
        save_conf(**kv)
        print("已写入", CONF_FILE)
        return

    if cmd == "init":
        # 一次性把身份信息写进 config.json，以后换账号只改这个文件
        # 用法：init                 交互式（回车保留原值）
        #       init <学号> <姓名>    非交互，直接写
        conf = load_conf()
        if len(argv) >= 2:
            u = argv[1].strip() or conf.get("xh")
            n = (argv[2].strip() if len(argv) > 2 else None) or conf.get("name")
        else:
            u = input("学号（回车保留 %s）: " % conf.get("xh", "空")).strip() or conf.get("xh")
            n = input("姓名（回车保留 %s）: " % conf.get("name", "空")).strip() or conf.get("name")
        d = save_conf(**{k: v for k, v in (("xh", u), ("name", n)) if v})
        print(json.dumps(d, ensure_ascii=False, indent=1))
        print("→", CONF_FILE)
        return

    if cmd == "device":
        # 查看机型池 / 抽一条看看效果
        # 用法：device            随机抽一条打印
        #       device --list     列出整个池子
        #       device --set M    把机型固定为 M（写进 config.json）
        #       device --random   清掉 config.json 里的固定值，恢复每次随机
        conf = load_conf()
        if "--list" in argv:
            for x in device.pool():
                print("  %-12s %-8s Android %-2s SDK %-2s %s"
                      % (x["model"], x["manufacturer"], x["release"], x["sdk"], x["build_id"]))
            print("\n当前固定值:", conf.get("device") or "（未固定，每次随机）")
            return
        if "--set" in argv:
            i = argv.index("--set")
            save_conf(device=argv[i + 1])
            print("已固定机型:", argv[i + 1])
            return
        if "--random" in argv:
            d = load_conf()
            d.pop("device", None)
            with open(CONF_FILE, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
            print("已恢复随机机型")
            return
        dev = device.pick(conf)
        print(device.describe(dev, device.imei_of(conf)))
        print("UA:", device.user_agent(dev))
        print("phoneVersion:", device.phone_version(dev))
        return

    if cmd == "token":
        # 手工录入：把 CAS 页里 getUserName('学号','<JWT>') 的第二参数粘进来即可
        tok = argv[1].strip() if len(argv) > 1 else input("粘贴 JWT（5 段，用 . 分隔）: ").strip()
        p = tok.split(".")
        if len(p) != 5:
            raise SystemExit("不是 5 段 JWT，长度 %d" % len(p))
        open(TOKEN_FILE, "w").write(tok)
        print("已写入", TOKEN_FILE)
        Client().get("/api/l/v6/currentTimeMillis?")
        return

    if cmd == "check":
        c = Client()
        left = c.exp - int(time.time())
        print("token 过期时间:", datetime.datetime.fromtimestamp(c.exp).strftime("%Y-%m-%d %H:%M:%S"),
              "剩余 %.1f 小时" % (left / 3600) if left > 0 else "（已过期）")
        c.get("/api/l/v6/currentTimeMillis?")
        return

    if cmd == "save":
        km, pace = 2.065, 344.0
        name = xh = None
        rest = argv[1:]

        def take(flag):
            """取 --flag VALUE 并从 rest 里删掉。"""
            if flag in rest:
                i = rest.index(flag)
                v = rest[i + 1]
                del rest[i:i + 2]
                return v
            return None

        v = take("--pace")
        if v:
            pace = float(v)
        name = take("--name")
        xh = take("--xh")
        nums = [a for a in rest if not a.startswith("--")]
        if nums:
            km = float(nums[0])
        if km < 2.0:
            print("⚠ 学校下限 2.0km，%.2fkm 会被判「未达到指定公里数」" % km)
        submit(target_km=km, pace=pace, name=name, xh=xh, dry_run="--dry" in argv)
        return

    if cmd == "detail":
        c = Client()
        c.get("/api/l/v7/sport/detail?sportId=" + argv[1])
        return

    print(__doc__)


if __name__ == "__main__":
    main()
