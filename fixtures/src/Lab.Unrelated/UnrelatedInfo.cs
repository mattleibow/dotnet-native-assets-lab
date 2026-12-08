using System;
using System.Runtime.InteropServices;

namespace Lab.Unrelated;

public static class UnrelatedInfo
{
    [DllImport("labunrelated", EntryPoint = "lab_unrelated_variant")]
    private static extern IntPtr NativeVariant();

    public static string Variant() => Marshal.PtrToStringAnsi(NativeVariant()) ?? "<null>";
}
