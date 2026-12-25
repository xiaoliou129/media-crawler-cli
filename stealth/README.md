# stealth —— 反爬识别辅助

独立目录，主程序通过 `crawler/stealth.py` 桥接层按需加载；不可用或出错时自动回退
`requests`，不影响原有功能。目前包含四部分：

1. **`tls_client.exe`**：用 msys2 g++ 编译的 TLS 指纹客户端，模拟 Chrome 的 TLS 套件/曲线与请求头。
2. **`tls_fetch.py`**：Python 封装，支持 `curl_cffi` / `exe` 双后端、自动回退、重试与原子下载。
3. **`stealth.js`**：无头 Edge/Chromium 的反检测注入脚本（主程序用 `--stealth-js` 开启，默认关闭）。
4. **`browser.py` / `fingerprint.py`**：纯标准库 CDP 无头浏览器，以及一致的设备指纹（UA/UA-CH、屏幕、时区、WebGL、硬件）。

---

## 一、TLS 客户端

### 编译

```bat
build.bat
```

依赖 msys2（ucrt64）：

```bash
pacman -S mingw-w64-ucrt-x86_64-gcc mingw-w64-ucrt-x86_64-curl
```

`build.bat` 编译后会把 exe 依赖的 18 个 msys2 DLL（libcurl / OpenSSL / nghttp2 等，
约 14 MB）复制到本目录，所以**编译完直接运行即可，不需要设置 PATH**。

> 这样也避免了另一种坑：PATH 里若有其它软件自带的旧版 `libcurl-4.dll`（比如基于
> OpenSSL 3、不支持 `X25519MLKEM768`），exe 会优先加载它并报
> `Could not use specified SSL cipher`。Windows 会优先从 exe 所在目录找 DLL。
>
> DLL 复制依赖 msys2 自带的 `bash` / `ldd`。如果 build.bat 提示跳过，仍需把
> `C:\msys64\ucrt64\bin` 加进 `PATH`（`tls_fetch.py` 会自动补上）。

### 用法

```bat
tls_client.exe https://example.com/
tls_client.exe -i -o page.html "https://example.com/api?x=1"
tls_client.exe --profile firefox --cookie "a=1; b=2" --referer https://example.com/ https://example.com/
tls_client.exe --http1 --timeout 10 https://example.com/
tls_client.exe --meta out.txt -D headers.txt -o body.bin --retry 2 https://example.com/
```

| 参数 | 说明 |
|---|---|
| `-o FILE` | 正文写入文件（流式落盘；`-i -o` 时先写临时文件，最后拼上头，仍不进内存） |
| `-i` | 输出状态行 + 响应头（放在正文前；输出到 stdout 时正文会缓冲在内存） |
| `-D FILE` | 只写最终响应头（重定向不会混入中间响应） |
| `--meta FILE` | 写机器可读结果：`status/url/content_type/http_version/tls/cipher/alpn/bytes` |
| `-H "K: V"` | 追加请求头，可重复 |
| `--ua/--referer/--cookie/--data` | 常用请求头与 POST 体 |
| `--profile` | `chrome`(默认) / `firefox` / `safari` / `none` |
| `--http1` | 强制 HTTP/1.1（默认协商 h2） |
| `--head` / `-I` | 只取响应头；忽略 `-o`，不会创建空文件 |
| `--timeout` / `--connect-timeout` | 总超时 / 连接超时（秒） |
| `--retry N` | 网络失败重试次数 |
| `--no-compress` | 不发送 `Accept-Encoding`，也不自动解压 |
| `--proxy` | 代理 |
| `--insecure` | 跳过证书校验（调试用） |

退出码：`0` 成功，`1` HTTP ≥ 400，`2` 网络/TLS 错误。

> `--meta` / `[tls]` 摘要里的 TLS 版本、套件、ALPN 取自**最终响应所在的连接**。
> 跟随 302 跳到另一台主机时，会在新响应开始时重新读取，不会记录重定向前的握手。
> 已用本地 TLS 1.2 → TLS 1.3 的重定向验证：最终记录为 `TLSv1.3 / TLS_AES_256_GCM_SHA384`。

