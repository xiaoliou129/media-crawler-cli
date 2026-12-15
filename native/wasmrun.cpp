// wasmrun.exe — 通用 WASM 执行器 (wasm3 静态链接)
//
// 用法: wasmrun.exe run < stdin
//   stdin  第 1 行 base64(meta), 第 2 行 base64(payload)
//   meta   以 '\n' 分隔的字段:
//           0 模块路径
//           1 导出函数名
//           2 参数模式: bytes | none | i32:ptr,len,0x10 | i64:...
//           3 返回模式: cstr | i32 | i64 | void | cstr_len:<导出名> | fixed:<地址>:<长度>
//           4 malloc 导出名 (空则用字段 5 的固定地址)
//           5 输入写入地址 (hex, 仅 bytes 且无 malloc 时使用)
//           6 保留 (必须为空)
//           7 初始化导出函数 (逗号分隔, 可空; 例如 __wasm_call_ctors)
//   payload 输入字节
//   stdout 每行一个 base64 结果
//   退出码: 0 成功, 2 用法/编码错误, 3 解析/加载/执行失败, 4 导入无法解析
//
// 设计原则: 只执行, 不做站点适配; 调用约定由 meta 描述, 失败一律返回非零,
// 由 Python 侧回退到无头浏览器 / 纯 Python 方案。

#include <chrono>
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

#include "third_party/wasm3/source/wasm3.h"

namespace {

const char kB64[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

std::string encode_b64(const std::string& in) {
    std::string out;
    out.reserve((in.size() + 2) / 3 * 4);
    size_t i = 0;
    while (i + 2 < in.size()) {
        const uint32_t v = (static_cast<uint8_t>(in[i]) << 16) |
                           (static_cast<uint8_t>(in[i + 1]) << 8) |
                           static_cast<uint8_t>(in[i + 2]);
        out.push_back(kB64[(v >> 18) & 63]);
        out.push_back(kB64[(v >> 12) & 63]);
        out.push_back(kB64[(v >> 6) & 63]);
        out.push_back(kB64[v & 63]);
        i += 3;
    }
    if (i < in.size()) {
        uint32_t v = static_cast<uint8_t>(in[i]) << 16;
        out.push_back(kB64[(v >> 18) & 63]);
        out.push_back(kB64[(v >> 12) & 63]);
        if (i + 1 < in.size()) {
            v |= static_cast<uint8_t>(in[i + 1]) << 8;
            out.push_back(kB64[(v >> 6) & 63]);
            out.push_back('=');
        } else {
            out.push_back('=');
            out.push_back('=');
        }
    }
    return out;
}

int b64_value(char c) {
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '+') return 62;
    if (c == '/') return 63;
    return -1;
}

bool decode_b64(const std::string& in, std::string& out) {
    out.clear();
    out.reserve(in.size() / 4 * 3);
    uint32_t acc = 0;
    int bits = 0;
    for (char c : in) {
        if (c == '\r' || c == '\n' || c == ' ' || c == '\t') continue;
        if (c == '=') break;
        const int v = b64_value(c);
        if (v < 0) return false;
        acc = (acc << 6) | static_cast<uint32_t>(v);
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            out.push_back(static_cast<char>((acc >> bits) & 0xFF));
        }
    }
    return true;
}

bool read_stdin_line(std::string& line) {
    line.clear();
    char buf[4096];
    while (true) {
        if (std::fgets(buf, sizeof(buf), stdin) == nullptr) return !line.empty();
        line += buf;
        if (!line.empty() && line.back() == '\n') {
            line.pop_back();
            if (!line.empty() && line.back() == '\r') line.pop_back();
            return true;
        }
    }
}

bool read_file(const std::string& path, std::vector<uint8_t>& out) {
    std::ifstream file(std::filesystem::u8path(path), std::ios::binary);
    if (!file) return false;
    file.seekg(0, std::ios::end);
    const std::streamoff size = file.tellg();
    if (size < 0) return false;
    file.seekg(0, std::ios::beg);
    out.resize(static_cast<size_t>(size));
    if (size > 0) file.read(reinterpret_cast<char*>(out.data()), size);
    return static_cast<bool>(file) || file.eof();
}

std::vector<std::string> split(const std::string& text, char sep, bool keep_empty) {
    std::vector<std::string> parts;
    size_t start = 0;
    while (true) {
        const size_t pos = text.find(sep, start);
        if (pos == std::string::npos) {
            const std::string tail = text.substr(start);
            if (keep_empty || !tail.empty()) parts.push_back(tail);
            break;
        }
        parts.push_back(text.substr(start, pos - start));
        start = pos + 1;
    }
    return parts;
}

