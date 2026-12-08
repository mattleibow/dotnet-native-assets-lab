using System.Runtime.InteropServices;

namespace Lab.Unrelated;

public static class UnrelatedInfo
{
    public const string LibraryName = "labunrelated";

    [DllImport(LibraryName, EntryPoint = "lab_unrelated_variant")]
    private static extern IntPtr NativeVariant();

    public static string Variant() => Marshal.PtrToStringAnsi(NativeVariant()) ?? "<null>";
}
