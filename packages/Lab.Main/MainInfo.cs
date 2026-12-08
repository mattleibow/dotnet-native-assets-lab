using System.Runtime.InteropServices;

namespace Lab.Main;

public static class MainInfo
{
    public const string LibraryName = "labnative";

    [DllImport(LibraryName, EntryPoint = "lab_native_variant")]
    private static extern IntPtr NativeVariant();

    public static string Variant() => Marshal.PtrToStringAnsi(NativeVariant()) ?? "<null>";
}
