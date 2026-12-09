import("core.base.json")
import("core.project.config")
import("core.project.project")

local function absolute_files(files)
    local result = {}
    for _, file in ipairs(files or {}) do
        table.insert(result, path.absolute(file, os.projectdir()))
    end
    return json.mark_as_array(result)
end

function main(output)
    config.load()
    local result = {}
    for _, target in ipairs(project.ordertargets()) do
        local dependencies = {}
        local prerequisites = target:get("deps") or {}
        if type(prerequisites) == "string" then prerequisites = {prerequisites} end
        for _, name in ipairs(prerequisites) do
            local dependency = target:dep(name)
            if dependency then table.insert(dependencies, dependency:fullname()) end
        end
        local targetfile = target:targetfile()
        local rundir = target:rundir()
        table.insert(result, {
            name = target:fullname(),
            kind = target:kind(),
            output = targetfile and path.absolute(targetfile, os.projectdir()),
            rundir = rundir and path.absolute(rundir, os.projectdir()),
            sources = absolute_files(target:sourcefiles()),
            headers = absolute_files(target:headerfiles()),
            dependencies = json.mark_as_array(dependencies),
            includes = absolute_files(table.wrap(target:get("includedirs"))),
            defines = json.mark_as_array(table.wrap(target:get("defines"))),
            group = target:get("group"),
            system_links = json.mark_as_array(table.wrap(target:get("syslinks"))),
            conan_components = json.mark_as_array(table.wrap(target:values("almond.conan.components"))),
        })
    end
    json.savefile(output, json.mark_as_array(result))
end
