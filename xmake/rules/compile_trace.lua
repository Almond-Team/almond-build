option("almond_trace_target")
set_showmenu(true)
set_description("Collect Clang time traces for the named target")
option_end()

rule("almond.compile_trace")
on_config(function(target)
    if get_config("almond_trace_target") ~= target:name() then
        return
    end
    if target:has_tool("cxx", "clang_cl") then
        target:add("cxxflags", "/clang:-ftime-trace", { force = true })
    elseif target:has_tool("cxx", "clang", "clangxx") then
        target:add("cxxflags", "-ftime-trace", { force = true })
    else
        raise("almond.compile_trace requires Clang for " .. target:name())
    end
    target:set("policy", "build.ccache", false)
end)