bool parse_u32(const std::string& text, uint32_t& value) {
    if (text.empty()) return false;
    char* end = nullptr;
    const unsigned long long parsed = std::strtoull(text.c_str(), &end, 0);
    if (end == text.c_str() || *end != '\0' || parsed > 0xFFFFFFFFull) return false;
    value = static_cast<uint32_t>(parsed);
    return true;
}

std::string error_text(IM3Runtime runtime, M3Result result) {
    std::string text = result ? result : "unknown error";
    M3ErrorInfo info;
    std::memset(&info, 0, sizeof(info));
    m3_GetErrorInfo(runtime, &info);
    if (info.message && *info.message) {
        text += " (";
        text += info.message;
        text += ")";
    }
    if (info.file && *info.file) {
        text += " at ";
        text += info.file;
    }
    return text;
}

bool call_with_args(IM3Runtime runtime, IM3Function fn, const uint64_t* argv, uint32_t argc,
                    uint64_t* ret, uint32_t retc, std::string& err) {
    std::vector<const void*> args;
    args.reserve(argc);
    for (uint32_t i = 0; i < argc; ++i) args.push_back(&argv[i]);
    const M3Result result = m3_Call(fn, argc, args.empty() ? nullptr : args.data());
    if (result) {
        err = error_text(runtime, result);
        return false;
    }
    if (ret && retc > 0) {
        std::vector<const void*> rets;
        rets.reserve(retc);
        for (uint32_t i = 0; i < retc; ++i) rets.push_back(&ret[i]);
        const M3Result rr = m3_GetResults(fn, retc, rets.data());
        if (rr) {
            err = error_text(runtime, rr);
            return false;
        }
    }
    return true;
}

bool call_named(IM3Runtime runtime, const std::string& name, std::vector<uint64_t> argv,
                uint64_t* ret, uint32_t retc, std::string& err) {
    IM3Function fn = nullptr;
    const M3Result found = m3_FindFunction(&fn, runtime, name.c_str());
    if (found || !fn) {
        err = "missing export: " + name;
        return false;
    }
    std::vector<const void*> args;
    args.reserve(argv.size());
    for (uint64_t& v : argv) args.push_back(&v);
    const M3Result result = m3_Call(fn, static_cast<uint32_t>(args.size()),
                                   args.empty() ? nullptr : args.data());
    if (result) {
        err = error_text(runtime, result);
        return false;
    }
    if (ret && retc > 0) {
        std::vector<const void*> rets;
        rets.reserve(retc);
        for (uint32_t i = 0; i < retc; ++i) rets.push_back(&ret[i]);
        const M3Result rr = m3_GetResults(fn, retc, rets.data());
        if (rr) {
            err = error_text(runtime, rr);
            return false;
        }
    }
    return true;
}

bool append_le(std::string& out, uint64_t value, size_t width) {
    for (size_t i = 0; i < width; ++i) {
        out.push_back(static_cast<char>((value >> (8 * i)) & 0xFF));
    }
    return true;
}

bool read_memory_string(const uint8_t* memory, uint32_t memory_size, uint32_t address,
                        bool nul_terminated, uint32_t length, std::string& out) {
    if (address > memory_size) return false;
    if (nul_terminated) {
        const uint32_t limit = memory_size - address;
        const void* found = std::memchr(memory + address, 0, limit);
        if (!found) return false;
        length = static_cast<uint32_t>(static_cast<const uint8_t*>(found) - (memory + address));
    }
    if (static_cast<uint64_t>(address) + length > memory_size) return false;
    out.assign(reinterpret_cast<const char*>(memory + address), length);
    return true;
}

}  // namespace

