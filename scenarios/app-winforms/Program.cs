static class Program
{
    // Initializes WinForms and creates (but never shows) a form, then runs the probe and exits.
    [STAThread]
    static int Main()
    {
        ApplicationConfiguration.Initialize();
        using var form = new Form { Text = "LabApp" };
        return LabProbe.Run(Console.Out);
    }
}
