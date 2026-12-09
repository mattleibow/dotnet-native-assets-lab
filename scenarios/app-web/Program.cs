using Microsoft.AspNetCore.Hosting.Server;
using Microsoft.AspNetCore.Hosting.Server.Features;

// Starts Kestrel on a free loopback port, calls its own /probe endpoint (so the natives load inside a
// request of the running web host), prints the LAB-RESULT line and exits with the probe's exit code.
// Pass --serve to keep it running.
var builder = WebApplication.CreateSlimBuilder(args);
builder.WebHost.UseUrls("http://127.0.0.1:0");
builder.Logging.ClearProviders();
var app = builder.Build();
app.MapGet("/probe", () =>
{
    var output = new StringWriter();
    var code = LabProbe.Run(output);
    return Results.Text($"{code}\n{output}");
});
await app.StartAsync();
if (args.Contains("--serve"))
{
    await app.WaitForShutdownAsync();
    return 0;
}
var address = app.Services.GetRequiredService<IServer>().Features.Get<IServerAddressesFeature>()!.Addresses.First();
using var http = new HttpClient();
var body = await http.GetStringAsync($"{address}/probe");
await app.StopAsync();
var lines = body.Split('\n', 2);
Console.Write(lines[1]);
return int.Parse(lines[0]);
