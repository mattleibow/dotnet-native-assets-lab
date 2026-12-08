#!/usr/bin/env python3
"""Native-assets SDK lab harness (stdlib only).

  python eng/lab.py packages          # build host native libs + fixture nupkgs into artifacts/feed
  python eng/lab.py run [case ...]    # run scenarios, write artifacts/results/<host>/report.{json,md}
  python eng/lab.py all               # both

Every case runs in its own copy of fixtures/app under artifacts/work/<case>. The stock SDK is used;
nothing in this harness changes asset-selection policy. Expectations encode *previously observed*
or *hypothesised* stock behaviour and are labelled as such; a mismatch fails the run visibly.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import zipfile
from xml.sax.saxutils import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "fixtures"
ART = ROOT / "artifacts"
FEED = ART / "feed"
STAGE = ART / "stage"
SHARED_CACHE = ART / "nuget-packages"
WORK = ART / "work"
MANIFEST = ART / "package-manifest.json"
VERSION = "1.0.0"
NUGET_V2 = "https://www.nuget.org/api/v2/"

# RID folders shipped by each fixture package. Lab.Native.Runtime deliberately ships only the
# portable "osx" folder (no osx-arm64/osx-x64) so macOS hosts exercise RID fallback.
NATIVE_RIDS = ["win-x64", "win-arm64", "linux-x64", "linux-arm64", "linux-musl-x64", "osx"]
UNRELATED_RIDS = ["win-x64", "linux-x64", "osx-x64", "osx-arm64"]

PACKAGES = {
    "Lab.Native.Runtime": {"lib": "labnative", "func": "lab_native_variant", "rids": NATIVE_RIDS,
                           "desc": "Regular native payload for Lab.Native.Core."},
    "Lab.Native.Runtime.Alternate": {"lib": "labnative", "func": "lab_native_variant", "rids": NATIVE_RIDS,
                                     "desc": "Alternate build with the SAME runtimes/<rid>/native paths."},
    "Lab.Unrelated": {"lib": "labunrelated", "func": "lab_unrelated_variant", "rids": UNRELATED_RIDS,
                      "desc": "Unrelated managed+native package (noninterference control).",
                      "managed": "Lab.Unrelated"},
    "Lab.Native.Core": {"managed": "Lab.Native.Core", "deps": ["Lab.Native.Runtime"],
                        "desc": "Managed core that P/Invokes labnative; depends on Lab.Native.Runtime."},
}
LAB_IDS = set(PACKAGES)


# ----------------------------------------------------------------------------- helpers

def log(msg: str) -> None:
    print(f"[lab] {msg}", flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def native_file_name(lib: str, rid: str) -> str:
    if rid.startswith("win"):
        return f"{lib}.dll"
    if rid.startswith("osx"):
        return f"lib{lib}.dylib"
    return f"lib{lib}.so"


def dotnet_env(cache: Path) -> dict:
    # MSVC dev shells export Platform=x64, which MSBuild reads as a global property and
    # turns into PlatformTarget=x64 (NETSDK1032 for arm64 RIDs). Keep it out of dotnet.
    env = {k: v for k, v in os.environ.items() if k.lower() != "platform"}
    env.update({
        "NUGET_PACKAGES": str(cache),
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_NOLOGO": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
        "MSBUILDDISABLENODEREUSE": "1",
    })
    return env


def run_cmd(args: list[str], cwd: Path, env: dict, log_file: Path | None = None) -> tuple[int, str, float]:
    start = time.time()
    p = subprocess.run(args, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, encoding="utf-8", errors="replace")
    elapsed = time.time() - start
    if log_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(f"$ {' '.join(args)}\n(cwd={cwd})\nexit={p.returncode}\n\n{p.stdout}", encoding="utf-8")
    return p.returncode, p.stdout, elapsed


def host_info() -> dict:
    code, out, _ = run_cmd(["dotnet", "--info"], ROOT, dotnet_env(SHARED_CACHE))
    m = re.search(r"^\s*RID:\s*(\S+)", out, re.M)
    v = re.search(r"^\s*Version:\s*(\S+)", out, re.M)
    if code != 0 or not m:
        sys.exit(f"dotnet --info failed or reported no RID:\n{out}")
    rid = m.group(1)
    return {
        "hostRid": rid,
        "sdkVersion": v.group(1) if v else "?",
        "os": f"{platform.system()} {platform.release()}",
        "pythonMachine": platform.machine(),
        "runnerOs": os.environ.get("RUNNER_OS", ""),
        "runnerArch": os.environ.get("RUNNER_ARCH", ""),
        "imageOs": os.environ.get("ImageOS", ""),
    }


def package_rid_for(package: str, rid: str) -> str | None:
    """The runtimes/<rid> folder of `package` expected to serve `rid` (simple portable fallback)."""
    rids = PACKAGES[package]["rids"]
    if rid in rids:
        return rid
    portable = rid.split("-")[0]
    if rid.startswith("linux-musl"):
        portable = "linux-musl"
    return portable if portable in rids else None


def cross_rid(host_rid: str) -> str:
    """A representative non-host target: osx-arm64 (exercises osx fallback) unless we are on macOS."""
    return "linux-x64" if host_rid.startswith("osx") else "osx-arm64"


# ----------------------------------------------------------------------------- packages

def compile_native(lib: str, func: str, variant: str, out: Path, tmp: Path) -> None:
    """Generates a one-function C file returning `variant` and compiles it as a host shared library."""
    tmp.mkdir(parents=True, exist_ok=True)
    src = tmp / f"{lib}_{abs(hash(variant)) % 10**8}.c"
    src.write_text(
        "#if defined(_WIN32)\n#define LAB_EXPORT __declspec(dllexport)\n#else\n"
        "#define LAB_EXPORT __attribute__((visibility(\"default\")))\n#endif\n"
        f"LAB_EXPORT const char* {func}(void) {{ return \"{variant}\"; }}\n", encoding="utf-8")
    out.parent.mkdir(parents=True, exist_ok=True)
    system = platform.system()
    candidates: list[list[str]]
    if system == "Windows":
        candidates = [
            ["cl", "/nologo", "/LD", str(src), f"/Fe:{out}", f"/Fo:{tmp}\\"],
            ["clang", "-shared", "-O2", "-o", str(out), str(src)],
            ["gcc", "-shared", "-O2", "-o", str(out), str(src)],
        ]
    elif system == "Darwin":
        candidates = [["cc", "-dynamiclib", "-O2", "-o", str(out), str(src)]]
    else:
        candidates = [["cc", "-shared", "-fPIC", "-O2", "-o", str(out), str(src)]]
    errors = []
    for cmd in candidates:
        if not shutil.which(cmd[0]):
            errors.append(f"{cmd[0]}: not found")
            continue
        p = subprocess.run(cmd, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if p.returncode == 0 and out.exists():
            return
        errors.append(f"{' '.join(cmd)} -> {p.returncode}\n{p.stdout}")
    sys.exit("Could not compile host native library:\n" + "\n".join(errors))


def build_packages() -> None:
    info = host_info()
    host = info["hostRid"]
    log(f"building fixture packages on {host} with SDK {info['sdkVersion']}")
    for d in (FEED, STAGE, SHARED_CACHE):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
    env = dotnet_env(SHARED_CACHE)
    nuget_config = write_nuget_config(STAGE, include_feed=False)

    managed = {}
    for name in ("Lab.Native.Core", "Lab.Unrelated"):
        out = STAGE / "managed" / name
        code, text, _ = run_cmd(["dotnet", "build", str(FIX / "src" / name / f"{name}.csproj"), "-c", "Release",
                                 "-o", str(out), f"-p:RestoreConfigFile={nuget_config}", "-nologo"], ROOT, env)
        if code != 0:
            sys.exit(f"managed build of {name} failed:\n{text}")
        managed[name] = out / f"{name}.dll"

    real = {}
    for pkg, meta in PACKAGES.items():
        stage = STAGE / pkg
        files = []  # (package-relative path, source file)
        if "managed" in meta:
            files.append((f"lib/net10.0/{meta['managed']}.dll", managed[meta["managed"]]))
        host_folder = package_rid_for(pkg, host) if "rids" in meta else None
        for rid in meta.get("rids", []):
            rel = f"runtimes/{rid}/native/{native_file_name(meta['lib'], rid)}"
            dest = stage / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if rid == host_folder:
                variant = f"{pkg}|{rid}|real|built-on-{host}"
                compile_native(meta["lib"], meta["func"], variant, dest, STAGE / "native-obj" / pkg)
                real[f"{pkg}/{rel}"] = variant
            else:
                dest.write_text(f"LAB-MARKER package={pkg} path={rel} (not a loadable binary)\n", encoding="utf-8")
            files.append((rel, None))
        if "rids" in meta and host_folder is None:
            sys.exit(f"host RID {host} has no runtimes folder in {pkg}; extend the fixture RID list")
        for rel, src in files:
            if src is not None:
                dest = stage / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
        deps = "".join(f'<dependency id="{d}" version="{VERSION}" />' for d in meta.get("deps", []))
        file_list = "".join(f'<file src="{rel}" target="{rel}" />' for rel, _ in files)
        nuspec = stage / f"{pkg}.nuspec"
        nuspec.write_text(f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://schemas.microsoft.com/packaging/2013/05/nuspec.xsd">
  <metadata>
    <id>{pkg}</id>
    <version>{VERSION}</version>
    <authors>dotnet-native-assets-lab</authors>
    <description>{escape(meta['desc'])} Synthetic lab fixture; not for distribution.</description>
    <dependencies><group targetFramework="net10.0">{deps}</group></dependencies>
  </metadata>
  <files>{file_list}</files>
</package>
""", encoding="utf-8")
        code, text, _ = run_cmd(["dotnet", "pack", str(FIX / "pack" / "Pack.csproj"), "-o", str(FEED), "-nologo",
                                 f"-p:NuspecFile={nuspec}", f"-p:NuspecBasePath={stage}",
                                 f"-p:RestoreConfigFile={nuget_config}"], ROOT, env)
        if code != 0:
            sys.exit(f"pack of {pkg} failed:\n{text}")

    # Provenance manifest: hash every entry of every produced nupkg.
    manifest = {"hostRid": host, "sdkVersion": info["sdkVersion"], "realVariants": real, "byHash": {}, "packages": {}}
    for nupkg in sorted(FEED.glob("*.nupkg")):
        pkg = nupkg.name[: -len(f".{VERSION}.nupkg")]
        entries = []
        with zipfile.ZipFile(nupkg) as z:
            for e in z.infolist():
                if not (e.filename.startswith("runtimes/") or e.filename.startswith("lib/")):
                    continue
                data = z.read(e)
                digest = hashlib.sha256(data).hexdigest()
                kind = "managed" if e.filename.startswith("lib/") else (
                    "marker" if data.startswith(b"LAB-MARKER") else "real-native")
                rec = {"package": pkg, "path": e.filename, "kind": kind, "size": len(data)}
                entries.append(rec)
                manifest["byHash"].setdefault(digest, []).append(rec)
        manifest["packages"][pkg] = {"nupkgSha256": sha256(nupkg), "entries": entries}
    MANIFEST.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    log(f"wrote {len(manifest['packages'])} packages to {FEED} and {MANIFEST.name}")


