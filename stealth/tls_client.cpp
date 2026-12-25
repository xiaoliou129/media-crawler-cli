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
//   -o FILE          响应正文写入 FILE (默认 stdout; 直接流式落盘)
//   -i               输出状态行 + 响应头 (跟在正文前; 配 -o 时正文经临时文件拼接)
//   -D FILE          只把最终响应的头写入 FILE (重定向时不会混入中间响应)
//   --meta FILE      写出机器可读的请求结果 (TLS 信息取最终响应所在连接)
//   -H "K: V"        追加请求头, 可重复
//   --ua STRING      User-Agent
//   --referer URL    Referer
//   --cookie STRING  Cookie
//   --data STRING    请求体 (自动改为 POST)
//   --profile NAME   TLS/请求头指纹: chrome(默认) / firefox / safari / none
//   --http1          强制 HTTP/1.1 (默认协商 h2)
//   --head           只取响应头 (HEAD; 忽略 -o)
//   --timeout SEC    总超时秒数 (默认 30)
//   --connect-timeout SEC  连接超时秒数 (默认与 --timeout 相同)
//   --retry N        网络失败重试次数 (默认 0)
//   --no-compress    不发送 Accept-Encoding, 也不自动解压
//   --proxy URL      代理, 如 http://127.0.0.1:7890
//   --insecure       跳过证书校验 (仅调试)
//   -q               不打印 [tls] 摘要
//
// 退出码: 0 成功; 1 HTTP >= 400; 2 网络/TLS 错误。

#include <curl/curl.h>

#include <openssl/ssl.h>

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#include <windows.h>
#endif

