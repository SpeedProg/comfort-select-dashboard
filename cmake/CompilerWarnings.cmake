# Compiler warnings for this project's own targets. Dependencies are not affected:
# their headers are included as system headers.
option(DASHBOARD_WARNINGS_AS_ERRORS "Treat compiler warnings as errors (enabled in CI)" OFF)

function(dashboard_enable_warnings target)
    if(NOT CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
        return()
    endif()
    set(warnings
        -Wall
        -Wextra
        -Wpedantic
        -Wshadow
        -Wconversion
        -Wsign-conversion
        -Wnon-virtual-dtor
        -Wold-style-cast
    )
    # Windows resource files are compiled in the same target, without these flags.
    target_compile_options(${target} PRIVATE "$<$<COMPILE_LANGUAGE:CXX>:${warnings}>")
    if(DASHBOARD_WARNINGS_AS_ERRORS)
        target_compile_options(${target} PRIVATE $<$<COMPILE_LANGUAGE:CXX>:-Werror>)
    endif()
endfunction()