def write_nuget_config(directory: Path, include_feed: bool = True) -> Path:
    """Self-contained config: ignores machine/user sources, mappings and disabled-source lists."""
    feed = f'<add key="lab" value="{FEED}" />' if include_feed else ""
    mapping = ('<packageSource key="lab"><package pattern="Lab.*" /></packageSource>' if include_feed else "")
    path = directory / "NuGet.config"
    path.write_text(f"""<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <packageSources>
    <clear />
    {feed}
    <add key="nuget.org" value="{NUGET_V2}" protocolVersion="2" />
  </packageSources>
  <disabledPackageSources><clear /></disabledPackageSources>
  <packageSourceMapping>
    <clear />
    {mapping}
    <packageSource key="nuget.org"><package pattern="*" /></packageSource>
  </packageSourceMapping>
</configuration>
""", encoding="utf-8")
    return path


# ----------------------------------------------------------------------------- inspection

class Ctx:
    def __init__(self, info: dict, manifest: dict):
        self.info = info
        self.host = info["hostRid"]
        self.cross = cross_rid(self.host)
        self.manifest = manifest


NATIVE_NAME = re.compile(r"^(lib)?lab(native|unrelated)\.(so|dylib|dll)$")
RUNTIME_MARKERS = ("coreclr.dll", "libcoreclr.so", "libcoreclr.dylib")


