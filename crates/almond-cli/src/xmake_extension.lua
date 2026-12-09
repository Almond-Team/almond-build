rule("almond.extension.contract")
    after_config(function (target)
        local expected = target:values("almond.contract.kind")
        local extensions = table.concat(table.wrap(target:values("almond.contract.extensions")), ", ")
        local hint = "Extension " .. extensions .. " conflicts with managed target " .. target:name() .. ": "
        assert(target:kind() == expected, hint .. "expected kind " .. expected)
        local standard = target:values("almond.contract.language")
        local found = false
        for _, language in ipairs(table.wrap(target:get("languages"))) do
            local normalized = language:gsub("xx", "++")
            if normalized:startswith("c++") then
                assert(normalized == standard, hint .. "expected " .. standard)
                found = true
            end
        end
        assert(found, hint .. "missing " .. standard)
        local interface = table.wrap(target:get("deps", {interface = true}))
        for _, dependency in ipairs(table.wrap(target:values("almond.contract.public_deps"))) do
            assert(table.contains(interface, dependency), hint .. "missing public dependency " .. dependency)
        end
        local definitions = table.wrap(target:get("defines", {interface = true}))
        for _, definition in ipairs(table.wrap(target:values("almond.contract.public_defines"))) do
            assert(table.contains(definitions, definition), hint .. "missing public definition " .. definition)
            local macro = definition:match("^[^=]+")
            for _, value in ipairs(table.wrap(target:get("defines", {public = true}))) do
                assert(value:match("^[^=]+") ~= macro or value == definition, hint .. "conflicting public definition " .. macro)
            end
        end
    end)
    after_build(function (target)
        for _, output in ipairs(table.wrap(target:values("almond.contract.outputs"))) do
            assert(os.isfile(output), "Missing extension output for " .. target:name() .. ": " .. output)
        end
    end)
rule_end()
