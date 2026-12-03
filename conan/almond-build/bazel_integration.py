"""Expose the Conan graph and distributable module sources to Bzlmod."""

import json
from pathlib import Path

from conan.errors import ConanException
from conan.tools.files import save
from conan.tools.google import BazelDeps

from deps import ComponentGraph
from toolchain import configuration


class AlmondBazelDeps:
    def __init__(self, recipe, module_components=()):
        self.recipe = recipe
        self.module_components = module_components

    def generate(self):
        BazelDeps(self.recipe).generate()
        save(self.recipe, "almond-bazel.json", json.dumps(configuration(self.recipe), indent=2) + "\n")
        graph = ComponentGraph(self.recipe)
        for selector in self.module_components:
            name = selector.partition("::")[0]
            dependency = self.recipe.dependencies.direct_host[name]
            root = Path(dependency.package_folder).resolve()
            repository = dependency.cpp_info.get_property("bazel_repository_name") or name
            files = []
            for module in graph.interface(selector)["modules"]:
                source = Path(module).resolve()
                if not source.is_file() or not source.is_relative_to(root):
                    raise ConanException(f"{selector} must export module sources from {root}: {source}.")
                files.append(source.relative_to(root).as_posix())
            if files:
                save(self.recipe, f"{repository}/BUILD.rules_cc.bazel",
                     "\nexports_files(" + json.dumps(files) + ")\n", append=True)
