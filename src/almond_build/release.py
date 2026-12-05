"""Verify release payloads and derive the SBOM from resolved dependencies."""

from urllib.parse import quote

from almond_build.integrations.tools import artifact_sha256
from almond_build.integrations.windows import SetupError


def inventory(directory):
    return {path.relative_to(directory).as_posix(): artifact_sha256(path)
            for path in sorted(directory.rglob("*")) if path.is_file()}


def verify_release_files(directory, hashes):
    directory = directory.resolve()
    for name, expected in hashes.items():
        path = (directory / name).resolve()
        if not path.is_relative_to(directory) or not path.is_file():
            raise SetupError(f"Missing release artifact: {name}.")
        if artifact_sha256(path) != expected:
            raise SetupError(f"SHA-256 mismatch for release artifact: {name}.")


def verify_replayed_packages(recorded, resolved):
    keys = ("full_reference", "settings", "options", "context")
    if recorded.keys() != resolved.keys():
        raise SetupError("The replayed Conan graph selected different packages.")
    for reference, package in recorded.items():
        if any(package[key] != resolved[reference][key] for key in keys):
            raise SetupError(f"The replayed Conan binary or configuration differs for {reference}.")


def bzlmod_records(graph, lock):
    registries = lock["registryFileHashes"]
    records = {}
    edges = {}

    def walk(node):
        key = node["key"]
        edges.setdefault(key, set()).update(child["key"] for child in node.get("dependencies", ()))
        if key != "<root>" and key not in records:
            name, version = node["name"], node["version"]
            suffix = f"/modules/{name}/{version}/MODULE.bazel"
            descriptors = {url: digest for url, digest in registries.items() if url.endswith(suffix) and digest}
            if not descriptors:
                raise SetupError(f"No locked registry provenance for Bazel module {key}.")
            records[key] = {"name": name, "version": version, "registry_files": descriptors}
        for child in node.get("dependencies", ()):
            walk(child)

    walk(graph)
    return records, {key: sorted(children) for key, children in sorted(edges.items())}


def cyclonedx(release_ref, packages, conan_edges, modules, module_edges, origins, runtime):
    root = f"conan:{packages[release_ref]['full_reference']}"
    components = []
    references = {}
    for reference, package in sorted(packages.items()):
        package_name, package_version = reference.split("/", 1)
        provenance = origins[reference]
        identity = f"conan:{package['full_reference']}"
        references[reference] = identity
        component = {
            "type": "library", "name": package_name, "version": package_version, "bom-ref": identity,
            "purl": f"pkg:conan/{quote(package_name)}@{quote(package_version)}",
            "properties": [
                {"name": "almond:conan:recipe-revision", "value": package["recipe_revision"]},
                {"name": "almond:conan:package-id", "value": package["package_id"]},
                {"name": "almond:conan:package-revision", "value": package["package_revision"]},
                {"name": "almond:conan:recipe-sha256", "value": provenance["recipe_sha256"]},
            ],
        }
        if provenance["recipe_repository"]:
            component["externalReferences"] = [{"type": "vcs", "url": provenance["recipe_repository"]}]
        if provenance["license"]:
            component["licenses"] = [{"license": {"id": provenance["license"]}}]
        if reference == release_ref:
            root_component = component
        else:
            components.append(component)

    for key, module in sorted(modules.items()):
        components.append({
            "type": "library", "name": module["name"], "version": module["version"], "bom-ref": f"bazel:{key}",
            "externalReferences": [
                {"type": "distribution", "url": url, "hashes": [{"alg": "SHA-256", "content": digest}]}
                for url, digest in sorted(module["registry_files"].items())
            ],
            "properties": [{"name": "almond:dependency:context", "value": "bazel-build"}],
        })

    graph = {identity: set() for identity in references.values()}
    graph.update({f"bazel:{key}": set() for key in modules})
    for parent, children in conan_edges.items():
        graph[references[parent]].update(references[child] for child in children)
    for parent, children in module_edges.items():
        ref = root if parent == "<root>" else f"bazel:{parent}"
        graph[ref].update(f"bazel:{child}" for child in children)
    for filename, digest in sorted(runtime.items()):
        identity = f"release-file:{filename}"
        components.append({"type": "file", "name": filename, "bom-ref": identity,
                           "hashes": [{"alg": "SHA-256", "content": digest}]})
        graph[root].add(identity)
        graph[identity] = set()
    return {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
        "metadata": {"component": root_component},
        "components": components,
        "dependencies": [{"ref": ref, "dependsOn": sorted(children)} for ref, children in sorted(graph.items())],
    }
