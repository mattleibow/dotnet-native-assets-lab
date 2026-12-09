#!/usr/bin/env python3
"""Native-assets SDK lab runner (stdlib only). It never creates or edits anything under packages/ or
scenarios/; it only packs, builds, runs and compares. All output goes to artifacts/.

  python3 eng/lab.py packages                 # dotnet pack packages/ into artifacts/feed + hash manifest
  python3 eng/lab.py run [scenario ...]       # run scenarios, compare with scenarios/<name>/expected/<host>.json
  python3 eng/lab.py all                      # both

Options for run/all:
  --version V   package version to consume (1.0.0 = stock packages, default)

Every build/publish output whose effective RID is empty or equals the SDK host RID is executed from
its own folder (apphost and/or `dotnet LabApp.dll`); other outputs are marked not-runnable and only
file-checked. Native provenance is established by SHA-256 against the packed nupkg contents.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ART = ROOT / "artifacts"
FEED = ART / "feed"
GPF = ART / "nuget-packages"          # globalPackagesFolder from NuGet.config
MANIFEST = FEED / "manifest.json"
SCEN = ROOT / "scenarios"
NATIVE_RE = re.compile(r"^(lib)?lab(native|sibling|unrelated)\.(dll|so|dylib)$")
LIBS = ["labnative", "labsibling", "labunrelated"]
DEFAULT_VERSION = "1.0.0"


def log(msg: str) -> None:
    print(f"[lab] {msg}", flush=True)


def dotnet_env() -> dict:
    env = dict(os.environ)
    # VS dev prompts (msvc-dev-cmd) export Platform=x64, which MSBuild reads as a global property and
    # turns into PlatformTarget=x64 for every RID. Real users building from a plain shell don't have it.
    for k in list(env):
        if k.lower() == "platform":
            del env[k]
    env.update(DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1", DOTNET_SKIP_FIRST_TIME_EXPERIENCE="1",
               MSBUILDDISABLENODEREUSE="1")
    return env


def run(cmd, cwd=ROOT, log_file: Path | None = None, timeout=900):
    p = subprocess.run(cmd, cwd=cwd, env=dotnet_env(), capture_output=True, text=True, timeout=timeout)
    if log_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(f"$ {' '.join(map(str, cmd))}\n(cwd {cwd})\nexit {p.returncode}\n\n{p.stdout}\n{p.stderr}")
    return p


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rel(p: Path) -> str:
    try:
        return p.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return p.as_posix()


# ----------------------------------------------------------------------------- packages

def cmd_packages() -> int:
    for d in (FEED, ART / "packages"):
        shutil.rmtree(d, ignore_errors=True)
    for d in GPF.glob("lab.*"):
        shutil.rmtree(d, ignore_errors=True)
    FEED.mkdir(parents=True, exist_ok=True)
    # 1.0.0 = stock packages (no MSBuild logic); 2.0.0 = same payload plus the buildTransitive prototype.
    for ver, extra in (("1.0.0", []), ("2.0.0", ["-p:LabNativeAssetsPolicy=true"])):
        p = run(["dotnet", "pack", "packages/Lab.Packages.slnx", "-c", "Release", "-o", str(FEED), "-nologo",
                 f"-p:Version={ver}", *extra, f"-bl:{ART / 'logs' / f'pack-{ver}.binlog'}"],
                log_file=ART / "logs" / f"pack-{ver}.log")
        print(p.stdout[-3000:], p.stderr[-2000:])
        if p.returncode != 0:
            log(f"dotnet pack {ver} failed")
            return p.returncode
    manifest = {"files": {}, "packages": {}}
    for nupkg in sorted(FEED.glob("*.nupkg")):
        with zipfile.ZipFile(nupkg) as z:
            nuspec = next(n for n in z.namelist() if n.endswith(".nuspec"))
            m = re.search(r"<id>([^<]+)</id>.*?<version>([^<]+)</version>", z.read(nuspec).decode(), re.S)
            pid, ver = m.group(1), m.group(2)
            manifest["packages"][f"{pid}/{ver}"] = {"bytes": nupkg.stat().st_size, "entries": sorted(z.namelist())}
            for n in z.namelist():
                if n.startswith("runtimes/") and not n.endswith("/"):
                    data = z.read(n)
                    kind = "marker" if data.startswith(b"LAB-MARKER") else "real"
                    manifest["files"].setdefault(hashlib.sha256(data).hexdigest(), []).append(f"{pid}/{ver}:{n} ({kind})")
    MANIFEST.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    log(f"packed {len(manifest['packages'])} packages into {rel(FEED)}")
    return 0


# ----------------------------------------------------------------------------- inspection

def provenance(manifest, digest: str) -> str:
    hits = manifest["files"].get(digest)
    return " | ".join(dict.fromkeys(h.split("/", 1)[0] + ":" + h.split(":", 1)[1] for h in hits)) if hits else f"UNKNOWN sha256={digest[:16]}"


def read_blocks(path: Path):
    if not path.exists():
        return []
    blocks, cur = [], {}
    for line in path.read_text().splitlines():
        if line == "---":
            blocks.append(cur)
            cur = {}
        elif "=" in line:
            k, v = line.split("=", 1)
            cur[k] = v
    return blocks


def deps_natives(folder: Path):
    out = []
    for deps in folder.glob("*.deps.json"):
        data = json.loads(deps.read_text())
        for tfm, libs in data.get("targets", {}).items():
            for lib, info in libs.items():
                if not lib.lower().startswith("lab."):
                    continue
                for a in info.get("native", {}):
                    out.append(f"{lib}: native {a}")
                for a, meta in info.get("runtimeTargets", {}).items():
                    if meta.get("assetType") == "native":
                        out.append(f"{lib}: runtimeTarget {a} (rid={meta.get('rid')})")
    return sorted(set(out))


def archive_natives(f: Path):
    """Lab natives packed inside app archives: Android .apk/.aab (zip) and container image tarballs
    (tar of layer tars). Yields (path inside the archive, bytes)."""
    if f.suffix in (".apk", ".aab"):
        with zipfile.ZipFile(f) as z:
            for n in z.namelist():
                if NATIVE_RE.match(n.rsplit("/", 1)[-1]):
                    yield n, z.read(n)
    elif f.name.endswith((".tar.gz", ".tar")):
        yield from sorted(_tar_natives(f))


def _tar_natives(f: Path):
    # Layer blobs are named by digest, which changes with any app byte; report them as <layer>.
    with tarfile.open(f) as outer:
        for m in outer.getmembers():
            if not m.isfile():
                continue
            if NATIVE_RE.match(m.name.rsplit("/", 1)[-1]):
                yield m.name, outer.extractfile(m).read()
            elif m.name.endswith((".tar", ".tar.gz", ".tgz")) or "/blobs/" in m.name or m.name.endswith("layer.tar"):
                try:
                    with tarfile.open(fileobj=outer.extractfile(m)) as layer:
                        for lm in layer.getmembers():
                            if lm.isfile() and NATIVE_RE.match(lm.name.rsplit("/", 1)[-1]):
                                yield f"<layer>!{lm.name}", layer.extractfile(lm).read()
                except tarfile.TarError:
                    pass  # config/manifest blobs are not layers


def inspect_output(manifest, folder: Path, skip_publish: bool):
    natives, total = [], []
    for f in sorted(folder.rglob("*")):
        if not f.is_file() or (skip_publish and f.relative_to(folder).parts[0] == "publish"):
            continue
        r = f.relative_to(folder).as_posix()
        total.append(f.stat().st_size)
        if NATIVE_RE.match(f.name):
            natives.append((r, f.read_bytes()))
        elif f.suffix in (".apk", ".aab") or f.name.endswith((".tar.gz", ".tar")):
            natives += [(f"{r}!{n}", data) for n, data in archive_natives(f)]
    native_list = [f"{r} <- {provenance(manifest, hashlib.sha256(d).hexdigest())}" for r, d in natives]
    runtimes = sorted({r.split("/")[1] for r, _ in natives if r.startswith("runtimes/")})
    return {
        "natives": native_list,
        "nativeCount": len(natives),
        "runtimesFolders": runtimes,
        "dotnetRuntimeIncluded": (folder / "System.Private.CoreLib.dll").exists(),
        "depsJsonNatives": deps_natives(folder),
    }, {"outputBytes": sum(total), "nativeBytes": sum(len(d) for _, d in natives)}


def parse_result(manifest, stdout: str, hashes: dict | None = None):
    """Raw SHA-256 of each loaded native goes to `hashes` (kept under metrics, which expected-file
    comparison ignores, because host-compiled natives are not byte-reproducible across CI runs)."""
    m = re.search(r"^LAB-RESULT (\{.*\})$", stdout, re.M)
    if not m:
        return None
    data = json.loads(m.group(1))
    libs = {}
    for lib in LIBS:
        e = dict(data.get(lib) or {})
        if e.get("sha256"):
            if hashes is not None:
                hashes[lib] = e["sha256"]
            e["provenance"] = provenance(manifest, e.pop("sha256"))
        e.pop("pathError", None) if e.get("loadedFrom") else None
        libs[lib] = e
    return {"processArchitecture": data.get("processArchitecture"), "runtimeIdentifier": data.get("runtimeIdentifier"), **libs}


def execute(manifest, folder: Path, block, logs: Path, tag: str):
    execs = []
    exe = folder / ("LabApp.exe" if os.name == "nt" else "LabApp")
    if exe.exists():
        execs.append(("apphost", [str(exe)]))
    pt = (block.get("PlatformTarget") or "").lower()
    if block.get("SelfContained") != "true" and pt in ("", "anycpu", HOST_ARCH) and (folder / "LabApp.dll").exists():
        execs.append(("dotnet LabApp.dll", ["dotnet", str(folder / "LabApp.dll")]))
    results, hashes = [], []
    for how, cmd in execs:
        p = run(cmd, cwd=folder, log_file=logs / f"{tag}-{how.split()[0]}.log", timeout=120)
        h = {}
        results.append({"how": how, "exitCode": p.returncode, "result": parse_result(manifest, p.stdout, h)})
        hashes.append({"how": how, "loadedSha256": h})
    return results, hashes


# ----------------------------------------------------------------------------- scenarios

HOST_ARCH = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64", "x86": "x86"}.get(platform.machine().lower(), "")


def host_rid() -> str:
    p = run(["dotnet", "msbuild", "scenarios/build-no-rid/build-no-rid.csproj", "-getProperty:NETCoreSdkRuntimeIdentifier"])
    return p.stdout.strip()


def lab_packages(assets: Path):
    if not assets.exists():
        return None
    return sorted(k for k in json.loads(assets.read_text()).get("libraries", {}) if k.lower().startswith("lab."))


def run_scenario(name: str, host: str, version: str, manifest, out_root: Path):
    sdir = SCEN / name
    spec = json.loads((sdir / "scenario.json").read_text())
    proj = sdir / f"{name}.csproj"
    cross = "linux-x64" if host.startswith("osx") else "osx-arm64"
    art = ART / "scenarios" / version
    for p in sdir.rglob("*.csproj"):
        shutil.rmtree(art / p.stem, ignore_errors=True)
    effective = art / name / "obj" / "lab-effective.txt"
    logs = out_root / "logs" / name
    shutil.rmtree(logs, ignore_errors=True)
    snap = {"scenario": name, "host": host, "packageVersion": version, "steps": []}
    metrics = {"outputs": []}
    seen = 0
    for i, args in enumerate(spec["steps"], 1):
        out = Path(os.path.relpath(art / name / "out", sdir)).as_posix()  # relative to the project, like MSBuild
        args = [a.replace("{host}", host).replace("{cross}", cross).replace("{out}", out) for a in args]
        verb = args[0]
        target = ["--project", rel(proj)] if verb == "run" else [rel(proj)]
        extra = [] if version == DEFAULT_VERSION else [f"-p:LabPackageVersion={version}"]
        cmd = ["dotnet", verb, *target, *args[1:], *extra, f"-bl:{logs / f'step{i}.binlog'}"]
        p = run(cmd, log_file=logs / f"step{i}.log")
        display = " ".join(["dotnet", verb, *target, *args[1:], *extra])
        step = {"command": display.replace(rel(proj), f"scenarios/{name}/{name}.csproj"), "exitCode": p.returncode, "outputs": []}
        if verb == "run":
            h = {}
            step["run"] = {"exitCode": p.returncode, "result": parse_result(manifest, p.stdout, h)}
            metrics.setdefault("runs", []).append({"step": i, "loadedSha256": h})
        blocks = read_blocks(effective)
        for j, b in enumerate(blocks[seen:], 1):
            kind = b.get("target")
            folder = Path(b["PublishDir"] if kind == "Publish" else b["OutDir"])
            rid = b.get("RuntimeIdentifier", "")
            o = {"target": kind, "folder": rel(folder), "RuntimeIdentifier": rid,
                 "RuntimeIdentifiers": b.get("RuntimeIdentifiers", ""), "SelfContained": b.get("SelfContained"),
                 "UseAppHost": b.get("UseAppHost"), "PlatformTarget": b.get("PlatformTarget"), "Configuration": b.get("Configuration")}
            files, m = inspect_output(manifest, folder, kind == "Build") if folder.exists() else ({"missing": True}, {})
            o.update(files)
            m = dict(m)
            pt = (b.get("PlatformTarget") or "").lower()
            arch = host.rsplit("-", 1)[1]
            # x86 on win-x64 runs only through the apphost with an x86 runtime (DOTNET_ROOT_X86).
            arch_ok = pt in ("", "anycpu", arch) or (pt == "x86" and host == "win-x64" and bool(os.environ.get("DOTNET_ROOT_X86")))
            runnable = rid in ("", host) and arch_ok
            if verb == "run":
                o["execution"] = "via dotnet run (see step.run)"
            elif b.get("TargetFrameworkIdentifier") == ".NETFramework":
                o["execution"] = "not-runnable (.NET Framework output; the probe is .NET-only); file check only"
            elif not runnable:
                why = f"target {rid or 'portable'}" if rid not in ("", host) else f"PlatformTarget {pt}"
                o["execution"] = f"not-runnable ({why} on host {host}); file check only"
            elif folder.exists():
                o["executions"], m["executions"] = execute(manifest, folder, b, logs, f"step{i}-{j}")
            step["outputs"].append(o)
            metrics["outputs"].append({"step": i, "target": kind, "rid": rid, "folder": rel(folder),
                                       "nativeCount": o.get("nativeCount"), **m})
        seen = len(blocks)
        if spec.get("recordRestorePerStep"):  # opt-in, so other scenarios' expected files are unchanged
            step["restoredLabPackages"] = lab_packages(art / name / "obj" / "project.assets.json")
        snap["steps"].append(step)
    assets = art / name / "obj" / "project.assets.json"
    if assets.exists():
        lab = lab_packages(assets)
        snap["restoredLabPackages"] = lab
        dl = 0
        for k in lab:
            pid, ver = k.split("/")
            n = GPF / pid.lower() / ver / f"{pid.lower()}.{ver}.nupkg"
            dl += n.stat().st_size if n.exists() else 0
        metrics["labPackageDownloadBytes"] = dl
    snap["metrics"] = metrics
    return spec, snap


def compare(expected_path: Path, observed):
    if not expected_path.exists():
        return "no-baseline", ""
    exp = json.loads(expected_path.read_text())
    strip = lambda d: {k: v for k, v in d.items() if k != "metrics"}
    a = json.dumps(strip(exp), indent=2, sort_keys=True).splitlines()
    b = json.dumps(strip(observed), indent=2, sort_keys=True).splitlines()
    if a == b:
        return "match", ""
    return "MISMATCH", "\n".join(difflib.unified_diff(a, b, "expected", "observed", lineterm=""))


def native_set(o):
    out = set()
    for n in o.get("natives", []):
        prov = n.split(" <- ", 1)[1].split(" | ")[0]
        pkg, path = prov.split(":", 1)
        out.add(f"{pkg}:{path.split('/')[1]}")
    return out


def check_sets(spec, snap, host, version, manifest):
    """Gate: exact native set ("Package:runtimes folder") per output, from scenario.json nativeSets."""
    sets = spec.get("nativeSets", {}).get(version)
    exp_all = None if sets is None else sets.get(host, sets.get("*"))
    if exp_all is None:
        return None, ""
    folders = {}
    for hits in manifest["files"].values():
        for h in hits:
            pkg, path = h.split("/", 1)[0], h.split(":", 1)[1]
            if path.startswith("runtimes/"):
                folders.setdefault(pkg, set()).add(path.split("/")[1])
    outs = [o for st in snap["steps"] for o in st["outputs"]]
    errs = []
    if len(outs) != len(exp_all):
        errs.append(f"expected {len(exp_all)} outputs, observed {len(outs)}")
    for i, (o, exp) in enumerate(zip(outs, exp_all), 1):
        if any("=" in e for e in exp):  # path-level: "output/relative/path=Package:folder"
            want = set(exp)
            got = {n.split(" <- ", 1)[0] + "=" + s for n in o.get("natives", []) for s in native_set({"natives": [n]})}
            if got != want:
                errs.append(f"output {i} ({o['target']} {o['folder']}): missing {sorted(want - got)} extra {sorted(got - want)}")
            continue
        want = set()
        for e in exp:
            pkg, f = e.split(":", 1)
            want |= {f"{pkg}:{x}" for x in folders.get(pkg, ())} if f == "*" else {e}
        got = native_set(o)
        if got != want:
            errs.append(f"output {i} ({o['target']} {o['folder']}): missing {sorted(want - got)} extra {sorted(got - want)}")
    return not errs, "\n".join(errs)


def exec_summary(o, m=None):
    if "executions" not in o:
        return o.get("execution", "")
    parts = []
    hashes = (m or {}).get("executions", [])
    for k, e in enumerate(o["executions"]):
        r = e["result"] or {}
        ln = r.get("labnative", {})
        sha = (hashes[k]["loadedSha256"].get("labnative", "") if k < len(hashes) else "")
        parts.append(f"{e['how']}: exit {e['exitCode']}, labnative {ln.get('status', '?')} "
                     f"{ln.get('loadedFrom', '')} [{ln.get('provenance', ln.get('error', ''))}]"
                     + (f" sha256 `{sha}`" if sha else ""))
    return "<br>".join(parts)


def cmd_run(names, version: str) -> int:
    if not MANIFEST.exists():
        log("missing artifacts/feed/manifest.json; run `python3 eng/lab.py packages` first")
        return 2
    manifest = json.loads(MANIFEST.read_text())
    host = host_rid()
    label = "stock" if version == DEFAULT_VERSION else f"v{version}"
    extra = os.environ.get("LAB_LABEL", "")  # e.g. sdk8: separate results, no expected-file comparison
    if extra:
        label += f"-{extra}"
    out_root = ART / "results" / label / host
    (out_root / "observed").mkdir(parents=True, exist_ok=True)
    names = names or sorted(p.name for p in SCEN.iterdir() if (p / "scenario.json").exists())
    rows, failed = [], 0
    md = [f"# Lab results: host `{host}`, packages {version} ({label})", ""]
    for name in names:
        spec = json.loads((SCEN / name / "scenario.json").read_text())
        # Optional scenario.json filters: "hosts" (host RIDs) and "requiresEnv" (e.g. LAB_ANDROID, set by
        # the job that installs the workload).
        skip = (f"host {host} not in {spec['hosts']}" if "hosts" in spec and host not in spec["hosts"] else
                f"{spec['requiresEnv']} not set" if spec.get("requiresEnv") and not os.environ.get(spec["requiresEnv"]) else "")
        if skip:
            log(f"scenario {name}: skipped ({skip})")
            rows.append((name, f"skipped ({skip})"))
            continue
        log(f"scenario {name}")
        spec, snap = run_scenario(name, host, version, manifest, out_root)
        (out_root / "observed" / f"{name}.json").write_text(json.dumps(snap, indent=2, sort_keys=True) + "\n")
        suffix = ("" if version == DEFAULT_VERSION else f".v{version}") + (f".{extra}" if extra else "")
        status, diff = compare(SCEN / name / "expected" / f"{host}{suffix}.json", snap)
        ok, set_err = check_sets(spec, snap, host, version, manifest)
        xfail = spec.get("knownSetFailures", {}).get(extra)  # declared per LAB_LABEL, e.g. SDK tasks missing on sdk9
        if ok is not None:
            if not ok:
                status, diff = ("SET-XFAIL" if xfail else "SET-FAIL"), set_err + ("\n" + diff if diff else "")
            elif xfail:
                status = "SET-XPASS"
        failed += status in ("MISMATCH", "SET-FAIL", "SET-XPASS")
        log(f"  -> {status}" + ("" if ok is None else f" (native-set gate {'pass' if ok else 'FAIL'})"))
        if diff:
            print(diff)
        rows.append((name, status))
        md += [f"## {name}: {spec['title']} ({status})", ""]
        if ok is not None:
            md += [f"Native-set gate: {'pass' if ok else 'FAIL'}" + (f" (expected failure: {xfail})" if xfail else ""), ""]
        for c in spec.get("claims", []):
            md.append(f"- claim [{c['source']}]: {c['text']}")
        md += ["", "| step | command | exit | output | RID | natives | bytes | runtimes/ | execution |", "|---|---|---|---|---|---|---|---|---|"]
        mi = iter(snap["metrics"]["outputs"])
        for i, st in enumerate(snap["steps"], 1):
            if not st["outputs"]:
                md.append(f"| {i} | `{st['command']}` | {st['exitCode']} | | | | | | |")
            for o in st["outputs"]:
                m = next(mi, {})
                md.append(f"| {i} | `{st['command']}` | {st['exitCode']} | {o['target']} `{o['folder'].split('artifacts/scenarios/')[-1]}` | "
                          f"{o['RuntimeIdentifier'] or '(none)'} | {o.get('nativeCount')} | {m.get('outputBytes')} | "
                          f"{', '.join(o.get('runtimesFolders', []))} | {exec_summary(o, m)} |")
            if "run" in st:
                ln = (st["run"]["result"] or {}).get("labnative", {})
                md.append(f"| {i} | dotnet run | {st['run']['exitCode']} | | | | | | labnative {ln.get('status')} {ln.get('loadedFrom', '')} [{ln.get('provenance', ln.get('error', ''))}] |")
        md += ["", f"Restored lab packages: {', '.join(snap.get('restoredLabPackages', []))} "
                   f"({snap['metrics'].get('labPackageDownloadBytes')} bytes of lab nupkgs)", ""]
        if diff:
            md += ["```diff", diff, "```", ""]
    summary = ["", "| scenario | result |", "|---|---|", *[f"| {n} | {s} |" for n, s in rows], ""]
    md[2:2] = summary
    (out_root / "report.md").write_text("\n".join(md) + "\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(f"## {host} ({label})\n" + "\n".join(summary) + "\n")
    log(f"report: {rel(out_root / 'report.md')}; {failed} mismatch(es); "
        f"{sum(s == 'no-baseline' for _, s in rows)} without expected results")
    return 1 if failed else 0


def main(argv) -> int:
    if not argv:
        print(__doc__)
        return 2
    version = DEFAULT_VERSION
    if "--version" in argv:
        i = argv.index("--version")
        version = argv[i + 1]
        del argv[i:i + 2]
    cmd, rest = argv[0], argv[1:]
    if cmd == "packages":
        return cmd_packages()
    if cmd == "run":
        return cmd_run(rest, version)
    if cmd == "all":
        return cmd_packages() or cmd_run(rest, version)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
