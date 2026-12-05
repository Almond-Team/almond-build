"""Expose the dependency registry and its recorded qualification evidence."""

import re

from .output import emit
from almond_build.resources import resource_root
from almond_build.integrations.windows import SetupError

GROUPS = {
    "Сборка и управление пакетами": "build-tools",
    "LLVM, качество и сопровождение": "quality-tools",
    "Тесты, измерения и анализ": "testing",
    "CPU, SIMD и математические библиотеки": "math",
    "GPU, поставка и эксплуатация": "gpu",
}
EVIDENCE = {
    "CBLAS": ("blas-lapack", "run", "guides/cpu-numerical-backends.md", ()),
    "LAPACKE": ("blas-lapack", "run", "guides/cpu-numerical-backends.md", ()),
    "Eigen": ("math", "build", "qualification/conan-qualification.md", ("eigen",)),
    "OpenBLAS": ("blas-lapack", "run", "guides/cpu-numerical-backends.md", ("openblas",)),
    "Intel oneMKL": ("blas-lapack", "run", "guides/numerical-addons.md#intel-onemkl", ("mkl", "onemkl")),
    "BLIS и при необходимости libFLAME": ("blas-lapack", "run", "guides/numerical-addons.md#blis", ("blis",)),
    "Reference LAPACK Netlib": ("blas-lapack", "run", "guides/numerical-addons.md", ("netlib", "lapack")),
    "CLAPACK": ("blas-lapack", "run", "guides/numerical-addons.md", ("clapack",)),
    "BLAS++ Netlib": ("blas-lapack", "run", "guides/numerical-addons.md", ("blas++",)),
    "LAPACK++ Netlib": ("blas-lapack", "run", "guides/numerical-addons.md", ("lapack++",)),
    "Highway": ("simd", "run", "guides/optimization.md#simd-и-генераторы", ("highway",)),
    "xsimd": ("simd", "run", "guides/optimization.md#simd-и-генераторы", ("xsimd",)),
    "ISPC": ("simd", "run", "guides/optimization.md#simd-и-генераторы", ()),
    "GA-компилятор": ("simd", "probe", "guides/optimization.md#simd-и-генераторы", ()),
    "SLEEF": ("simd", "run", "guides/optimization.md#численные-узкие-места", ("sleef",)),
    "CppAD": ("autodiff", "run", "guides/numerical-addons.md#автоматическое-дифференцирование", ("cppad",)),
    "autodiff": ("autodiff", "run", "guides/numerical-addons.md#автоматическое-дифференцирование", ()),
    "oneTBB": ("parallel", "run", "guides/numerical-addons.md#математические-зависимости-и-тесты", ("tbb",)),
    "Taskflow": ("parallel", "run", "guides/numerical-addons.md#математические-зависимости-и-тесты", ()),
    "OpenMP": ("parallel", "run", "guides/numerical-addons.md#математические-зависимости-и-тесты", ()),
    "mimalloc": ("allocators", "run", "guides/numerical-addons.md#аллокаторы", ()),
    "jemalloc": ("allocators", "run", "guides/numerical-addons.md#аллокаторы", ()),
    "CLBlast": ("gpu", "run", "qualification/gpu-qualification.md#устройство-и-численные-операции", ("clblast",)),
    "VkFFT": ("gpu", "run", "qualification/gpu-qualification.md#устройство-и-численные-операции", ("vkfft",)),
    "Slang": ("gpu", "build", "qualification/gpu-qualification.md#сборка-шейдеров-и-синхронизация", ("slangc",)),
    "HIP SDK / TheRock и драйвер AMD": (
        "gpu", "probe", "qualification/gpu-qualification.md#обнаружение-hip-sdk-и-therock", ("hip", "therock"),
    ),
    **{name: ("math", "run", "guides/numerical-addons.md#математические-зависимости-и-тесты", ())
       for name in ("GLM", "xtensor", "NLopt", "Ipopt", "SUNDIALS", "Boost.Math", "Boost.Multiprecision")},
    **{name: ("testing", "run", "qualification/cpp-qualification.md", ()) for name in ("GoogleTest", "GoogleMock")},
    **{name: ("testing", "run", "guides/windows-diagnostics.md", ())
       for name in ("Catch2", "RapidCheck", "snitch", "FuzzTest", "Trompeloeil", "FakeIt", "libFuzzer")},
    **{name: ("testing", "run", "guides/benchmarking.md", ())
       for name in ("Google Benchmark", "ankerl::nanobench", "Catch2 Benchmark", "Celero", "CodSpeed",
                    "Bencher", "Plotly")},
    **{name: ("build-tools", "build", "qualification/windows-qualification.md", ()) for name in (
        "Conan 2", "Xmake", "Bazelisk", "Bazel", "rules_cc", "MSVC, MSVC STL и link.exe",
        "Windows SDK, UCRT и MSBuild", "LLVM / clang-cl и clang-scan-deps", "Python", "PowerShell",
    )},
    **{name: ("build-tools", "run", "qualification/build-qualification.md#ide", ())
       for name in ("Visual Studio", "JetBrains Rider")},
    **{name: ("build-tools", "build", "qualification/cpp-qualification.md", ()) for name in ("CMake", "Ninja")},
    "Git": ("build-tools", "run", "qualification/conan-qualification.md", ()),
    "GCC и Clang для Linux": ("build-tools", "build", "development/debian-qualification.md", ()),
    "Fortran toolchain": ("build-tools", "build", "guides/numerical-addons.md", ()),
    "lld / lld-link": ("quality-tools", "build", "guides/optimization.md#выбор-lto-и-обучение-pgo", ()),
    **{name: ("quality-tools", "run", "guides/compiler-tools.md", ()) for name in (
        "LLDB", "llvm-readobj", "llvm-pdbutil", "opt", "llc", "sccache", "ccache", "Clang -ftime-trace",
        "MSVC Build Insights", "Perfetto", "llvm-objdump", "llvm-nm", "llvm-size", "llvm-mca",
    )},
    **{name: ("quality-tools", "run", "qualification/cpp-qualification.md#форматирование-линтеры-и-api", ())
       for name in ("clang-format", "Doxygen", "Ruff", "StyLua", "Buildifier")},
    **{name: ("quality-tools", "run", "guides/windows-diagnostics.md#статический-анализ", ()) for name in (
        "clang-tidy", "Clang Static Analyzer (включая clang-analyzer и scan-build)", "MSVC /analyze", "cppcheck", "IWYU",
    )},
    **{name: ("quality-tools", "probe", "guides/windows-diagnostics.md#проблемы-с-памятью", ())
       for name in ("Dr. Memory", "WinDbg")},
    **{name: ("quality-tools", "run", "guides/windows-diagnostics.md#проблемы-с-памятью", ())
       for name in ("Application Verifier", "PageHeap и GFlags", "UMDH", "CRT Debug Heap")},
    "PVS-Studio": ("quality-tools", "probe", "guides/windows-diagnostics.md#статический-анализ", ()),
    **{name: ("quality-tools", "run", "guides/instrumentation.md", ()) for name in (
        "llvm-profdata", "llvm-cov", "ASan, UBSan и LLVM profile runtime",
    )},
    **{name: ("testing", "run", "guides/profiling.md", ()) for name in (
        "Windows Performance Toolkit", "WPR", "WPA", "xperf", "Intel VTune", "Tracy client", "Tracy viewer", "Speedscope",
    )},
    **{name: ("gpu", "run", "qualification/gpu-qualification.md", ()) for name in (
        "Vulkan SDK, headers и loader", "Vulkan Compute и timestamp queries", "Vulkan Memory Allocator",
        "Vulkan Validation Layers", "SPIRV-Tools", "RenderDoc", "GPUView", "OpenCL loader и драйвер",
        "TracyVulkan.hpp",
    )},
    **{name: ("release", "run", "qualification/release-qualification.md", ()) for name in (
        "CycloneDX", "Syft", "ScanCode Toolkit", "Crashpad", "Sphinx", "Breathe", "MrDocs",
    )},
}
VERIFIED_VERSIONS = {
    "Eigen": "5.0.1", "Highway": "1.4.0", "xsimd": "14.3.0", "CppAD": "20260000.0",
    "Slang": "2026.23", "HIP SDK / TheRock и драйвер AMD": "7.2.1", "ISPC": "1.32.0",
    "BLIS и при необходимости libFLAME": "2.1", "GoogleTest": "1.17.0", "GoogleMock": "1.17.0",
    "Google Benchmark": "1.10.0", "FuzzTest": "2026-06-29",
    "Visual Studio": "18.12.1", "JetBrains Rider": "2026.3.0.2", "Bazel": "9.2.0", "Bazelisk": "1.31.0",
    "Conan 2": "2.34.0", "Xmake": "3.1.2", "rules_cc": "0.2.25", "Bencher": "0.6.17", "IWYU": "0.27",
    "Doxygen": "1.18.0", "Ruff": "0.17.6", "StyLua": "2.6.0", "Buildifier": "10.2.0", "Speedscope": "1.25.0",
}
REPORT_LINK = re.compile(r"\[[^\]]+\]\(([^ )]+\.md(?:#[^ )]+)?)\)")
OBSERVED = re.compile(r"\b(?:проверен(?:а|о|ы)?|проверили|квалифицированы|воспроизведён(?:а|о)?|"
                      r"собран(?:а|о|ы)?|запущен(?:а|о|ы)?|прош[её]л(?:а|о|и)?|подтверждён(?:а|о|ы)?)\b",
                      re.IGNORECASE)


