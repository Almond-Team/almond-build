rule("almond.math_codegen")
    before_build(function (target)
        local source = target:values("almond.extension.math-codegen.inputs")
        local directory = target:values("almond.extension.math-codegen.directory")
        local output = path.join(directory, target:values("almond.extension.math-codegen.outputs"))
        local code = assert(io.readfile(source), "Cannot read " .. source)
        if not os.isfile(output) or io.readfile(output) ~= code then
            os.mkdir(path.directory(output))
            io.writefile(output, code)
        end
    end)
