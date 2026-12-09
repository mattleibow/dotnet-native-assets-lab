# Track A vs Track B

- **Track A** changes what gets **copied**: one package carries every RID's native (`Lab.Native`),
  and the 2.0.0 prototype filters the output.
- **Track B** changes what gets **restored**: the natives are split into per-RID packages
  (`Lab.Native.<rid>`), chosen by NuGet `runtime.json`, by a TFM dependency group, or by an
  MSBuild-conditioned `PackageReference`.

Track B is **measured only**: nothing is gated. Every number below comes from the committed
`expected/*.json` files, accepted from run
[48227815292](https://github.com/mattleibow/dotnet-native-assets-lab/actions/runs/48227815292)
on SDK 10.0.405.

Unless noted, the table shows `labnative` only. Results were identical on linux-x64, linux-musl-x64,
osx-arm64 and win-x64; only the RID names change. Native files are small synthetic builds, so the
byte counts show package overhead, not real native sizes.

## Console app, labnative only

| approach | RID-less build + run | `-r <host>` | `-r <cross>` | portable publish | labnative packages restored |
|---|---|---|---|---|---|
| A stock (`Lab.Main` -> `Lab.Native`) | 9 natives, loads | 1, loads | 1 | 9, loads | `Lab.Native` (all RIDs) |
| A 2.0.0 output filter | 1 (host), loads | 1, loads | 1 | 9, loads | `Lab.Native` (same download as stock) |
| B `runtime.json` only (`restore-runtimejson`) | **0, `DllNotFoundException`** (run exit 3) | 1 from `Lab.Native.<host>`, loads | 1 from `Lab.Native.<cross>` | **0, fails** | only `Lab.Native.<rid>` for each RID actually restored |
| B `runtime.json` + full fallback (`restore-fallback`) | 9 (1 with 2.0.0), loads | 1, **`Lab.Native`'s file wins** | 1, `Lab.Native`'s file | 9, loads | `Lab.Native` **and** `Lab.Native.<rid>` |
| B host-conditioned reference (`restore-host-conditioned`) | 1 from `Lab.Native.<SDK RID>`, loads | not measured | 1 from `Lab.Native.<cross>` | not measured (would be host only) | `Lab.Native.<RID or SDK RID>` |

Download sizes on linux-x64 (all `Lab.*` packages restored by the scenario):

| scenario | bytes |
|---|---|
| A `build-no-rid` (Lab.Main, Native, Sibling, Unrelated) | 23140 |
| B `restore-runtimejson` | 5968 |
| B `restore-fallback` | 12358 |
| B `restore-host-conditioned` | 7287 |

## RID-less app models

| scenario | output | result |
|---|---|---|
| `app-winforms`, `app-wpf` (A, win-x64) | stock: 18 natives (every RID of all 3 packages); 2.0.0: 7 (host `labnative` + `labsibling`, plus all 5 `Lab.Unrelated` files, which the filter leaves alone) | loads; no RID needed |
| `restore-wingroup` (B, `net10.0-windows`) | the `-windows` group restores only `Lab.Native.win-x64/x86/arm64`; RID-less build has those 3 | loads on Windows; builds but cannot run elsewhere; `-r win-*` gives 1 each |
| `app-android` (A) | `.apk`: `arm64-v8a` <- `linux-bionic-arm64`, `x86_64` <- `linux-x64`; 4 lab packages | builds; RID-less `publish` fails (exit 1, existing finding) |
| `restore-runtimejson-android` (B) | same ABI mapping from `Lab.Native.linux-bionic-arm64` and `Lab.Native.linux-x64`; 2 per-RID packages | builds and publishes; Android always restores its `RuntimeIdentifiers`, so `runtime.json` works without a fallback |

On Android, `x86_64` receives the glibc `linux-x64` file in both tracks. The fixtures have no
`linux-bionic-x64` asset, so the RID graph falls back to `linux-x64`.

## Findings

1. **`runtime.json` alone breaks RID-less build, run and portable publish.** NuGet expands
   `runtime.json` only for the RIDs in the restore graph. Without a RID, no per-RID package is
   restored and no native is copied, with no warning.
2. **A full fallback package defeats the per-RID split.** With `-r`, both `Lab.Native` and
   `Lab.Native.<rid>` are restored. They ship the same `runtimes/<rid>/native/<file>` path, and
   `Lab.Native`'s file is used, with no conflict warning. The per-RID download is wasted.
3. **TFM groups only help Windows TFMs.** A `net*-windows` group can restore Windows-only packages.
   A plain `net10.0` consumer is unchanged.
4. **Host-conditioned references give the desired build/run output, but make restore
   machine-dependent.**
   - A lock file written on another host fails `restore --locked-mode` with `NU1004`.
   - A `--no-restore` build against that assets file deploys the other host's native. The
     host's stale file stays in the folder but drops out of `deps.json`, so the load fails.
   - The snippet is evaluated in the project body, so it does not see SDK-inferred RIDs (Android
     `RuntimeIdentifiers`, `PublishRuntimeIdentifier`).
5. **A package cannot use its own MSBuild props to choose a download** (`restore-first-restore`).
   NuGet evaluates projects for restore with `ExcludeRestorePackageImports=true`, which disables
   the `nuget.g.props` package imports. The props-added `PackageReference` never enters the graph,
   on the first or any later restore. The build sees the reference, but it is missing from the
   assets file and the build still succeeds, with no warning.

## SDK versions

The sdk-compat jobs run the 2.0.0 packages on SDK 8, 9 and 11 on ubuntu-latest and
windows-latest.

- SDK 9 and 11: every Track B result matches SDK 10.
- SDK 8: the only difference is `dotnet run`, which exits 1. That also happens in Track A
  (`run-no-rid`, `projectref-chain`), so Track B did not cause it.
- The `net8.0` / `net8.0-windows` `Lab.B.WinGroup` packs and restores on SDK 8.

Plural `RuntimeIdentifiers` was not measured for Track B: a `;` list is awkward to pass on the CLI.
