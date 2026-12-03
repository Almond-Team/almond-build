set_project("almond-optional-qualification")
set_xmakever("3.1.2")
add_rules("mode.debug", "mode.release", "mode.releasedbg")

option("almond_conan_dir")
set_showmenu(true)
option_end()

local metadata = get_config("almond_conan_dir")
if metadata and os.isfile(path.join(metadata, "almond-conan.lua")) then
    includes(path.join(metadata, "almond-conan.lua"))
    includes(path.join(metadata, "probe.lua"))
else
    target("optional_probe")
    on_load(function()
        raise("Prepare the optional example using Conan and explicit Windows profiles.")
    end)
end
