set_project("almond-qualification-benchmark")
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
        raise("Prepare the benchmark with the selected Conan host and build profiles.")
    end)
end
includes("xmake/rules/benchmark.lua")

target("operation_benchmarks")
set_kind("binary")
add_rules("almond.benchmark")
set_values("almond.conan.components", "benchmark::_benchmark")
add_files("operation_benchmarks.cpp")
