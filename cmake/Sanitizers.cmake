# Sanitizer builds. Use a separate build directory, for example:
#   cmake --preset conan-release -B build/asan --toolchain build/Release/generators/conan_toolchain.cmake \
#     -DDASHBOARD_SANITIZE=address,undefined
# Dependencies from Conan and the system are not instrumented.
set(DASHBOARD_SANITIZE "" CACHE STRING
    "Sanitizers to build with: address,undefined or thread (empty: none)")

if(DASHBOARD_SANITIZE)
    if(NOT CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang" OR WIN32)
        message(FATAL_ERROR "DASHBOARD_SANITIZE needs GCC or Clang on a non-Windows system")
    endif()
    # These follow the build type's flags, so they replace -O3 and -DNDEBUG.
    add_compile_options(
        -fsanitize=${DASHBOARD_SANITIZE}
        -fno-sanitize-recover=all
        -fno-omit-frame-pointer
        -O1
        -g
        -UNDEBUG
    )
    add_compile_definitions(_GLIBCXX_ASSERTIONS)
    add_link_options(-fsanitize=${DASHBOARD_SANITIZE})
endif()
