set_project("almond-blas-qualification")
set_xmakever("3.1.2")
add_rules("mode.debug", "mode.release", "mode.releasedbg")

option("almond_conan_dir")
set_showmenu(true)
option_end()

local metadata = get_config("almond_conan_dir")
if metadata then
    includes(path.join(metadata, "almond-conan.lua"))
end

target("blas_probe")
    set_kind("binary")
    add_rules("almond.conan")
    set_values("almond.conan.components", "almond-qualification-blas")
    add_files("probe.cpp")
