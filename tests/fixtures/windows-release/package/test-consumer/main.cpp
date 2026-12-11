#include <cstdio>
#include "library.hpp"
int main() { if (almond_library_version() != 1) return 1; puts("conan package verified"); }
