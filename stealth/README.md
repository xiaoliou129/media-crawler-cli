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

产物 `tls_client.exe` 为动态链接，运行需要 `C:\msys64\ucrt64\bin` 在 `PATH` 中
（`tls_fetch.py` 会自动补上）。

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
| `-o FILE` | 正文写入文件（直接流式落盘，大文件不进内存） |
| `-i` | 输出状态行 + 响应头 |
| `-D FILE` | 只写最终响应头（重定向不会混入中间响应） |
| `--meta FILE` | 写机器可读结果：`status/url/content_type/http_version/tls/cipher/alpn/bytes` |
| `-H "K: V"` | 追加请求头，可重复 |
| `--ua/--referer/--cookie/--data` | 常用请求头与 POST 体 |
| `--profile` | `chrome`(默认) / `firefox` / `safari` / `none` |
| `--http1` | 强制 HTTP/1.1（默认协商 h2） |
| `--head` / `-I` | 只取响应头 |
| `--timeout` / `--connect-timeout` | 总超时 / 连接超时（秒） |
| `--retry N` | 网络失败重试次数 |
| `--no-compress` | 不发送 `Accept-Encoding`，也不自动解压 |
| `--proxy` | 代理 |
| `--insecure` | 跳过证书校验（调试用） |

退出码：`0` 成功，`1` HTTP ≥ 400，`2` 网络/TLS 错误。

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

10 个离线用例（参数拼装、头/元数据解析、charset、错误处理），不需要网络和 exe。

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
