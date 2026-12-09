"""Expose the profile selection and Conan C++ interfaces prepared by Almond."""

def _configure(ctx):
    selection = ctx.getenv("ALMOND_BAZEL_SELECTION")
    components = ctx.getenv("ALMOND_BAZEL_COMPONENTS")
    if not selection or not components:
        fail("Missing Almond profile metadata. Run almond build configure.")
    selected = json.decode(ctx.read(ctx.path(selection)))
    interfaces = json.decode(ctx.read(ctx.path(components)))
    lines = [
        "load(\"@rules_cc//cc:cc_import.bzl\", \"cc_import\")",
        "load(\"@rules_cc//cc:cc_library.bzl\", \"cc_library\")",
        "package(default_visibility = [\"//visibility:public\"])",
    ]
    imported = {}
    selectors = {}
    for index, name in enumerate(sorted(interfaces)):
        component = "component_%s" % index
        selectors[name] = "@almond_config//:" + component
        interface = interfaces[name]
        includes = []
        for i, directory in enumerate(interface["includedirs"]):
            local = "%s/includes/%s" % (component, i)
            ctx.symlink(ctx.path(directory), local)
            includes.append(local)
        imports = []
        for library in interface["archives"]:
            archive = ctx.path(library)
            base = archive.basename.rsplit(".", 1)[0].lower()
            runtime = None
            for directory in interface["bindirs"]:
                folder = ctx.path(directory)
                if folder.exists:
                    for entry in folder.readdir():
                        if entry.basename.lower() == base + ".dll":
                            if not runtime or folder.dirname == archive.dirname.dirname:
                                runtime = entry
            identity = (str(archive), str(runtime))
            label = imported.get(identity)
            if not label:
                label = "library_%s" % len(imported)
                imported[identity] = label
                local = "%s/lib/%s" % (label, archive.basename)
                ctx.symlink(archive, local)
                if runtime:
                    binary = "%s/bin/%s" % (label, runtime.basename)
                    ctx.symlink(runtime, binary)
                    lines.append("cc_import(name = %r, interface_library = %r, shared_library = %r)" %
                                 (label, local, binary))
                else:
                    lines.append("cc_import(name = %r, static_library = %r)" % (label, local))
            imports.append(":" + label)
        headers = [path + "/**" for path in includes]
        linkopts = [name if "/" in name else "/DEFAULTLIB:" + name for name in interface["system_libs"]]
        linkopts += interface["sharedlinkflags"] + interface["exelinkflags"]
        lines.append("cc_library(name = %r, hdrs = glob(%r, allow_empty = True), includes = %r, defines = %r, deps = %r, linkopts = %r)" %
                     (component, headers, includes, interface["defines"], imports, linkopts))
    ctx.file("BUILD.bazel", "\n".join(lines) + "\n")
    ctx.file("selection.bzl", "PREPARED = json.decode(%r)\nSELECTORS = %r\n" %
             (json.encode(selected), selectors))

almond_configure = repository_rule(implementation = _configure, configure = True, local = True)