namespace {

std::string exe_dir() {
#ifdef _WIN32
    char buf[MAX_PATH] = {0};
    const DWORD n = GetModuleFileNameA(nullptr, buf, MAX_PATH);
    if (n > 0 && n < MAX_PATH) {
        std::string path(buf, n);
        const auto pos = path.find_last_of("\\/");
        if (pos != std::string::npos) return path.substr(0, pos);
    }
#endif
    return ".";
}

bool file_exists(const std::string& path) {
    std::ifstream probe(path, std::ios::binary);
    return probe.good();
}

struct Profile {
    const char* name;
    const char* tls13;
    const char* tls12;
    const char* curves;
    const char* ua;
    const char* sec_ch_ua;
    const char* sec_ch_ua_platform;
    const char* sec_ch_ua_mobile;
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
    "\"Chromium\";v=\"140\", \"Not=A?Brand\";v=\"24\", \"Google Chrome\";v=\"140\"",
    "\"Windows\"",
    "?0",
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
    nullptr,
    nullptr,
    nullptr,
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
    nullptr,
    nullptr,
    nullptr,
};

const char* const kChromeHeaderOrder[] = {
    "Host",
    "sec-ch-ua",
    "sec-ch-ua-mobile",
    "sec-ch-ua-platform",
    "Upgrade-Insecure-Requests",
    "User-Agent",
    "Accept",
    "Sec-Fetch-Site",
    "Sec-Fetch-Mode",
    "Sec-Fetch-User",
    "Sec-Fetch-Dest",
    "Referer",
    "Origin",
    "Accept-Encoding",
    "Accept-Language",
    "Cookie",
    "Content-Type",
    "Content-Length",
    "Cache-Control",
    "Pragma",
    "X-Requested-With",
};

const Profile* profile_by_name(const std::string& name, bool* known) {
    *known = true;
    if (name == "chrome") return &kChrome;
    if (name == "firefox") return &kFirefox;
    if (name == "safari") return &kSafari;
    if (name == "none") return nullptr;
    *known = false;
    return nullptr;
}

struct Options {
    std::string url;
    std::string out_path;
    std::string header_path;
    std::string meta_path;
    std::vector<std::string> extra_headers;
    std::string ua;
    std::string referer;
    std::string cookie;
    std::string data;
    std::string proxy;
    std::string cacert;
    std::string profile = "chrome";
    bool include_headers = false;
    bool http1 = false;
    bool insecure = false;
    bool quiet = false;
    bool no_compress = false;
    bool head_only = false;
    bool has_data = false;
    long timeout = 30;
    long connect_timeout = 0;
    long retries = 0;
};

struct TlsInfo {
    std::string version = "TLS?";
    std::string cipher;
    std::string alpn = "-";
};

TlsInfo read_tls_info(CURL* curl) {
    TlsInfo info;
    struct curl_tlssessioninfo* tls_info = nullptr;
    const CURLcode info_rc = curl_easy_getinfo(curl, CURLINFO_TLS_SSL_PTR, &tls_info);
    if (info_rc != CURLE_OK || tls_info == nullptr || tls_info->internals == nullptr) {
        return info;
    }
    auto* ssl = static_cast<SSL*>(tls_info->internals);
    info.version = SSL_get_version(ssl);
    const char* cipher = SSL_get_cipher_name(ssl);
    info.cipher = cipher ? cipher : "";
    const unsigned char* alpn = nullptr;
    unsigned int alpn_len = 0;
    SSL_get0_alpn_selected(ssl, &alpn, &alpn_len);
    if (alpn_len > 0) {
        info.alpn.assign(reinterpret_cast<const char*>(alpn), alpn_len);
    }
    return info;
}

struct BodySink {
    std::string* buffer = nullptr;
    std::ofstream* file = nullptr;
    std::string* file_path = nullptr;  // 供重定向时清空并重开
    long long written = 0;
};

struct HeaderSink {
    std::string all;   // 所有响应块 (含重定向)
    std::string last;  // 最后一个响应块
    CURL* curl = nullptr;
    TlsInfo tls;       // 最后收到的响应块所在连接的 TLS 信息
    BodySink* body = nullptr;
    int responses = 0;
};

// 重定向会依次收到多个响应, 正文只保留最终那个; 否则 -i 会把中间响应体也拼进去。
void reset_body(BodySink* sink) {
    if (sink == nullptr) return;
    sink->written = 0;
    if (sink->file != nullptr && sink->file->is_open() && sink->file_path != nullptr) {
        sink->file->close();
        sink->file->clear();  // close 失败会置 failbit, 重开前要清除
        sink->file->open(*sink->file_path, std::ios::binary | std::ios::trunc);
    } else if (sink->buffer != nullptr) {
        sink->buffer->clear();
    }
}

size_t body_cb(char* data, size_t size, size_t nmemb, void* userp) {
    auto* sink = static_cast<BodySink*>(userp);
    const size_t len = size * nmemb;
    if (sink->file != nullptr) {
        sink->file->write(data, static_cast<std::streamsize>(len));
        if (!*sink->file) return 0;  // 写盘失败, 让 curl 中止
    } else if (sink->buffer != nullptr) {
        sink->buffer->append(data, len);
    }
    sink->written += static_cast<long long>(len);
    return len;
}

size_t header_cb(char* data, size_t size, size_t nmemb, void* userp) {
    auto* sink = static_cast<HeaderSink*>(userp);
    const size_t len = size * nmemb;
    std::string line(data, len);
    if (line.rfind("HTTP/", 0) == 0) {
        if (sink->responses > 0) reset_body(sink->body);  // 丢弃上一个响应的正文
        ++sink->responses;
        sink->last.clear();  // 新响应开始 (含重定向)
        if (sink->curl != nullptr) {
            // 此刻连接活跃, 才能拿到当前连接的 SSL* (传输结束后 curl 可能已释放)。
            // 重定向到新主机会再次收到 "HTTP/", 这里会刷新成最终连接的指纹。
            sink->tls = read_tls_info(sink->curl);
        }
    }
    sink->all += line;
    sink->last += line;
    return len;
}

void usage() {
    std::cerr
        << "用法: tls_client.exe [选项] URL\n"
        << "  -o FILE          响应正文写入 FILE (默认 stdout; 流式落盘)\n"
        << "  -i               输出状态行 + 响应头 (放在正文前)\n"
        << "  -D FILE          只写最终响应头\n"
        << "  --meta FILE      写出机器可读结果 (TLS 取最终连接)\n"
        << "  -H \"K: V\"        追加请求头, 可重复\n"
        << "  --ua STRING      User-Agent\n"
        << "  --referer URL    Referer\n"
        << "  --cookie STRING  Cookie\n"
        << "  --data STRING    请求体 (POST)\n"
        << "  --profile NAME   chrome(默认)/firefox/safari/none\n"
        << "  --http1          强制 HTTP/1.1\n"
        << "  --head           只取响应头 (HEAD; 忽略 -o)\n"
        << "  --timeout SEC    总超时, 默认 30\n"
        << "  --connect-timeout SEC  连接超时\n"
        << "  --retry N        网络失败重试次数\n"
        << "  --no-compress    不发送 Accept-Encoding\n"
        << "  --proxy URL      代理\n"
        << "  --cacert FILE    CA 证书文件 (默认用 exe 同目录 ca-bundle.crt)\n"
        << "  --insecure       跳过证书校验\n"
        << "  -q               不打印 [tls] 摘要\n";
}

long parse_seconds(const std::string& name, const std::string& value) {
    errno = 0;
    char* end = nullptr;
    const long parsed = std::strtol(value.c_str(), &end, 10);
    if (errno != 0 || end == value.c_str() || *end != '\0' || parsed <= 0) {
        std::cerr << "[错误] " << name << " 需要正整数秒: " << value << "\n";
        std::exit(2);
    }
    return parsed;
}

long parse_count(const std::string& name, const std::string& value) {
    errno = 0;
    char* end = nullptr;
    const long parsed = std::strtol(value.c_str(), &end, 10);
    if (errno != 0 || end == value.c_str() || *end != '\0' || parsed < 0) {
        std::cerr << "[错误] " << name << " 需要非负整数: " << value << "\n";
        std::exit(2);
    }
    return parsed;
}

const char* proto_name(long version) {
    switch (version) {
        case CURL_HTTP_VERSION_1_0: return "http/1.0";
        case CURL_HTTP_VERSION_1_1: return "http/1.1";
        case CURL_HTTP_VERSION_2_0: return "h2";
        case CURL_HTTP_VERSION_3: return "h3";
        default: return "http/?";
    }
}

void write_meta(const std::string& path, long status, const std::string& url,
                const std::string& content_type, long http_version,
                const TlsInfo& tls, long long bytes) {
    std::ofstream meta(path, std::ios::binary | std::ios::trunc);
    if (!meta) {
        std::cerr << "[警告] 无法写入 meta: " << path << "\n";
        return;
    }
    meta << "status=" << status << "\n";
    meta << "url=" << url << "\n";
    meta << "content_type=" << content_type << "\n";
    meta << "http_version=" << proto_name(http_version) << "\n";
    meta << "tls=" << tls.version << "\n";
    meta << "cipher=" << tls.cipher << "\n";
    meta << "alpn=" << tls.alpn << "\n";
    meta << "bytes=" << bytes << "\n";
}

}  // namespace

