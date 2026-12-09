static class Program
{
    // Creates (but never shows) a WPF window, then runs the probe and exits.
    [STAThread]
    static int Main()
    {
        var window = new System.Windows.Window { Title = "LabApp" };
        return LabProbe.Run(Console.Out);
    }
}
