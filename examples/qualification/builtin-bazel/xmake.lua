set_project("almond-module-features")
set_xmakever("3.1.2")
add_rules("mode.debug", "mode.release", "mode.releasedbg")

option("almond_conan_dir")
    set_showmenu(true)
option_end()

local metadata = get_config("almond_conan_dir")
if metadata and os.isfile(path.join(metadata, "almond-conan.lua")) then
    includes(path.join(metadata, "almond-conan.lua"))
end

target("standard_library_import")
    set_kind("binary")
    add_rules("almond.conan", "c++.build.modules")
    set_policy("build.c++.modules", true)
    set_policy("build.c++.modules.std", true)
    add_files("std_probe.cpp")

target("header_unit_import")
    set_kind("binary")
    add_rules("almond.conan", "c++.build.modules")
    set_policy("build.c++.modules", true)
    set_policy("build.c++.modules.std", false)
    add_includedirs(".")
    add_files("header_probe.cpp")
