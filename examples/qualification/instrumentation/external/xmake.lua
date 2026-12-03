set_project("almond-qual-external")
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

target("external_probe")
set_kind("static")
add_rules("almond.conan")
add_includedirs("include")
add_files("src/*.cpp")
add_headerfiles("include/(external/*.hpp)")