bool iequals(const std::string& a, const std::string& b) {
    if (a.size() != b.size()) return false;
    for (size_t i = 0; i < a.size(); ++i) {
        char x = a[i];
        char y = b[i];
        if (x >= 'A' && x <= 'Z') x = static_cast<char>(x - 'A' + 'a');
        if (y >= 'A' && y <= 'Z') y = static_cast<char>(y - 'A' + 'a');
        if (x != y) return false;
    }
    return true;
}

int main(int argc, char** argv) {
    Options opt;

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
            opt.out_path = next("-o");
        } else if (arg == "-i") {
            opt.include_headers = true;
        } else if (arg == "-D") {
            opt.header_path = next("-D");
        } else if (arg == "--meta") {
            opt.meta_path = next("--meta");
        } else if (arg == "-H") {
            opt.extra_headers.push_back(next("-H"));
        } else if (arg == "--ua") {
            opt.ua = next("--ua");
        } else if (arg == "--referer") {
            opt.referer = next("--referer");
        } else if (arg == "--cookie") {
            opt.cookie = next("--cookie");
        } else if (arg == "--data") {
            opt.data = next("--data");
            opt.has_data = true;
        } else if (arg == "--profile") {
            opt.profile = next("--profile");
        } else if (arg == "--http1" || arg == "--http1.1") {
            opt.http1 = true;
        } else if (arg == "--head" || arg == "-I") {
            opt.head_only = true;
        } else if (arg == "--timeout") {
            opt.timeout = parse_seconds("--timeout", next("--timeout"));
        } else if (arg == "--connect-timeout") {
            opt.connect_timeout = parse_seconds("--connect-timeout", next("--connect-timeout"));
        } else if (arg == "--retry") {
            opt.retries = parse_count("--retry", next("--retry"));
        } else if (arg == "--no-compress") {
            opt.no_compress = true;
        } else if (arg == "--proxy") {
            opt.proxy = next("--proxy");
        } else if (arg == "--cacert") {
            opt.cacert = next("--cacert");
        } else if (arg == "--insecure" || arg == "-k") {
            opt.insecure = true;
        } else if (arg == "-q") {
            opt.quiet = true;
        } else if (!arg.empty() && arg[0] != '-') {
            opt.url = arg;
        } else {
            std::cerr << "[错误] 未知参数: " << arg << "\n";
            usage();
            return 2;
        }
    }
    if (opt.url.empty()) {
        usage();
        return 2;
    }
    if (opt.connect_timeout <= 0) opt.connect_timeout = opt.timeout;
    if (opt.head_only && !opt.out_path.empty() && !opt.quiet) {
        std::cerr << "[提示] --head 没有正文, 忽略 -o " << opt.out_path << "\n";
    }

    curl_global_init(CURL_GLOBAL_DEFAULT);
    CURL* curl = curl_easy_init();
    if (curl == nullptr) {
        std::cerr << "[错误] curl_easy_init 失败\n";
        return 2;
    }

    bool known_profile = true;
    const Profile* prof = profile_by_name(opt.profile, &known_profile);
    if (!known_profile) {
        std::cerr << "[错误] 未知 --profile: " << opt.profile
                  << " (可选: chrome/firefox/safari/none)\n";
        curl_easy_cleanup(curl);
        curl_global_cleanup();
        return 2;
    }
    std::string body;
    HeaderSink header_sink;
    header_sink.curl = curl;
    std::ofstream out_file;
    std::string body_file_path;  // 正文实际写入的路径 (-i -o 时是临时文件)
    BodySink sink;
    header_sink.body = &sink;

    if (!opt.out_path.empty() && !opt.head_only) {
        // --head 没有正文, 不创建 -o 文件。
        // -i -o 时先把正文流式写进临时文件, 结束后再拼上响应头, 避免大文件全进内存。
        body_file_path = opt.include_headers ? opt.out_path + ".body.tmp" : opt.out_path;
        out_file.open(body_file_path, std::ios::binary | std::ios::trunc);
        if (!out_file) {
            std::cerr << "[错误] 无法写入: " << body_file_path << "\n";
            curl_easy_cleanup(curl);
            curl_global_cleanup();
            return 2;
        }
        sink.file = &out_file;
        sink.file_path = &body_file_path;
    } else {
        sink.buffer = &body;
    }

    curl_easy_setopt(curl, CURLOPT_URL, opt.url.c_str());
    // 独立分发时 curl 编译期的 CA 路径可能不存在, 优先用 exe 同目录的 ca-bundle.crt。
    std::string cacert = opt.cacert;
    if (cacert.empty()) {
        const std::string local = exe_dir() + "\\ca-bundle.crt";
        if (file_exists(local)) {
            cacert = local;
        } else if (file_exists("C:\\msys64\\ucrt64\\etc\\ssl\\certs\\ca-bundle.crt")) {
            cacert = "C:\\msys64\\ucrt64\\etc\\ssl\\certs\\ca-bundle.crt";
        }
    }
    if (!cacert.empty()) curl_easy_setopt(curl, CURLOPT_CAINFO, cacert.c_str());
    curl_easy_setopt(curl, CURLOPT_FOLLOWLOCATION, 1L);
    curl_easy_setopt(curl, CURLOPT_MAXREDIRS, 10L);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT, opt.timeout);
    curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, opt.connect_timeout);
    curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, body_cb);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &sink);
    curl_easy_setopt(curl, CURLOPT_HEADERFUNCTION, header_cb);
    curl_easy_setopt(curl, CURLOPT_HEADERDATA, &header_sink);
    curl_easy_setopt(curl, CURLOPT_HTTP_VERSION,
                     opt.http1 ? CURL_HTTP_VERSION_1_1 : CURL_HTTP_VERSION_2TLS);
    curl_easy_setopt(curl, CURLOPT_SSL_VERIFYPEER, opt.insecure ? 0L : 1L);
    curl_easy_setopt(curl, CURLOPT_SSL_VERIFYHOST, opt.insecure ? 0L : 2L);
    curl_easy_setopt(curl, CURLOPT_SSLVERSION, CURL_SSLVERSION_TLSv1_2);
    curl_easy_setopt(curl, CURLOPT_TCP_KEEPALIVE, 1L);

    if (!opt.no_compress) {
        curl_easy_setopt(curl, CURLOPT_ACCEPT_ENCODING, "gzip, deflate, br, zstd");
    }
    if (opt.head_only) {
        curl_easy_setopt(curl, CURLOPT_NOBODY, 1L);
    }

    if (prof != nullptr) {
        curl_easy_setopt(curl, CURLOPT_TLS13_CIPHERS, prof->tls13);
        curl_easy_setopt(curl, CURLOPT_SSL_CIPHER_LIST, prof->tls12);
        curl_easy_setopt(curl, CURLOPT_SSL_EC_CURVES, prof->curves);
        if (opt.ua.empty()) opt.ua = prof->ua;
    }
    if (!opt.proxy.empty()) curl_easy_setopt(curl, CURLOPT_PROXY, opt.proxy.c_str());
    if (opt.has_data) {
        curl_easy_setopt(curl, CURLOPT_POST, 1L);
        curl_easy_setopt(curl, CURLOPT_POSTFIELDS, opt.data.c_str());
        curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE, static_cast<long>(opt.data.size()));
    }

    std::vector<std::pair<std::string, std::string>> header_list;
    auto set_header = [&header_list](const std::string& key, const std::string& value) {
        for (auto& item : header_list) {
            if (iequals(item.first, key)) {
                item.second = value;  // 同名覆盖, 避免重复发送
                return;
            }
        }
        header_list.emplace_back(key, value);
    };
    if (prof != nullptr) {
        if (prof->sec_ch_ua != nullptr) set_header("sec-ch-ua", prof->sec_ch_ua);
        if (prof->sec_ch_ua_platform != nullptr) {
            set_header("sec-ch-ua-platform", prof->sec_ch_ua_platform);
        }
        if (prof->sec_ch_ua_mobile != nullptr) {
            set_header("sec-ch-ua-mobile", prof->sec_ch_ua_mobile);
        }
    }
    if (!opt.referer.empty()) set_header("Referer", opt.referer);
    if (!opt.cookie.empty()) set_header("Cookie", opt.cookie);
    if (!opt.ua.empty()) set_header("User-Agent", opt.ua);

    std::vector<std::string> raw_headers;  // 没有冒号的 -H 原样发送
    for (const auto& h : opt.extra_headers) {
        const auto pos = h.find(':');
        if (pos == std::string::npos) {
            raw_headers.push_back(h);
            continue;
        }
        std::string key = h.substr(0, pos);
        std::string value = h.substr(pos + 1);
        while (!key.empty() && (key.back() == ' ' || key.back() == '\t')) key.pop_back();
        const auto first = value.find_first_not_of(" \t");
        value = first == std::string::npos ? std::string() : value.substr(first);
        set_header(key, value);
    }

    struct curl_slist* hdrs = nullptr;
    bool has_ua = false;
    std::vector<bool> emitted(header_list.size(), false);
    for (const char* ordered_key : kChromeHeaderOrder) {
        for (std::size_t i = 0; i < header_list.size(); ++i) {
            if (emitted[i] || !iequals(header_list[i].first, ordered_key)) continue;
            if (iequals(header_list[i].first, "User-Agent")) has_ua = true;
            hdrs = curl_slist_append(
                hdrs, (header_list[i].first + ": " + header_list[i].second).c_str());
            emitted[i] = true;
        }
    }
    for (std::size_t i = 0; i < header_list.size(); ++i) {
        if (emitted[i]) continue;
        if (iequals(header_list[i].first, "User-Agent")) has_ua = true;
        hdrs = curl_slist_append(
            hdrs, (header_list[i].first + ": " + header_list[i].second).c_str());
    }
    for (const auto& raw : raw_headers) hdrs = curl_slist_append(hdrs, raw.c_str());
    if (hdrs != nullptr) curl_easy_setopt(curl, CURLOPT_HTTPHEADER, hdrs);
    if (!has_ua) curl_easy_setopt(curl, CURLOPT_USERAGENT, "");  // 不要 libcurl 默认 UA

    CURLcode rc = CURLE_OK;
    long status = 0;
    long http_version = 0;
    int attempt = 0;

    for (;;) {
        body.clear();
        sink.written = 0;
        header_sink.all.clear();
        header_sink.last.clear();
        if (out_file.is_open()) {
            out_file.close();
            out_file.open(body_file_path, std::ios::binary | std::ios::trunc);
            if (!out_file) {
                std::cerr << "[错误] 无法写入: " << opt.out_path << "\n";
                rc = CURLE_WRITE_ERROR;
                break;
            }
        }
        rc = curl_easy_perform(curl);
        curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status);
        curl_easy_getinfo(curl, CURLINFO_HTTP_VERSION, &http_version);
        if (rc == CURLE_OK || attempt >= opt.retries) break;
        ++attempt;
        if (!opt.quiet) {
            std::cerr << "[tls] 重试 " << attempt << "/" << opt.retries
                      << " (" << curl_easy_strerror(rc) << ")\n";
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(400 * attempt));
    }

    if (out_file.is_open()) {
        out_file.flush();
        if (!out_file) rc = CURLE_WRITE_ERROR;
        out_file.close();
    }

    if (rc != CURLE_OK) {
        std::cerr << "[错误] 请求失败: " << curl_easy_strerror(rc) << "\n";
        if (!header_sink.all.empty()) std::cerr << header_sink.all;
        if (opt.include_headers && !body_file_path.empty()) {
            std::remove(body_file_path.c_str());
        }
        if (hdrs != nullptr) curl_slist_free_all(hdrs);
        curl_easy_cleanup(curl);
        curl_global_cleanup();
        return 2;
    }

    char* effective_url = nullptr;
    char* content_type = nullptr;
    curl_easy_getinfo(curl, CURLINFO_EFFECTIVE_URL, &effective_url);
    curl_easy_getinfo(curl, CURLINFO_CONTENT_TYPE, &content_type);
    const TlsInfo tls = header_sink.tls;
    const long long bytes = sink.written;

    if (!opt.quiet) {
        std::cerr << "[tls] " << proto_name(http_version) << " " << tls.version << " "
                  << (tls.cipher.empty() ? "-" : tls.cipher) << " alpn=" << tls.alpn
                  << " status=" << status << " bytes=" << bytes
                  << " url=" << (effective_url ? effective_url : opt.url);
        if (content_type != nullptr) std::cerr << " type=" << content_type;
        std::cerr << "\n";
    }

    if (!opt.header_path.empty()) {
        std::ofstream hout(opt.header_path, std::ios::binary | std::ios::trunc);
        if (!hout) {
            std::cerr << "[警告] 无法写入响应头: " << opt.header_path << "\n";
        } else {
            hout.write(header_sink.last.data(),
                       static_cast<std::streamsize>(header_sink.last.size()));
        }
    }

    if (!opt.meta_path.empty()) {
        write_meta(opt.meta_path, status, effective_url ? effective_url : opt.url,
                   content_type ? content_type : "", http_version, tls, bytes);
    }

    if (!opt.out_path.empty()) {
        if (opt.head_only) {
            // --head 没有正文, 上面已跳过创建 -o 文件
        } else if (opt.include_headers) {
            // 正文已在临时文件里; 现在按 "头 + 正文" 顺序写最终文件, 分块拷贝不进内存
            std::ofstream out(opt.out_path, std::ios::binary | std::ios::trunc);
            if (!out) {
                std::cerr << "[错误] 无法写入: " << opt.out_path << "\n";
                rc = CURLE_WRITE_ERROR;
            } else {
                out.write(header_sink.last.data(),
                          static_cast<std::streamsize>(header_sink.last.size()));
                std::ifstream in(body_file_path, std::ios::binary);
                if (!in) {
                    std::cerr << "[错误] 无法读取临时正文: " << body_file_path << "\n";
                    rc = CURLE_WRITE_ERROR;
                } else {
                    char buf[64 * 1024];
                    while (in.read(buf, sizeof(buf)) || in.gcount() > 0) {
                        out.write(buf, static_cast<std::streamsize>(in.gcount()));
                        if (!out) {
                            rc = CURLE_WRITE_ERROR;
                            break;
                        }
                    }
                }
            }
            std::remove(body_file_path.c_str());
        }
        // 普通 -o 已在回调里流式写入
    } else {
        const std::string& payload = opt.include_headers ? header_sink.last : body;
#ifdef _WIN32
        _setmode(_fileno(stdout), _O_BINARY);
#endif
        std::fwrite(payload.data(), 1, payload.size(), stdout);
        std::fflush(stdout);
        if (opt.include_headers) {
            std::fwrite(body.data(), 1, body.size(), stdout);
            std::fflush(stdout);
        }
    }

    if (hdrs != nullptr) curl_slist_free_all(hdrs);
    curl_easy_cleanup(curl);
    curl_global_cleanup();
    if (rc != CURLE_OK) return 2;
    return status >= 400 ? 1 : 0;
}
