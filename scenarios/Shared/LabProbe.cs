using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text.Json;

// Calls into every lab native library for real, then reports which file the OS actually loaded
// (dladdr / GetModuleFileName on the resolved export) and its SHA-256, so provenance is proven by
// hash rather than by file name. Prints one "LAB-RESULT {json}" line.
public static unsafe class LabProbe
{
    public static int Run(TextWriter output)
    {
        var result = new Dictionary<string, object?>
        {
            ["runtimeIdentifier"] = RuntimeInformation.RuntimeIdentifier,
            ["processArchitecture"] = RuntimeInformation.ProcessArchitecture.ToString(),
            ["frameworkDescription"] = RuntimeInformation.FrameworkDescription,
        };
        var ok = true;
#if LAB_TRACK_B
        // Track B restore experiments: one managed package (Lab.B.*) calling labnative only.
        ok &= Probe(result, Lab.B.MainInfo.LibraryName, typeof(Lab.B.MainInfo).Assembly, "lab_native_variant", Lab.B.MainInfo.Variant);
#else
        ok &= Probe(result, Lab.Main.MainInfo.LibraryName, typeof(Lab.Main.MainInfo).Assembly, "lab_native_variant", Lab.Main.MainInfo.Variant);
        ok &= Probe(result, Lab.Sibling.SiblingInfo.LibraryName, typeof(Lab.Sibling.SiblingInfo).Assembly, "lab_sibling_variant", Lab.Sibling.SiblingInfo.Variant);
        ok &= Probe(result, Lab.Unrelated.UnrelatedInfo.LibraryName, typeof(Lab.Unrelated.UnrelatedInfo).Assembly, "lab_unrelated_variant", Lab.Unrelated.UnrelatedInfo.Variant);
#endif
        output.WriteLine("LAB-RESULT " + JsonSerializer.Serialize(result));
        return ok ? 0 : 3;
    }

    static bool Probe(Dictionary<string, object?> result, string name, Assembly assembly, string export, Func<string> call)
    {
        var entry = new Dictionary<string, string?>();
        result[name] = entry;
        try
        {
            entry["variant"] = call();
            entry["status"] = "loaded";
        }
        catch (Exception ex)
        {
            entry["status"] = "failed";
            entry["error"] = ex.GetType().Name + ": " + ex.Message.Split('\n')[0];
            return false;
        }
        try
        {
            // Same resolution as the DllImport above, so this returns the already-loaded module.
            var handle = NativeLibrary.Load(name, assembly, null);
            var path = ModulePath(handle, NativeLibrary.GetExport(handle, export));
            if (path is not null)
            {
                var full = Path.GetFullPath(path);
                var baseDir = AppContext.BaseDirectory;
                entry["loadedFrom"] = full.StartsWith(baseDir, StringComparison.OrdinalIgnoreCase)
                    ? Path.GetRelativePath(baseDir, full).Replace('\\', '/')
                    : full;
#if NET9_0_OR_GREATER
                entry["sha256"] = Convert.ToHexStringLower(SHA256.HashData(File.ReadAllBytes(full)));
#else
                entry["sha256"] = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(full))).ToLowerInvariant();
#endif
            }
        }
        catch (Exception ex)
        {
            entry["pathError"] = ex.GetType().Name + ": " + ex.Message.Split('\n')[0];
        }
        return true;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct DlInfo { public IntPtr fname, fbase, sname, saddr; }

    static string? ModulePath(IntPtr handle, IntPtr symbol)
    {
        if (OperatingSystem.IsWindows())
        {
            var buffer = new char[32768];
            fixed (char* p = buffer)
            {
                var length = GetModuleFileNameW(handle, p, buffer.Length);
                return length > 0 ? new string(p, 0, length) : null;
            }
        }
        // glibc, musl (libc.musl-<arch>.so.1, reachable through the main program's global scope) and macOS.
        var candidates = new List<IntPtr> { NativeLibrary.GetMainProgramHandle() };
        foreach (var lib in new[] { "libc", "libc.so.6", "libdl.so.2", "/usr/lib/libSystem.dylib",
                     "libc.musl-x86_64.so.1", "libc.musl-aarch64.so.1" })
            if (NativeLibrary.TryLoad(lib, out var h))
                candidates.Add(h);
        foreach (var libc in candidates)
        {
            if (!NativeLibrary.TryGetExport(libc, "dladdr", out var dladdr))
                continue;
            DlInfo info;
            if (((delegate* unmanaged<IntPtr, DlInfo*, int>)dladdr)(symbol, &info) != 0)
                return Marshal.PtrToStringUTF8(info.fname);
        }
        return null;
    }

    [DllImport("kernel32", ExactSpelling = true)]
    static extern int GetModuleFileNameW(IntPtr module, char* filename, int size);
}
