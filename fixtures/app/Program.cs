using System.Runtime.InteropServices;
using System.Text.Json;

// Prints one JSON object describing the process and the result of genuinely calling into each
// native library. Exit code 0 only when every native call succeeded.
var result = new Dictionary<string, string>
{
    ["runtimeIdentifier"] = RuntimeInformation.RuntimeIdentifier,
    ["osDescription"] = RuntimeInformation.OSDescription,
    ["processArchitecture"] = RuntimeInformation.ProcessArchitecture.ToString(),
    ["frameworkDescription"] = RuntimeInformation.FrameworkDescription,
    ["appContextBase"] = AppContext.BaseDirectory,
    ["nativeSearchDirectories"] = AppContext.GetData("NATIVE_DLL_SEARCH_DIRECTORIES") as string ?? "",
};

var ok = true;
ok &= Probe("labnative", () => Lab.Native.Core.NativeInfo.Variant());
ok &= Probe("labunrelated", () => Lab.Unrelated.UnrelatedInfo.Variant());

Console.WriteLine("LAB-RESULT " + JsonSerializer.Serialize(result));
return ok ? 0 : 3;

bool Probe(string name, Func<string> call)
{
    try
    {
        result[name] = call();
        result[name + "Status"] = "loaded";
        return true;
    }
    catch (Exception ex)
    {
        result[name] = ex.GetType().Name + ": " + ex.Message.Split('\n')[0];
        result[name + "Status"] = "failed";
        return false;
    }
}
