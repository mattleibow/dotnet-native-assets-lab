using Xunit;

public class NativeTests
{
    // Fails the `dotnet test` step when any lab native does not load inside the test host.
    [Fact]
    public void LabNativesLoad() => Assert.Equal(0, LabProbe.Run(Console.Out));
}
