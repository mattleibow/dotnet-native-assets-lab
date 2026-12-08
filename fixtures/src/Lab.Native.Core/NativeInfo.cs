using System;
using System.Runtime.InteropServices;

namespace Lab.Native.Core;

public static class NativeInfo
{
    [DllImport("labnative", EntryPoint = "lab_native_variant")]
    private static extern IntPtr NativeVariant();

    /// <summary>Calls into the native library shipped by Lab.Native.Runtime (or a same-path alternate).</summary>
    public static string Variant() => Marshal.PtrToStringAnsi(NativeVariant()) ?? "<null>";
}
