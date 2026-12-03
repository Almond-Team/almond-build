# OpenBLAS enables C and ASM in one project. Its GNU-style assembler can set
# Windows import-library conventions even though C uses the MSVC ABI.
set(CMAKE_LINK_DEF_FILE_FLAG "/DEF:")
set(CMAKE_IMPORT_LIBRARY_PREFIX "")
set(CMAKE_IMPORT_LIBRARY_SUFFIX ".lib")
set(CMAKE_SHARED_LIBRARY_PREFIX "")

function(almond_openblas_exclude_upstream_tests)
    foreach(directory IN ITEMS utest ctest test)
        if(IS_DIRECTORY "${OpenBLAS_BINARY_DIR}/${directory}")
            set_property(DIRECTORY "${OpenBLAS_SOURCE_DIR}/${directory}" PROPERTY EXCLUDE_FROM_ALL TRUE)
        endif()
    endforeach()
endfunction()

# Conan disables BUILD_TESTING. Older OpenBLAS still adds its BLAS test subdirectories.
cmake_language(DEFER CALL almond_openblas_exclude_upstream_tests)