def inventory(ctx: Ctx, directory: Path) -> dict:
    if not directory.is_dir():
        return {"exists": False}
    natives, unknown, total, count = [], [], 0, 0
    has_runtime = False
    rid_folders = sorted(p.name for p in (directory / "runtimes").iterdir()) if (directory / "runtimes").is_dir() else []
    for f in sorted(directory.rglob("*")):
        if not f.is_file():
            continue
        count += 1
        total += f.stat().st_size
        rel = f.relative_to(directory).as_posix()
        if f.name in RUNTIME_MARKERS:
            has_runtime = True
        if NATIVE_NAME.match(f.name):
            digest = sha256(f)
            prov = ctx.manifest["byHash"].get(digest)
            rec = {"path": rel, "sha256": digest, "size": f.stat().st_size}
            if prov:
                rec.update({"package": prov[0]["package"], "packagePath": prov[0]["path"], "kind": prov[0]["kind"]})
                if len(prov) > 1:
                    rec["alsoIn"] = [p["package"] + ":" + p["path"] for p in prov[1:]]
                natives.append(rec)
            else:
                unknown.append(rec)
    deps = {}
    for dj in directory.glob("*.deps.json"):
        deps = summarize_deps(dj)
    return {
        "exists": True, "dir": str(directory), "fileCount": count, "totalBytes": total,
        "nativeBytes": sum(n["size"] for n in natives + unknown), "natives": natives,
        "unprovenancedNatives": unknown, "runtimesFolders": rid_folders,
        "containsDotnetRuntime": has_runtime, "subdirs": sorted(p.name for p in directory.iterdir() if p.is_dir()),
        "deps": deps,
    }


def summarize_deps(path: Path) -> dict:
    d = json.loads(path.read_text(encoding="utf-8-sig"))
    target_name = d.get("runtimeTarget", {}).get("name", "")
    entries = []
    for lib, val in d.get("targets", {}).get(target_name, {}).items():
        if lib.split("/")[0] not in LAB_IDS:
            continue
        for p in val.get("native", {}):
            entries.append({"library": lib, "asset": p, "kind": "native"})
        for p, meta in val.get("runtimeTargets", {}).items():
            entries.append({"library": lib, "asset": p, "kind": meta.get("assetType"), "rid": meta.get("rid")})
    return {"file": path.name, "runtimeTarget": target_name, "labNativeAssets": entries}


