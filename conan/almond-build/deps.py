"""Project Conan host components into compile, link, and runtime interfaces."""

import json
from pathlib import Path

from conan.errors import ConanException
from conan.tools.env import VirtualBuildEnv, VirtualRunEnv
from conan.tools.files import save

from toolchain import configuration


class ComponentGraph:
    def __init__(self, recipe):
        self.recipe = recipe
        self.nodes = {}
        self.edges = {}
        self.traits = {str(dep.ref): req for req, dep in recipe.dependencies.host.items()}

    def add(self, selector, dependencies):
        package, _, component = selector.partition("::")
        try:
            requirement, dependency = dependencies.of(package)
        except KeyError as error:
            raise ConanException(f"Conan host requirement {package!r} for {selector!r} is missing.") from error
        info = dependency.cpp_info
        if component == dependency.ref.name and component not in info.components:
            component = ""
        if component and component not in info.components:
            raise ConanException(f"{dependency.ref} has no component {component!r}.")

        key = (str(dependency.ref), component)
        if key not in self.nodes:
            if component:
                info = info.components[component]
            self.nodes[key] = info
            self.edges[key] = []
            if not component and info.components:
                self.edges[key].extend(
                    self.add(f"{package}::{name}", dependencies) for name in info.components
                )
            for required in info.requires:
                if "::" in required and required.split("::", 1)[0] != package:
                    edge = self.add(required, dependency.dependencies.host)
                else:
                    local = required.rsplit("::", 1)[-1]
                    edge = self.add(f"{package}::{local}", dependencies)
                    edge = (edge[0], True, True, True)
                self.edges[key].append(edge)
            if not component and not info.components and not info.requires:
                for _, child in dependency.dependencies.direct_host.items():
                    self.edges[key].append(self.add(child.ref.name, dependency.dependencies.host))
        return key, requirement.headers, requirement.libs, requirement.run

    def interface(self, selector):
        root = self.add(selector, self.recipe.dependencies.direct_host)
        visible = {}

        def mark(edge, headers_visible):
            key, headers, libs, run = edge
            requirement = self.traits[key[0]]
            current = (headers_visible and headers and requirement.headers,
                       libs and requirement.libs, run and requirement.run)
            previous = visible.get(key)
            combined = current if previous is None else tuple(a or b for a, b in zip(current, previous))
            if previous != combined:
                visible[key] = combined
                for child in self.edges[key]:
                    mark(child, combined[0])

        mark(root, True)

        ordered = []
        visited = set()
        visiting = set()

        def order(key):
            if key in visiting:
                raise ConanException(f"Circular Conan component requirement involving {key}.")
            if key in visited:
                return
            visiting.add(key)
            for child, *_ in reversed(self.edges[key]):
                order(child)
            visiting.remove(key)
            visited.add(key)
            ordered.append(key)

        order(root[0])
        fields = ("includedirs", "defines", "cflags", "cxxflags", "archives", "system_libs",
                  "objects", "sharedlinkflags", "exelinkflags", "bindirs", "modules")
        result = {field: [] for field in fields}
        defines = {}
        for key in reversed(ordered):
            info = self.nodes[key]
            headers, libs, run = visible[key]
            if headers:
                for field in ("includedirs", "defines", "cflags", "cxxflags"):
                    result[field].extend(getattr(info, field))
                for define in info.defines:
                    name, separator, value = define.partition("=")
                    value = value if separator else "1"
                    if name in defines and defines[name][0] != value:
                        prior, origin = defines[name]
                        raise ConanException(f"Conflicting public macro {name}: {origin}={prior}, {key}={value}.")
                    defines[name] = value, key
                result["modules"].extend(info.get_property("almond_module_sources") or [])
            if libs:
                for name in info.libs:
                    filename = name if name.lower().endswith(".lib") else name + ".lib"
                    archive = next((Path(directory) / filename for directory in info.libdirs
                                    if (Path(directory) / filename).is_file()), None)
                    if archive is None:
                        profile = configuration(self.recipe)["key"]
                        raise ConanException(
                            f"Missing {filename} for {key[0]}::{key[1]} in {profile}. "
                            f"Expected library under {', '.join(info.libdirs)}."
                        )
                    result["archives"].append(archive.as_posix())
                for field in ("system_libs", "objects", "sharedlinkflags", "exelinkflags"):
                    result[field].extend(getattr(info, field))
            if run:
                result["bindirs"].extend(info.bindirs)
        return {field: list(dict.fromkeys(values)) for field, values in result.items()}


class XmakeDeps:
    def __init__(self, recipe, components=()):
        self.recipe = recipe
        self.components = components

    def generate(self):
        graph = ComponentGraph(self.recipe)
        metadata = {
            "configuration": configuration(self.recipe)["key"],
            "components": {name: graph.interface(name) for name in self.components},
        }
        save(self.recipe, "almond-deps.json", json.dumps(metadata, indent=2) + "\n")
        VirtualBuildEnv(self.recipe).generate()
        VirtualRunEnv(self.recipe).generate()
