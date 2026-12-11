workspace "almond-math"
    backend "xmake"
    backends { "xmake", "bazel" }
    cppstd(20)
    defaultprofile "debug"
    package {
        version = "0.1.0",
        backend = "xmake",
        main_target = "math",
        components = { "core", "math", "ffi" },
    }
    options { shared = false, ffi = false }

profile "debug"
    compiler "msvc"

profile "release"
    compiler "msvc"
    cppstd(23)

profile "release-shared"
    compiler "msvc"
    mode "release"
    cppstd(23)
    profilesettings { platform = "windows", options = { shared = true } }

profile "release-ffi"
    compiler "msvc"
    mode "release"
    cppstd(23)
    profilesettings { platform = "windows", options = { ffi = true } }

profile "release-shared-ffi"
    compiler "msvc"
    mode "release"
    cppstd(23)
    profilesettings { platform = "windows", options = { shared = true, ffi = true } }

project "core"
    targetsettings { name = "almond-math-core" }
    kind "header-only"
    headers { "include/almond/core.hpp" }
    publicincludedirs { "include" }

project "math"
    targetsettings {
        name = "almond-math",
        shared_if = "shared",
        variants = {
            {
                when = { options = { shared = true } },
                public_defines = { "ALMOND_MATH_SHARED" },
                private_defines = { "ALMOND_MATH_BUILD" },
            },
        },
    }
    kind "library"
    files { "src/*.cpp" }
    headers { "include/almond/math.hpp" }
    publicincludedirs { "include" }
    targetdeps { "core" }

project "ffi"
    targetsettings {
        name = "almond-math-ffi",
        bazel_package = "bindings/c",
        private_defines = { "ALMOND_FFI_BUILD" },
        when = { options = { ffi = true } },
    }
    kind "shared"
    files { "bindings/c/src/*.cpp" }
    headers { "bindings/c/include/almond_math_ffi.h" }
    publicincludedirs { "bindings/c/include" }
    targetdeps { "math" }

project "cpp-probe"
    targetsettings { bazel_package = "consumers" }
    kind "test"
    files { "consumers/check.cpp" }
    targetdeps { "math" }

project "c-probe"
    targetsettings {
        bazel_package = "consumers",
        when = { options = { ffi = true } },
    }
    kind "test"
    files { "consumers/check.c" }
    targetdeps { "ffi" }

hostrequire "almond-manifest-values/1.0"
    component("core", "constants", "public")
    component("math", "scale", "private")
