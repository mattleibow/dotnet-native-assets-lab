using System.Runtime.InteropServices;

namespace Lab.Sibling;

public static class SiblingInfo
{
    public const string LibraryName = "labsibling";

    [DllImport(LibraryName, EntryPoint = "lab_sibling_variant")]
    private static extern IntPtr NativeVariant();

    public static string Variant() => Marshal.PtrToStringAnsi(NativeVariant()) ?? "<null>";
}
