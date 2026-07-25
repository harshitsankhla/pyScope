cmake_minimum_required(VERSION 3.16)
project(pyscope VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

add_executable(pyscope
  src/main.cpp
  src/process_monitor.cpp
  src/json_merge.cpp
)

target_include_directories(pyscope PRIVATE ${CMAKE_SOURCE_DIR}/include)
