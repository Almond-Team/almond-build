#include "almond_cli_fixture.hpp"
#include "generated.hpp"
static_assert(ALMOND_GENERATED == 42);
#include <winsock2.h>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <string_view>

int wmain(int argc, wchar_t **argv) {
    WSADATA data{};
    if (WSAStartup(MAKEWORD(2, 2), &data) != 0) return 3;
    WSACleanup();
    const std::wstring_view expected[] = {L"two words", L"", L"-flag", L"quote\"x", L"\u2713"};
    if (argc != 6 || almond_cli_fixture() != 42) return 4;
    for (int i = 1; i < argc; ++i) {
        if (expected[i - 1] != argv[i]) return 5;
    }
    if (const char* marker = std::getenv("ALMOND_LAUNCH_MARKER")) {
        if (std::string_view(marker) != "fixture" ||
            std::filesystem::current_path().filename() != "config & notes") return 6;
        std::puts("almond fixture launch verified");
    }
    std::puts("almond fixture argv verified");
    return 0;
}
