set_project("almond-qual-testing")
set_xmakever("3.1.2")
add_rules("mode.debug", "mode.release", "mode.releasedbg")

option("almond_conan_dir")
set_showmenu(true)
option_end()

local metadata = get_config("almond_conan_dir")
if metadata and os.isfile(path.join(metadata, "almond-conan.lua")) then
    includes(path.join(metadata, "almond-conan.lua"))
else
    rule("almond.conan")
    on_load(function()
        raise("Run Conan with explicit host and build profiles before configuring the tests.")
    end)
end
includes("xmake/rules/test.lua")

rule("almond.qualification.clang_cl_standard")
after_config(function(target)
    if
        target:has_tool("cxx", "clang_cl")
        and table.contains(table.wrap(target:get("languages")), "c++23")
    then
        -- Xmake 3.1.2 falls back to c++latest with the pinned clang-cl.
        target:set("languages", {})
        target:add("cxxflags", "/clang:-std=c++23", { force = true })
    end
end)

target("projection_tests")
set_kind("binary")
add_rules("almond.test", "c++.build.modules", "almond.qualification.clang_cl_standard")
set_policy("build.c++.modules.std", false)
set_values("almond.conan.components", "gtest::gmock", "eigen::eigen3")
add_includedirs("include")
add_defines("EIGEN_MPL2_ONLY")
add_files("src/projection.cppm", "tests/*.cpp")

target("invalid_dimension")
set_kind("object")
set_default(false)
add_rules("almond.conan", "almond.qualification.clang_cl_standard")
add_includedirs("include")
add_files("negative/invalid_dimension.cpp")
