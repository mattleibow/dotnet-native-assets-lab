/* Shared by every lab native library. The variant string is built only from compiler-predefined
   macros, so the same committed source produces a host-specific, self-describing binary. */
#if defined(_WIN32)
#  define LAB_EXPORT __declspec(dllexport)
#  define LAB_OS "windows"
#elif defined(__APPLE__)
#  define LAB_EXPORT __attribute__((visibility("default")))
#  define LAB_OS "macos"
#elif defined(__linux__)
#  define LAB_EXPORT __attribute__((visibility("default")))
#  if defined(__GLIBC__)
#    define LAB_OS "linux-glibc"
#  elif defined(__BIONIC__)
#    define LAB_OS "linux-bionic"
#  else
#    define LAB_OS "linux-musl"
#  endif
#else
#  define LAB_EXPORT
#  define LAB_OS "unknown"
#endif

#if defined(__aarch64__) || defined(_M_ARM64)
#  define LAB_ARCH "arm64"
#elif defined(__x86_64__) || defined(_M_X64)
#  define LAB_ARCH "x64"
#elif defined(__i386__) || defined(_M_IX86)
#  define LAB_ARCH "x86"
#else
#  define LAB_ARCH "unknown"
#endif

#define LAB_VARIANT(package) package "|real|built-for-" LAB_OS "-" LAB_ARCH