def summarize_assets(project_dir: Path) -> dict:
    path = project_dir / "obj" / "project.assets.json"
    if not path.exists():
        return {}
    d = json.loads(path.read_text(encoding="utf-8-sig"))
    targets = {}
    for tname, libs in d.get("targets", {}).items():
        lab = {}
        for lib, val in libs.items():
            if lib.split("/")[0] in LAB_IDS:
                lab[lib] = {"native": sorted(val.get("native", {})),
                            "runtimeTargets": sorted(val.get("runtimeTargets", {}))}
        targets[tname] = lab
    return {"targets": targets, "libraries": sorted(d.get("libraries", {}))}


def cache_listing(cache: Path) -> list[str]:
    if not cache.is_dir():
        return []
    return sorted(f"{p.name}/{v.name}" for p in cache.iterdir() if p.is_dir() for v in p.iterdir() if v.is_dir())


def read_effective(project_dir: Path) -> list[dict]:
    f = project_dir / "lab-effective.txt"
    if not f.exists():
        return []
    blocks, cur = [], {}
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line == "---":
            blocks.append(cur)
            cur = {}
        elif "=" in line:
            k, v = line.split("=", 1)
            cur[k] = v
    f.unlink()
    return blocks


# ----------------------------------------------------------------------------- scenarios
#
# A case = optional project settings (Lab.Scenario.props), an ordered list of steps, and expectations.
# Step kinds:  ("dotnet", label, args, inspect)  inspect in {"OutDir","PublishDir",None}
#              ("exec",   label, from_step_label, how)  run the app produced by an earlier step
# Expectations are (source, description, predicate(case_result) -> bool). source is one of
#   "prior-confirmed"  behaviour previously observed on SDK 10.0.401 by the requester
#   "lab-hypothesis"   expected stock behaviour not yet confirmed by prior evidence
# Cases with no expectations are "observe-only" and are reported without pass/fail judgement.

