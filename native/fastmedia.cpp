// fastmedia.cpp - small native helper that speeds up the crawler's hot paths:
//   * HTML image / video URL extraction (replaces BeautifulSoup + whole-page regex)
//   * ordered de-duplication of URL lists
//   * file-name sanitising (safe_name / name_from_url) for ASCII inputs
//
// The tool is intentionally a standalone process (no Python ABI involved):
//   fastmedia.exe <command>
// and the caller feeds two base64 lines on stdin (meta, payload) and receives
// one base64 line per result on stdout.  Meta/payload use "\n" as inner
// separator.  Anything the native code is not 100% sure about exits with a
// non-zero status so the Python side falls back to its own implementation.
//
// Semantics deliberately mirror CPython's html.parser + urllib.parse, because
// that is what the pure-Python path uses.

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <string_view>
#include <unordered_set>
#include <vector>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

#include "entities.h"

namespace {

// ============================ base64 ============================
const char kB64Alphabet[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

std::string b64_encode(std::string_view data) {
    std::string out;
    out.reserve((data.size() + 2) / 3 * 4);
    size_t i = 0;
    while (i + 3 <= data.size()) {
        std::uint32_t v = (static_cast<unsigned char>(data[i]) << 16) |
                          (static_cast<unsigned char>(data[i + 1]) << 8) |
                          static_cast<unsigned char>(data[i + 2]);
        out.push_back(kB64Alphabet[(v >> 18) & 0x3F]);
        out.push_back(kB64Alphabet[(v >> 12) & 0x3F]);
        out.push_back(kB64Alphabet[(v >> 6) & 0x3F]);
        out.push_back(kB64Alphabet[v & 0x3F]);
        i += 3;
    }
    const size_t rest = data.size() - i;
    if (rest == 1) {
        std::uint32_t v = static_cast<unsigned char>(data[i]) << 16;
        out.push_back(kB64Alphabet[(v >> 18) & 0x3F]);
        out.push_back(kB64Alphabet[(v >> 12) & 0x3F]);
        out.append("==");
    } else if (rest == 2) {
        std::uint32_t v = (static_cast<unsigned char>(data[i]) << 16) |
                          (static_cast<unsigned char>(data[i + 1]) << 8);
        out.push_back(kB64Alphabet[(v >> 18) & 0x3F]);
        out.push_back(kB64Alphabet[(v >> 12) & 0x3F]);
        out.push_back(kB64Alphabet[(v >> 6) & 0x3F]);
        out.push_back('=');
    }
    return out;
}

int b64_value(unsigned char c) {
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '+') return 62;
    if (c == '/') return 63;
    return -1;
}

bool b64_decode(std::string_view text, std::string& out) {
    out.clear();
    out.reserve(text.size() / 4 * 3 + 3);
    std::uint32_t acc = 0;
    int bits = 0;
    for (unsigned char c : text) {
        if (c == '=' || c == '\r' || c == '\n' || c == ' ' || c == '\t') continue;
        const int v = b64_value(c);
        if (v < 0) return false;
        acc = (acc << 6) | static_cast<std::uint32_t>(v);
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            out.push_back(static_cast<char>((acc >> bits) & 0xFF));
        }
    }
    return true;
}

// ============================ utf-8 ============================
bool decode_utf8(const std::string& s, size_t i, std::uint32_t& cp, size_t& len) {
    const unsigned char c0 = static_cast<unsigned char>(s[i]);
    if (c0 < 0x80) {
        cp = c0;
        len = 1;
        return true;
    }
    if ((c0 & 0xE0) == 0xC0) {
        if (i + 1 >= s.size()) return false;
        const unsigned char c1 = static_cast<unsigned char>(s[i + 1]);
        if ((c1 & 0xC0) != 0x80) return false;
        cp = ((c0 & 0x1F) << 6) | (c1 & 0x3F);
        len = 2;
        return cp >= 0x80;
    }
    if ((c0 & 0xF0) == 0xE0) {
        if (i + 2 >= s.size()) return false;
        const unsigned char c1 = static_cast<unsigned char>(s[i + 1]);
        const unsigned char c2 = static_cast<unsigned char>(s[i + 2]);
        if ((c1 & 0xC0) != 0x80 || (c2 & 0xC0) != 0x80) return false;
        cp = ((c0 & 0x0F) << 12) | ((c1 & 0x3F) << 6) | (c2 & 0x3F);
        len = 3;
        return cp >= 0x800 && !(cp >= 0xD800 && cp <= 0xDFFF);
    }
    if ((c0 & 0xF8) == 0xF0) {
        if (i + 3 >= s.size()) return false;
        const unsigned char c1 = static_cast<unsigned char>(s[i + 1]);
        const unsigned char c2 = static_cast<unsigned char>(s[i + 2]);
        const unsigned char c3 = static_cast<unsigned char>(s[i + 3]);
        if ((c1 & 0xC0) != 0x80 || (c2 & 0xC0) != 0x80 || (c3 & 0xC0) != 0x80) {
            return false;
        }
        cp = ((c0 & 0x07) << 18) | ((c1 & 0x3F) << 12) | ((c2 & 0x3F) << 6) |
             (c3 & 0x3F);
        len = 4;
        return cp >= 0x10000 && cp <= 0x10FFFF;
    }
    return false;
}

