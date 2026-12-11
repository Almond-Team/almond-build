set_project("native-qualification")
add_rules("mode.debug", "mode.release", "mode.releasedbg")

option("almond_conan_dir")
option_end()

local metadata = get_config("almond_conan_dir")
if metadata then
    includes(path.join(metadata, "almond-conan.lua"))
end

target("core")
    set_kind("static")
    add_rules("almond.conan")
    add_files("src/core.cpp")
target_end()

target("native-app")
    set_kind("binary")
    add_rules("almond.conan")
    set_values("almond.conan.components", "almond-cli-fixture::api")
    add_files("src/main.cpp")
    add_headerfiles("include/core/api.hpp")
    add_includedirs("include")
    add_deps("core")
    add_syslinks("ws2_32")
    on_load(function ()
        assert(os.getenv("ALMOND_FIXTURE_TOOL") == "present", "Conan build context was not activated")
    end)
target_end()
