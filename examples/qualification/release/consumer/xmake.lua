set_project("almond-qual-release-consumer")
set_xmakever("3.1.2")
add_rules("mode.release", "mode.releasedbg")

option("almond_conan_dir")
    set_showmenu(true)
option_end()

includes(path.join(get_config("almond_conan_dir"), "almond-conan.lua"))

target("almond_release_probe")
    set_kind("binary")
    set_symbols("debug")
    add_rules("almond.conan", "c++.build.modules")
    set_policy("build.c++.modules.std", false)
    set_values("almond.conan.components", "almond-qual-release::api")
    add_files("main.cpp")
    add_ldflags("/DEBUG:FULL", "/OPT:REF", "/OPT:ICF", "/INCREMENTAL:NO", {force = true})
