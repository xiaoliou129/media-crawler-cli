// tls_client.cpp - 用 msys2 g++ 编译的 TLS 指纹客户端
//
// 目标: 让 HTTPS 请求的 TLS ClientHello / 请求头尽量接近真实浏览器,
//       供爬虫在对 TLS 指纹敏感(JA3/JA4)的站点上取页面或接口。
//
// 依赖: msys2 ucrt64 的 libcurl (OpenSSL 后端) + nghttp2, 见 build.bat。
// 说明: OpenSSL 无法发送 GREASE、也不能任意调整扩展顺序, 所以 JA3 只能"接近"
//       Chrome, 不能做到逐字节一致; 需要完全一致请用 BoringSSL/curl-impersonate。
//
// 用法: tls_client.exe [选项] URL
//   -o FILE          响应正文写入 FILE (默认 stdout)
//   -i               输出状态行 + 响应头 (跟在正文前)
//   -H "K: V"        追加请求头, 可重复
//   --ua STRING      User-Agent
//   --referer URL    Referer
//   --cookie STRING  Cookie
//   --data STRING    请求体 (自动改为 POST)
//   --profile NAME   TLS/请求头指纹: chrome(默认) / firefox / safari / none
//   --http1          强制 HTTP/1.1 (默认协商 h2)
//   --timeout SEC    超时秒数 (默认 30)
//   --proxy URL      代理, 如 http://127.0.0.1:7890
//   --insecure       跳过证书校验 (仅调试)
//   -q               不打印 [tls] 摘要
//
// 退出码: 0 成功; 1 HTTP >= 400; 2 网络/TLS 错误。

#include <curl/curl.h>

#include <openssl/ssl.h>

#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

namespace {

struct Profile {
    const char* name;
    const char* tls13;
    const char* tls12;
    const char* curves;
    const char* ua;
    const char* accept;
    const char* language;
};

const Profile kChrome = {
    "chrome",
    "TLS_AES_128_GCM_SHA256:TLS_AES_256_GCM_SHA384:TLS_CHACHA20_POLY1305_SHA256",
    "ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:"
    "ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:"
    "ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305:"
    "ECDHE-RSA-AES128-SHA:ECDHE-RSA-AES256-SHA:"
    "AES128-GCM-SHA256:AES256-GCM-SHA384:AES128-SHA:AES256-SHA",
    "X25519MLKEM768:X25519:P-256:P-384",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
    "text/html,application/xhtml+xml,application/xml;q=0.9,"
    "image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
    "zh-CN,zh;q=0.9,en;q=0.8",
};

const Profile kFirefox = {
    "firefox",
    "TLS_AES_128_GCM_SHA256:TLS_AES_256_GCM_SHA384:TLS_CHACHA20_POLY1305_SHA256",
    "ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:"
    "ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305:"
    "ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:"
    "ECDHE-ECDSA-AES256-SHA:ECDHE-ECDSA-AES128-SHA:"
    "ECDHE-RSA-AES128-SHA:ECDHE-RSA-AES256-SHA:"
    "AES128-GCM-SHA256:AES256-GCM-SHA384:AES128-SHA:AES256-SHA",
    "X25519:P-256:P-384:P-521",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0",
    "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
    "image/webp,image/png,image/svg+xml,*/*;q=0.8",
    "zh-CN,zh;q=0.8,zh-TW;q=0.7,zh-HK;q=0.5,en-US;q=0.3,en;q=0.2",
};

const Profile kSafari = {
    "safari",
    "TLS_AES_128_GCM_SHA256:TLS_AES_256_GCM_SHA384:TLS_CHACHA20_POLY1305_SHA256",
    "ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:"
    "ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-AES128-GCM-SHA256:"
    "ECDHE-RSA-AES256-GCM-SHA384:ECDHE-RSA-CHACHA20-POLY1305:"
    "ECDHE-ECDSA-AES256-SHA:ECDHE-ECDSA-AES128-SHA:"
    "ECDHE-RSA-AES256-SHA:ECDHE-RSA-AES128-SHA:"
    "AES128-GCM-SHA256:AES256-GCM-SHA384:AES128-SHA:AES256-SHA",
    "X25519:P-256:P-384:P-521",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.5 Safari/605.1.15",
    "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "zh-CN,zh;q=0.9",
};

const Profile* profile_by_name(const std::string& name) {
    if (name == "firefox") return &kFirefox;
    if (name == "safari") return &kSafari;
    if (name == "none") return nullptr;
    return &kChrome;
}

size_t body_cb(char* data, size_t size, size_t nmemb, void* userp) {
    auto* out = static_cast<std::string*>(userp);
    out->append(data, size * nmemb);
    return size * nmemb;
}

size_t header_cb(char* data, size_t size, size_t nmemb, void* userp) {
    auto* out = static_cast<std::string*>(userp);
    out->append(data, size * nmemb);
    return size * nmemb;
}

void usage() {
    std::cerr
        << "用法: tls_client.exe [选项] URL\n"
        << "  -o FILE          响应正文写入 FILE (默认 stdout)\n"
        << "  -i               输出状态行 + 响应头\n"
        << "  -H \"K: V\"        追加请求头, 可重复\n"
        << "  --ua STRING      User-Agent\n"
        << "  --referer URL    Referer\n"
        << "  --cookie STRING  Cookie\n"
        << "  --data STRING    请求体 (POST)\n"
        << "  --profile NAME   chrome(默认)/firefox/safari/none\n"
        << "  --http1          强制 HTTP/1.1\n"
        << "  --timeout SEC    默认 30\n"
        << "  --proxy URL      代理\n"
        << "  --insecure       跳过证书校验\n"
        << "  -q               不打印 [tls] 摘要\n";
}

}  // namespace

