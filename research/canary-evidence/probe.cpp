// Synthetic four-feature classifier for studying evidence coverage on a CPU.
#include <array>
#include <iostream>
#include <limits>
#include <string_view>

#ifdef __FAST_MATH__
#error "The probe requires strict floating-point addition order"
#endif

namespace {
using Input = std::array<float, 4>;
constexpr int stride = 229;
static_assert(std::numeric_limits<float>::is_iec559 &&
              std::numeric_limits<float>::digits == 24);

Input features(int cell, int row) {
    if (row % 29 == 0) {
        const float sign = (row / 29 + cell) % 2 == 0 ? 1.0f : -1.0f;
        const float a = sign * (16777216.0f + 2 * (cell * 323 + row));
        return {a, sign * 0.5f, -a, -sign * 0.25f};
    }
    // Small dyadic inputs whose partial sums are exact in either order.
    return {float(row - 114), (row % 11 - 5) * 0.5f,
            float((37 * row + 53 * cell) % stride - 114),
            (2 * cell - 7) * 0.25f};
}

float paired(const Input& x) {
    return (x[0] + x[2]) + (x[1] + x[3]);
}

float sequential(const Input& x) {
    // Materialize the first binary32 addition even on extended-precision CPUs.
    const volatile float partial = x[0] + x[1];
    return (partial + x[2]) + x[3];
}
}  // namespace

int main(int argc, char** argv) {
    using namespace std::literals;
    if ((argc != 2 && argc != 3) || (argv[1] != "control"sv && argv[1] != "candidate"sv) ||
        (argc == 3 && argv[2] != "local"sv && argv[2] != "combined"sv)) {
        std::cerr << "usage: ./probe control|candidate [local|combined]\n";
        return 2;
    }
    const int sessions = argc == 3 && argv[2] == "combined"sv ? 323 : 229;
    std::cout << "release,epoch,cell,session,reference,observed\n";
    for (int cell = 0; cell < 8; ++cell) {
        const bool alternate = argv[1] == "candidate"sv && cell == 7;
        for (int row = 0; row < sessions; ++row) {
            const Input x = features(cell, row);
            const float baseline = paired(x);
            const double exact = double(x[0]) + x[1] + x[2] + x[3];
            if (baseline != exact) {
                std::cerr << "paired score disagrees with binary64 check\n";
                return 1;
            }
            const float observed = alternate ? sequential(x) : baseline;
            std::cout << "toy,1," << cell << ",s" << cell * 323 + row
                      << ',' << (baseline > 0) << ',' << (observed > 0) << '\n';
        }
    }
    return std::cout ? 0 : 1;
}
