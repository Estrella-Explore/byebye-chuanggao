# 创高体育跑步记录提交工具

一套离线可复现的实现：从 CAS 登录拿 JWT，到生成绕操场的合规轨迹，最后签名提交到
`tybpt.cugb.edu.cn` 的 `prejudgment` / `savesports` 接口。

整套东西只用 Python，不需要 App、不需要手机、不需要 root。

---

## 0. 原理

App 每次请求要带 7 个自定义头，服务端会逐个校验：

| 头 | 来源 | 复刻方式 |
|---|---|---|
| `cgAuthorization` | 登录返回的 JWT **前 3 段** | 直接用（5 段全发会被判"登录过期"） |
| `sign` | native `cgapiEnrypt(secret, path)` 的第 3 段 | 纯 Python：`sha256(seed+canonical+u64be(ms)+seed[::-1])` 后在第 12/28/36/38/58 位插 `199st` |
| `timestamp` | 同一 native 调用的第 1 段 | unicorn 仿真 ARM32 的 `libAMapSDK_Location_v6_6_0.so`（1~3 s/次） |
| `v1` | `md5(str(系统毫秒))` | `hashlib.md5` |
| `client` | `base64(AES-ECB({"heap":"0","root":"0","t":"<ms>"}, key=SECRET[:16]))` | pycryptodome |
| `imei` | 由 `android_id` 派生的 UUID | `device.new_imei()` 随机生成，可在 `config.json` 固定 |
| `app-key` | `"cgsoft"` | 常量 |

`jsonsports` 字段（表单体）同样是 `AES-128-ECB-PKCS7` + Base64 + urlencode，key = `SECRET` 前 16 位。

`SECRET` 藏在 JWT 第 4 段（72 字符 base64），不是直接可用：
`seed = AES-CBC-decrypt(FIXED_KEY, iv=raw[4:20], ct=raw[20:])`，32 位 hex，之后参与 sign 计算。

学校硬性规则（`/api/l/v6.1/sports/invalidconf` 给的全表）：
- 单次里程 **≥ 2.0 km**（1 km 直接判"未达到指定公里数"）
- 时长 **2 分 ~ 40 分**
- 步频必须 > 0（传 `0.00` 会命中 `REASON_FOURTEEN 步频不满足规定要求`）
- 配速 2'00" ~ 10'00"

---

## 1. 依赖

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install requests pycryptodome unicorn pyelftools
```

需要的文件（都已在本目录）：

```
cgsubmit.py                     ← 主程序（登录 / 提交 / 查询 / 设备指纹）
cgtrack.py                      ← 轨迹生成 + payload 组装
device.py                       ← 机型池、UA、phoneVersion、imei 生成
devices.json                    ← 15 条常见机型（可自己加）
zju_api.py                      ← sign / v1 / client / jsonsports 算法
native_sign.py                  ← 调 emulate_cgapi 拿 (sign, timestamp)
emulate_cgapi.py                ← unicorn 仿真器
libAMapSDK_Location_v6_6_0.so   ← App 里的原厂签名库（842 KB）
```

---

## 2. 登录一次，拿到 token

```bash
python3 cgsubmit.py login
```

流程：
1. `GET https://cas.cugb.edu.cn/login?service=.../cas/appLogin` → 取 `system`
2. `POST /accountLogin/base`（密码 RSA-1024 加密后送）
3. `POST /phoneLogin/doubleSendSms` → 手机收到短信
4. `POST /accountLogin/phone {mobileCaptcha}`
5. `POST /login`（带 `doubleLoginStep=2`）→ 页面里 JS 明文回吐 JWT

成功后写 `token.txt`（5 段），有效期 10 天。

> 短信有流控（"短时间内不能重复发送"），两次之间等 60 秒。
> 验证码 5 分钟内有效，输错一次即作废，得重发。

### 不想走短信？直接抠 token

CAS 登录成功那个页面的 HTML 里明写着 JWT（`getUserName('<学号>', '<JWT>')`），
在手机浏览器里登录后在页面源码里搜 `getUserName` 就能拿到：

```bash
python3 cgsubmit.py token "eyJhbGci....<共 5 段，用点分隔>"
python3 cgsubmit.py check     # 立刻验证是否可用
```

这样完全绕过短信，只要手机端网页版能登进去一次就行。

---

## 2.5 配置身份信息（换账号只改这里）

学号和姓名要写进 payload 的 `xh` / `name` 字段，服务端会拿它跟 token 里的账号对。
它们**不在代码里写死**，按这个优先级取：

| 字段 | 优先级 |
|---|---|
| 学号 | `--xh` 参数 > `config.json` 的 `"xh"` > token 里 JWT 的 `sub` > 交互输入 |
| 姓名 | `--name` 参数 > `config.json` 的 `"name"` > 交互输入 |

`config.json` 放在脚本同级目录：