def cases(ctx: Ctx) -> list[dict]:
    H, F = ctx.host, ctx.cross
    all_native = {f"runtimes/{r}/native/{native_file_name('labnative', r)}" for r in NATIVE_RIDS}
    all_unrel = {f"runtimes/{r}/native/{native_file_name('labunrelated', r)}" for r in UNRELATED_RIDS}

    def pkg_paths(step, pkg):
        return {n["packagePath"] for n in step["inventory"].get("natives", []) if n["package"] == pkg}

    def only(step, pkg, rid):
        folder = package_rid_for(pkg, rid)
        want = f"runtimes/{folder}/native/{native_file_name(PACKAGES[pkg]['lib'], rid)}"
        ns = [n for n in step["inventory"].get("natives", []) if n["package"] == pkg]
        return len(ns) == 1 and ns[0]["packagePath"] == want and "/" not in ns[0]["path"]

    def all_variants(step):
        return pkg_paths(step, "Lab.Native.Runtime") == all_native and pkg_paths(step, "Lab.Unrelated") == all_unrel

    def ran_host(step):
        r = step.get("probe") or {}
        want = package_rid_for("Lab.Native.Runtime", H)
        return (step["exitCode"] == 0 and r.get("labnativeStatus") == "loaded"
                and r.get("labnative", "").startswith(f"Lab.Native.Runtime|{want}|real")
                and r.get("labunrelatedStatus") == "loaded")

    def eff(step, key):
        return (step.get("effective") or {}).get(key, "")

    S = lambda c, i: c["steps"][i]  # noqa: E731
    PC, HY = "prior-confirmed", "lab-hypothesis"
    return [
        {"id": "build-no-rid", "title": "dotnet build, no RID",
         "steps": [("dotnet", "build", ["build"], "OutDir")],
         "expect": [(PC, "copies every resolved native variant (runtimes/<rid>/native/*)", lambda c: all_variants(S(c, 0))),
                    (HY, "effective RuntimeIdentifier is empty", lambda c: eff(S(c, 0), "RuntimeIdentifier") == "")]},
        {"id": "run-no-rid", "title": "dotnet run, no RID (genuine host load)",
         "steps": [("dotnet", "run", ["run"], "OutDir")],
         "expect": [(HY, "host resolves its runtimes/<host>/native lib from the portable layout and the call succeeds",
                     lambda c: ran_host(S(c, 0))),
                    (PC, "output still contains every variant", lambda c: all_variants(S(c, 0)))]},
        {"id": "publish-portable", "title": "dotnet publish, no RID, UseAppHost=false",
         "steps": [("dotnet", "publish", ["publish", "-p:UseAppHost=false"], "PublishDir"),
                   ("exec", "run-published", "publish", "dll")],
         "expect": [(PC, "portable publish keeps every variant", lambda c: all_variants(S(c, 0))),
                    (HY, "framework-dependent: no .NET runtime in output", lambda c: not S(c, 0)["inventory"]["containsDotnetRuntime"]),
                    (HY, "`dotnet app.dll` loads the host lib", lambda c: ran_host(S(c, 1)))]},
        {"id": "build-rid-project", "title": f"<RuntimeIdentifier>{H}</RuntimeIdentifier> in project, dotnet build",
         "props": {"RuntimeIdentifier": H},
         "steps": [("dotnet", "build", ["build"], "OutDir"), ("exec", "run-apphost", "build", "apphost")],
         "expect": [(PC, "singular RID selects exactly one labnative (flattened to output root)",
                     lambda c: only(S(c, 0), "Lab.Native.Runtime", H) and only(S(c, 0), "Lab.Unrelated", H)),
                    (HY, "apphost run loads the host lib", lambda c: ran_host(S(c, 1)))]},
        {"id": "build-rids-plural", "title": f"<RuntimeIdentifiers>{H};{F}</RuntimeIdentifiers>, dotnet build",
         "props": {"RuntimeIdentifiers": f"{H};{F}"},
         "steps": [("dotnet", "build", ["build"], "OutDir"), ("exec", "run-dll", "build", "dll")],
         "expect": [(PC, "plural RuntimeIdentifiers alone still copies every variant", lambda c: all_variants(S(c, 0))),
                    (HY, "effective RuntimeIdentifier stays empty", lambda c: eff(S(c, 0), "RuntimeIdentifier") == ""),
                    (HY, "host run loads the host lib", lambda c: ran_host(S(c, 1)))]},
        {"id": "publish-rids-plural", "title": f"<RuntimeIdentifiers>{H};{F}</RuntimeIdentifiers>, dotnet publish UseAppHost=false",
         "props": {"RuntimeIdentifiers": f"{H};{F}"},
         "steps": [("dotnet", "publish", ["publish", "-p:UseAppHost=false"], "PublishDir")],
         "expect": [(HY, "publish does NOT fan out per RID: one portable output with every variant, no per-RID folders",
                     lambda c: all_variants(S(c, 0)) and H not in S(c, 0)["inventory"]["subdirs"]
                     and F not in S(c, 0)["inventory"]["subdirs"])]},
        {"id": "publish-rid-host", "title": f"dotnet publish -r {H} (framework-dependent)",
         "steps": [("dotnet", "publish", ["publish", "-r", H], "PublishDir"), ("exec", "run-apphost", "publish", "apphost")],
         "expect": [(PC, "publish -r selects exactly one variant", lambda c: only(S(c, 0), "Lab.Native.Runtime", H)),
                    (HY, "-r alone is framework-dependent (SelfContained=false, no .NET runtime files)",
                     lambda c: eff(S(c, 0), "SelfContained").lower() == "false" and not S(c, 0)["inventory"]["containsDotnetRuntime"]),
                    (HY, "apphost run loads the host lib", lambda c: ran_host(S(c, 1)))]},
        {"id": "publish-self-contained", "title": f"dotnet publish -r {H} --self-contained",
         "steps": [("dotnet", "publish", ["publish", "-r", H, "--self-contained"], "PublishDir"),
                   ("exec", "run-apphost", "publish", "apphost")],
         "expect": [(HY, "self-contained adds the .NET runtime but native selection is unchanged (one variant)",
                     lambda c: S(c, 0)["inventory"]["containsDotnetRuntime"] and only(S(c, 0), "Lab.Native.Runtime", H)),
                    (HY, "apphost run loads the host lib", lambda c: ran_host(S(c, 1)))]},
        {"id": "publish-rid-each", "title": f"separate publish invocations: -r {H} and -r {F}",
         "steps": [("dotnet", "publish-host", ["publish", "-r", H, "-o", "out/host"], "PublishDir"),
                   ("dotnet", "publish-cross", ["publish", "-r", F, "-o", "out/cross"], "PublishDir")],
         "expect": [(HY, "each invocation yields one output with its own single variant (cross output not executed)",
                     lambda c: only(S(c, 0), "Lab.Native.Runtime", H) and only(S(c, 1), "Lab.Native.Runtime", F))]},
        {"id": "publish-cli-override", "title": f"project RID {H}, dotnet publish -r {F}",
         "props": {"RuntimeIdentifier": H},
         "steps": [("dotnet", "publish", ["publish", "-r", F], "PublishDir")],
         "expect": [(HY, f"CLI target wins: effective RID {F}, only the {F} variant (not executed)",
                     lambda c: eff(S(c, 0), "RuntimeIdentifier") == F and only(S(c, 0), "Lab.Native.Runtime", F)
                     and only(S(c, 0), "Lab.Unrelated", F))]},
        {"id": "build-cross", "title": f"dotnet build -r {F} (cross target, not executed)",
         "steps": [("dotnet", "build", ["build", "-r", F], "OutDir")],
         "expect": [(HY, "target RID wins over host: only the target variant",
                     lambda c: only(S(c, 0), "Lab.Native.Runtime", F))]},
        {"id": "sequential-stale", "title": f"same project: build, publish portable -o pub, then publish -r {H} -o pub",
         "steps": [("dotnet", "build", ["build"], "OutDir"),
                   ("dotnet", "publish-portable", ["publish", "-p:UseAppHost=false", "-o", "pub"], "PublishDir"),
                   ("dotnet", "publish-rid", ["publish", "-r", H, "-o", "pub"], "PublishDir")],
         "expect": []},
        {"id": "restore-isolated-default", "title": "isolated NuGet cache: default references",
         "isolatedCache": True,
         "steps": [("dotnet", "build", ["build"], "OutDir")],
         "expect": [(HY, "Lab.Native.Runtime is downloaded", lambda c: any(p.startswith("lab.native.runtime/") for p in c["restoredPackages"]))]},
        {"id": "restore-isolated-exclude-native", "title": "isolated NuGet cache: Lab.Native.Core ExcludeAssets=native",
         "isolatedCache": True, "props": {"LabCoreExcludeAssets": "native"},
         "steps": [("dotnet", "build", ["build"], "OutDir"), ("exec", "run-dll", "build", "dll")],
         "expect": [(PC, "the transitive native package is still downloaded", lambda c: any(p.startswith("lab.native.runtime/") for p in c["restoredPackages"])),
                    (HY, "no Lab.Native.Runtime natives in output", lambda c: not pkg_paths(S(c, 0), "Lab.Native.Runtime")),
                    (HY, "noninterference: Lab.Unrelated natives all present", lambda c: pkg_paths(S(c, 0), "Lab.Unrelated") == all_unrel),
                    (HY, "run: labnative fails to load, labunrelated loads (exit 3)",
                     lambda c: S(c, 1)["exitCode"] == 3 and (S(c, 1).get("probe") or {}).get("labnativeStatus") == "failed"
                     and (S(c, 1).get("probe") or {}).get("labunrelatedStatus") == "loaded")],
         "allowedExit": {"run-dll": 3}},
        {"id": "alternate-same-path", "title": "Lab.Native.Runtime + Lab.Native.Runtime.Alternate (same native paths)",
         "props": {"LabUseAlternate": "true"},
         "steps": [("dotnet", "build", ["build"], "OutDir"), ("exec", "run-dll", "build", "dll"),
                   ("dotnet", "publish-rid", ["publish", "-r", H], "PublishDir"),
                   ("exec", "run-published", "publish-rid", "apphost")],
         "expect": []},
    ]


