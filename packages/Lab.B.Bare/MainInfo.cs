using System.Runtime.InteropServices;

namespace Lab.B;

// Track B managed package API. Calls labnative, which comes from whichever native package the
// variant (runtime.json, fallback, TFM group, host-conditioned reference) brings in.
public static class MainInfo
{
    public const string LibraryName = "labnative";

    [DllImport(LibraryName, EntryPoint = "lab_native_variant")]
    private static extern IntPtr NativeVariant();

    public static string Variant() => Marshal.PtrToStringAnsi(NativeVariant()) ?? "<null>";
}
