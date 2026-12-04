# stealth —— 反爬识别辅助

独立目录，不影响主程序运行；目前包含两部分：

1. **`tls_client.exe`**：用 msys2 g++ 编译的 TLS 指纹客户端，模拟 Chrome 的 TLS 套件/曲线与请求头。
2. **`stealth.js`**：无头 Edge/Chromium 的反检测注入脚本，已接入抖音主页枚举流程。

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

产物 `tls_client.exe` 为动态链接，运行需要 `C:\msys64\ucrt64\bin` 在 `PATH` 中
（`tls_fetch.py` 会自动补上）。

### 用法

```bat
tls_client.exe https://example.com/
tls_client.exe -i -o page.html "https://example.com/api?x=1"
tls_client.exe --profile firefox --cookie "a=1; b=2" --referer https://example.com/ https://example.com/
tls_client.exe --http1 --timeout 10 https://example.com/
```

| 参数 | 说明 |
|---|---|
| `-o FILE` | 正文写入文件 |
| `-i` | 输出状态行 + 响应头 |
| `-H "K: V"` | 追加请求头，可重复 |
| `--ua/--referer/--cookie/--data` | 常用请求头与 POST 体 |
| `--profile` | `chrome`(默认) / `firefox` / `safari` / `none` |
| `--http1` | 强制 HTTP/1.1（默认协商 h2） |
| `--proxy` | 代理 |
| `--insecure` | 跳过证书校验（调试用） |

退出码：`0` 成功，`1` HTTP ≥ 400，`2` 网络/TLS 错误。

### Python 调用

```python
from stealth.tls_fetch import fetch, available

if available():
    resp = fetch("https://example.com/", cookie="a=1")
    print(resp.status, len(resp.body))
```

### 实测指纹（本机 2026-12）

用本地 ClientHello 抓包对比（同一台机器、同一网络）：

| | JA3 |
|---|---|
| 本客户端 | `c503c7d538f63f143f82fb19aec753f8` |
| Edge/Chromium | `94bd81d59a63a1da645d583dc7e204a1` |

已对齐的部分：

- TLS 1.2 套件顺序与 Chrome 完全一致（`4865-4866-4867-49195-...-53`）
- 曲线顺序一致（`X25519MLKEM768, X25519, P-256, P-384`）
- HTTP/2、Chrome 的 `User-Agent`、`sec-ch-ua`、`Sec-Fetch-*` 等请求头

仍然不一致的部分（OpenSSL 限制）：

- 无法发送 **GREASE**（Chrome 的 `0xdada` 套件 / `0x5a5a` 曲线 / `0x3a3a` 扩展）
- **扩展顺序和扩展集合**不同：Chrome 有 `session_ticket(35)`、`SCT(18)`、`ECH(65037)`、
  `ALPS(17613)`、`status_request(5)` 等，OpenSSL 不发或顺序固定
- 因此 JA3/JA4 哈希无法与 Chrome 完全相同

结论：**能过大多数只看套件/曲线/请求头的站点，但过不了严格比对 JA3 全串的风控。**
需要逐字节一致时必须换 BoringSSL（curl-impersonate 方案，通常用 MSVC 构建），
msys2 g++ + OpenSSL 做不到。

> 本机装有 FastGithub，会把部分域名劫持到本地 MITM，测指纹时请直连目标站。

---

## 二、反检测 JS

`stealth.js` 处理的无头特征：

- `navigator.webdriver`、`window.chrome`、`navigator.plugins/mimeTypes`
- `navigator.languages/hardwareConcurrency/deviceMemory`
- `Notification` 权限查询、WebGL 厂商/渲染器（SwiftShader）
- 被改写函数的 `toString()` 仍返回 `[native code]`
- iframe 内的 `navigator.webdriver`

接入方式（`crawler/douyin.py` 已实现，**默认关闭**）：

```bat
set CRAWLER_STEALTH=1
```

设置后，抖音主页枚举会在 `Page.navigate` 之前调用

```python
cdp.call("Page.addScriptToEvaluateOnNewDocument", source=js)
```

并打印 `[抖音] 已注入反检测 JS (stealth.js)`。

> 实测警告：注入后抖音主页会渲染出 0 个作品（不注入时正常）。说明抖音对这类
> JS 改写有检测或页面逻辑被影响，因此默认不开启，只作为实验开关保留。
> 想继续调，可先只保留 `navigator.webdriver` 一项逐步二分。

---

## 三、注意

- 这两个组件只提高通过率，不保证 100% 不被识别。
- 请遵守目标站点的 robots/服务条款，控制请求频率。
- `tls_client.exe` 不参与打包；`打包.bat` 不会把它塞进主 exe。