def write_props(project_dir: Path, props: dict) -> None:
    if not props:
        return
    body = "".join(f"    <{k}>{v}</{k}>\n" for k, v in props.items())
    (project_dir / "Lab.Scenario.props").write_text(
        f"<Project>\n  <PropertyGroup>\n{body}  </PropertyGroup>\n</Project>\n", encoding="utf-8")


def parse_probe(output: str) -> dict | None:
    for line in output.splitlines():
        if line.startswith("LAB-RESULT "):
            return json.loads(line[len("LAB-RESULT "):])
    return None


def diagnostics(output: str) -> list[str]:
    codes = re.findall(r"\b(?:warning|error) ((?:NETSDK|NU|MSB|CS)\d+)", output)
    return sorted(set(codes))


def run_case(ctx: Ctx, case: dict, results_dir: Path) -> dict:
    cid = case["id"]
    pdir = WORK / cid
    shutil.rmtree(pdir, ignore_errors=True)
    pdir.mkdir(parents=True)
    for f in ("ConsoleApp.csproj", "Program.cs"):
        shutil.copy2(FIX / "app" / f, pdir / f)
    write_props(pdir, case.get("props", {}))
    write_nuget_config(pdir)
    cache = (ART / "isolated-caches" / cid) if case.get("isolatedCache") else SHARED_CACHE
    if case.get("isolatedCache"):
        shutil.rmtree(cache, ignore_errors=True)
    env = dotnet_env(cache)
    logs = results_dir / "logs"
    binlogs = results_dir / "binlogs"
    binlogs.mkdir(parents=True, exist_ok=True)
    allowed = case.get("allowedExit", {})
    observe_only = not case["expect"]

    result = {"id": cid, "title": case["title"], "props": case.get("props", {}),
              "nugetCache": "isolated" if case.get("isolatedCache") else "shared", "steps": [], "problems": []}
    by_label: dict[str, dict] = {}
    log(f"case {cid}")
    for i, step in enumerate(case["steps"]):
        kind, label = step[0], step[1]
        rec: dict = {"label": label, "kind": kind}
        if kind == "dotnet":
            args, inspect = step[2], step[3]
            cmd = ["dotnet", *args, "ConsoleApp.csproj", "-nologo"] if args[0] != "run" else \
                ["dotnet", "run", "--project", "ConsoleApp.csproj"]
            binlog = binlogs / f"{cid}-{i}-{label}.binlog"
            cmd += [f"-bl:{binlog}"]
            code, out, secs = run_cmd(cmd, pdir, env, logs / f"{cid}-{i}-{label}.log")
            effective = read_effective(pdir)
            want = "Publish" if inspect == "PublishDir" else "Build"
            eff = next((b for b in reversed(effective) if b.get("target") == want), effective[-1] if effective else {})
            rec.update({"command": " ".join(cmd[:1] + [a for a in cmd[1:] if not a.startswith("-bl:")]),
                        "exitCode": code, "seconds": round(secs, 1), "diagnostics": diagnostics(out),
                        "effective": eff, "binlog": binlog.name})
            out_dir = Path(eff[inspect]) if eff.get(inspect) else None
            rec["inventory"] = inventory(ctx, out_dir) if out_dir else {"exists": False}
            if args[0] == "run":
                rec["probe"] = parse_probe(out)
            if code != 0 and allowed.get(label) != code:
                (rec.setdefault("notes", [])).append("command failed; see log")
                if not observe_only:
                    result["problems"].append(f"step {label}: unexpected exit code {code}")
        else:
            src = by_label.get(step[2])
            how = step[3]
            if not src or src.get("exitCode") != 0 or not src["inventory"].get("exists"):
                rec.update({"exitCode": None, "notes": [f"skipped: step {step[2]} did not produce output"]})
                if not observe_only:
                    result["problems"].append(f"step {label}: skipped")
            else:
                d = Path(src["inventory"]["dir"])
                exe = d / ("ConsoleApp.exe" if platform.system() == "Windows" else "ConsoleApp")
                cmd = ["dotnet", str(d / "ConsoleApp.dll")] if how == "dll" else [str(exe)]
                code, out, secs = run_cmd(cmd, d, env, logs / f"{cid}-{i}-{label}.log")
                rec.update({"command": " ".join(cmd), "exitCode": code, "seconds": round(secs, 1),
                            "probe": parse_probe(out)})
                if code != 0 and allowed.get(label) != code and not observe_only:
                    result["problems"].append(f"step {label}: unexpected exit code {code}")
        by_label[label] = rec
        result["steps"].append(rec)

    result["restoreGraph"] = summarize_assets(pdir)
    result["restoredPackages"] = [p for p in cache_listing(cache)] if case.get("isolatedCache") else []
    checks = []
    for source, desc, pred in case["expect"]:
        try:
            ok = bool(pred(result))
            err = None
        except Exception as ex:  # a broken step makes the expectation fail, not the harness
            ok, err = False, f"{type(ex).__name__}: {ex}"
        checks.append({"source": source, "expectation": desc, "observedMatches": ok, **({"error": err} if err else {})})
    result["expectations"] = checks
    result["status"] = ("observe-only" if observe_only and not result["problems"]
                        else "pass" if all(c["observedMatches"] for c in checks) and not result["problems"]
                        else "MISMATCH")
    (results_dir / "cases").mkdir(parents=True, exist_ok=True)
    (results_dir / "cases" / f"{cid}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    log(f"  -> {result['status']}")
    return result


# ----------------------------------------------------------------------------- reporting

def short_natives(inv: dict, pkg: str) -> str:
    if not inv.get("exists"):
        return "(no output)"
    ns = [n for n in inv.get("natives", []) if n["package"] == pkg]
    if not ns:
        return "none"
    parts = []
    for n in ns:
        rid = n["packagePath"].split("/")[1]
        where = "root" if "/" not in n["path"] else n["path"].rsplit("/", 1)[0]
        parts.append(f"{rid}{'*' if n['kind'] == 'real-native' else ''}@{where}")
    return ", ".join(sorted(parts))


def render_markdown(report: dict) -> tuple[str, str]:
    h = report["host"]
    head = [f"## Native-assets lab — {h['hostRid']} (SDK {h['sdkVersion']})", "",
            f"OS `{h['os']}` · runner `{h['runnerOs']}/{h['runnerArch']}` · cross target `{report['crossRid']}` · "
            f"commit `{report.get('commit', '?')}`", "",
            "`*` = real host-built library (genuinely loadable); others are text markers proving selection only. "
            "`@root` = flattened into the output root; otherwise the relative folder.", "",
            "| case | status | step | exit | eff. RID | Lab.Native.Runtime natives | Lab.Unrelated natives | probe |",
            "|---|---|---|---|---|---|---|---|"]
    for c in report["cases"]:
        for s in c["steps"]:
            inv = s.get("inventory", {})
            probe = s.get("probe")
            probe_s = "" if probe is None else (
                f"labnative={probe.get('labnativeStatus')} ({probe.get('labnative', '')[:48]}) "
                f"unrelated={probe.get('labunrelatedStatus')}")
            eff = s.get("effective") or {}
            rid = eff.get("RuntimeIdentifier") or ("(none)" if eff else "")
            if eff.get("RuntimeIdentifiers"):
                rid += f" [RIDs {eff['RuntimeIdentifiers']}]"
            head.append(f"| {c['id']} | {c['status']} | {s['label']} | {s.get('exitCode')} | {rid} | "
                        f"{short_natives(inv, 'Lab.Native.Runtime') if s['kind'] == 'dotnet' else ''} | "
                        f"{short_natives(inv, 'Lab.Unrelated') if s['kind'] == 'dotnet' else ''} | {probe_s} |")
    summary = "\n".join(head)
    mism = [(c, e) for c in report["cases"] for e in c["expectations"] if not e["observedMatches"]]
    if mism or any(c["problems"] for c in report["cases"]):
        summary += "\n\n### Mismatches\n" + "\n".join(
            [f"- **{c['id']}** [{e['source']}] expected: {e['expectation']}" for c, e in mism] +
            [f"- **{c['id']}** {p}" for c in report["cases"] for p in c["problems"]])

    detail = [summary, "", "## Case details", ""]
    for c in report["cases"]:
        detail += [f"### {c['id']} — {c['title']}", "", f"status **{c['status']}** · NuGet cache: {c['nugetCache']}"
                   + (f" · project props: `{json.dumps(c['props'])}`" if c["props"] else ""), ""]
        for e in c["expectations"]:
            detail.append(f"- [{'x' if e['observedMatches'] else ' '}] ({e['source']}) {e['expectation']}"
                          + (f" — error {e['error']}" if e.get("error") else ""))
        if not c["expectations"]:
            detail.append("- observe-only: no baseline expectation encoded; read the observations below.")
        detail.append("")
        for s in c["steps"]:
            detail.append(f"**{s['label']}** `{s.get('command', '')}` → exit {s.get('exitCode')}"
                          + (f" · diagnostics {', '.join(s['diagnostics'])}" if s.get("diagnostics") else "")
                          + (f" · {'; '.join(s['notes'])}" if s.get("notes") else ""))
            eff = s.get("effective")
            if eff:
                detail.append(f"- effective: RID=`{eff.get('RuntimeIdentifier')}` RIDs=`{eff.get('RuntimeIdentifiers')}` "
                              f"SelfContained=`{eff.get('SelfContained')}` UseAppHost=`{eff.get('UseAppHost')}` "
                              f"Configuration=`{eff.get('Configuration')}`")
            inv = s.get("inventory") or {}
            if inv.get("exists"):
                detail.append(f"- output `{Path(inv['dir']).relative_to(WORK).as_posix() if Path(inv['dir']).is_relative_to(WORK) else inv['dir']}`: "
                              f"{inv['fileCount']} files, {inv['totalBytes']} bytes, native bytes {inv['nativeBytes']}, "
                              f".NET runtime included: {inv['containsDotnetRuntime']}, runtimes/: {inv['runtimesFolders'] or '-'}")
                for n in inv["natives"]:
                    detail.append(f"  - `{n['path']}` ← {n['package']}:`{n['packagePath']}` ({n['kind']}, "
                                  f"{n['size']} B, sha256 {n['sha256'][:12]})" + (f" also in {n['alsoIn']}" if n.get("alsoIn") else ""))
                for n in inv["unprovenancedNatives"]:
                    detail.append(f"  - `{n['path']}` UNPROVENANCED sha256 {n['sha256'][:12]}")
                if inv.get("deps"):
                    dd = inv["deps"]
                    detail.append(f"  - deps.json runtimeTarget `{dd['runtimeTarget']}`: " + (", ".join(
                        f"{e['asset']}{' (rid ' + e['rid'] + ')' if e.get('rid') else ''}" for e in dd["labNativeAssets"]
                        if "native" in (e.get("kind") or "")) or "no Lab native entries"))
            if s.get("probe"):
                p = s["probe"]
                detail.append(f"- probe: process RID `{p.get('runtimeIdentifier')}` arch `{p.get('processArchitecture')}`; "
                              f"labnative **{p.get('labnativeStatus')}** `{p.get('labnative')}`; "
                              f"labunrelated **{p.get('labunrelatedStatus')}** `{p.get('labunrelated')}`")
        if c["restoredPackages"]:
            detail.append(f"- isolated cache contents: {', '.join(c['restoredPackages'])}")
        g = c.get("restoreGraph") or {}
        if g.get("targets"):
            detail.append(f"- project.assets.json targets: {', '.join(g['targets'])}")
        detail.append("")
    return summary, "\n".join(detail)


def run_cases(selected: list[str]) -> int:
    if not MANIFEST.exists():
        sys.exit("no package manifest; run `python eng/lab.py packages` first")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    info = host_info()
    if manifest["hostRid"] != info["hostRid"]:
        sys.exit(f"packages were built on {manifest['hostRid']} but host is {info['hostRid']}; rebuild packages")
    ctx = Ctx(info, manifest)
    results_dir = ART / "results" / ctx.host
    shutil.rmtree(results_dir, ignore_errors=True)
    results_dir.mkdir(parents=True)
    all_cases = cases(ctx)
    unknown = set(selected) - {c["id"] for c in all_cases}
    if unknown:
        sys.exit(f"unknown case(s): {', '.join(sorted(unknown))}")
    chosen = [c for c in all_cases if not selected or c["id"] in selected]
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, stdout=subprocess.PIPE, text=True).stdout.strip()
    report = {"host": info, "crossRid": ctx.cross, "commit": os.environ.get("GITHUB_SHA", commit),
              "packages": {k: v["nupkgSha256"] for k, v in manifest["packages"].items()},
              "realVariants": manifest["realVariants"], "cases": [run_case(ctx, c, results_dir) for c in chosen]}
    (results_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    summary, detail = render_markdown(report)
    (results_dir / "report.md").write_text(detail, encoding="utf-8")
    shutil.copy2(MANIFEST, results_dir / "package-manifest.json")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(summary + "\n\nFull per-case details: `report.md` in the results artifact.\n")
    print(summary)
    bad = [c["id"] for c in report["cases"] if c["status"] == "MISMATCH"]
    if bad:
        log(f"MISMATCH in: {', '.join(bad)}")
        return 1
    log("all expectations matched (observe-only cases are reported without judgement)")
    return 0


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not argv or argv[0] not in ("packages", "run", "all"):
        print(__doc__)
        return 2
    if argv[0] in ("packages", "all"):
        build_packages()
    if argv[0] in ("run", "all"):
        return run_cases(argv[1:])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
