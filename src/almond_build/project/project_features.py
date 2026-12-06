"""Maintain optional project integration files and additive ignore rules."""

import shutil

from almond_build.integrations.configuration import write_text
from almond_build.integrations.conan_graph import run_logged
from .project_templates import render, write_new
from .tool_settings import LOCAL_CONFIG
from almond_build.integrations.windows import SetupError

FEATURES = ("graphify", "openspec", "agents")


def has_openspec(root):
    return any((root / "openspec" / name).is_file() for name in ("config.yaml", "config.yml"))


def status(root):
    return {
        "graphify": (root / ".graphifyignore").is_file(),
        "openspec": has_openspec(root),
        "agents": (root / "AGENTS.md").is_file(),
    }


def add_patterns(path, template, *, check=False):
    initial = path.read_bytes() if path.is_file() else b""
    text = initial.decode("utf-8-sig")
    patterns = set(text.splitlines())
    added = [pattern for pattern in template.splitlines() if pattern and pattern not in patterns]
    if added and not check:
        newline = "\r\n" if b"\r\n" in initial else "\n"
        block = ["# Almond Build generated paths", *added, ""]
        prefix = "\ufeff" if initial.startswith(b"\xef\xbb\xbf") else ""
        write_text(path, prefix + newline.join(block) + (newline + text if text else ""))
    return added


def add_ignores(project, *, check=False):
    root = project.root
    files = {".gitignore": render("gitignore", {
        "PROJECT_NAME": root.name,
        "LOCAL_CONFIG_RULE": "" if (root / ".gitignore").exists() else f"/{LOCAL_CONFIG}",
    })}
    if status(root)["graphify"]:
        files[".graphifyignore"] = render("graphifyignore", {})
    return {name: add_patterns(root / name, rules, check=check) for name, rules in files.items()}


def enable(project, feature):
    root = project.root
    if feature == "agents":
        write_new(root / "AGENTS.md", render("AGENTS.md", {"PROJECT_NAME": project.name}))
    elif feature == "graphify":
        add_patterns(root / ".graphifyignore", render("graphifyignore", {}))
    elif feature == "openspec" and not has_openspec(root):
        executable = shutil.which("openspec")
        if not executable:
            raise SetupError("OpenSpec is not installed. Install its CLI before enabling the OpenSpec feature.")
        run_logged([executable, "init", "--tools", "codex"], root / "build/openspec-init.log", cwd=root)
        if not has_openspec(root):
            raise SetupError(f"OpenSpec did not create its configuration in {root}.")
