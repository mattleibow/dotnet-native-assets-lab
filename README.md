# .NET native assets lab

Synthetic NuGet packages and committed scenario projects that record what the **stock** .NET SDK
does with `runtimes/<rid>/native/*` package assets during restore, build, run and publish.

No SkiaSharp source or binaries are included. Packages are packed locally into `artifacts/feed`
and are never published.

Everything that defines an experiment is committed and reviewable: package projects, C sources and
marker files, one app project per scenario, `NuGet.config`, `global.json`, `Directory.Build.*` and
the expected results. `eng/lab.py` only packs, builds, runs and compares. It never creates or edits
anything under `packages/` or `scenarios/`.

## Layout

```
global.json                    SDK pin (10.0.405, rollForward disabled)
NuGet.config                   <clear/>; Lab.* -> artifacts/feed, everything else -> nuget.org v2
packages/                      fixture package projects (version 1.0.0)
  native/lab.h                 shared C helper; the variant string comes from compiler macros
  Lab.Main/                    managed API (P/Invokes labnative); depends on Lab.Native + Lab.Sibling
  Lab.Native/                  regular natives: win-x64/arm64/x86, linux-x64/arm64,
                               linux-musl-x64/arm64, linux-bionic-arm64, osx
  Lab.Native.NoDeps/           same file names and paths, different bytes (linux-x64/arm64, linux-musl-x64)
  Lab.Sibling/                 a second native library that is never overridden (HarfBuzz analogue)
  Lab.Unrelated/               unrelated package (osx-x64 + osx-arm64, win-x64, linux-x64, linux-musl-x64)
  Lab.Native.<rid>/            Track B: one RID's labnative per package (9 packages, same paths as Lab.Native)
  Lab.B.Bare/                  Track B managed API (Lab.B.MainInfo), no native dependency
  Lab.B.RuntimeJson/           Lab.B API + runtime.json: RID -> Lab.Native.<rid>; no RID-less fallback
  Lab.B.Fallback/              same runtime.json, plus a plain dependency on the full Lab.Native
  Lab.B.WinGroup/              <tfm> -> Lab.Native; <tfm>-windows -> Lab.Native.win-x64/x86/arm64 only
  Lab.B.AddsRef/               build/*.props adds a PackageReference (restore-order probe)
scenarios/
  Directory.Build.props        output under artifacts/scenarios/<version>/<name>/; links Shared/*.cs
  Directory.Build.targets      appends effective RID/SelfContained/UseAppHost/paths to obj/lab-effective.txt
  Shared/LabProbe.cs           calls each native, finds the loaded module path, prints LAB-RESULT {json}
  <name>/<name>.csproj         the scenario app; RID properties are written in the project
  <name>/scenario.json         title, commands ({host} = host RID, {cross} = a RID the host can't run), claims
  <name>/expected/<host>.json  committed expected observation per host RID
eng/lab.py                     read-only runner
```

### Real libraries vs markers

When packing, the folder that serves the packing host gets a **real** shared library compiled from
the package's C source (`cc` on Linux/macOS, `cl` on Windows). Every other `runtimes/<rid>/native`
file is a committed text **marker**. A marker only proves selection or copying. A native counts as
loaded only when the probe in the running app reports it.

`artifacts/feed/manifest.json` hashes every package entry. Every native in an output is attributed
to `Package:path (real|marker)` **by SHA-256**, not by file name.

## Scenarios

