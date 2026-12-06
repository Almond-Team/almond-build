# Almond Build release qualification fixture 0.1.0

## Overview

Use the Conan component `almond-qual-release::api` in a Windows x64 Release build. The qualification uses MSVC, C++20 and the dynamic MSVC runtime. Supply the release host profile, build profile and Conan lockfile when installing the consumer.

## Consumer API

Include `<almond/release_fixture.hpp>` or import `almond.qualification.release`. The package provides the module interface source. The consumer builds its IFC with the selected compiler and links the library through `almond_release_fixture.lib`.

## Runtime and symbols

Deploy `almond_release_fixture.dll` and the selected OpenBLAS DLL alongside the application. Provide the declared MSVC runtime. The release manifest identifies the exact binaries, and the symbols archive supplies their corresponding qualification PDBs.

## Qualification scope

The standalone consumer builds and runs both entry points with the configured Windows x64 Release profile. See the release manifest for the selected CRT, package revisions, file hashes, and matching PDBs.
