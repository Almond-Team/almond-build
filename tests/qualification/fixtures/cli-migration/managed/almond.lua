assert(_VERSION == "Lua 5.4")

workspace "almond-migration-managed"
    backend "xmake"
    cppstd(20)
    defaultprofile "release"

profile "debug"
    runtime "dynamic"

profile "release"
    cppstd(23)

project "core"
    kind "header-only"
    headers { "include/core/**/*.hpp" }
    publicincludedirs { "include" }

project "app"
    kind "executable"
    files { "src/*.cpp" }
    targetdeps { "core" }
    syslinks { "ws2_32" }

local version = env("ALMOND_FIXTURE_VERSION") or "1.0"
hostrequire("almond-cli-fixture/" .. version)
    component("core", "api", "public")
buildrequire "almond-cli-generator/1.0"
