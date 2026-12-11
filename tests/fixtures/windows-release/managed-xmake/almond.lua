assert(_VERSION == "Lua 5.4")

workspace "almond-managed-qualification"
    backend "xmake"
    dependencyfile "almond-deps.toml"
    solutiondir "IDE export & check"
    ideproject("Inspect", "config & notes/inspect.vcxproj", { group = "Tools/External" })
    ideproject("Active", "config & notes/active.vcxproj", { group = "Tools/External", build = true })
    solutionitems { "config & notes/custom.lua" }
    cppstd(20)
    defaultprofile "release"

profile "debug"
    runtime "dynamic"

profile "release"
    cppstd(23)

project "core"
    projectgroup "Code"
    buildinide(false)
    kind "header-only"
    headers { "include/core/**/*.hpp" }
    publicincludedirs { "include" }

project "app"
    projectgroup "Code/Apps"
    kind "executable"
    files { "src/*.cpp", "src/empty/**.cpp" }
    targetdeps { "core" }
    syslinks { "ws2_32" }


launch "verify"
    launch_target "app"
    working_directory "config & notes"
    arguments { "two words", "", "-flag", "quote\"x", "✓" }
    environment { ALMOND_LAUNCH_MARKER = "fixture" }