def register(actions):
    parser = actions.add_parser("catalog", help="Find qualified libraries and tools",
        description="Find qualified libraries and tools",
    )
    parser.add_argument("--category", help="Restrict results to a catalog category")
    parser.add_argument("--include-unverified", action="store_true",
        help="Include entries without qualification evidence",
    )
    commands = parser.add_subparsers(dest="catalog_action")
    show = commands.add_parser("show", help="Show the evidence for one entry",
        description="Show the evidence for one entry",
    )
    show.add_argument("name", help="Catalog entry name or alias")
    parser.set_defaults(handler=catalog_command)


def catalog_entries():
    docs = resource_root() / "docs"
    registry = docs / "reference" / "dependencies.md"
    current = None
    for line_number, line in enumerate(registry.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("### "):
            current = GROUPS.get(line[4:])
        elif line.startswith(("# ", "## ")):
            current = None
        if not current or not line.startswith("| ") or line.startswith(("| ---", "| Компонент ")):
            continue
        columns = [column.strip() for column in line.split("|")[1:-1]]
        if len(columns) != 5:
            continue
        name, role, status, evidence, source = columns
        override = EVIDENCE.get(name)
        report = REPORT_LINK.search(evidence)
        links = [f"{registry}:{line_number}"]
        if override:
            category, level, target, aliases = override
            links.insert(0, str(docs / target))
        else:
            category, aliases = current, ()
            level = "probe" if OBSERVED.search(evidence) else "unverified"
            if level != "unverified" and report:
                path, separator, fragment = report[1].partition("#")
                links.insert(0, f"{(registry.parent / path).resolve()}{separator}{fragment}")
        versions = list(dict.fromkeys(re.findall(r"(?<![\d.])v?(\d+\.\d+(?:\.\d+)+)(?![\d.])", evidence)))
        if name in VERIFIED_VERSIONS:
            versions = [VERIFIED_VERSIONS[name]]
        yield {
            "name": name, "category": category, "level": level, "role": role, "status": status,
            "source": source, "versions": versions, "evidence": evidence, "reports": links,
            "aliases": list(aliases),
        }


def catalog_command(args):
    entries = list(catalog_entries())
    if args.catalog_action == "show":
        name = args.name.casefold()
        exact = [row for row in entries if name in (row["name"].casefold(), *row["aliases"])]
        if len(exact) != 1:
            raise SetupError(f"No unique registry entry for {args.name!r}. Run almond deps catalog.")
        emit(exact[0])
        return
    categories = {}
    for row in entries:
        category = row["category"]
        if args.category and category != args.category:
            continue
        if args.include_unverified or row["level"] != "unverified":
            categories.setdefault(category, []).append(row)
    if args.category and not categories:
        raise SetupError(f"No matching dependencies in category {args.category!r}.")
    emit(dict(sorted(categories.items())))
