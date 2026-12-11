set_project("almond-macro-qualification")
set_xmakever("3.1.2")
add_rules("mode.debug", "mode.release", "mode.releasedbg")

option("almond_conan_dir")
    set_showmenu(true)
    set_description("Directory prepared by the matching Conan host/build profiles")
option_end()

local metadata = get_config("almond_conan_dir")
if metadata and os.isfile(path.join(metadata, "almond-conan.lua")) then
    includes(path.join(metadata, "almond-conan.lua"))
else
    rule("almond.conan")
        on_load(function (target)
            raise("Missing Conan metadata for " .. target:arch() .. "/" .. target:mode()
                  .. ". Run conan install with the corresponding host/build profiles and configure --almond_conan_dir.")
        end)
    rule_end()
end

target("almond_qual_macros_a")
    set_kind("binary")
    add_rules("almond.conan")
    set_values("almond.conan.components", "almond-eigen-bridge")
    add_files("main.cpp")

target("almond_qual_macros_b")
    set_kind("binary")
    add_rules("almond.conan")
    set_values("almond.conan.components", "almond-eigen-bridge")
    add_files("main.cpp")
