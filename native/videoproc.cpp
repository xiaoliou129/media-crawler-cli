#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

#ifdef _WIN32
#include <windows.h>
#else
#include <sys/wait.h>
#include <unistd.h>
#endif

namespace fs = std::filesystem;

namespace {

std::string to_utf8(const fs::path& path) {
    const auto text = path.u8string();
    return std::string(text.begin(), text.end());
}

fs::path from_utf8(const std::string& text) {
#ifdef _WIN32
    if (text.empty()) return fs::path();
    const int size = MultiByteToWideChar(
        CP_UTF8, 0, text.data(), static_cast<int>(text.size()), nullptr, 0);
    if (size <= 0) return fs::path();
    std::wstring wide(static_cast<size_t>(size), L'\0');
    MultiByteToWideChar(
        CP_UTF8, 0, text.data(), static_cast<int>(text.size()), wide.data(), size);
    return fs::path(wide);
#else
    return fs::path(text);
#endif
}

int parse_int(const std::string& text, int fallback) {
    try {
        size_t used = 0;
        const int value = std::stoi(text, &used);
        if (used != text.size()) return fallback;
        return value;
    } catch (...) {
        return fallback;
    }
}

std::string lower_ascii(std::string text) {
    for (char& ch : text) {
        if (ch >= 'A' && ch <= 'Z') ch = static_cast<char>(ch - 'A' + 'a');
    }
    return text;
}

bool same_path(const fs::path& first, const fs::path& second) {
    std::error_code ec;
    if (fs::exists(first, ec) && fs::exists(second, ec)) {
        if (fs::equivalent(first, second, ec)) return true;
    }
    std::string left = to_utf8(fs::absolute(first, ec).lexically_normal());
    std::string right = to_utf8(fs::absolute(second, ec).lexically_normal());
#ifdef _WIN32
    left = lower_ascii(left);
    right = lower_ascii(right);
#endif
    return left == right;
}

void append_quiet_flags(std::vector<fs::path>& cmd) {
    cmd.push_back(from_utf8("-hide_banner"));
    cmd.push_back(from_utf8("-loglevel"));
    cmd.push_back(from_utf8("error"));
    cmd.push_back(from_utf8("-nostats"));
}

std::string env_text(const char* name) {
    const char* value = std::getenv(name);
    return value == nullptr ? std::string() : std::string(value);
}

fs::path locate_ffmpeg(const fs::path& explicit_path) {
    if (!explicit_path.empty()) return explicit_path;
    const std::string env_path = env_text("FFMPEG_PATH");
    if (!env_path.empty()) return from_utf8(env_path);
    const std::string path_value = env_text("PATH");
    const char separator = 
#ifdef _WIN32
        ';';
#else
        ':';
#endif
    size_t start = 0;
    while (start <= path_value.size()) {
        const size_t end = path_value.find(separator, start);
        const std::string part = path_value.substr(
            start, end == std::string::npos ? std::string::npos : end - start);
        if (!part.empty()) {
            const fs::path dir = from_utf8(part);
            std::vector<fs::path> names = {dir / "ffmpeg.exe"};
#ifndef _WIN32
            names.push_back(dir / "ffmpeg");
#else
            names.push_back(dir / "ffmpeg");
#endif
            for (const auto& candidate : names) {
                std::error_code ec;
                if (fs::is_regular_file(candidate, ec)) return candidate;
            }
        }
        if (end == std::string::npos) break;
        start = end + 1;
    }
    return fs::path(
#ifdef _WIN32
        L"ffmpeg.exe"
#else
        "ffmpeg"
#endif
    );
}

#ifdef _WIN32
std::wstring quote_windows_arg(const std::wstring& arg) {
    if (arg.empty()) return L"\"\"";
    if (arg.find_first_of(L" \t\n\v\"") == std::wstring::npos) return arg;
    std::wstring out;
    out.push_back(L'"');
    size_t backslashes = 0;
    for (wchar_t ch : arg) {
        if (ch == L'\\') {
            ++backslashes;
        } else if (ch == L'"') {
            out.append(backslashes * 2 + 1, L'\\');
            out.push_back(L'"');
            backslashes = 0;
        } else {
            out.append(backslashes, L'\\');
            backslashes = 0;
            out.push_back(ch);
        }
    }
    out.append(backslashes * 2, L'\\');
    out.push_back(L'"');
    return out;
}
#endif

int run_process(const std::vector<fs::path>& args) {
    if (args.empty()) return 2;
#ifdef _WIN32
    std::wstring command_line;
    for (size_t i = 0; i < args.size(); ++i) {
        if (i > 0) command_line.push_back(L' ');
        command_line += quote_windows_arg(args[i].wstring());
    }
    std::vector<wchar_t> mutable_command(command_line.begin(), command_line.end());
    mutable_command.push_back(L'\0');
    STARTUPINFOW startup;
    std::memset(&startup, 0, sizeof(startup));
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    startup.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    startup.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    PROCESS_INFORMATION process;
    std::memset(&process, 0, sizeof(process));
    DWORD flags = 0;
    if (GetConsoleWindow() == nullptr) flags |= CREATE_NO_WINDOW;
    const BOOL ok = CreateProcessW(
        nullptr,
        mutable_command.data(),
        nullptr,
        nullptr,
        TRUE,
        flags,
        nullptr,
        nullptr,
        &startup,
        &process);
    if (!ok) {
        std::cout << "[错误] 无法启动进程: " << to_utf8(args[0])
                  << " (Windows 错误 " << GetLastError() << ")" << std::endl;
        return 2;
    }
    WaitForSingleObject(process.hProcess, INFINITE);
    DWORD exit_code = 1;
    GetExitCodeProcess(process.hProcess, &exit_code);
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    return static_cast<int>(exit_code);
#else
    std::vector<std::string> values;
    values.reserve(args.size());
    for (const auto& arg : args) values.push_back(arg.string());
    std::vector<char*> argv;
    argv.reserve(values.size() + 1);
    for (auto& value : values) argv.push_back(value.data());
    argv.push_back(nullptr);
    const pid_t pid = fork();
    if (pid < 0) return 2;
    if (pid == 0) {
        execvp(argv[0], argv.data());
        _exit(127);
    }
    int status = 0;
    if (waitpid(pid, &status, 0) < 0) return 2;
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 1;
#endif
}

void print_usage() {
    std::cout
        << "用法:\n"
        << "  videoproc convert <输入> -o <输出> [--codec libx264] [--crf 23] "
           "[--preset veryfast] [--width N] [--height N] [--fps N] "
           "[--no-audio] [--audio-bitrate 128k] [--ffmpeg PATH]\n"
        << "  videoproc merge <输入...> -o <输出> [--reencode] [--crf 23] "
           "[--preset veryfast] [--ffmpeg PATH]\n"
        << "  videoproc transcode <输入> -o <输出> (等同 convert)\n";
}

struct ConvertOptions {
    fs::path input;
    fs::path output;
    std::string codec = "libx264";
    std::string preset = "veryfast";
    std::string audio_bitrate = "128k";
    fs::path ffmpeg;
    int crf = 23;
    int width = 0;
    int height = 0;
    int fps = 0;
    bool no_audio = false;
};

struct MergeOptions {
    std::vector<fs::path> inputs;
    fs::path output;
    fs::path ffmpeg;
    int crf = 23;
    std::string preset = "veryfast";
    bool reencode = false;
};

bool parse_convert(const std::vector<fs::path>& args, ConvertOptions& opt) {
    std::vector<fs::path> positionals;
    for (size_t i = 0; i < args.size(); ++i) {
        const std::string arg = to_utf8(args[i]);
        auto next_value = [&](std::string& target) -> bool {
            if (i + 1 >= args.size()) return false;
            target = to_utf8(args[++i]);
            return true;
        };
        if (arg == "-o" || arg == "--output") {
            std::string value;
            if (!next_value(value)) return false;
            opt.output = from_utf8(value);
        } else if (arg == "--codec") {
            if (!next_value(opt.codec)) return false;
        } else if (arg == "--preset") {
            if (!next_value(opt.preset)) return false;
        } else if (arg == "--audio-bitrate") {
            if (!next_value(opt.audio_bitrate)) return false;
        } else if (arg == "--ffmpeg") {
            std::string value;
            if (!next_value(value)) return false;
            opt.ffmpeg = from_utf8(value);
        } else if (arg == "--crf") {
            std::string value;
            if (!next_value(value)) return false;
            opt.crf = parse_int(value, opt.crf);
        } else if (arg == "--width") {
            std::string value;
            if (!next_value(value)) return false;
            opt.width = parse_int(value, 0);
        } else if (arg == "--height") {
            std::string value;
            if (!next_value(value)) return false;
            opt.height = parse_int(value, 0);
        } else if (arg == "--fps") {
            std::string value;
            if (!next_value(value)) return false;
            opt.fps = parse_int(value, 0);
        } else if (arg == "--no-audio") {
            opt.no_audio = true;
        } else if (!arg.empty() && arg[0] == '-') {
            return false;
        } else {
            positionals.push_back(args[i]);
        }
    }
    if (opt.input.empty() && !positionals.empty()) {
        opt.input = positionals[0];
        positionals.erase(positionals.begin());
    }
    if (opt.output.empty() && !positionals.empty()) {
        opt.output = positionals[0];
    }
    return !opt.input.empty() && !opt.output.empty();
}

bool parse_merge(const std::vector<fs::path>& args, MergeOptions& opt) {
    std::vector<fs::path> positionals;
    for (size_t i = 0; i < args.size(); ++i) {
        const std::string arg = to_utf8(args[i]);
        auto next_value = [&](std::string& target) -> bool {
            if (i + 1 >= args.size()) return false;
            target = to_utf8(args[++i]);
            return true;
        };
        if (arg == "-o" || arg == "--output") {
            std::string value;
            if (!next_value(value)) return false;
            opt.output = from_utf8(value);
        } else if (arg == "--crf") {
            std::string value;
            if (!next_value(value)) return false;
            opt.crf = parse_int(value, opt.crf);
        } else if (arg == "--preset") {
            if (!next_value(opt.preset)) return false;
        } else if (arg == "--ffmpeg") {
            std::string value;
            if (!next_value(value)) return false;
            opt.ffmpeg = from_utf8(value);
        } else if (arg == "--reencode") {
            opt.reencode = true;
        } else if (!arg.empty() && arg[0] == '-') {
            return false;
        } else {
            positionals.push_back(args[i]);
        }
    }
    if (opt.output.empty()) {
        if (positionals.size() < 2) return false;
        opt.output = positionals.front();
        positionals.erase(positionals.begin());
    }
    opt.inputs = positionals;
    return !opt.inputs.empty() && !opt.output.empty();
}

bool prepare_output(const fs::path& output) {
    std::error_code ec;
    const fs::path parent = output.parent_path();
    if (!parent.empty()) fs::create_directories(parent, ec);
    return true;
}

int run_convert(const ConvertOptions& opt) {
    std::error_code ec;
    if (!fs::is_regular_file(opt.input, ec)) {
        std::cout << "[错误] 输入文件不存在: " << to_utf8(opt.input) << std::endl;
        return 1;
    }
    if (same_path(opt.input, opt.output)) {
        std::cout << "[错误] 输出文件不能覆盖输入视频: " << to_utf8(opt.output)
                  << std::endl;
        return 1;
    }
    prepare_output(opt.output);
    const fs::path ffmpeg = locate_ffmpeg(opt.ffmpeg);
    std::vector<fs::path> cmd;
    cmd.push_back(ffmpeg);
    cmd.push_back("-y");
    append_quiet_flags(cmd);
    cmd.push_back("-i");
    cmd.push_back(opt.input);
    cmd.push_back("-c:v");
    cmd.push_back(from_utf8(opt.codec));
    if (lower_ascii(opt.codec) != "copy") {
        cmd.push_back("-crf");
        cmd.push_back(from_utf8(std::to_string(opt.crf)));
        cmd.push_back("-preset");
        cmd.push_back(from_utf8(opt.preset));
    }
    if (opt.width > 0 && opt.height > 0) {
        cmd.push_back("-vf");
        cmd.push_back(from_utf8(
            "scale=" + std::to_string(opt.width) + ":" + std::to_string(opt.height)));
    } else if (opt.width > 0) {
        cmd.push_back("-vf");
        cmd.push_back(from_utf8("scale=" + std::to_string(opt.width) + ":-2"));
    } else if (opt.height > 0) {
        cmd.push_back("-vf");
        cmd.push_back(from_utf8("scale=-2:" + std::to_string(opt.height)));
    }
    if (opt.fps > 0) {
        cmd.push_back("-r");
        cmd.push_back(from_utf8(std::to_string(opt.fps)));
    }
    if (opt.no_audio) {
        cmd.push_back("-an");
    } else {
        cmd.push_back("-c:a");
        cmd.push_back(from_utf8("aac"));
        cmd.push_back("-b:a");
        cmd.push_back(from_utf8(opt.audio_bitrate));
    }
    cmd.push_back(opt.output);
    std::cout << "[转码] " << to_utf8(opt.input) << " -> " << to_utf8(opt.output)
              << std::endl;
    const int code = run_process(cmd);
    if (code != 0) {
        std::error_code remove_ec;
        fs::remove(opt.output, remove_ec);
    }
    std::cout << (code == 0 ? "[完成] 转码成功。" : "[错误] 转码失败。") << std::endl;
    return code == 0 ? 0 : 1;
}

struct TempDir {
    fs::path path;
    ~TempDir() {
        if (path.empty()) return;
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

std::string concat_path_text(const fs::path& path) {
    std::string text = to_utf8(fs::absolute(path).lexically_normal());
    std::replace(text.begin(), text.end(), '\\', '/');
    std::string escaped;
    for (char ch : text) {
        if (ch == '\'') {
            escaped += "'\\''";
        } else {
            escaped.push_back(ch);
        }
    }
    return escaped;
}

int run_merge(const MergeOptions& opt) {
    std::error_code ec;
    for (const auto& input : opt.inputs) {
        if (!fs::is_regular_file(input, ec)) {
            std::cout << "[错误] 输入文件不存在: " << to_utf8(input) << std::endl;
            return 1;
        }
        if (same_path(input, opt.output)) {
            std::cout << "[错误] 输出文件不能覆盖输入视频: " << to_utf8(opt.output)
                      << std::endl;
            return 1;
        }
    }
    prepare_output(opt.output);
    const fs::path ffmpeg = locate_ffmpeg(opt.ffmpeg);
    const auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
    TempDir temp;
    temp.path = fs::temp_directory_path(ec) /
                from_utf8("crawlertool_videoproc_" + std::to_string(
#ifdef _WIN32
                    static_cast<unsigned long>(GetCurrentProcessId())
#else
                    static_cast<unsigned long>(getpid())
#endif
                ) + "_" + std::to_string(stamp));
    fs::create_directories(temp.path, ec);
    std::vector<fs::path> inputs;
    for (size_t i = 0; i < opt.inputs.size(); ++i) {
        const fs::path& src = opt.inputs[i];
        if (!opt.reencode) {
            inputs.push_back(src);
            continue;
        }
        const fs::path ts = temp.path / from_utf8("seg_" + std::to_string(i) + ".ts");
        std::vector<fs::path> cmd;
        cmd.push_back(ffmpeg);
        cmd.push_back("-y");
        append_quiet_flags(cmd);
        cmd.push_back("-i");
        cmd.push_back(src);
        cmd.push_back("-c:v");
        cmd.push_back(from_utf8("libx264"));
        cmd.push_back("-preset");
        cmd.push_back(from_utf8(opt.preset));
        cmd.push_back("-crf");
        cmd.push_back(from_utf8(std::to_string(opt.crf)));
        cmd.push_back("-c:a");
        cmd.push_back(from_utf8("aac"));
        cmd.push_back("-b:a");
        cmd.push_back(from_utf8("128k"));
        cmd.push_back("-f");
        cmd.push_back(from_utf8("mpegts"));
        cmd.push_back(ts);
        std::cout << "[转码] " << to_utf8(src) << " -> ts" << std::endl;
        if (run_process(cmd) != 0) {
            std::cout << "[错误] 转码失败: " << to_utf8(src) << std::endl;
            return 1;
        }
        inputs.push_back(ts);
    }
    const fs::path list_file = temp.path / from_utf8("list.txt");
    {
        std::ofstream stream(list_file, std::ios::binary | std::ios::trunc);
        if (!stream) {
            std::cout << "[错误] 无法创建合并列表。" << std::endl;
            return 1;
        }
        for (const auto& input : inputs) {
            stream << "file '" << concat_path_text(input) << "'\n";
        }
    }
    std::vector<fs::path> cmd;
    cmd.push_back(ffmpeg);
    cmd.push_back("-y");
    cmd.push_back("-f");
    cmd.push_back(from_utf8("concat"));
    cmd.push_back("-safe");
    cmd.push_back(from_utf8("0"));
    append_quiet_flags(cmd);
    cmd.push_back("-i");
    cmd.push_back(list_file);
    cmd.push_back("-c");
    cmd.push_back(from_utf8("copy"));
    const std::string suffix = lower_ascii(to_utf8(opt.output.extension()));
    if (suffix == ".mp4" || suffix == ".mov" || suffix == ".m4a") {
        cmd.push_back("-bsf:a");
        cmd.push_back(from_utf8("aac_adtstoasc"));
        cmd.push_back("-movflags");
        cmd.push_back(from_utf8("+faststart"));
    }
    cmd.push_back(opt.output);
    std::cout << "[合并] " << inputs.size() << " 个文件 -> " << to_utf8(opt.output)
              << std::endl;
    const int code = run_process(cmd);
    if (code != 0) {
        std::error_code remove_ec;
        fs::remove(opt.output, remove_ec);
    }
    std::cout << (code == 0 ? "[完成] 合并成功。" : "[错误] 合并失败。") << std::endl;
    return code == 0 ? 0 : 1;
}

}

#ifdef _WIN32
int wmain(int argc, wchar_t** argv)
#else
int main(int argc, char** argv)
#endif
{
#ifdef _WIN32
    SetConsoleOutputCP(CP_UTF8);
    SetConsoleCP(CP_UTF8);
#endif
    std::vector<fs::path> args;
    args.reserve(static_cast<size_t>(argc > 0 ? argc - 1 : 0));
    for (int i = 1; i < argc; ++i) args.emplace_back(argv[i]);
    if (args.empty()) {
        print_usage();
        return 2;
    }
    const std::string command = lower_ascii(to_utf8(args[0]));
    std::vector<fs::path> rest(args.begin() + 1, args.end());
    if (command == "convert" || command == "transcode") {
        ConvertOptions opt;
        if (!parse_convert(rest, opt)) {
            print_usage();
            return 2;
        }
        return run_convert(opt);
    }
    if (command == "merge") {
        MergeOptions opt;
        if (!parse_merge(rest, opt)) {
            print_usage();
            return 2;
        }
        return run_merge(opt);
    }
    if (command == "-h" || command == "--help" || command == "help") {
        print_usage();
        return 0;
    }
    print_usage();
    return 2;
}