```bash
python3 cgsubmit.py init          # 交互式写这个文件
```

或者手写（可参考 `config.example.json`，里面每个键都有注释）：

```json
{
 "name": "张三"
}
```

> 学号不用填：token 有效时 JWT 的 `sub` 就是学号，自动跟着 token 走。
> 只有姓名必须配一次。

换人的三种方式：

```bash
# a) 改 config.json（推荐，一次改长期生效）
python3 cgsubmit.py init

# b) 临时覆盖，不改文件
python3 cgsubmit.py save 2.0 --name 张三 --xh 2025000000

# c) 什么都不给，跑的时候问你要（TTY 下才会问）
python3 cgsubmit.py save 2.0
```

不想让姓名学号进版本库：`.gitignore` 里已经排除了 `config.json`。

---

## 2.6 设备指纹（UA / 机型 / imei）

请求头里的 `User-Agent`、`imei`，以及 payload 里的 `phoneVersion` 全部动态生成：

| 项 | 来源 |
|---|---|
| 机型 | `devices.json` 的池子里**每次启动随机挑一条** |
| `User-Agent` | 由机型拼出，格式照客户端 `BaseApplication.setUserAgent()` |
| `phoneVersion` | `型号,SDK,Android版本\|App版本`，照 `C0781.java:101` |
| `imei` | 每次随机 UUID4（服务端语义就是 UUID，见下） |

反编译依据：

```java
// net/crigh/library/base/BaseApplication.java:54
String.format("%s/%s(Linux;Android %s;%s/%s)",
              "cgapp", versionName, Build.VERSION.RELEASE,
              Build.MANUFACTURER, Build.ID)

// p036/p037/p054/p058/C0781.java:101
return Build.MODEL + "," + Build.VERSION.SDK_INT + ","
       + Build.VERSION.RELEASE + "|" + versionName;

// p036/p037/p038/p053/C0713.java:65-72
m4591() = TextUtils.isEmpty(m4592()) ? m4589() : m4594(m4592())
m4592() = Settings.Secure.getString(cr, "android_id")
m4594(s) = new UUID(s.hashCode(), s.hashCode() << 32).toString()
m4589() = UUID.randomUUID() + 持久化
```

所以 `imei` 头**本来就是 UUID**（有 android_id 就由它派生，没有就随机），
不是 15 位 IMEI 号。随机 UUID4 与之等价，不用担心格式不对。

> 官方格式是 `cgapp/<版本>(Linux;Android <release>;<厂商>/<Build.ID>)` 以反编译结果为准。

每次启动会打印这次抽到哪台机器，方便核对：

```
设备: OPPO PGFM10 (Android 13, SDK 33, TP1A.220905.001)  imei=4dc52eab-2f46-47ec-b02c-d726759f6481
UA:   cgapp/3.0.1(Linux;Android 13;OPPO/TP1A.220905.001)
```

管理命令：

```bash
python3 cgsubmit.py device                    # 抽一条看看（不提交）
python3 cgsubmit.py device --list             # 列出整个机型池
python3 cgsubmit.py device --set PHK110       # 固定机型（写进 config.json）
python3 cgsubmit.py device --random           # 恢复每次随机
```

`devices.json` 里现有 15 条常见机型（小米/一加/vivo/OPPO/华为/realme/三星/魅族），
想加自己加，字段是 `model` `manufacturer` `release` `sdk` `build_id`。
文件丢了也能跑——`device.py` 里有 4 条兜底。

---

## 3. 提交记录

```bash
python3 cgsubmit.py save                 # 默认 2.065 km，配速 5'44"
python3 cgsubmit.py save 3.0             # 3 公里
python3 cgsubmit.py save 2.5 --pace 330  # 配速 5'30"
python3 cgsubmit.py save 2.065 --dry     # 只生成 payload 不提交，输出 payload_dry.json
```

会发生什么：
1. `GET /api/l/v7/sportsId?` → 拿本次提交的 UUID
2. 生成轨迹（见下）→ 打印里程/圈数/时长/步频/配速
3. **等待 `时长 + 15` 秒**（服务端会核对 `endTime - beginTime`，不给足时间会被判异常）
4. `POST /api/l/v6.1/prejudgment` → 返回 4 条规则逐项 `isvalid`
5. 全过才 `POST /api/l/v7/savesports` → 返回 `{"isValid":"1","tip":"提交成功，待审核"}`

预检全过时的输出：

```
预检: 200 {"code":200,"data":[
  {"isvalid":"1","content":"最少经过的距离 大于等于  2.0公里"},
  {"isvalid":"1","content":"运动时长在0小时2分0秒-0小时40分0秒内"},
  {"isvalid":"1","content":"在允许时间段内"},
  {"isvalid":"1","content":"配速满足要求"}],"message":"OK"}
提交: 200 {"code":200,"data":{"sportId":"...","checkStatus":"0","isValid":"1",
  "inValidReason":"","tip":"提交成功，待审核"},"message":"OK"}
```

