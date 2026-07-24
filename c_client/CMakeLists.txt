# CMake для нативного C-клиента (Этап 4). Собирается и под Linux (gcc), и
# под Windows (MSVC) -- версия генератора Visual Studio НЕ хардкодится,
# CMake определяет её сам (`cmake ..`, без -G).
#
# Амальгамированные open62541.c/open62541.h НЕ хранятся в репозитории (см.
# README, раздел "Этап 4: получение amalgamation") -- их нужно положить в
# third_party/open62541/ (или указать свой путь через OPEN62541_AMALGAMATION_DIR).

cmake_minimum_required(VERSION 3.16)
project(teststand_c_client C)

set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "" FORCE)
endif()

set(OPEN62541_AMALGAMATION_DIR "${CMAKE_CURRENT_SOURCE_DIR}/third_party/open62541"
    CACHE PATH "Каталог с амальгамированными open62541.c/open62541.h")

set(OPEN62541_C "${OPEN62541_AMALGAMATION_DIR}/open62541.c")
set(OPEN62541_H "${OPEN62541_AMALGAMATION_DIR}/open62541.h")

if(NOT EXISTS "${OPEN62541_C}" OR NOT EXISTS "${OPEN62541_H}")
    message(FATAL_ERROR
        "Не найдены амальгамированные open62541.c/open62541.h в "
        "${OPEN62541_AMALGAMATION_DIR}.\n"
        "Эти файлы намеренно не хранятся в репозитории -- см. README, "
        "раздел \"Этап 4: получение amalgamation open62541\", как их "
        "получить и куда положить (либо переопределите путь через "
        "-DOPEN62541_AMALGAMATION_DIR=...)."
    )
endif()

# Амальгамация -- сторонний код: не применяем к ней наши флаги предупреждений.
add_library(open62541_amalgamated STATIC "${OPEN62541_C}")
target_include_directories(open62541_amalgamated PUBLIC "${OPEN62541_AMALGAMATION_DIR}")

if(WIN32)
    target_link_libraries(open62541_amalgamated PUBLIC ws2_32 iphlpapi)
    target_compile_definitions(open62541_amalgamated PUBLIC _CRT_SECURE_NO_WARNINGS)
    if(MSVC)
        target_compile_options(open62541_amalgamated PRIVATE /utf-8)
    endif()
endif()

add_executable(teststand_client
    main.c
    csv_writer.c
    value_format.c
)
target_link_libraries(teststand_client PRIVATE open62541_amalgamated)

if(MSVC)
    target_compile_options(teststand_client PRIVATE /W4 /utf-8)
    target_compile_definitions(teststand_client PRIVATE _CRT_SECURE_NO_WARNINGS)
else()
    target_compile_options(teststand_client PRIVATE -Wall -Wextra)
endif()