void append_utf8(std::string& out, std::uint32_t cp) {
    if (cp < 0x80) {
        out.push_back(static_cast<char>(cp));
    } else if (cp < 0x800) {
        out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else if (cp < 0x10000) {
        out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else {
        out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    }
}

// Python's str.isspace() table.
bool is_py_space(std::uint32_t cp) {
    switch (cp) {
        case 0x09:
        case 0x0A:
        case 0x0B:
        case 0x0C:
        case 0x0D:
        case 0x1C:
        case 0x1D:
        case 0x1E:
        case 0x1F:
        case 0x20:
        case 0x85:
        case 0xA0:
        case 0x1680:
        case 0x2028:
        case 0x2029:
        case 0x202F:
        case 0x205F:
        case 0x3000:
            return true;
        default:
            return cp >= 0x2000 && cp <= 0x200A;
    }
}

std::string py_strip(const std::string& s) {
    size_t begin = 0;
    size_t end = s.size();
    while (begin < end) {
        std::uint32_t cp = 0;
        size_t len = 0;
        if (!decode_utf8(s, begin, cp, len) || !is_py_space(cp)) break;
        begin += len;
    }
    while (end > begin) {
        size_t start = end - 1;
        while (start > begin && (static_cast<unsigned char>(s[start]) & 0xC0) == 0x80) {
            --start;
        }
        std::uint32_t cp = 0;
        size_t len = 0;
        if (!decode_utf8(s, start, cp, len) || start + len != end || !is_py_space(cp)) {
            break;
        }
        end = start;
    }
    return s.substr(begin, end - begin);
}

bool starts_with(const std::string& s, size_t pos, std::string_view prefix) {
    if (pos > s.size() || s.size() - pos < prefix.size()) return false;
    return std::memcmp(s.data() + pos, prefix.data(), prefix.size()) == 0;
}

bool ieq_at(const std::string& s, size_t pos, std::string_view token) {
    if (pos > s.size() || s.size() - pos < token.size()) return false;
    for (size_t i = 0; i < token.size(); ++i) {
        const unsigned char a = static_cast<unsigned char>(s[pos + i]);
        const unsigned char b = static_cast<unsigned char>(token[i]);
        const unsigned char la = (a >= 'A' && a <= 'Z') ? a + 32 : a;
        const unsigned char lb = (b >= 'A' && b <= 'Z') ? b + 32 : b;
        if (la != lb) return false;
    }
    return true;
}

std::string ascii_lower(std::string text) {
    for (char& c : text) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c + 32);
    }
    return text;
}

bool is_ascii_alpha(unsigned char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z');
}

bool is_hex_digit(unsigned char c) {
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
}

int hex_value(unsigned char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return c - 'A' + 10;
}

// ============================ HTML attribute unescaping ============================
// Mirrors html.parser's attr_charref + _replace_attr_charref exactly.
const char* lookup_entity(std::string_view name) {
    size_t lo = 0;
    size_t hi = kHtmlEntityCount;
    while (lo < hi) {
        const size_t mid = (lo + hi) / 2;
        const int cmp = name.compare(kHtmlEntities[mid].name);
        if (cmp == 0) return kHtmlEntities[mid].value;
        if (cmp < 0) {
            hi = mid;
        } else {
            lo = mid + 1;
        }
    }
    return nullptr;
}

