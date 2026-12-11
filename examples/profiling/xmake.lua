set_project("almond-profile-qualification")
set_xmakever("3.1.2")
add_rules("mode.debug", "mode.release", "mode.releasedbg")

option("almond_conan_dir")
set_showmenu(true)
option_end()

local metadata = get_config("almond_conan_dir")
if metadata and os.isfile(path.join(metadata, "almond-conan.lua")) then
    includes(path.join(metadata, "almond-conan.lua"))
    target("almond-tracy-probe")
    set_kind("binary")
    add_rules("almond.conan")
    add_files("tracy_workload.cpp")
    if os.isfile(path.join(metadata, "tracy.enabled")) then
        set_values("almond.conan.components", "tracy::tracyclient")
    end
else
    target("almond-tracy-probe")
    on_load(function()
        raise("Prepare the profiling example using Conan and explicit Windows profiles.")
    end)
end