### Python 调用

```python
from stealth.tls_fetch import fetch, download, available

if available():
    resp = fetch("https://example.com/", cookie="a=1", retries=2)
    print(resp.status, resp.url, resp.meta["tls"])
    print(resp.text[:100])
    resp.json()          # 自动按 charset 解码

    download("https://x/a.webp", "a.webp", referer="https://x/")
```

`fetch()` 返回 `Response(status, headers, body, url, meta, stderr)`，
HTTP ≥ 400 不抛异常（看 `.status`），网络/TLS 失败抛 `TlsClientError`。

#### 两种后端

| `backend` | 实现 | 指纹 |
|---|---|---|
| `"auto"`（默认） | 装了 curl_cffi 就用它，否则用 exe；curl_cffi 出错会自动回退 exe | 优先真 Chrome |
| `"curl_cffi"` | [curl_cffi](https://github.com/lexiforest/curl_cffi)（BoringSSL） | GREASE、扩展顺序、HTTP/2 与 Chrome 一致，JA3/JA4 可过严格校验 |
| `"exe"` | 本目录自编译的 `tls_client.exe`（OpenSSL） | 只能接近 Chrome，见下方差异 |

```bash
pip install curl_cffi
```

```python
resp = fetch(url, backend="curl_cffi", impersonate="chrome136")
resp = fetch(url, backend="exe")                 # 强制用自编译客户端
```

`impersonate` 默认按 `profile` 映射：`chrome → chrome136`、`firefox → firefox135`、
`safari → safari184`。**不要用 `"chrome"`**：curl_cffi 会把它解析成最新版（146），
B 站等站点会直接返回风控灰页（1374 B）；固定 `chrome136` 实测返回完整首页。

常用参数：

```python
resp = fetch(
    url,
    headers={"X-Client": "demo"},   # 与内置头合并，同名不重复追加
    cookie={"a": "1"},              # 也接受 "a=1; b=2" 字符串
    data="",                        # 空字符串也会发 POST
    timeout=30,                     # 总超时
    connect_timeout=5,              # 不传则 max(1, min(timeout, 10))
    retries=2,                      # 网络错误 / 429 5xx 自动退避重试
    retry_statuses=(503,),          # 覆盖默认可重试状态码
    profile="firefox",              # chrome / firefox / safari / none
    http1=True, no_compress=True,
)
```

`download(url, path)` 是**原子写**：先写 `.<name>.part`，成功才 `os.replace`；
失败会删除临时文件，不会留下半截文件。

需要复用连接时用 `Session`：

```python
with Session(profile="chrome", backend="auto") as s:
    s.fetch("https://a/")
    s.fetch("https://b/")
    s.download("https://c/x.jpg", "x.jpg")
```

`Response` 行为：

- `resp.headers` 是合并后的 dict；多值头（`Set-Cookie`）用换行分隔，
  完整列表看 `resp.headers_multi["set-cookie"]` 或 `resp.cookies`。
- `resp.text` / `resp.json()` 按 charset 解码，`json()` 会去掉 UTF-8 BOM。
- HTTP ≥ 400 不抛异常；网络/TLS 失败抛 `TlsClientError`。

抖音分享页需要移动端 UA，否则会跳到桌面首页：

```python
MOBILE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
          "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
resp = fetch("https://www.iesdouyin.com/share/video/<id>/", ua=MOBILE, cookie=cookie)
```

已实测：该方式能取到 `_ROUTER_DATA`（5 张图），并用 `download()` 下到无水印原图
（100,494 B，与 `requests` 版本一致）。

### 测试

```bash
python -m unittest stealth.test_tls_fetch -v
```

31 个离线用例（参数拼装、最后响应头/obs-fold、多值 `Set-Cookie`、`http_version` 映射、
charset 与 BOM、超时余量、路径解析、错误处理、原子下载、重试策略、`Session` 复用、
curl_cffi 后端与 auto 回退），不需要网络和 exe。

### 实测指纹（本机 2026-12，`tls.browserleaks.com/json`）

| 后端 | JA3 | JA4 |
|---|---|---|
| `curl_cffi`（chrome136） | `669a7ae9fde7927faa6897ab038d1794` | `t13d1516h2_8daaf6152771_d8a2da3f94cd` |
| `tls_client.exe`（OpenSSL） | `2fe519809e0ea7469db980bd5d9139d7` | `t13d1513h2_8daaf6152771_6d4fccf7b2ef` |

curl_cffi 的 JA3/JA4 与真实 Chrome 一致（带 GREASE、扩展顺序相同），
exe 只能做到“接近”。主流站点实测（同一台机器、同一网络）：

```
zhihu        curl_cffi=403/650B     exe=403/650B     <- JS 挑战页, 纯 TLS 过不了
weibo        curl_cffi=200/9486B    exe=200/9486B
xiaohongshu  curl_cffi=200/191729B  exe=200/191522B
toutiao      curl_cffi=200/4911B    exe=200/4911B
douban       curl_cffi=200/147498B  exe=200/147492B
jd           curl_cffi=200/35949B   exe=200/35949B
taobao       curl_cffi=200/93269B   exe=200/93269B
bilibili     curl_cffi=200/160857B  exe=200/158817B
```

知乎的 403 是 ZSE 风控，需要执行 JS 生成签名或带登录 Cookie，TLS 层改不了；
其余站点两种后端都能拿到完整页面。

exe 已对齐的部分：

- TLS 1.2 套件顺序与 Chrome 完全一致（`4865-4866-4867-49195-...-53`）
- 曲线顺序一致（`X25519MLKEM768, X25519, P-256, P-384`）
- HTTP/2、Chrome 的 `User-Agent`、`sec-ch-ua`、`Sec-Fetch-*` 等请求头
- `chrome` profile 自动附带 `sec-ch-ua` / `sec-ch-ua-mobile` / `sec-ch-ua-platform`（`-H` 可覆盖），`firefox` / `safari` / `none` 不自动发送；请求头按 `kChromeHeaderOrder` 排序

exe 仍然不一致的部分（OpenSSL 限制）：

- 无法发送 **GREASE**（Chrome 的 `0xdada` 套件 / `0x5a5a` 曲线 / `0x3a3a` 扩展）
- **扩展顺序和扩展集合**不同：Chrome 有 `session_ticket(35)`、`SCT(18)`、`ECH(65037)`、
  `ALPS(17613)`、`status_request(5)` 等，OpenSSL 不发或顺序固定
- 因此 JA3/JA4 哈希无法与 Chrome 完全相同

结论：**exe 能过大多数只看套件/曲线/请求头的站点，但过不了严格比对 JA3 全串的风控；
要过严格校验请用 `backend="curl_cffi"`（BoringSSL），它才是真正的 Chrome 指纹。**

> 本机装有 FastGithub，会把部分域名劫持到本地 MITM，测指纹时请直连目标站。

### 保持 Cookie 的会话

`tls_fetch.Session` 会在多次请求间保留 Cookie：curl_cffi 后端用自身 Cookie 池；
exe 后端没有连接池，库会手动解析 `Set-Cookie` 并在下一次请求带上。

抖音单作品就是靠这个：分享页第一次请求由服务端下发匿名 `ttwid`，同一会话再请求一次，
SSR 才会返回 `_ROUTER_DATA.videoInfoRes.item_list`。主程序入口是
`crawler/stealth.py::session()`，因此单个作品不需要用户提供 Cookie。

---

## 二、反检测 JS

`stealth.js` 只做低风险的三件事（避免过度伪造反而暴露）：

- 删除 `navigator.webdriver` 原型属性（`'webdriver' in navigator` 为 `false`，读取返回 `undefined`）
- 补齐 `window.chrome`：`runtime`（含 `connect/sendMessage/getManifest` 与 `onMessage` 等事件对象）、
  `app`（`InstallState`/`RunningState`/`getDetails`）；不伪造现代 Chrome 已移除的 `csi` / `loadTimes`；伪造函数带 `[native code]` 的 `toString`
- `navigator.languages` 缺失时补 `zh-CN,zh,en`

接入方式：主程序 `CrawlerTool.py auto <抖音主页> --stealth-js` 时，
`crawler/douyin.py::_stealth_script()` 读取本文件并通过
`Page.addScriptToEvaluateOnNewDocument` 注入；**默认关闭**。

手动试验：

```python
cdp.call("Page.addScriptToEvaluateOnNewDocument", source=js)
```

> 实测警告：注入后抖音主页会渲染出 0 个作品（不注入时正常）。说明抖音对这类
> JS 改写有检测或页面逻辑被影响，因此不默认启用，只作为实验脚本保留。
> 想继续调，可先只保留 `navigator.webdriver` 一项逐步二分。

---

## 三、无头浏览器

`browser.py` 用标准库直接说 CDP，驱动本机 Edge/Chrome，无 selenium/playwright 依赖。

```python
from stealth.browser import Browser

with Browser(headless=True, stealth_js=True) as page:
    page.goto('https://example.com/')
    page.wait_for("document.querySelector('h1')")
    print(page.title(), page.challenge())
    page.screenshot('shot.png', full_page=True)
```

能力：

- `goto/evaluate/html/title/scroll`、`wait_for(表达式)`
- `click(selector)`、`fill(selector, value)`、`type_text()`、`press('Enter')`、`screenshot()`
- Cookie 注入：`set_cookies({...}, domain='.douyin.com')`
- 网络拦截：`capture('/aweme/post', json_only=True)` / `wait_capture(...)`，
  直接拿页面 XHR 的 JSON 正文，省去 DOM 解析和签名
- 默认使用桌面 Chrome UA（含 `userAgentMetadata`），可用 `set_user_agent()` 覆盖
- `challenge()` 检测验证码/安全验证页（iframe 或页面文案，按可见性判断）
- `profile_dir=...` 复用持久浏览器配置（Cookie/localStorage）；默认建临时目录，关闭即删
- `disable_gpu=False` + `extra_args=[...]` 可开启 GPU/自定义 Chromium 参数
- `screenshot()` 截图、`json_items` 解析常见列表字段

主程序接入：抖音主页枚举优先走网络拦截（`crawler/douyin.py::_douyin_user_videos_capture`），
取不到时回退 DOM 解析。被抖音验证码拦截时会打印提示而不是干等。

单作品同理：分享页拿不到数据时，`crawler/douyin.py::_douyin_detail_headless` 会打开
`https://www.douyin.com/video/<id>`，用 `wait_capture("aweme/v1/web/aweme/detail")`
捕获页面**自己签名**的请求（`a_bogus` / `msToken` 由页面里的 `webmssdk` 计算）。
这样无需复制或维护混淆的签名算法，SDK 更新后也不用改代码；代价是需要启动一次无头浏览器。

命令行相关：

```bat
--browser-visible                 显示浏览器窗口（方便手动过验证）
--browser-profile DIR             持久化配置目录（默认 %LOCALAPPDATA%\CrawlerTool\browser-profile）
--stealth-js                      注入 stealth.js（默认关）
```

注入抖音主页前会自动过滤过期、环境相关的安全 Cookie（`bd_ticket*`、`UIFID*`、
`s_v_web_id`、`web_sign_token`、`__ac_*` 等），这些 Cookie 与新的浏览器 profile 不匹配时
反而会触发验证页。

> 实测：同一出口 IP 请求过多后，抖音主页会返回滑块/无感验证页（`rc-verifycenter`），
> 此时 `/aweme/post` 不会发出，任何无头方案都拿不到列表。用真实浏览器完成验证、
> 换 IP 或等待冷却后再试；单个作品的 App detail 接口不受影响。

---

## 四、设备指纹

`fingerprint.py` 的参考对象是 [Camoufox](https://github.com/daijro/camoufox)（一个打过补丁的
Firefox）。它的核心结论不是"加噪声"，而是**整台设备前后一致**：UA、UA-CH、platform、
屏幕、硬件、时区、WebGL 如果互相矛盾，比不伪装更容易被判定为机器人。

一台虚拟设备的字段：

| 类别 | 内容 |
|---|---|
| 系统 | Windows / macOS / Linux 三套（UA、`navigator.platform`、oscpu 风格） |
| Client Hints | `brands`、`fullVersionList`、`platform`、`architecture`、`bitness`、`wow64` |
| 屏幕 | 分辨率、可用区域、`devicePixelRatio`、色深；`matchMedia` 的 width/resolution 同步 |
| 硬件 | `hardwareConcurrency`、`deviceMemory` |
| 语言/时区 | `languages`、`Intl` 时区、locale |
| GPU | WebGL/WebGL2 的 vendor/renderer 与常见 `MAX_*` 参数 |
| Canvas | 2D 读取/导出（`getImageData` / `toDataURL` / `toBlob`）按 seed 的稳定微弱扰动 |
| 其它 | plugins、mimeTypes、`navigator.webdriver`、touch 点数、权限查询 |

```python
from stealth.browser import Browser

# 默认 fingerprint="auto"（跟随本机系统），相同 seed 得到同一台设备
with Browser(headless=True, fingerprint="windows", fingerprint_seed=7) as page:
    page.goto("https://example.com/")
    print(page.identity.webgl_renderer)
```

命令行：

```bat
--fingerprint auto|windows|macos|linux|off    默认 auto
```

- `auto` 跟随宿主系统，避免"Windows 机器声称自己是 Mac"这种矛盾。
- `off` 关闭，只保留原来的 UA 覆盖（仍会去掉 HeadlessChrome 标记）。
- 图形界面里对应"设备指纹"下拉框，留空表示不传、由 CLI 默认值接管。

### 与 Camoufox 的差异

- Camoufox 在 Firefox C++ 层改写字段；这里通过 CDP + 页面脚本实现。
  时区/locale 用 `Emulation.setTimezoneOverride` / `setLocaleOverride` 原生覆盖，
  其余字段由 `Page.addScriptToEvaluateOnNewDocument` 注入。
- **Canvas 使用按 seed 稳定的微弱扰动**。`getImageData` / `toDataURL` / `toBlob`
  返回的 2D 像素按指纹 seed 每 173 个像素选一个通道 ±1（不透明度不变），同一身份
  在会话内结果稳定、不同 seed 得到不同画布哈希；WebGL 仍只覆盖 vendor/renderer，
  不改写 `readPixels`。**Audio 不做噪声**：噪声本身就是罕见指纹，且容易破坏音频站点。
- **字体不伪造**。Camoufox 会打包目标系统的整套字体；这里跟随宿主系统字体，
  因此默认 `auto` 才自洽。强行声称 macOS 字体列表会与文本测量结果冲突。
- **WebRTC 不改写**。srflx 候选暴露的公网 IP 与 HTTP 出口相同，对爬虫不是额外泄漏，
  改写 SDP 反而容易破坏视频站点。

> 指纹不能解决所有问题：抖音主页的滑块/无感验证是服务端按 IP/账号风险下发的，
> 浏览器侧再一致也只能降低触发概率。遇到验证页仍应 `--browser-visible` 手动过一次。

---

## 五、注意

- 这两个组件只提高通过率，不保证 100% 不被识别。
- 请遵守目标站点的 robots/服务条款，控制请求频率。
- `tls_client.exe` 不参与打包；`打包.bat` 不会把它塞进主 exe。