bool is_invalid_codepoint(std::uint32_t cp) {
    size_t lo = 0;
    size_t hi = kInvalidCodepointCount;
    while (lo < hi) {
        const size_t mid = (lo + hi) / 2;
        if (kInvalidCodepoints[mid] == cp) return true;
        if (kInvalidCodepoints[mid] < cp) {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    return false;
}

void append_numeric_ref(std::string& out, std::uint32_t cp) {
    for (size_t i = 0; i < kInvalidCharrefCount; ++i) {
        if (kInvalidCharrefs[i].code == cp) {
            out.append(kInvalidCharrefs[i].value);
            return;
        }
    }
    if (cp == 0 || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) {
        append_utf8(out, 0xFFFD);
        return;
    }
    if (is_invalid_codepoint(cp)) return;
    append_utf8(out, cp);
}

bool is_named_ref_char(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9');
}

std::string unescape_attr(const std::string& value) {
    if (value.find('&') == std::string::npos) return value;
    std::string out;
    out.reserve(value.size());
    const size_t n = value.size();
    size_t i = 0;
    while (i < n) {
        const size_t amp = value.find('&', i);
        if (amp == std::string::npos) {
            out.append(value, i, std::string::npos);
            break;
        }
        out.append(value, i, amp - i);
        i = amp;

        size_t j = i + 1;
        if (j < n && value[j] == '#') {
            const size_t digits = j + 1;
            bool hex = false;
            size_t p = digits;
            if (p < n && (value[p] == 'x' || value[p] == 'X')) {
                hex = true;
                ++p;
            }
            const size_t body = p;
            while (p < n && (hex ? is_hex_digit(static_cast<unsigned char>(value[p]))
                                 : (value[p] >= '0' && value[p] <= '9'))) {
                ++p;
            }
            if (p == body) {  // "&#" or "&#x" without digits: not a reference
                out.push_back('&');
                i += 1;
                continue;
            }
            std::uint32_t cp = 0;
            bool overflow = false;
            for (size_t k = body; k < p; ++k) {
                const unsigned char c = static_cast<unsigned char>(value[k]);
                const std::uint32_t digit =
                    static_cast<std::uint32_t>(hex ? hex_value(c) : (c - '0'));
                if (cp > (0x10FFFFu - digit) / (hex ? 16u : 10u)) {
                    overflow = true;
                } else {
                    cp = cp * (hex ? 16u : 10u) + digit;
                }
            }
            if (overflow) cp = 0x110000;
            append_numeric_ref(out, cp);
            // attr_charref consumes one optional ';' or '=' after the digits.
            if (p < n && (value[p] == ';' || value[p] == '=')) {
                if (value[p] == '=') out.push_back('=');
                ++p;
            }
            i = p;
            continue;
        }
        if (j < n && is_ascii_alpha(static_cast<unsigned char>(value[j]))) {
            size_t p = j + 1;
            while (p < n && is_named_ref_char(static_cast<unsigned char>(value[p]))) ++p;
            const size_t name_end = p;
            bool equals = false;
            bool semicolon = false;
            if (p < n && (value[p] == ';' || value[p] == '=')) {
                equals = (value[p] == '=');
                semicolon = (value[p] == ';');
                ++p;
            }
            if (equals) {
                out.append(value, i, p - i);  // kept verbatim
                i = p;
                continue;
            }
            std::string name(value, j, name_end - j);
            if (semicolon) name.push_back(';');
            if (const char* replacement = lookup_entity(name)) {
                out.append(replacement);
                i = p;
                continue;
            }
            out.append(value, i, p - i);  // unknown entity: kept verbatim
            i = p;
            continue;
        }
        out.push_back('&');
        i += 1;
    }
    return out;
}

// ============================ HTML tag scanner ============================
struct Attr {
    std::string name;   // lowercased
    std::string value;  // raw (entities not decoded yet)
};

bool is_html_space(unsigned char c) {
    return c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == ' ';
}

bool is_tag_name_stop(unsigned char c) {
    return c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == ' ' || c == '/' || c == '>';
}

bool is_attr_name_stop(unsigned char c) {
    return c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == ' ' || c == '/' ||
           c == '>' || c == '=';
}

bool is_bare_value_stop(unsigned char c) {
    return c == '>' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == ' ';
}

// Find "</name" followed by [\t\n\r\f />] (case-insensitive), as html.parser does.
size_t find_raw_close(const std::string& s, size_t from, const std::string& name) {
    const size_t n = s.size();
    size_t i = from;
    while (i + 2 + name.size() < n + 1) {
        const size_t lt = s.find("</", i);
        if (lt == std::string::npos) return std::string::npos;
        if (ieq_at(s, lt + 2, name)) {
            const size_t after = lt + 2 + name.size();
            if (after < n) {
                const unsigned char c = static_cast<unsigned char>(s[after]);
                if (is_html_space(c) || c == '/' || c == '>') return lt;
            }
        }
        i = lt + 2;
    }
    return std::string::npos;
}

bool is_raw_text_element(const std::string& name) {
    return name == "script" || name == "style" || name == "xmp" || name == "iframe" ||
           name == "noembed" || name == "noframes" || name == "textarea" ||
           name == "title";
}

// Iterate start tags in document order.  Raw-text element contents are skipped,
// comments / declarations / processing instructions are ignored, and entity
// references inside attribute values are left untouched (decode them lazily).
template <typename Fn>
void scan_html(const std::string& s, Fn&& on_tag) {
    const size_t n = s.size();
    size_t i = 0;
    while (i < n) {
        const size_t lt = s.find('<', i);
        if (lt == std::string::npos) break;
        i = lt;
        if (starts_with(s, i, "<!--")) {
            size_t end = s.find("-->", i + 4);
            const size_t bang = s.find("--!>", i + 4);
            if (bang != std::string::npos && (end == std::string::npos || bang < end)) {
                end = bang + 4;
            } else if (end != std::string::npos) {
                end += 3;
            }
            if (end == std::string::npos) {
                if (starts_with(s, i + 4, "->")) {
                    i += 6;
                } else if (i + 4 < n && s[i + 4] == '>') {
                    i += 5;
                } else {
                    break;
                }
            } else {
                i = end;
            }
            continue;
        }
        if (i + 1 < n && s[i + 1] == '!') {
            if (starts_with(s, i, "<![CDATA[")) {
                const size_t end = s.find("]]>", i + 9);
                i = (end == std::string::npos) ? n : end + 3;
            } else {
                const size_t end = s.find('>', i + 2);
                i = (end == std::string::npos) ? n : end + 1;
            }
            continue;
        }
        if (i + 1 < n && s[i + 1] == '?') {
            const size_t end = s.find('>', i + 2);
            i = (end == std::string::npos) ? n : end + 1;
            continue;
        }
        if (i + 1 < n && s[i + 1] == '/') {
            const size_t end = s.find('>', i + 2);
            i = (end == std::string::npos) ? n : end + 1;
            continue;
        }
        if (i + 1 >= n || !is_ascii_alpha(static_cast<unsigned char>(s[i + 1]))) {
            i += 1;
            continue;
        }

        // tag name
        size_t p = i + 1;
        const size_t name_start = p;
        while (p < n && !is_tag_name_stop(static_cast<unsigned char>(s[p]))) ++p;
        std::string name = ascii_lower(s.substr(name_start, p - name_start));
        const size_t after_name = p;

        std::vector<Attr> attrs;
        size_t endpos = std::string::npos;
        while (p < n) {
            while (p < n) {
                const unsigned char c = static_cast<unsigned char>(s[p]);
                if (is_html_space(c)) {
                    ++p;
                } else if (c == '/' && !(p + 1 < n && s[p + 1] == '>')) {
                    ++p;
                } else {
                    break;
                }
            }
            if (p >= n) break;
            if (s[p] == '>') {
                endpos = p + 1;
                break;
            }
            if (s[p] == '/') {  // "/>" terminator
                ++p;
                continue;
            }
            const size_t attr_start = p;
            ++p;  // first character may be anything except the stop set
            while (p < n && !is_attr_name_stop(static_cast<unsigned char>(s[p]))) ++p;
            std::string attr_name = ascii_lower(s.substr(attr_start, p - attr_start));
            std::string attr_value;
            const size_t after_name_pos = p;
            while (p < n && is_html_space(static_cast<unsigned char>(s[p]))) ++p;
            if (p < n && s[p] == '=') {
                ++p;
                while (p < n && is_html_space(static_cast<unsigned char>(s[p]))) ++p;
                if (p < n && (s[p] == '"' || s[p] == '\'')) {
                    const char quote = s[p];
                    ++p;
                    const size_t close = s.find(quote, p);
                    if (close != std::string::npos) {
                        attr_value.assign(s, p, close - p);
                        p = close + 1;
                    } else {
                        p = after_name_pos;  // unterminated: keep as valueless attr
                    }
                } else {
                    const size_t value_start = p;
                    while (p < n && !is_bare_value_stop(static_cast<unsigned char>(s[p]))) ++p;
                    attr_value.assign(s, value_start, p - value_start);
                }
            } else {
                p = after_name_pos;
            }
            attrs.push_back({std::move(attr_name), std::move(attr_value)});
        }
        if (endpos == std::string::npos) break;  // incomplete tag: rest is data

        // html.parser uses rawdata[k:endpos].strip() == "/>" to detect <x/>.
        size_t tail_begin = after_name;
        while (tail_begin < endpos &&
               is_html_space(static_cast<unsigned char>(s[tail_begin]))) {
            ++tail_begin;
        }
        size_t tail_end = endpos;
        while (tail_end > tail_begin &&
               is_html_space(static_cast<unsigned char>(s[tail_end - 1]))) {
            --tail_end;
        }
        const bool self_closing =
            (tail_end - tail_begin == 2) && s[tail_begin] == '/' && s[tail_begin + 1] == '>';

        on_tag(name, attrs);

        if (!self_closing && is_raw_text_element(name)) {
            const size_t close = find_raw_close(s, endpos, name);
            if (close == std::string::npos) {
                i = n;
                break;
            }
            const size_t gt = s.find('>', close);
            i = (gt == std::string::npos) ? n : gt + 1;
        } else {
            i = endpos;
        }
    }
}

const std::string* raw_attr(const std::vector<Attr>& attrs, const char* name) {
    for (auto it = attrs.rbegin(); it != attrs.rend(); ++it) {
        if (it->name == name) return &it->value;
    }
    return nullptr;
}

std::string attr_value(const std::vector<Attr>& attrs, const char* name) {
    const std::string* raw = raw_attr(attrs, name);
    if (raw == nullptr || raw->empty()) return std::string();
    return unescape_attr(*raw);
}

// ============================ URL handling (CPython mirrors) ============================
struct UrlParts {
    bool has_scheme = false;
    std::string scheme;
    bool has_netloc = false;
    std::string netloc;
    std::string path;
    bool has_query = false;
    std::string query;
    bool has_fragment = false;
    std::string fragment;
};

bool is_scheme_char(unsigned char c) {
    return is_ascii_alpha(c) || (c >= '0' && c <= '9') || c == '+' || c == '-' || c == '.';
}

void remove_chars(std::string& s, const char* chars) {
    std::string out;
    out.reserve(s.size());
    for (char c : s) {
        if (std::strchr(chars, c) == nullptr) out.push_back(c);
    }
    s.swap(out);
}

UrlParts urlsplit(const std::string& input) {
    std::string url = input;
    size_t begin = 0;
    while (begin < url.size() && static_cast<unsigned char>(url[begin]) <= 0x20) ++begin;
    url.erase(0, begin);
    remove_chars(url, "\t\r\n");

    UrlParts parts;
    const size_t colon = url.find(':');
    if (colon != std::string::npos && colon > 0 &&
        is_ascii_alpha(static_cast<unsigned char>(url[0]))) {
        bool ok = true;
        for (size_t k = 0; k < colon; ++k) {
            if (!is_scheme_char(static_cast<unsigned char>(url[k]))) {
                ok = false;
                break;
            }
        }
        if (ok) {
            parts.has_scheme = true;
            parts.scheme = ascii_lower(url.substr(0, colon));
            url.erase(0, colon + 1);
        }
    }
    if (url.size() >= 2 && url[0] == '/' && url[1] == '/') {
        size_t delim = url.size();
        for (char c : {'/', '?', '#'}) {
            const size_t found = url.find(c, 2);
            if (found != std::string::npos && found < delim) delim = found;
        }
        parts.has_netloc = true;
        parts.netloc = url.substr(2, delim - 2);
        url.erase(0, delim);
    }
    const size_t hash = url.find('#');
    if (hash != std::string::npos) {
        parts.has_fragment = true;
        parts.fragment = url.substr(hash + 1);
        url.erase(hash);
    }
    const size_t query = url.find('?');
    if (query != std::string::npos) {
        parts.has_query = true;
        parts.query = url.substr(query + 1);
        url.erase(query);
    }
    parts.path = url;
    return parts;
}

// urllib.parse.urlparse: additionally splits ";params" from the path, but only
// for schemes listed in urllib.parse.uses_params (file: is notably absent).
bool scheme_in(std::string_view scheme, std::initializer_list<std::string_view> values);

std::string urlparse_path(const std::string& raw) {
    UrlParts parts = urlsplit(raw);
    std::string path = parts.path;
    const std::string scheme = parts.has_scheme ? parts.scheme : std::string();
    const bool params_scheme = scheme_in(
        scheme, {"", "ftp", "hdl", "prospero", "http", "imap", "https", "shttp", "rtsp",
                 "rtsps", "rtspu", "sip", "sips", "mms", "sftp", "tel"});
    if (params_scheme && path.find(';') != std::string::npos) {
        const size_t slash = path.rfind('/');
        const size_t semi =
            (slash == std::string::npos) ? path.find(';') : path.find(';', slash);
        if (semi != std::string::npos) path.erase(semi);
    }
    return path;
}

bool scheme_in(std::string_view scheme, std::initializer_list<std::string_view> values) {
    for (std::string_view value : values) {
        if (scheme == value) return true;
    }
    return false;
}

bool uses_relative(std::string_view scheme) {
    return scheme_in(scheme, {"", "ftp", "http", "gopher", "nntp", "imap", "wais", "file",
                              "https", "shttp", "mms", "prospero", "rtsp", "rtsps", "rtspu",
                              "sftp", "svn", "svn+ssh", "ws", "wss"});
}

bool uses_netloc(std::string_view scheme) {
    return scheme_in(scheme, {"", "ftp", "http", "gopher", "nntp", "telnet", "imap", "wais",
                              "file", "mms", "https", "shttp", "snews", "prospero", "rtsp",
                              "rtsps", "rtspu", "rsync", "svn", "svn+ssh", "sftp", "nfs",
                              "git", "git+ssh", "ws", "wss", "itms-services"});
}

std::string urlunsplit(const std::string& scheme, bool has_netloc, const std::string& netloc,
                       const std::string& path, bool has_query, const std::string& query,
                       bool has_fragment, const std::string& fragment) {
    std::string url = path;
    if (has_netloc) {
        if (!url.empty() && url[0] != '/') url.insert(url.begin(), '/');
        url = "//" + netloc + url;
    } else if (url.size() >= 2 && url[0] == '/' && url[1] == '/') {
        url = "//" + url;
    }
    if (!scheme.empty()) url = scheme + ":" + url;
    if (has_query) url += "?" + query;
    if (has_fragment) url += "#" + fragment;
    return url;
}

std::vector<std::string> split_char(const std::string& text, char sep) {
    std::vector<std::string> parts;
    size_t start = 0;
    while (true) {
        const size_t pos = text.find(sep, start);
        if (pos == std::string::npos) {
            parts.push_back(text.substr(start));
            break;
        }
        parts.push_back(text.substr(start, pos - start));
        start = pos + 1;
    }
    return parts;
}

// Mirrors urllib.parse.urljoin (allow_fragments=True).
std::string urljoin(const std::string& base, const std::string& reference) {
    if (base.empty()) return reference;
    if (reference.empty()) return base;

    const UrlParts b = urlsplit(base);
    const UrlParts r = urlsplit(reference);
    const std::string bscheme = b.has_scheme ? b.scheme : std::string();
    std::string scheme = r.has_scheme ? r.scheme : bscheme;

    if (scheme != bscheme || (!scheme.empty() && !uses_relative(scheme))) {
        return reference;
    }

    std::string netloc = r.netloc;
    bool has_netloc = r.has_netloc;
    if (scheme.empty() || uses_netloc(scheme)) {
        if (r.has_netloc) {
            return urlunsplit(scheme, true, r.netloc, r.path, r.has_query, r.query,
                              r.has_fragment, r.fragment);
        }
        netloc = b.netloc;
        has_netloc = b.has_netloc;
    }

    if (r.path.empty()) {
        const std::string& path = b.path;
        bool has_query = r.has_query;
        std::string query = r.query;
        bool has_fragment = r.has_fragment;
        std::string fragment = r.fragment;
        if (!has_query) {
            has_query = b.has_query;
            query = b.query;
            if (!has_fragment) {
                has_fragment = b.has_fragment;
                fragment = b.fragment;
            }
        }
        return urlunsplit(scheme, has_netloc, netloc, path, has_query, query, has_fragment,
                          fragment);
    }

    std::vector<std::string> segments;
    if (r.path[0] == '/') {
        segments = split_char(r.path, '/');
    } else {
        std::vector<std::string> base_parts = split_char(b.path, '/');
        if (!base_parts.empty() && !base_parts.back().empty()) base_parts.pop_back();
        segments = std::move(base_parts);
        std::vector<std::string> extra = split_char(r.path, '/');
        segments.insert(segments.end(), extra.begin(), extra.end());
        if (segments.size() > 2) {
            std::vector<std::string> collapsed;
            collapsed.reserve(segments.size());
            collapsed.push_back(segments.front());
            for (size_t k = 1; k + 1 < segments.size(); ++k) {
                if (!segments[k].empty()) collapsed.push_back(segments[k]);
            }
            collapsed.push_back(segments.back());
            segments.swap(collapsed);
        }
    }

    std::vector<std::string> resolved;
    resolved.reserve(segments.size());
    for (const std::string& seg : segments) {
        if (seg == "..") {
            if (!resolved.empty()) resolved.pop_back();
        } else if (seg == ".") {
            continue;
        } else {
            resolved.push_back(seg);
        }
    }
    if (!segments.empty() && (segments.back() == "." || segments.back() == "..")) {
        resolved.emplace_back();
    }

    std::string joined;
    for (size_t k = 0; k < resolved.size(); ++k) {
        if (k) joined.push_back('/');
        joined += resolved[k];
    }
    if (joined.empty()) joined = "/";
    return urlunsplit(scheme, has_netloc, netloc, joined, r.has_query, r.query,
                      r.has_fragment, r.fragment);
}

// ============================ URL regex scan ============================
bool is_url_boundary(const std::string& text, size_t pos) {
    const unsigned char c = static_cast<unsigned char>(text[pos]);
    if (c < 0x80) {
        if (c == '"' || c == '\'' || c == '<' || c == '>') return true;
        if (c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == '\v') {
            return true;
        }
        return false;
    }
    std::uint32_t cp = 0;
    size_t len = 0;
    if (!decode_utf8(text, pos, cp, len)) return false;
    return is_py_space(cp);
}

bool match_ext(const std::string& text, size_t pos, size_t limit,
               const std::vector<std::string>& exts, size_t& end) {
    for (const std::string& ext : exts) {
        if (pos + ext.size() > limit) continue;
        if (ieq_at(text, pos, ext)) {
            end = pos + ext.size();
            return true;
        }
    }
    return false;
}

std::vector<std::string> scan_urls(const std::string& text,
                                   const std::vector<std::string>& exts) {
    std::vector<std::string> found;
    const size_t n = text.size();
    size_t i = 0;
    while (i + 7 <= n) {
        const char c = text[i];
        if (c != 'h' && c != 'H') {
            ++i;
            continue;
        }
        size_t scheme_len = 0;
        if (ieq_at(text, i, "http://")) {
            scheme_len = 7;
        } else if (ieq_at(text, i, "https://")) {
            scheme_len = 8;
        }
        if (scheme_len == 0) {
            ++i;
            continue;
        }
        const size_t host = i + scheme_len;
        size_t stop = host;
        while (stop < n && !is_url_boundary(text, stop)) ++stop;

        bool matched = false;
        for (size_t p = host + 1; p < stop; ++p) {
            if (text[p] != '.') continue;
            size_t end = 0;
            if (!match_ext(text, p + 1, stop, exts, end)) continue;
            if (end < stop && text[end] == '?') end = stop;
            found.emplace_back(text, i, end - i);
            i = end;
            matched = true;
            break;
        }
        if (!matched) ++i;
    }
    return found;
}

// ============================ names ============================
bool is_illegal_name_char(unsigned char c) {
    switch (c) {
        case '\\':
        case '/':
        case ':':
        case '*':
        case '?':
        case '"':
        case '<':
        case '>':
        case '|':
        case '\r':
        case '\n':
        case '\t':
            return true;
        default:
            return false;
    }
}

// urllib.parse.unquote: percent-decodes each ASCII run, then UTF-8-decodes it.
// Returns false on invalid UTF-8 (Python would insert U+FFFD; we fall back).
bool is_valid_utf8(const std::string& s) {
    for (size_t i = 0; i < s.size();) {
        std::uint32_t cp = 0;
        size_t len = 0;
        if (!decode_utf8(s, i, cp, len)) return false;
        i += len;
    }
    return true;
}

bool unquote_py(const std::string& raw, std::string& out) {
    out.clear();
    out.reserve(raw.size());
    const size_t n = raw.size();
    size_t i = 0;
    while (i < n) {
        if (static_cast<unsigned char>(raw[i]) >= 0x80) {
            std::uint32_t cp = 0;
            size_t len = 0;
            if (!decode_utf8(raw, i, cp, len)) return false;
            out.append(raw, i, len);
            i += len;
            continue;
        }
        size_t end = i;
        while (end < n && static_cast<unsigned char>(raw[end]) < 0x80) ++end;
        std::string decoded;
        decoded.reserve(end - i);
        for (size_t k = i; k < end;) {
            if (raw[k] == '%' && k + 2 < end &&
                is_hex_digit(static_cast<unsigned char>(raw[k + 1])) &&
                is_hex_digit(static_cast<unsigned char>(raw[k + 2]))) {
                decoded.push_back(static_cast<char>(
                    hex_value(static_cast<unsigned char>(raw[k + 1])) * 16 +
                    hex_value(static_cast<unsigned char>(raw[k + 2]))));
                k += 3;
            } else {
                decoded.push_back(raw[k]);
                ++k;
            }
        }
        if (!is_valid_utf8(decoded)) return false;
        out += decoded;
        i = end;
    }
    return true;
}

bool safe_name_native(const std::string& raw, const std::string& fallback, std::string& out) {
    std::string name;
    if (!unquote_py(raw, name)) return false;
    name = py_strip(name);

    std::string cleaned;
    cleaned.reserve(name.size());
    bool in_illegal = false;
    for (char ch : name) {
        const unsigned char c = static_cast<unsigned char>(ch);
        if (is_illegal_name_char(c)) {
            if (!in_illegal) {
                cleaned.push_back('_');
                in_illegal = true;
            }
        } else {
            cleaned.push_back(ch);
            in_illegal = false;
        }
    }
    size_t begin = 0;
    size_t end = cleaned.size();
    while (begin < end && (cleaned[begin] == ' ' || cleaned[begin] == '.')) ++begin;
    while (end > begin && (cleaned[end - 1] == ' ' || cleaned[end - 1] == '.')) --end;
    out.assign(cleaned, begin, end - begin);
    if (out.empty()) out = fallback;
    return true;
}

// ntpath.basename over the RFC 3986 path component: everything after the last
// separator, so a trailing separator yields "" (ntpath.split semantics).
std::string path_basename(const std::string& path) {
    const size_t slash = path.find_last_of("/\\");
    if (slash == std::string::npos) return path;
    return path.substr(slash + 1);
}

// ============================ extraction ============================
std::vector<std::string> extract_images(const std::string& html, const std::string& base_url,
                                        bool allow_file,
                                        const std::vector<std::string>& scan_exts,
                                        const std::vector<std::string>& keep_exts) {
    std::vector<std::string> found;
    const bool base_is_file = starts_with(base_url, 0, "file:");

    auto add = [&](std::string url) {
        if (url.empty()) return;
        url = py_strip(url);
        if (starts_with(url, 0, "data:") || starts_with(url, 0, "javascript:")) return;
        if (allow_file && base_is_file && url[0] == '/' &&
            !(url.size() >= 2 && url[1] == '/')) {
            url.erase(0, 1);
        }
        url = urljoin(base_url, url);
        const UrlParts joined = urlsplit(url);
        const bool ok = joined.has_scheme &&
                        (joined.scheme == "http" || joined.scheme == "https" ||
                         (allow_file && joined.scheme == "file"));
        if (!ok) return;
        const std::string path = urlparse_path(url);
        const size_t dot = path.rfind('.');
        const std::string ext = ascii_lower(dot == std::string::npos ? path : path.substr(dot + 1));
        bool keep = false;
        for (const std::string& candidate : keep_exts) {
            if (candidate == ext) {
                keep = true;
                break;
            }
        }
        if (keep) found.push_back(std::move(url));
    };

    static const char* kImageAttrs[] = {"src", "data-src", "data-original", "data-url",
                                        "data-echo"};
    scan_html(html, [&](const std::string& name, const std::vector<Attr>& attrs) {
        if (name != "img") return;
        for (const char* attr : kImageAttrs) add(attr_value(attrs, attr));
        std::string srcset = attr_value(attrs, "srcset");
        if (!srcset.empty()) {
            std::string last;
            bool has_last = false;
            for (const std::string& part : split_char(srcset, ',')) {
                const std::string candidate = py_strip(part);
                if (candidate.empty()) continue;
                const size_t space = candidate.find(' ');
                last = candidate.substr(0, space);
                has_last = true;
            }
            if (has_last) add(last);
        }
    });
    for (const std::string& match : scan_urls(html, scan_exts)) add(match);

    std::vector<std::string> result;
    std::unordered_set<std::string> seen;
    seen.reserve(found.size() * 2 + 1);
    for (std::string& url : found) {
        if (seen.insert(url).second) result.push_back(std::move(url));
    }
    return result;
}

std::vector<std::string> extract_videos(const std::string& html, const std::string& base_url,
                                        const std::vector<std::string>& scan_exts) {
    std::vector<std::string> found;

    auto add = [&](std::string url) {
        if (url.empty()) return;
        url = py_strip(url);
        if (starts_with(url, 0, "data:") || starts_with(url, 0, "blob:") ||
            starts_with(url, 0, "javascript:")) {
            return;
        }
        url = urljoin(base_url, url);
        const UrlParts joined = urlsplit(url);
        if (!joined.has_scheme || (joined.scheme != "http" && joined.scheme != "https")) return;
        found.push_back(std::move(url));
    };

    static const char* kVideoAttrs[] = {"src", "data-src", "data-url"};
    scan_html(html, [&](const std::string& name, const std::vector<Attr>& attrs) {
        if (name != "video" && name != "audio" && name != "source") return;
        for (const char* attr : kVideoAttrs) add(attr_value(attrs, attr));
    });

    // Many players keep the m3u8 in a JS string with escaped slashes.
    std::string text;
    text.reserve(html.size());
    for (size_t i = 0; i < html.size();) {
        if (html[i] == '\\' && i + 1 < html.size() && html[i + 1] == '/') {
            text.push_back('/');
            i += 2;
        } else {
            text.push_back(html[i]);
            ++i;
        }
    }
    for (const std::string& match : scan_urls(text, scan_exts)) add(match);

    std::vector<std::string> result;
    std::unordered_set<std::string> seen;
    seen.reserve(found.size() * 2 + 1);
    for (std::string& url : found) {
        if (seen.insert(url).second) result.push_back(std::move(url));
    }
    return result;
}

// ============================ helpers ============================
std::vector<std::string> split_lines(const std::string& text) {
    std::vector<std::string> lines;
    size_t start = 0;
    while (true) {
        const size_t pos = text.find('\n', start);
        if (pos == std::string::npos) {
            if (start < text.size() || !lines.empty()) lines.push_back(text.substr(start));
            break;
        }
        lines.push_back(text.substr(start, pos - start));
        start = pos + 1;
    }
    return lines;
}

std::vector<std::string> split_commas(const std::string& text) {
    std::vector<std::string> parts;
    size_t start = 0;
    while (start <= text.size()) {
        const size_t pos = text.find(',', start);
        if (pos == std::string::npos) {
            if (start < text.size()) parts.push_back(text.substr(start));
            break;
        }
        if (pos > start) parts.push_back(text.substr(start, pos - start));
        start = pos + 1;
    }
    return parts;
}

std::string read_all_stdin() {
    std::string data;
    char buffer[65536];
    size_t read = 0;
    while ((read = std::fread(buffer, 1, sizeof(buffer), stdin)) > 0) {
        data.append(buffer, read);
    }
    return data;
}

void write_output(const std::vector<std::string>& lines) {
    std::string out;
    size_t total = 0;
    for (const std::string& line : lines) total += line.size() + 2;
    out.reserve(total * 2);
    for (const std::string& line : lines) {
        out += b64_encode(line);
        out.push_back('\n');
    }
    std::fwrite(out.data(), 1, out.size(), stdout);
    std::fflush(stdout);
}

bool read_request(std::string& meta, std::string& payload) {
    const std::string raw = read_all_stdin();
    const size_t first = raw.find('\n');
    if (first == std::string::npos) {
        if (!b64_decode(raw, meta)) return false;
        payload.clear();
        return true;
    }
    const size_t second = raw.find('\n', first + 1);
    const std::string_view meta_b64(raw.data(), first);
    const std::string_view payload_b64 =
        (second == std::string::npos)
            ? std::string_view(raw.data() + first + 1, raw.size() - first - 1)
            : std::string_view(raw.data() + first + 1, second - first - 1);
    return b64_decode(meta_b64, meta) && b64_decode(payload_b64, payload);
}

}  // namespace

int main(int argc, char** argv) {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    if (argc < 2) {
        std::fprintf(stderr, "usage: fastmedia.exe <img|vid|names|nurls>\n");
        return 2;
    }
    const std::string command = argv[1];
    std::string meta;
    std::string payload;
    if (!read_request(meta, payload)) {
        std::fprintf(stderr, "bad request encoding\n");
        return 2;
    }

    std::vector<std::string> results;
    if (command == "img") {
        const std::vector<std::string> lines = split_lines(meta);
        if (lines.size() < 4) return 2;
        const std::string& base_url = lines[0];
        const bool allow_file = lines[1] == "1";
        const std::vector<std::string> scan_exts = split_commas(lines[2]);
        const std::vector<std::string> keep_exts = split_commas(lines[3]);
        results = extract_images(payload, base_url, allow_file, scan_exts, keep_exts);
    } else if (command == "vid") {
        const std::vector<std::string> lines = split_lines(meta);
        if (lines.size() < 2) return 2;
        results = extract_videos(payload, lines[0], split_commas(lines[1]));
    } else if (command == "names" || command == "nurls") {
        const std::vector<std::string> lines = split_lines(meta);
        const std::string fallback = lines.empty() ? "download" : lines[0];
        for (const std::string& item : split_lines(payload)) {
            const std::string raw = (command == "names") ? item : path_basename(urlparse_path(item));
            std::string name;
            if (!safe_name_native(raw, fallback, name)) return 3;
            results.push_back(std::move(name));
        }
    } else {
        std::fprintf(stderr, "unknown command: %s\n", command.c_str());
        return 2;
    }

    write_output(results);
    return 0;
}
