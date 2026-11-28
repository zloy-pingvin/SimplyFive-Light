cmake_minimum_required(VERSION 3.20)
if(CMAKE_HOST_APPLE AND NOT DEFINED CMAKE_OSX_DEPLOYMENT_TARGET)
  set(CMAKE_OSX_DEPLOYMENT_TARGET "11.2" CACHE STRING "Minimum macOS version")
endif()
if(CMAKE_HOST_APPLE AND NOT DEFINED CMAKE_OSX_ARCHITECTURES)
  set(CMAKE_OSX_ARCHITECTURES "arm64;x86_64" CACHE STRING "Mac architectures")
endif()
project(SimplyFiveNative VERSION 1.5.0 LANGUAGES CXX)
find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
if(NOT CMAKE_CONFIGURATION_TYPES AND NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()
# meshoptimizer stays in its upstream repository; only the build cache holds a copy.
set(SF_MESHOPT_SOURCE_DIR "" CACHE PATH "Existing pinned meshoptimizer source (optional, for offline builds)")
file(READ "${CMAKE_CURRENT_SOURCE_DIR}/sources.lock.json" SOURCE_LOCK)
string(JSON MESHOPT_URL GET "${SOURCE_LOCK}" sources meshoptimizer archive_url)
string(JSON MESHOPT_HASH GET "${SOURCE_LOCK}" sources meshoptimizer archive_sha256)
string(JSON MESHOPT_REF GET "${SOURCE_LOCK}" sources meshoptimizer ref)
if(NOT SF_MESHOPT_SOURCE_DIR)
  set(MESHOPT_CACHE "${CMAKE_BINARY_DIR}/_deps")
  set(SF_MESHOPT_SOURCE_DIR "${MESHOPT_CACHE}/meshoptimizer-${MESHOPT_REF}")
  if(NOT EXISTS "${SF_MESHOPT_SOURCE_DIR}/src/meshoptimizer.h")
    file(MAKE_DIRECTORY "${MESHOPT_CACHE}")
    message(STATUS "Downloading pinned meshoptimizer sources from upstream")
    file(DOWNLOAD "${MESHOPT_URL}" "${MESHOPT_CACHE}/meshoptimizer.tar.gz"
      EXPECTED_HASH "SHA256=${MESHOPT_HASH}" TLS_VERIFY ON SHOW_PROGRESS)
    file(ARCHIVE_EXTRACT INPUT "${MESHOPT_CACHE}/meshoptimizer.tar.gz" DESTINATION "${MESHOPT_CACHE}")
  endif()
endif()
get_filename_component(SF_MESHOPT_SOURCE_DIR "${SF_MESHOPT_SOURCE_DIR}" ABSOLUTE BASE_DIR "${CMAKE_CURRENT_SOURCE_DIR}")

option(SF_VERIFY_SOURCES "Require unmodified release sources" ON)
set(VERIFY_ARGS --meshoptimizer-source "${SF_MESHOPT_SOURCE_DIR}")
if(NOT SF_VERIFY_SOURCES)
  list(APPEND VERIFY_ARGS --allow-modified)
endif()
execute_process(COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/check_sources.py"
  ${VERIFY_ARGS} RESULT_VARIABLE checked)
if(NOT checked EQUAL 0)
  message(FATAL_ERROR "Source verification failed")
endif()
add_custom_target(verify_sources
  COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/check_sources.py" ${VERIFY_ARGS}
  VERBATIM)

set(MESHOPT_EXPORTS
  meshopt_simplify meshopt_simplifyWithAttributes meshopt_simplifyWithUpdate
  meshopt_simplifyPrune meshopt_simplifySloppy meshopt_generateNormals
  meshopt_remesh meshopt_generatePositionRemap meshopt_generateVertexRemap
  meshopt_optimizeVertexCache meshopt_optimizeOverdraw meshopt_optimizeVertexFetchRemap)
file(GLOB MESHOPT_SOURCES CONFIGURE_DEPENDS "${SF_MESHOPT_SOURCE_DIR}/src/*.cpp")
list(FILTER MESHOPT_SOURCES EXCLUDE REGEX "/module\\.cpp$")
add_library(lodgen_meshopt SHARED ${MESHOPT_SOURCES})
set_target_properties(lodgen_meshopt PROPERTIES CXX_STANDARD 11 CXX_STANDARD_REQUIRED YES
  MSVC_RUNTIME_LIBRARY MultiThreadedDLL)
add_library(lodgen_core SHARED
  lodgen_core/lodgen_xatlas.cpp lodgen_core/smart_seams.cpp
  lodgen_core/bff_solve.cpp lodgen_core/remesh_tools.cpp
  third_party/xatlas/source/xatlas/xatlas.cpp)
set_target_properties(lodgen_core PROPERTIES CXX_STANDARD 14 CXX_STANDARD_REQUIRED YES
  CXX_VISIBILITY_PRESET hidden MSVC_RUNTIME_LIBRARY MultiThreaded)
target_include_directories(lodgen_core PRIVATE third_party/xatlas/source/xatlas third_party/eigen)
target_compile_definitions(lodgen_core PRIVATE XA_MULTITHREADED=0)
if(MSVC)
  target_compile_options(lodgen_core PRIVATE /fp:precise)
  foreach(symbol IN LISTS MESHOPT_EXPORTS)
    target_link_options(lodgen_meshopt PRIVATE "/EXPORT:${symbol}")
  endforeach()
else()
  target_compile_options(lodgen_core PRIVATE -ffp-contract=off)
endif()
foreach(lib IN ITEMS lodgen_core lodgen_meshopt)
  add_dependencies(${lib} verify_sources)
  target_compile_definitions(${lib} PRIVATE NDEBUG)
  set_target_properties(${lib} PROPERTIES PREFIX "" POSITION_INDEPENDENT_CODE ON
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/lib/$<CONFIG>"
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/lib/$<CONFIG>")
  if(MSVC)
    target_compile_options(${lib} PRIVATE /O2 /GL /EHsc)
    target_link_options(${lib} PRIVATE /LTCG)
  else()
    target_compile_options(${lib} PRIVATE -O2)
    if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
      target_link_options(${lib} PRIVATE -static-libstdc++ -static-libgcc)
    endif()
  endif()
endforeach()
add_custom_target(native_manifest ALL
  COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/check_sources.py" ${VERIFY_ARGS}
    --record "$<TARGET_FILE_DIR:lodgen_core>"
    --compiler "${CMAKE_CXX_COMPILER_ID} ${CMAKE_CXX_COMPILER_VERSION}"
    --compiler-path "${CMAKE_CXX_COMPILER}" --config "$<CONFIG>"
    --system "${CMAKE_SYSTEM_NAME}" --architecture "${CMAKE_SYSTEM_PROCESSOR}"
    --mac-architectures "${CMAKE_OSX_ARCHITECTURES}" --mac-min "${CMAKE_OSX_DEPLOYMENT_TARGET}"
  DEPENDS lodgen_core lodgen_meshopt VERBATIM)
enable_testing()
add_test(NAME native_smoke COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/tests/smoke.py"
  --lib-dir "$<TARGET_FILE_DIR:lodgen_core>")

add_test(NAME source_guards COMMAND "${CMAKE_COMMAND}" -E env
  "SF_MESHOPT_SOURCE_DIR=${SF_MESHOPT_SOURCE_DIR}"
  "${Python3_EXECUTABLE}" -m unittest discover -s "${CMAKE_CURRENT_SOURCE_DIR}/tests" -p test_checks.py -v)
