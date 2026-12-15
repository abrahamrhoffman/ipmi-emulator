// One fixed-size workload per process. No guest input is compiled or executed.
#include <cuda_runtime.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>

constexpr int M = 16, N = 128, K = 128;
#define CHECK(call) do { cudaError_t s = call; if (s != cudaSuccess) { \
    std::fprintf(stderr, "%s: %s\n", #call, cudaGetErrorString(s)); return 1; \
} } while (0)

__global__ void compute(int *out, int seed, bool add) {
    int idx = blockIdx.x * blockDim.x + threadIdx.x;
    if (idx >= M * N) return;
    if (add) {
        out[idx] = ((idx + seed) % 7 - 3) + ((idx * 3 + seed) % 11 - 5);
        return;
    }
    int sum = 0;
    for (int k = 0; k < K; ++k) {
        int a = ((idx / N * K + k) + seed) % 7 - 3;
        int b = ((k * N + idx % N) * 3 + seed) % 11 - 5;
        sum += a * b;
    }
    out[idx] = sum;
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    bool add = std::strcmp(argv[1], "gpu-add") == 0;
    int seed = std::atoi(argv[2]);
    if ((!add && std::strcmp(argv[1], "gpu-matmul")) || seed < 0 || seed > 255) return 2;
    cudaDeviceProp props;
    CHECK(cudaGetDeviceProperties(&props, 0));
    if (props.major != 12 || props.minor != 1) {
        std::fprintf(stderr, "expected sm_121, got sm_%d%d\n", props.major, props.minor);
        return 3;
    }
    int values[M * N], *device;
    CHECK(cudaMalloc(&device, sizeof(values)));
    compute<<<M, N>>>(device, seed, add);
    CHECK(cudaGetLastError());
    CHECK(cudaMemcpy(values, device, sizeof(values), cudaMemcpyDeviceToHost));
    CHECK(cudaFree(device));
    return std::fwrite(values, 1, sizeof(values), stdout) == sizeof(values) ? 0 : 4;
}
