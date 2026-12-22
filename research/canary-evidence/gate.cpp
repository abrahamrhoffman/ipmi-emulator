// Pure shadow decision. No clocks, network, side effects or actuator.
#include <algorithm>
#include <array>
#include <charconv>
#include <fstream>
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
bool record(std::istream& input, std::string& line) {
    line.clear();
    char ch;
    while (input.get(ch)) {
        if (ch == '\n') {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            return true;
        }
        require(line.size() < 256, "oversized_record");
        line.push_back(ch);
    }
    require(input.eof() && !input.bad() && line.empty(), "truncated_input");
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

struct Panel {
    std::map<std::string, Pair> seen;
    Counts n{}, errors{};
    unsigned rows = 0, total_errors = 0;
};

Panel read_panel(std::istream& input, std::string_view release, std::string_view epoch,
                 unsigned quota, const Panel* roster = nullptr) {
    Panel panel;
    std::string line;
    require(record(input, line) && line == header, "bad_header");
    while (record(input, line)) {
        require(++panel.rows <= cells * quota * 16, "row_limit");
        auto [r, e, cell, key, ref, obs] = fields(line);
        require(r == release && e == epoch, "wrong_release_or_epoch");
        require(cell.size() == 1 && cell[0] >= '0' && cell[0] < '0' + int(cells), "bad_cell");
        require(token(key), "bad_session");
        require((ref == "0" || ref == "1") && (obs == "0" || obs == "1"), "bad_label");
        const unsigned i = cell[0] - '0';
        const std::string session(key);
        const Pair value{i, ref == "1", obs == "1"};
        auto [it, fresh] = panel.seen.emplace(session, value);
        if (roster) {
            const auto planned = roster->seen.find(session);
            require(planned != roster->seen.end(), "unplanned_session");
            const Pair expected{i, ref == "1", ref == "1"};
            require(planned->second == expected, "changed_cell_or_reference");
            require(fresh || it->second == value, "conflicting_session");
            if (!fresh) continue;
        } else {
            require(fresh && ref == obs, "invalid_reference_panel");
        }
        require(++panel.n[i] <= quota, "over_quota");
        if (ref != obs) {
            ++panel.errors[i];
            ++panel.total_errors;
        }
    }
    return panel;
}

int decide(std::string_view policy, std::string_view release, std::string_view epoch,
           const char* roster_path) {
    require(policy == "local" || policy == "combined", "unknown_policy");
    require(token(release) && epoch_id(epoch), "expected_identity");
    const auto [quota, cutoff, pooled_cutoff, enforce_total] = policy == "local" ? local : combined;
    std::ifstream source(roster_path, std::ios::binary);
    require(source.is_open(), "missing_roster");
    const auto roster = read_panel(source, release, epoch, quota);
    require(roster.seen.size() == cells * quota, "incomplete_roster");
    const auto [seen, n, errors, rows, total_errors] =
        read_panel(std::cin, release, epoch, quota, &roster);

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
        require(argc == 5, "usage_gate_POLICY_RELEASE_EPOCH_ROSTER");
        return decide(argv[1], argv[2], argv[3], argv[4]);
    } catch (const std::invalid_argument& err) {
        std::cout << "{\"decision\":\"HOLD\",\"reason\":\"" << err.what() << "\"}\n";
        return 2;
    }
}