| scenario | command(s) |
|---|---|
| `build-no-rid` | `dotnet build` |
| `run-no-rid` | `dotnet run` |
| `publish-portable` | `dotnet publish -p:UseAppHost=false` |
| `build-rid-project` | `<RuntimeIdentifier>` = host in the project, `dotnet build` |
| `build-rids-plural` | `<RuntimeIdentifiers>` = host;cross, `dotnet build` |
| `publish-rids-plural` | same, `dotnet publish -p:UseAppHost=false` (one shared output) |
| `publish-rid-host` | `dotnet publish -r <host>` |
| `publish-self-contained` | `dotnet publish -r <host> --self-contained` |
| `publish-rid-each` | `dotnet publish -r <host>` then `-r <cross>` (separate folders) |
| `publish-rid-target` | committed `LabPublishPerRid` target: one inner publish per `RuntimeIdentifiers` entry |
| `publish-cli-override` | project RID = host, `dotnet publish -r <cross>` |
| `build-cross` | `dotnet build -r <cross>` |
| `publish-linux-x64` / `-linux-musl-x64` / `-linux-bionic-arm64` | `dotnet publish -r <rid>` |
| `sequential-stale` | build, portable publish to `pub/`, then `publish -r <host>` to the same `pub/` |
| `exclude-native` | `Lab.Main` with `ExcludeAssets="native"` |
| `nodeps-direct-after` / `-before` | `Lab.Main` and `Lab.Native.NoDeps`, in both reference orders |
| `nodeps-transitive` | app -> `Lib/Lib.csproj` -> `Lab.Main` + `Lab.Native.NoDeps` |
| `build-platform` | `dotnet build -p:PlatformTarget=x64`, `=x86`, `=arm64` (no RID) |
| `build-netfx` | `net48` exe, `dotnet build` and `-p:PlatformTarget=x64` (file check only) |
| `publish-single-file` | `dotnet publish -r <host> --self-contained -p:PublishSingleFile=true` |
| `design-time` | IDE design-time build, then `dotnet build` |
| `incremental-switch` | build, `LabNativeBuildAssets=all`, build, `-r <host>`, run, portable publish |
| `build-all` | `LabNativeBuildAssets=all` (prototype), build then run |
| `optin-publish` / `optin-fallback` | `LabNativeRuntimeIdentifiers` (prototype) on portable publish |
| `projectref-chain` | app -> `ChainMid` -> `ChainLeaf` -> `Lab.Main` + `Lab.Unrelated`; build, run, portable publish, `-r <host>` |
| `test-project` | xUnit project -> `TestedLib` -> packages; `dotnet test` and `dotnet test -r <host>` (the fact runs the probe in the test host) |
| `app-web` | ASP.NET Core minimal API that calls its own `/probe` endpoint; build, run, portable publish, `-r <host>` |
| `app-web-container` | linux-x64 only: `dotnet publish -r linux-x64 -t:PublishContainer` to an image tarball (natives read from its layers, reported as `<layer>` because layer digests change) |
| `app-winforms` | win-x64 only: WinForms app; build, run, `-r win-x64`, `-r win-arm64` |
| `app-android` | Android app, `dotnet build`, `dotnet publish` and `dotnet publish -r android-arm64`; natives read from the `.apk`/`.aab` per ABI. The RID-less publish fails (exit 1, recorded): Release turns on self-contained/trimmed publish, so the SDK defaults `RuntimeIdentifier` to the host RID (`linux-x64`) and restore asks for a `Microsoft.NETCore.App.Runtime.Mono.linux-x64` pack that does not exist. Only when `LAB_ANDROID` is set (CI `android` job) |
| `app-wasm` | Blazor WebAssembly build and publish (record only) |
| `app-wpf` | win-x64 only: WPF app; build, run, `-r win-x64`, `-r win-arm64` |
| `restore-runtimejson` | Track B `Lab.B.RuntimeJson`: build, run, `build -r <host>`, portable publish, `publish -r <cross>` |
| `restore-fallback` | Track B `Lab.B.Fallback`: same steps |
| `restore-wingroup` | Track B `net10.0-windows` console app on `Lab.B.WinGroup` (any OS, `EnableWindowsTargeting`): build, `-r win-x64`, `-r win-arm64` |
| `restore-host-conditioned` | Track B `Lab.B.Bare` + [`Shared/LabHostNative.targets`](scenarios/Shared/LabHostNative.targets) (reference `Lab.Native.<RuntimeIdentifier or SDK RID>`): build, run, `publish -r <cross>`, a lock file restored as if on `<cross>`, `--no-restore` build, `restore --locked-mode`, normal build |
| `restore-first-restore` | `Lab.B.AddsRef`: restore, restore, build; per-step restored packages |
| `restore-runtimejson-android` | Android app on `Lab.B.RuntimeJson`: build, `publish -r android-arm64` |

`scenario.json` can limit a scenario with `"hosts"` (host RIDs) and `"requiresEnv"` (an environment
variable); skipped scenarios are listed as skipped in the report. `"recordRestorePerStep": true` adds
the `Lab.*` packages in `project.assets.json` after every step (restore scenarios only).

Track B scenarios (`restore-*`) compile the probe with `LAB_TRACK_B`, so they probe only `labnative`
through `Lab.B.MainInfo`. They are measured only: no native-set gates. The results are compared with
Track A in [docs/a-vs-b.md](docs/a-vs-b.md).

For every Build/Publish output the runner records the effective properties, the native files with
their provenance, the `runtimes/` folders, the `deps.json` native entries and whether the .NET
runtime is included. Outputs the host can run (RID empty or equal to the host) are launched **from
that folder**: with the apphost and with `dotnet LabApp.dll` (framework-dependent only). The runner
records which file each native was loaded from and its provenance. Cross-RID outputs are marked
`not-runnable` and only file-checked.

Output byte and native-byte sizes and lab package download bytes are recorded under `metrics` but
are not compared, because host-compiled library sizes differ per runner.

