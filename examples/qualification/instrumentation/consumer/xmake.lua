set_project("almond-qualification-instrumentation")
set_xmakever("3.1.2")
add_rules("mode.debug", "mode.releasedbg", "mode.release")

option("almond_conan_dir")
set_showmenu(true)
option_end()

local metadata = get_config("almond_conan_dir")
if metadata and os.isfile(path.join(metadata, "almond-conan.lua")) then
    includes(path.join(metadata, "almond-conan.lua"))
else
    rule("almond.conan")
    on_load(function()
        raise("Prepare the Xmake metadata with the selected Conan host and build profiles.")
    end)
end

target("diagnostics")
set_kind("binary")
add_rules("almond.conan")
set_values("almond.conan.components", "almond-qual-diagnostics")
add_files("main.cpp")
on_config(function(target)
    local toolchain = target:data("almond.instrumentation")
    if toolchain and toolchain.instrumentation == "asan" and toolchain.toolchain == "msvc" then
        -- Simulate incompatible flags inherited from a Debug configuration.
        target:add("cxxflags", "/RTC1", "/ZI", { force = true })
        target:add("ldflags", "/INCREMENTAL", { force = true })
    end
end)
