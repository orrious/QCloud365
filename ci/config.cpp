#include <array>
#include <cerrno>
#include <cstdio>
#include <string_view>
#include <sys/random.h>

int main(int argc, char **argv) {
    const bool test = argc == 2 && std::string_view(argv[1]) == "--test-secret";
    if (argc != 1 && !test) {
        std::fputs("Usage: oneqgis-config [--test-secret]\n", stderr);
        return 2;
    }

    // Keep the existing 192-bit, dotenv-safe hex format for the database owner or a test user.
    constexpr size_t bytes = 24;
    std::array<unsigned char, bytes> random{};
    for (size_t pos = 0; pos < random.size();) {
        const auto n = getrandom(random.data() + pos, random.size() - pos, 0);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0) {
            std::fputs("Could not obtain secure random bytes\n", stderr);
            return 1;
        }
        pos += n;
    }

    constexpr char digits[] = "0123456789abcdef";
    char encoded[2 * bytes + 1]{};
    for (size_t i = 0; i < random.size(); ++i) {
        encoded[2 * i] = digits[random[i] >> 4];
        encoded[2 * i + 1] = digits[random[i] & 15];
    }
    const int written = test ? std::puts(encoded) : std::printf("DB_PASSWORD=%s\n", encoded);
    return written < 0 || std::fflush(stdout) != 0;
}
