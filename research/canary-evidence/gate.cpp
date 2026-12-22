// Pure shadow decision. No clocks, network, side effects or actuator.
#include <algorithm>
#include <array>
#include <charconv>
#include <iostream>
#include <map>
#include <stdexcept>
#include <string>
#include <string_view>
#include <tuple>

namespace {
constexpr unsigned cells = 8;
struct Plan {
    unsigned quota, cutoff, pooled_cutoff;
    bool enforce_total;
};
constexpr Plan local{229, 4, 14, false}, combined{323, 6, 19, true};

constexpr std::string_view header = "release,epoch,cell,session,reference,observed";
using Counts = std::array<unsigned, cells>;
using Pair = std::tuple<unsigned, bool, bool>;

void require(bool ok, const char* why) {
    if (!ok) throw std::invalid_argument(why);
}

// Bounded ASCII wire format. A malformed or torn record must never disappear.
bool record(std::string& line) {
    line.clear();
    char ch;
    while (std::cin.get(ch)) {
        if (ch == '\n') {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            return true;
        }
        require(line.size() < 256, "oversized_record");
        line.push_back(ch);
    }
    require(std::cin.eof() && !std::cin.bad() && line.empty(), "truncated_input");
    return false;
}

bool token(std::string_view s) {
    return !s.empty() && s.size() <= 64 &&
        std::all_of(s.begin(), s.end(), [](char c) {
            return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                   (c >= '0' && c <= '9') || c == '-' || c == '_';
        });
}

bool epoch_id(std::string_view s) {
    if (s.empty() || s[0] == '0') return false;
    unsigned long long epoch = 0;
    const auto end = s.data() + s.size();
    const auto parsed = std::from_chars(s.data(), end, epoch);
    return parsed.ec == std::errc{} && parsed.ptr == end && epoch > 0;
}

std::array<std::string_view, 6> fields(std::string_view line) {
    std::array<std::string_view, 6> f{};
    for (unsigned i = 0; i < f.size() - 1; ++i) {
        auto pos = line.find(',');
        require(pos != line.npos, "missing_field");
        f[i] = line.substr(0, pos);
        line.remove_prefix(pos + 1);
    }
    f.back() = line;
    return f;
}

void print_counts(const Counts& v) {
    std::cout << '[';
    for (unsigned i = 0; i < cells; ++i) std::cout << (i ? "," : "") << v[i];
    std::cout << ']';
}

int decide(std::string_view policy, std::string_view release, std::string_view epoch) {
    require(policy == "local" || policy == "combined", "unknown_policy");
    const auto [quota, cutoff, pooled_cutoff, enforce_total] = policy == "local" ? local : combined;
    const auto max_rows = cells * quota * 16;
    require(token(release) && epoch_id(epoch), "expected_identity");
    std::map<std::string, Pair> seen;
    Counts n{}, errors{};
    unsigned rows = 0, total_errors = 0;
    std::string line;
    require(record(line) && line == header, "bad_header");
    while (record(line)) {
        require(++rows <= max_rows, "row_limit");
        auto [r, e, cell, key, ref, obs] = fields(line);
        require(r == release && e == epoch, "wrong_release_or_epoch");
        require(cell.size() == 1 && cell[0] >= '0' && cell[0] < '0' + int(cells), "bad_cell");
        require(token(key), "bad_session");
        require((ref == "0" || ref == "1") && (obs == "0" || obs == "1"), "bad_label");
        const unsigned i = cell[0] - '0';
        const Pair value{i, ref == "1", obs == "1"};
        auto [it, fresh] = seen.emplace(std::string(key), value);
        require(fresh || it->second == value, "conflicting_session");
        if (!fresh) continue;
        require(++n[i] <= quota, "over_quota");
        if (ref != obs) {
            ++errors[i];
            ++total_errors;
        }
    }

    // Exactly one decision for a complete, preassigned panel. A retry is not a new trial.
    const bool complete = seen.size() == cells * quota;
    const bool veto = *std::max_element(errors.begin(), errors.end()) > cutoff ||
                      (enforce_total && total_errors > pooled_cutoff);
    const char* decision = !complete ? "HOLD" : veto ? "ROLLBACK" : "PROMOTE";
    const char* pooled = !complete ? "HOLD" : total_errors > pooled_cutoff ? "ROLLBACK" : "PROMOTE";
    std::cout << "{\"decision\":\"" << decision << "\",\"policy\":\"" << policy << "\",\"pooled\":\"" << pooled
              << "\",\"release\":\"" << release << "\",\"epoch\":" << epoch
              << ",\"duplicates\":" << rows - seen.size() << ",\"sessions\":";
    print_counts(n);
    std::cout << ",\"mismatches\":";
    print_counts(errors);
    std::cout << "}\n";
    return !complete ? 2 : veto ? 1 : 0;
}
} // namespace

int main(int argc, char** argv) {
    try {
        require(argc == 4, "usage_gate_POLICY_RELEASE_EPOCH");
        return decide(argv[1], argv[2], argv[3]);
    } catch (const std::invalid_argument& err) {
        std::cout << "{\"decision\":\"HOLD\",\"reason\":\"" << err.what() << "\"}\n";
        return 2;
    }
}