int main(int argc, char** argv) {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif

    if (argc < 2 || std::strcmp(argv[1], "run") != 0) {
        std::fprintf(stderr, "usage: wasmrun.exe run < base64(meta)\\nbase64(payload)\\n\n");
        return 2;
    }

    std::string meta_line;
    std::string payload_line;
    if (!read_stdin_line(meta_line) || !read_stdin_line(payload_line)) {
        std::fprintf(stderr, "error: expected two base64 lines on stdin\n");
        return 2;
    }
    std::string meta;
    std::string payload;
    if (!decode_b64(meta_line, meta) || !decode_b64(payload_line, payload)) {
        std::fprintf(stderr, "error: invalid base64 input\n");
        return 2;
    }

    std::vector<std::string> fields = split(meta, '\n', true);
    fields.resize(8);
    const std::string& module_path = fields[0];
    const std::string& export_name = fields[1];
    const std::string& arg_mode = fields[2];
    const std::string& ret_mode = fields[3];
    const std::string& malloc_export = fields[4];
    const std::string& input_ptr_text = fields[5];
    const std::string& reserved = fields[6];
    const std::string& init_exports = fields[7];

    if (module_path.empty() || export_name.empty()) {
        std::fprintf(stderr, "error: module path and export name are required\n");
        return 2;
    }
    if (!reserved.empty()) {
        std::fprintf(stderr, "error: reserved meta field must be empty\n");
        return 2;
    }

    std::vector<uint8_t> module_bytes;
    if (!read_file(module_path, module_bytes) || module_bytes.size() < 8) {
        std::fprintf(stderr, "error: cannot read wasm module: %s\n", module_path.c_str());
        return 3;
    }

    IM3Environment env = m3_NewEnvironment();
    if (!env) {
        std::fprintf(stderr, "error: cannot create wasm environment\n");
        return 3;
    }
    IM3Runtime runtime = m3_NewRuntime(env, 512 * 1024, nullptr);
    if (!runtime) {
        std::fprintf(stderr, "error: cannot create wasm runtime\n");
        m3_FreeEnvironment(env);
        return 3;
    }

    IM3Module module = nullptr;
    M3Result result = m3_ParseModule(env, &module, module_bytes.data(),
                                     static_cast<uint32_t>(module_bytes.size()));
    if (result) {
        std::fprintf(stderr, "error: parse failed: %s\n", result);
        m3_FreeRuntime(runtime);
        m3_FreeEnvironment(env);
        return 3;
    }
    result = m3_LoadModule(runtime, module);
    if (result) {
        std::fprintf(stderr, "error: load failed: %s\n", result);
        m3_FreeModule(module);
        m3_FreeRuntime(runtime);
        m3_FreeEnvironment(env);
        return 3;
    }

    // 运行 start 段 (如果有), 再按需调用初始化导出 (如 __wasm_call_ctors)
    result = m3_RunStart(module);
    if (result) {
        std::fprintf(stderr, "error: start failed: %s\n", error_text(runtime, result).c_str());
        m3_FreeRuntime(runtime);
        m3_FreeEnvironment(env);
        return 4;
    }

    std::string err;
    for (const std::string& init : split(init_exports, ',', false)) {
        if (init.empty()) continue;
        if (!call_named(runtime, init, {}, nullptr, 0, err)) {
            std::fprintf(stderr, "error: init %s failed: %s\n", init.c_str(), err.c_str());
            m3_FreeRuntime(runtime);
            m3_FreeEnvironment(env);
            return 3;
        }
    }

    uint32_t memory_size = 0;
    uint8_t* memory = m3_GetMemory(runtime, &memory_size, 0);

    uint32_t input_address = 0;
    if (!payload.empty()) {
        if (!malloc_export.empty()) {
            uint64_t length = payload.size();
            uint64_t pointer = 0;
            if (!call_named(runtime, malloc_export, {length}, &pointer, 1, err)) {
                std::fprintf(stderr, "error: malloc %s failed: %s\n", malloc_export.c_str(),
                             err.c_str());
                m3_FreeRuntime(runtime);
                m3_FreeEnvironment(env);
                return 3;
            }
            input_address = static_cast<uint32_t>(pointer);
        } else if (!parse_u32(input_ptr_text, input_address)) {
            std::fprintf(stderr, "error: input_ptr is required when malloc export is empty\n");
            m3_FreeRuntime(runtime);
            m3_FreeEnvironment(env);
            return 2;
        }
        memory = m3_GetMemory(runtime, &memory_size, 0);
        if (!memory || static_cast<uint64_t>(input_address) + payload.size() > memory_size) {
            std::fprintf(stderr, "error: input does not fit in guest memory\n");
            m3_FreeRuntime(runtime);
            m3_FreeEnvironment(env);
            return 3;
        }
        std::memcpy(memory + input_address, payload.data(), payload.size());
    }

    std::vector<uint64_t> arguments;
    if (arg_mode == "bytes") {
        arguments.push_back(input_address);
        arguments.push_back(payload.size());
    } else if (arg_mode == "none" || arg_mode.empty()) {
        // no arguments
    } else if (arg_mode.compare(0, 4, "i32:") == 0 || arg_mode.compare(0, 4, "i64:") == 0) {
        for (const std::string& token : split(arg_mode.substr(4), ',', false)) {
            if (token == "ptr") {
                arguments.push_back(input_address);
            } else if (token == "len") {
                arguments.push_back(payload.size());
            } else if (token == "time_ms") {
                arguments.push_back(static_cast<uint64_t>(
                    std::chrono::duration_cast<std::chrono::milliseconds>(
                        std::chrono::system_clock::now().time_since_epoch())
                        .count()));
            } else {
                char* end = nullptr;
                const unsigned long long value = std::strtoull(token.c_str(), &end, 0);
                if (end == token.c_str() || *end != '\0') {
                    std::fprintf(stderr, "error: bad argument token: %s\n", token.c_str());
                    m3_FreeRuntime(runtime);
                    m3_FreeEnvironment(env);
                    return 2;
                }
                arguments.push_back(value);
            }
        }
    } else {
        std::fprintf(stderr, "error: unknown arg mode: %s\n", arg_mode.c_str());
        m3_FreeRuntime(runtime);
        m3_FreeEnvironment(env);
        return 2;
    }

    IM3Function function = nullptr;
    result = m3_FindFunction(&function, runtime, export_name.c_str());
    if (result || !function) {
        std::fprintf(stderr, "error: missing export: %s\n", export_name.c_str());
        m3_FreeRuntime(runtime);
        m3_FreeEnvironment(env);
        return 3;
    }

    uint64_t returned = 0;
    if (!call_with_args(runtime, function, arguments.data(),
                        static_cast<uint32_t>(arguments.size()), &returned, 1, err)) {
        std::fprintf(stderr, "error: call %s failed: %s\n", export_name.c_str(), err.c_str());
        m3_FreeRuntime(runtime);
        m3_FreeEnvironment(env);
        return 3;
    }

    memory = m3_GetMemory(runtime, &memory_size, 0);
    std::string output;
    if (ret_mode == "void") {
        // empty
    } else if (ret_mode == "i32") {
        append_le(output, returned, 4);
    } else if (ret_mode == "i64") {
        append_le(output, returned, 8);
    } else if (ret_mode == "cstr") {
        if (returned != 0) {
            if (!read_memory_string(memory, memory_size, static_cast<uint32_t>(returned), true, 0,
                                    output)) {
                std::fprintf(stderr, "error: return pointer out of bounds\n");
                m3_FreeRuntime(runtime);
                m3_FreeEnvironment(env);
                return 3;
            }
        }
    } else if (ret_mode.compare(0, 9, "cstr_len:") == 0) {
        const std::string len_export = ret_mode.substr(9);
        uint64_t length = 0;
        if (!call_named(runtime, len_export, {}, &length, 1, err)) {
            std::fprintf(stderr, "error: length export %s failed: %s\n", len_export.c_str(),
                         err.c_str());
            m3_FreeRuntime(runtime);
            m3_FreeEnvironment(env);
            return 3;
        }
        if (returned != 0 &&
            !read_memory_string(memory, memory_size, static_cast<uint32_t>(returned), false,
                                static_cast<uint32_t>(length), output)) {
            std::fprintf(stderr, "error: result range out of bounds\n");
            m3_FreeRuntime(runtime);
            m3_FreeEnvironment(env);
            return 3;
        }
    } else if (ret_mode.compare(0, 6, "fixed:") == 0) {
        const std::vector<std::string> parts = split(ret_mode.substr(6), ':', true);
        uint32_t address = 0;
        uint32_t length = 0;
        if (parts.size() != 2 || !parse_u32(parts[0], address) || !parse_u32(parts[1], length) ||
            !read_memory_string(memory, memory_size, address, false, length, output)) {
            std::fprintf(stderr, "error: bad fixed result spec\n");
            m3_FreeRuntime(runtime);
            m3_FreeEnvironment(env);
            return 2;
        }
    } else {
        std::fprintf(stderr, "error: unknown return mode: %s\n", ret_mode.c_str());
        m3_FreeRuntime(runtime);
        m3_FreeEnvironment(env);
        return 2;
    }

    const std::string encoded = encode_b64(output);
    std::fwrite(encoded.data(), 1, encoded.size(), stdout);
    std::fputc('\n', stdout);

    m3_FreeRuntime(runtime);
    m3_FreeEnvironment(env);
    return 0;
}
