workspace "almond-migration-native"
    native()
    backend "bazel"

profile "debug"
    compiler "clang-cl"

profile "release-debug-info"
    runtime "static"

hostrequire "almond-cli-fixture/1.0"
    component("app", "api")
