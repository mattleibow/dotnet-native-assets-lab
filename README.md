# .NET native assets lab

Synthetic NuGet packages and cross-platform experiments that record what the **stock** .NET SDK
does with `runtimes/<rid>/native/*` package assets during restore, build, run and publish.

No SkiaSharp source code or binaries are included. Fixture packages are built locally on each
machine into `artifacts/feed` and are never published.

The first goal is an observed baseline (stock SDK, no policy changes). Later iterations can try
host-only natives for ordinary build/run, explicit RIDs for deployment, preserved portable
publish, and optional multi-platform portable output, then compare against this baseline.

## Fixture packages (version 1.0.0, built by `eng/lab.py packages`)

| package | contents | purpose |
|---|---|---|
| `Lab.Native.Core` | `lib/net10.0/Lab.Native.Core.dll` (P/Invokes `labnative`), depends on `Lab.Native.Runtime` | managed core with a native dependency |
| `Lab.Native.Runtime` | `runtimes/{win-x64,win-arm64,linux-x64,linux-arm64,linux-musl-x64,osx}/native/(lib)labnative.*` | regular native payload. **Only `osx`** (no `osx-arm64`), so macOS exercises RID fallback |
| `Lab.Native.Runtime.Alternate` | the same native paths with different bytes | alternate same-path provenance (like a "NoDependencies" variant) |
| `Lab.Unrelated` | managed dll + `runtimes/{win-x64,linux-x64,osx-x64,osx-arm64}/native/(lib)labunrelated.*` | unrelated package to prove noninterference of future scoped filters |

On each host, the folder that serves the host RID contains a **real** shared library compiled from
a generated one-line C file (`cc`/`cl`); the exported function returns an identity string such as
`Lab.Native.Runtime|osx|real|built-on-osx-arm64`. Every other RID folder contains a text
**marker** with the same file name. Markers only prove *selection/copying*; they are never
counted as a native load. Load success is shown only by the app's probe output.

`artifacts/package-manifest.json` hashes every nupkg entry. Reports attribute every output native
file to `package:path` **by SHA-256**, not by filename.

## Cases (`eng/lab.py run`)

Each case runs in its own copy of `fixtures/app` (`artifacts/work/<case>`). Project-level settings
are written to `Lab.Scenario.props`. `H` is the host RID and `F` is a cross target (`osx-arm64`, or
`linux-x64` on macOS). Cross outputs are never executed.

| case | what it does |
|---|---|
| `build-no-rid` | `dotnet build` |
| `run-no-rid` | `dotnet run` (genuine host load from the portable layout) |
| `publish-portable` | `dotnet publish -p:UseAppHost=false`, then `dotnet ConsoleApp.dll` |
| `build-rid-project` | `<RuntimeIdentifier>H</RuntimeIdentifier>`, build + run apphost |
| `build-rids-plural` | `<RuntimeIdentifiers>H;F</RuntimeIdentifiers>`, build + run |
| `publish-rids-plural` | same project, `dotnet publish -p:UseAppHost=false` (does publish fan out?) |
| `publish-rid-host` | `dotnet publish -r H` (framework-dependent), run apphost |
| `publish-self-contained` | `dotnet publish -r H --self-contained`, run apphost |
| `publish-rid-each` | separate `publish -r H -o out/host` and `publish -r F -o out/cross` |
| `publish-cli-override` | project RID `H`, `dotnet publish -r F` |
| `build-cross` | `dotnet build -r F` |
| `sequential-stale` | build, `publish -p:UseAppHost=false -o pub`, then `publish -r H -o pub` (stale assets) |
| `restore-isolated-default` | isolated `NUGET_PACKAGES`; records the downloaded package set |
| `restore-isolated-exclude-native` | isolated cache; `Lab.Native.Core` with `ExcludeAssets="native"` |
| `alternate-same-path` | references both `Lab.Native.Runtime` and `.Alternate` |

Expectations are labelled by source:

- **prior-confirmed** - previously observed on SDK 10.0.401 (no RID or plural `RuntimeIdentifiers`
  copies every native variant; singular RID and `publish -r` select one; `ExcludeAssets=native`
  doesn't prevent the transitive download).
- **lab-hypothesis** - stock behavior expected but not previously confirmed.
- **observe-only** cases have no expectation; the report shows what happened.

A mismatch, or an unexpected non-zero exit code, makes the run fail.

## Run locally

Prerequisites: the SDK pinned in `global.json`, Python 3.9+, and a C compiler (`cc` on
Linux/macOS; on Windows `cl` from a VS developer prompt, `clang`, or `gcc`).

```sh
python eng/lab.py packages        # build host natives + fixture nupkgs
python eng/lab.py run             # all cases
python eng/lab.py run build-no-rid publish-rid-host   # selected cases
```

The generated `NuGet.config` files clear inherited sources, disabled sources and source mappings.
`Lab.*` maps to the local feed, and everything else maps to nuget.org through the v2 endpoint
(`https://www.nuget.org/api/v2/`), which is needed for apphost/runtime packs. Most cases share
`artifacts/nuget-packages`, which is recreated whenever packages are rebuilt. Only the
`restore-isolated-*` cases use a clean per-case cache because they measure downloads.

## Outputs

`artifacts/results/<host-rid>/`:

- `report.md` - summary table + per-case details (effective RID/RIDs, SelfContained, UseAppHost,
  exit codes, output file/byte counts, native bytes, every native with provenance + hash, deps.json
  native entries, probe results, restored packages)
- `report.json` and `cases/<case>.json` - machine-readable versions
- `binlogs/*.binlog`, `logs/*.log` - one per command
- `package-manifest.json` - nupkg entry hashes

CI (`.github/workflows/desktop-baseline.yml`) runs on `ubuntu-latest`, `windows-latest` and
`macos-latest`, writes the summary table to the job summary, and uploads `results-<os>` artifacts.

## Deferred

Android, Mac Catalyst and other workload targets, .NET 11 comparisons, and any custom
asset-selection policy or `runtime.json` work are deferred until this baseline is agreed.
