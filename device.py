#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
device.py —— 机型指纹池 / UA / phoneVersion / imei 生成
=====================================================

为什么要有这个模块
------------------
旧版在 cgsubmit.py 里写死了三样东西，全部来自抓包那台真机：

    IMEI          = "<UUID>"           # 由那台机器的 android_id 派生
    UA            = "<app>/<ver>(Linux;Android <release>)"
    PHONE_VERSION = "<型号>,<SDK>,<release>|<app版本>"

换成别的机器跑、或者把脚本给别人用，这些值就是别人的指纹，既不像真的
（同一 imei 从多个出口 IP 提交），也把自己的机型漏出去了。现在改成：

  * 机型池在 devices.json，每次启动随机挑一条；
  * imei 每次随机生成 UUID（与服务端语义一致，见下）；
  * 想固定住就在 config.json 里写 "device" / "imei"，写谁用谁。

服务端到底怎么用这几个头（反编译结论，供对照）
----------------------------------------------
  net/crigh/library/base/BaseApplication.java:54
      setUserAgent() = String.format("%s/%s(Linux;Android %s;%s/%s)",
                                     "cgapp", versionName, Build.VERSION.RELEASE,
                                     Build.MANUFACTURER, Build.ID)
  → 官方 UA 是 cgapp/<版本>(Linux;Android <release>;<厂商>/<Build.ID>)

  p036/p037/p054/p058/C0781.java:101
      return Build.MODEL + "," + Build.VERSION.SDK_INT + ","
             + Build.VERSION.RELEASE + "|" + versionName
  → phoneVersion 是「型号,SDK,Android版本|App版本」

  p036/p037/p038/p053/C0713.java:65-72
      m4591() = TextUtils.isEmpty(m4592()) ? m4589() : m4594(m4592())
      m4592() = Settings.Secure.getString(cr, "android_id")
      m4594(s) = new UUID(s.hashCode(), s.hashCode() << 32).toString()
      m4589() = UUID.randomUUID()  + 持久化
  → imei 头本质是 UUID（不是 15 位 IMEI 号），有 android_id 就由它确定性派生，
    没有就随机一个。我们随机生成 UUID4 与之等价。

用法
----
    import device
    dev  = device.pick()                    # 随机一条机型
    ua   = device.user_agent(dev)           # 请求头 User-Agent
    pv   = device.phone_version(dev)        # payload 的 phoneVersion
    imei = device.new_imei()                # 请求头 imei

    dev  = device.pick(conf)                # 尊重 config.json 的 "device"
    imei = device.imei_of(conf, dev)        # 尊重 config.json 的 "imei"
"""
import json
import os
import random
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
POOL_FILE = os.path.join(HERE, "devices.json")

APP_VERSION = "3.0.1"        # 抓包时的 App 版本，与 payload 里的 |3.0.1 对应
TARGET_SDK = 28              # 该 APK 的 targetSdkVersion（仅备查）

# devices.json 读不到时的兜底池（保持脚本单独拷走也能跑）
_FALLBACK = [
    {"model": "23127PN0CC", "manufacturer": "Xiaomi",  "release": "14", "sdk": 34, "build_id": "UKQ1.231003.002"},
    {"model": "PHK110",     "manufacturer": "OnePlus", "release": "13", "sdk": 33, "build_id": "TP1A.220905.001"},
    {"model": "V2241A",     "manufacturer": "vivo",    "release": "13", "sdk": 33, "build_id": "TP1A.220624.014"},
    {"model": "SM-S9110",   "manufacturer": "samsung", "release": "14", "sdk": 34, "build_id": "UP1A.231005.007"},
]

_pool_cache = None


def pool():
    """读机型池；文件不存在或解析失败就用兜底池。"""
    global _pool_cache
    if _pool_cache is not None:
        return _pool_cache
    try:
        with open(POOL_FILE, encoding="utf-8") as f:
            d = json.load(f)
        lst = d.get("devices") or []
        _pool_cache = [x for x in lst if x.get("model") and x.get("manufacturer")] or _FALLBACK
    except Exception:
        _pool_cache = _FALLBACK
    return _pool_cache


def pick(conf=None, model=None):
    """随机挑一条机型。

    conf 里有 "device"（型号字符串，或直接给一条 dict）时优先用它，
    这样想固定机型的人不用改代码。model 参数优先级最高。
    """
    want = model
    if want is None and conf:
        want = conf.get("device")
    if isinstance(want, dict) and want.get("model"):
        return dict(want)
    if want:
        for x in pool():
            if x["model"] == want:
                return dict(x)
        # 池里没有：当成完整型号字符串用，其余字段取一个随机条目补齐
        base = dict(random.choice(pool()))
        base["model"] = want
        return base
    return dict(random.choice(pool()))


def user_agent(dev, app_version=APP_VERSION):
    """App 请求头的 User-Agent，严格照 BaseApplication.setUserAgent() 的格式。"""
    return "cgapp/%s(Linux;Android %s;%s/%s)" % (
        app_version, dev["release"], dev["manufacturer"], dev["build_id"])


def phone_version(dev, app_version=APP_VERSION):
    """payload 里的 phoneVersion：型号,SDK,Android版本|App版本。"""
    return "%s,%s,%s|%s" % (dev["model"], dev["sdk"], dev["release"], app_version)


def cas_user_agent(dev):
    """CAS 网页登录用的浏览器 UA，跟着同一台机型走（原来是那台小米写死的）。"""
    return ("Mozilla/5.0 (Linux; Android %s; %s %s) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
            % (dev["release"], dev["manufacturer"], dev["model"]))


def new_imei():
    """随机 UUID4 —— 与服务端语义一致（imei 头就是 android_id 派生的 UUID）。"""
    return str(uuid.uuid4())


def imei_of(conf, dev=None):
    """config.json 里写了 "imei" 就用它，否则现场随机一个。"""
    v = (conf or {}).get("imei")
    if v:
        return str(v)
    return new_imei()


def describe(dev, imei=None):
    """一行摘要，方便打印日志确认这次用的是哪台机器。"""
    s = "%s %s (Android %s, SDK %s, %s)" % (
        dev["manufacturer"], dev["model"], dev["release"], dev["sdk"], dev["build_id"])
    if imei:
        s += "  imei=%s" % imei
    return s


if __name__ == "__main__":
    for _ in range(5):
        d = pick()
        print(describe(d, new_imei()))
        print("   UA:", user_agent(d))
        print("   PV:", phone_version(d))