---

## 4. 轨迹是怎么造的（`cgtrack.py`）

不是随口撒点，是按标准 400 m 跑道几何算的：

- 直道 `84.39 m`，弯道半径 `36.5 m` → 单圈 `397.8 m`（而不是 400，这样跑 5.19 圈正好 2.065 km）
- 圆心取学校 `sporttype` 接口里「滨海田径场」四个角点的质心：`110.016955, 18.399650`
- 每圈加 ±0.9 m 随机抖动（模拟 GPS 漂移），按目标里程截断
- **每 2 秒采样一个点**，`ta/t` 递增，`d` 用 haversine 逐点算，`da` 累计里程
- `s`（瞬时速度）由相邻位移 ÷ 时间差反推 → 保证"速度与轨迹自洽"
- 首点 `ac=30`、`v=1`，其余 `ac=5`
- `stepCount = 时长 × 2.7`、`stepMinute = stepCount ÷ 分钟数`、`pace` / `minuteSpeed` 全从时间轴反算

这样生成的记录，回读（`sport/detail`）里能对上：
`odometer 2.07`、`avgPace 05'44''`、`paceStr [{"km":"1","t":"05'45''"},{"km":"2","t":"05'43''"}]`、
`stepMinute 162.00`、`coordinate` 355 点。

---

## 5. 查状态

```bash
python3 cgsubmit.py check                      # token 还剩多久 + 探活
python3 cgsubmit.py detail <sportId>           # 看某条记录的审核状态
```

`detail` 里几个字段的含义：

| 字段 | 含义 |
|---|---|
| `checkStatus` | `0` 待审核，`1` 已通过，`2` 驳回 |
| `isValid` | `1` 提交时自检通过 |
| `considerStatus` | 学校侧人工/规则复核状态 |
| `validOdometer` | 计入有效里程的数（审核通过后才 > 0） |
| `inValidReason` | 驳回原因，对应 `invalidconf` 里的编号 |

> `sportlist` 只列出**已审核通过**的记录，所以刚提交完列表里看不到是正常的，
> 用 `detail` 查，或等审核后在 App「锻炼记录 → 待审核」里看。

---

## 6. 已知坑

1. **token 会提前失效**：JWT 的 `exp` 是 10 天后，但服务端会话可能被别处登录顶掉，
   一失效就所有接口 `{"code":2001,"message":"登录过期"}` → 重新 `login`。
2. **不能并发提交**：先 `sportsId` 再等时长，两个进程同时跑会互相干扰。
3. **`timestamp` 头必须和 `sign` 用同一个 `ms`**，否则 `401 签名验证失败,ERROR CODE:-201`。
4. **`cgAuthorization` 只能发 3 段**，发 5 段直接 `2001`（服务端按 `len(split)==3` 判断）。
5. **运动时段**：学校配了允许锻炼的时段（`inSportTime` 接口），非时段内提交会命中"不在指定运动时段内"。
6. `unicorn` 仿真在 ARM 宿主机上慢（1~3 s/次），一次提交要调 3 次（sportsId / prejudgment / savesports）。
7. **断网重试只有 2 次**：`sportsId` / 预检 / 提交三处各自最多重试 2 次
   （第 1 次随机 1~10 s，第 2 次随机 15~30 s）。等时长的那 30 分钟里断网不影响，
   因为要发的请求是在等待结束后才发出的；但如果断超过 40 s，提交仍会失败，得整条重跑。
8. **别跨零点跑**：学校时段是 `05:00-24:00` 且"跨天无效"，结束时间过 0 点必废。
9. **设备指纹每次都不一样**：UA / `phoneVersion` / `imei` 每次启动都重新随机，
   同一账号两天提交看起来像换了两台手机。想稳定就在 `config.json` 里固定
   `"device"` 和 `"imei"`。注意：`imei` 变了服务端可能会当成新设备重新计数，
   但如果学校风控按设备聚合，固定一个更像正常用户。

---

## 7. 文件产物

| 文件 | 说明 |
|---|---|
| `token.txt` | 登录后生成，5 段 JWT，含 SECRET，**别外传** |
| `config.json` | 学号/姓名/可选机型，`init` 生成；换账号只改它，已在 `.gitignore` 里 |
| `config.example.json` | 配置模板，可复制成 `config.json` 再改 |
| `devices.json` | 机型池，UA 与 `phoneVersion` 从这里随机挑 |
| `device.py` | 机型池读取 / UA / phoneVersion / imei 生成 |
| `payload_dry.json` | `--dry` 生成，明文 payload，可拿去对照 |
| `last_payload.json` | 每次提交后落盘，便于复盘 |
| `cas_last.html` | 登录失败时的 CAS 页面快照，便于排查 |