int main(int argc, char** argv) {
    std::string url, out_path, ua, referer, cookie, data, proxy;
    std::vector<std::string> extra_headers;
    std::string profile_name = "chrome";
    bool include_headers = false, http1 = false, insecure = false, quiet = false;
    long timeout = 30;

    for (int i = 1; i < argc; ++i) {
        std::string arg = argv[i];
        auto next = [&](const char* name) -> std::string {
            if (i + 1 >= argc) {
                std::cerr << "[错误] " << name << " 缺少参数\n";
                std::exit(2);
            }
            return argv[++i];
        };
        if (arg == "-h" || arg == "--help") {
            usage();
            return 0;
        } else if (arg == "-o") {
            out_path = next("-o");
        } else if (arg == "-i") {
            include_headers = true;
        } else if (arg == "-H") {
            extra_headers.push_back(next("-H"));
        } else if (arg == "--ua") {
            ua = next("--ua");
        } else if (arg == "--referer") {
            referer = next("--referer");
        } else if (arg == "--cookie") {
            cookie = next("--cookie");
        } else if (arg == "--data") {
            data = next("--data");
        } else if (arg == "--profile") {
            profile_name = next("--profile");
        } else if (arg == "--http1") {
            http1 = true;
        } else if (arg == "--timeout") {
            timeout = std::stol(next("--timeout"));
        } else if (arg == "--proxy") {
            proxy = next("--proxy");
        } else if (arg == "--insecure") {
            insecure = true;
        } else if (arg == "-q") {
            quiet = true;
        } else if (arg.size() && arg[0] != '-') {
            url = arg;
        } else {
            std::cerr << "[错误] 未知参数: " << arg << "\n";
            usage();
            return 2;
        }
    }
    if (url.empty()) {
        usage();
        return 2;
    }

    curl_global_init(CURL_GLOBAL_DEFAULT);
    CURL* curl = curl_easy_init();
    if (!curl) {
        std::cerr << "[错误] curl_easy_init 失败\n";
        return 2;
    }

    const Profile* prof = profile_by_name(profile_name);
    std::string body, headers;

    curl_easy_setopt(curl, CURLOPT_URL, url.c_str());
    curl_easy_setopt(curl, CURLOPT_FOLLOWLOCATION, 1L);
    curl_easy_setopt(curl, CURLOPT_MAXREDIRS, 10L);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT, timeout);
    curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, timeout);
    curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, body_cb);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &body);
    curl_easy_setopt(curl, CURLOPT_HEADERFUNCTION, header_cb);
    curl_easy_setopt(curl, CURLOPT_HEADERDATA, &headers);
    curl_easy_setopt(curl, CURLOPT_ACCEPT_ENCODING, "gzip, deflate, br, zstd");
    curl_easy_setopt(curl, CURLOPT_HTTP_VERSION,
                     http1 ? CURL_HTTP_VERSION_1_1 : CURL_HTTP_VERSION_2TLS);
    curl_easy_setopt(curl, CURLOPT_SSL_VERIFYPEER, insecure ? 0L : 1L);
    curl_easy_setopt(curl, CURLOPT_SSL_VERIFYHOST, insecure ? 0L : 2L);
    curl_easy_setopt(curl, CURLOPT_SSLVERSION, CURL_SSLVERSION_TLSv1_2);

    if (prof) {
        curl_easy_setopt(curl, CURLOPT_TLS13_CIPHERS, prof->tls13);
        curl_easy_setopt(curl, CURLOPT_SSL_CIPHER_LIST, prof->tls12);
        curl_easy_setopt(curl, CURLOPT_SSL_EC_CURVES, prof->curves);
        if (ua.empty()) ua = prof->ua;
    }
    if (!ua.empty()) curl_easy_setopt(curl, CURLOPT_USERAGENT, ua.c_str());
    if (!proxy.empty()) curl_easy_setopt(curl, CURLOPT_PROXY, proxy.c_str());
    if (!data.empty()) {
        curl_easy_setopt(curl, CURLOPT_POST, 1L);
        curl_easy_setopt(curl, CURLOPT_POSTFIELDS, data.c_str());
        curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE, static_cast<long>(data.size()));
    }

    struct curl_slist* hdrs = nullptr;
    if (prof) {
        hdrs = curl_slist_append(hdrs, (std::string("Accept: ") + prof->accept).c_str());
        hdrs = curl_slist_append(hdrs, (std::string("Accept-Language: ") + prof->language).c_str());
        hdrs = curl_slist_append(hdrs, "Upgrade-Insecure-Requests: 1");
        hdrs = curl_slist_append(hdrs, "Sec-Fetch-Dest: document");
        hdrs = curl_slist_append(hdrs, "Sec-Fetch-Mode: navigate");
        hdrs = curl_slist_append(hdrs, "Sec-Fetch-Site: none");
        hdrs = curl_slist_append(hdrs, "Sec-Fetch-User: ?1");
        hdrs = curl_slist_append(hdrs,
            "sec-ch-ua: \"Chromium\";v=\"140\", \"Not=A?Brand\";v=\"24\", "
            "\"Google Chrome\";v=\"140\"");
        hdrs = curl_slist_append(hdrs, "sec-ch-ua-mobile: ?0");
        hdrs = curl_slist_append(hdrs, "sec-ch-ua-platform: \"Windows\"");
    }
    if (!referer.empty())
        hdrs = curl_slist_append(hdrs, (std::string("Referer: ") + referer).c_str());
    if (!cookie.empty())
        hdrs = curl_slist_append(hdrs, (std::string("Cookie: ") + cookie).c_str());
    for (const auto& h : extra_headers) hdrs = curl_slist_append(hdrs, h.c_str());
    if (hdrs) curl_easy_setopt(curl, CURLOPT_HTTPHEADER, hdrs);

    CURLcode rc = curl_easy_perform(curl);
    long status = 0;
    long http_version = 0;
    curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status);
    curl_easy_getinfo(curl, CURLINFO_HTTP_VERSION, &http_version);

    if (rc != CURLE_OK) {
        std::cerr << "[错误] 请求失败: " << curl_easy_strerror(rc) << "\n";
        if (hdrs) curl_slist_free_all(hdrs);
        curl_easy_cleanup(curl);
        curl_global_cleanup();
        if (!headers.empty()) std::cerr << headers;
        return 2;
    }

    if (!quiet) {
        const char* proto = "http/?";
        switch (http_version) {
            case CURL_HTTP_VERSION_1_0: proto = "http/1.0"; break;
            case CURL_HTTP_VERSION_1_1: proto = "http/1.1"; break;
            case CURL_HTTP_VERSION_2_0: proto = "h2"; break;
            case CURL_HTTP_VERSION_3:   proto = "h3"; break;
            default: break;
        }
        std::string tls_desc = "TLS?";
        struct curl_tlssessioninfo* tls_info = nullptr;
        if (curl_easy_getinfo(curl, CURLINFO_TLS_SSL_PTR, &tls_info) == CURLE_OK &&
            tls_info && tls_info->internals) {
            auto* ssl = static_cast<SSL*>(tls_info->internals);
            const unsigned char* alpn = nullptr;
            unsigned int alpn_len = 0;
            SSL_get0_alpn_selected(ssl, &alpn, &alpn_len);
            tls_desc = std::string(SSL_get_version(ssl)) + " " +
                       SSL_get_cipher_name(ssl) + " alpn=" +
                       (alpn_len ? std::string(reinterpret_cast<const char*>(alpn), alpn_len)
                                 : std::string("-"));
        }
        std::cerr << "[tls] " << proto << " " << tls_desc << " status=" << status
                  << " bytes=" << body.size() << "\n";
    }

    std::string payload;
    if (include_headers) payload = headers + body;
    else payload = body;

    if (!out_path.empty()) {
        std::ofstream out(out_path, std::ios::binary);
        if (!out) {
            std::cerr << "[错误] 无法写入: " << out_path << "\n";
            rc = CURLE_WRITE_ERROR;
        } else {
            out.write(payload.data(), static_cast<std::streamsize>(payload.size()));
        }
    } else {
#ifdef _WIN32
        _setmode(_fileno(stdout), _O_BINARY);
#endif
        std::fwrite(payload.data(), 1, payload.size(), stdout);
        std::fflush(stdout);
    }

    if (hdrs) curl_slist_free_all(hdrs);
    curl_easy_cleanup(curl);
    curl_global_cleanup();
    if (rc != CURLE_OK) return 2;
    return status >= 400 ? 1 : 0;
}