## Prototype policy (packages 2.0.0)

`--version 2.0.0` consumes packages that ship `buildTransitive/Lab.NativeAssets.targets`, which
filters the package's own `runtimes/<rid>/native` files after `ResolvePackageAssets`. The full rules
are in [`packages/build/Lab.NativeAssets.targets`](packages/build/Lab.NativeAssets.targets).
`scenario.json` `nativeSets` gate the exact `Package:folder` set per output (or exact `path=Package:folder` entries).

| case | natives kept |
|---|---|
| `RuntimeIdentifier` set (`-r`, project RID) | SDK selection, one variant (no filter) |
| build/run without RID | host RID (`NETCoreSdkRuntimeIdentifier`) and its fallback, on every OS; `PlatformTarget` is ignored |
| `LabNativeBuildAssets=all` | all |
| portable publish | all, or the best folder per RID in `LabNativeRuntimeIdentifiers` |
| .NET Framework | all Windows natives in `x86\`, `x64\`, `arm64\`, from Lab.Native's `buildTransitive/net4` targets (both versions, SkiaSharp-style; `ShouldIncludeNativeLabNative=False` opts out). On Windows the SDK also copies one flattened native for its inferred `win-x86`/`win-x64` RID. The SDK copies `runtimes/<rid>` files only for .NETCoreApp, so the filter does nothing |
| `LabNativeFilter=false` | all (opt out) |

## Run everything

Prerequisites: the SDK in `global.json`, Python 3.9+, and a C compiler (on Windows, run from a
VS developer prompt).

```sh
python3 eng/lab.py packages                      # pack into artifacts/feed + manifest
python3 eng/lab.py run                           # all scenarios, compare with expected/<host>.json
python3 eng/lab.py run build-no-rid nodeps-transitive
```

Results go to `artifacts/results/stock/<host>/`: `report.md`, `observed/<name>.json` and
`logs/<name>/*.binlog|.log`. Any mismatch exits non-zero. A scenario without an expected file for the host is reported as
`no-baseline` and does not fail.
A new or changed baseline is adopted by copying `observed/<name>.json` to
`scenarios/<name>/expected/<host>.json` after review.

## Run one scenario with plain `dotnet`

```sh
# 1. Pack the fixture packages (once, and again after any package change)
dotnet pack packages/Lab.Packages.slnx -c Release -o artifacts/feed
rm -rf artifacts/nuget-packages/lab.*        # drop cached copies of the old 1.0.0 packages

# 2. Run the scenario's commands from scenario.json, e.g. publish-rid-host on Apple silicon
dotnet publish scenarios/publish-rid-host/publish-rid-host.csproj -r osx-arm64

# 3. Run the output from its own folder; the probe prints which native it loaded
artifacts/scenarios/1.0.0/publish-rid-host/bin/Release/net10.0/osx-arm64/publish/LabApp
dotnet artifacts/scenarios/1.0.0/publish-rid-host/bin/Release/net10.0/osx-arm64/publish/LabApp.dll
```

The `LAB-RESULT` line includes the loaded file's path and SHA-256. The runner maps that hash to the
packed nupkg entry (provenance, compared with expected files) and keeps the raw hash under
`metrics` in `observed/<name>.json` and in `report.md`. Raw hashes are not compared, because
host-compiled natives are not byte-reproducible across CI runs.

Use `dotnet run --project scenarios/run-no-rid/run-no-rid.csproj` for the `dotnet run` case.
The app scenarios work the same way, for example `dotnet test scenarios/test-project/test-project.csproj`
(the test prints `LAB-RESULT`), `dotnet run --project scenarios/app-web/app-web.csproj` (add
`-- --serve` to keep the web app running and open `/probe`), or, with the android workload installed,
`dotnet build scenarios/app-android/app-android.csproj` and `unzip -l` on the `.apk` in its `bin` folder.
`NuGet.config` clears inherited sources, disabled sources and source mappings, and sends everything
except `Lab.*` to nuget.org through the v2 endpoint (`https://www.nuget.org/api/v2/`).

## CI

`.github/workflows/desktop-baseline.yml` runs on `ubuntu-latest`, `windows-latest` and
`macos-latest`, plus an Alpine (`linux-musl-x64`) job that packs and runs inside
`mcr.microsoft.com/dotnet/sdk:10.0.405-alpine3.25`, and an `android` job that installs the android
workload and runs `app-android` with `LAB_ANDROID=1`. Each job writes its report to the job summary
and uploads `results-<os>`.

## Next

Package-owned output filtering prototypes (static RID table vs SDK RID tasks), per-RID package
experiments, and Mac Catalyst.
