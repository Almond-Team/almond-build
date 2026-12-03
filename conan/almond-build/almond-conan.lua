rule("almond.conan")
    on_load(function (target)
        import("core.base.json")
        import("core.project.config")
        local directory = config.get("almond_conan_dir")
        local hint = "Run conan install with the selected host/build profiles, then configure Xmake with --almond_conan_dir."
        assert(directory and os.isdir(directory), "Missing Conan metadata. " .. hint)
        local toolchain, toolchain_error = json.loadfile(path.join(directory, "almond-toolchain.json"))
        local deps, deps_error = json.loadfile(path.join(directory, "almond-deps.json"))
        assert(toolchain and deps, "Missing Conan metadata at " .. directory .. ". " .. hint
               .. " " .. tostring(toolchain_error or deps_error))
        assert(toolchain.key == deps.configuration, "Conan metadata configurations disagree at "
               .. directory .. ": " .. toolchain.key .. " / " .. deps.configuration .. ". " .. hint)
        local expected = {
            arch = toolchain.arch,
            plat = toolchain.platform,
            toolchain = toolchain.toolchain,
            mode = toolchain.mode,
            runtimes = toolchain.crt,
            cc = toolchain.driver,
            cxx = toolchain.driver,
            ld = toolchain.linker,
            vs_toolset = toolchain.toolset,
            vs_sdkver = toolchain.sdk
        }
        assert(path.translate(config.builddir({absolute = true})) == path.translate(toolchain.builddir),
               "Conan/Xmake build directory mismatch (" .. toolchain.key .. "). " .. hint)
        for _, name in ipairs(table.orderkeys(expected)) do
            local actual = config.get(name)
            assert(actual == expected[name], "Conan/Xmake mismatch (" .. toolchain.key .. ") "
                   .. name .. ": expected " .. expected[name] .. ", got " .. tostring(actual) .. ". " .. hint)
        end
        local languages = target:get("languages")
        if languages then
            for _, language in ipairs(table.wrap(languages)) do
                assert(not (language:startswith("c++") or language:startswith("cxx"))
                       or language:gsub("xx", "++") == toolchain.language,
                       "Conan/Xmake C++ standard mismatch (" .. toolchain.key .. "). " .. hint)
            end
        end
        target:set("languages", toolchain.language)
        -- MSVC's module emitter fails on some relative output paths.
        target:set("objectdir", path.join(toolchain.builddir, "obj"))
        target:set("autogendir", path.join(toolchain.builddir, "gen"))
        target:set("policy", "build.intermediate_directory", false)
        if toolchain.instrumentation then
            target:data_set("almond.instrumentation", toolchain)
            local flags = toolchain.diagnostic_flags
            target:add("cflags", flags.cflags, {force = true})
            target:add("cxxflags", flags.cxxflags, {force = true})
            target:add("shflags", flags.sharedlinkflags, {force = true})
            target:add("ldflags", flags.exelinkflags, {force = true})
            target:add("runenvs", "PATH", toolchain.runtime_dirs)
        end
        local defines = {}
        local function check_define(define)
            local name, separator, value = define:match("^([^=]+)(=?)(.*)$")
            value = separator == "" and "1" or value
            assert(not defines[name] or defines[name] == value, "Conflicting public Conan macro "
                   .. name .. ": " .. tostring(defines[name]) .. " / " .. value)
            defines[name] = value
        end
        for _, define in ipairs(table.wrap(target:get("defines"))) do
            check_define(define)
        end
        for _, selector in ipairs(table.wrap(target:values("almond.conan.components"))) do
            local component = deps.components[selector]
            assert(component, "Conan component " .. selector .. " was not generated at " .. directory)
            for _, define in ipairs(component.defines) do
                check_define(define)
            end
            target:add("includedirs", component.includedirs)
            target:add("defines", component.defines)
            target:add("cflags", component.cflags, {force = true})
            target:add("cxxflags", component.cxxflags, {force = true})
            target:add("links", component.archives)
            if target:is_binary() or target:is_shared() then
                target:data_add("linkdepfiles", component.archives)
            end
            target:add("syslinks", component.system_libs)
            target:add("files", component.objects, component.modules)
            target:add("shflags", component.sharedlinkflags, {force = true})
            target:add("ldflags", component.exelinkflags, {force = true})
            target:add("runenvs", "PATH", component.bindirs)
            if #component.archives > 1 then
                target:add("linkorders", component.archives)
            end
        end
    end)
    after_config(function (target)
        local toolchain = target:data("almond.instrumentation")
        if not toolchain then
            return
        end
        if target:has_tool("cxx", "clang_cl") and toolchain.language == "c++23" then
            target:set("languages", {})
            target:add("cxxflags", "/clang:-std=c++23", {force = true})
        end
        if toolchain.toolchain == "msvc" and toolchain.instrumentation == "asan" then
            for _, key in ipairs({"cxflags", "cflags", "cxxflags", "ldflags", "shflags"}) do
                local flags = {}
                for _, flag in ipairs(table.wrap(target:get(key))) do
                    local option = flag:gsub("^%-", "/")
                    if not option:upper():match("^/RTC") and option ~= "/ZI"
                       and option:upper() ~= "/INCREMENTAL" and option:upper() ~= "/INCREMENTAL:YES" then
                        table.insert(flags, flag)
                    end
                end
                target:set(key, flags)
            end
        end
    end)
