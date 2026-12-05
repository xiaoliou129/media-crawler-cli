# stealth —— 反爬识别辅助

独立目录，不影响主程序运行；目前包含两部分：

1. **`tls_client.exe`**：用 msys2 g++ 编译的 TLS 指纹客户端，模拟 Chrome 的 TLS 套件/曲线与请求头。
2. **`stealth.js`**：无头 Edge/Chromium 的反检测注入脚本（独立工具，**暂未接入主程序**）。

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

19 个离线用例（参数拼装、头/元数据解析、charset、超时余量、路径解析、错误处理、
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

exe 仍然不一致的部分（OpenSSL 限制）：

- 无法发送 **GREASE**（Chrome 的 `0xdada` 套件 / `0x5a5a` 曲线 / `0x3a3a` 扩展）
- **扩展顺序和扩展集合**不同：Chrome 有 `session_ticket(35)`、`SCT(18)`、`ECH(65037)`、
  `ALPS(17613)`、`status_request(5)` 等，OpenSSL 不发或顺序固定
- 因此 JA3/JA4 哈希无法与 Chrome 完全相同

结论：**exe 能过大多数只看套件/曲线/请求头的站点，但过不了严格比对 JA3 全串的风控；
要过严格校验请用 `backend="curl_cffi"`（BoringSSL），它才是真正的 Chrome 指纹。**

> 本机装有 FastGithub，会把部分域名劫持到本地 MITM，测指纹时请直连目标站。

---

## 二、反检测 JS

`stealth.js` 只做低风险的三件事（避免过度伪造反而暴露）：

- 删除 `navigator.webdriver`（并让属性读取返回 `undefined`）
- 补齐 `window.chrome` / `chrome.runtime`
- `navigator.languages` 缺失时补 `zh-CN,zh,en`

接入方式：**暂未接入主程序**。`crawler/` 保持拆分后的可用版本，不加载 `stealth.js`。

如果以后要手动试验，可在无头浏览器里这样注入：

```python
cdp.call("Page.addScriptToEvaluateOnNewDocument", source=js)
```

> 实测警告：注入后抖音主页会渲染出 0 个作品（不注入时正常）。说明抖音对这类
> JS 改写有检测或页面逻辑被影响，因此不默认启用，只作为实验脚本保留。
> 想继续调，可先只保留 `navigator.webdriver` 一项逐步二分。

---

## 三、注意

- 这两个组件只提高通过率，不保证 100% 不被识别。
- 请遵守目标站点的 robots/服务条款，控制请求频率。
- `tls_client.exe` 不参与打包；`打包.bat` 不会把它塞进主 exe。
