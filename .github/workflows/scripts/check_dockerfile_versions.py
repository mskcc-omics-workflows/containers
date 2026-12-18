#!/usr/bin/env python3
"""Check that each containers/<name>/<version>/Dockerfile matches its version folder.

Rules (each violation is reported as "<name>/<version>: <kind>: <detail>"):

  layout   every directory containers/<name>/<version>/ must contain a Dockerfile,
           and <version> must look like a version: optional leading "v", dotted
           numbers, optional "-suffix" (e.g. 1.6.4, 1.1, v1.5.2-msk, 1.7.1-imgt3.65.0).
  label    the Dockerfile must set the org.opencontainers.image.version label, and
           its value (after resolving ${VAR} from ARG/ENV defaults) must equal <version>.
  tag      if the Dockerfile pins the image's own subject via ARG/ENV <NAME>_TAG,
           that pin must equal <version>. <NAME> is the folder name upper-cased with
           "-" -> "_"; a trailing "-base" is also accepted, so neoantigen-utils-base
           is checked against NEOANTIGEN_UTILS_TAG. Pins of other tools
           (NEOSV_TAG, MUTALYZER_TAG, ...) are not compared.

A leading "v" is ignored on both sides of a comparison (folder v1.5.2-msk == 1.5.2-msk).

Known legacy violations are listed in dockerfile_version_allowlist.txt as
"<name>/<version> <kind>  # reason". They print as WARN instead of failing. An
allow-list entry that no longer matches a violation is itself an error, so the list
cannot go stale.

Usage: check_dockerfile_versions.py [--root REPO_ROOT] [--allowlist FILE]
Exit status: 0 if no unallowed violations, 1 otherwise.
"""
import argparse
import re
import shlex
import sys
from pathlib import Path

VERSION_LABEL = "org.opencontainers.image.version"
VERSION_DIR_RE = re.compile(r"^v?\d+(\.\d+)*(-[0-9A-Za-z][0-9A-Za-z.\-]*)?$")
VAR_RE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")
SCRIPT_DIR = Path(__file__).resolve().parent


def logical_lines(text):
    """Join backslash continuations and drop comment lines, as Docker does."""
    out, buf = [], ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#"):
            continue
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        buf += line
        if buf.strip():
            out.append(buf.strip())
        buf = ""
    if buf.strip():
        out.append(buf.strip())
    return out


def expand(value, env):
    return VAR_RE.sub(lambda m: env.get(m.group(1), m.group(0)), value)


def parse_pairs(args):
    """Parse 'K=V K2="V 2"' (or legacy 'K V') into a list of (key, value)."""
    tokens = shlex.split(args, posix=True)
    if len(tokens) > 1 and "=" not in tokens[0]:
        return [(tokens[0], " ".join(tokens[1:]))]
    return [tuple(t.split("=", 1)) if "=" in t else (t, None) for t in tokens]


def parse_dockerfile(text):
    """Return (resolved version label or None, {var: resolved value} for ARG/ENV)."""
    env, label, pins = {}, None, {}
    for line in logical_lines(text):
        instr, _, args = line.partition(" ")
        instr = instr.upper()
        if instr not in ("ARG", "ENV", "LABEL"):
            continue
        try:
            pairs = parse_pairs(args)
        except ValueError:
            continue
        for key, val in pairs:
            if instr == "LABEL":
                if key == VERSION_LABEL:
                    label = expand(val or "", env)
            elif val is not None:
                env[key] = expand(val, env)
                pins[key] = env[key]
    return label, pins


def subject_pin_names(name):
    base = name.upper().replace("-", "_")
    names = [base + "_TAG"]
    if base.endswith("_BASE"):
        names.append(base[: -len("_BASE")] + "_TAG")
    return names


def norm(v):
    return v[1:] if v.startswith("v") else v


def check_folder(name, version, folder):
    errs = []
    if not VERSION_DIR_RE.match(version):
        errs.append(("layout", f"version folder '{version}' is not a version-like name"))
    dockerfile = folder / "Dockerfile"
    if not dockerfile.is_file():
        errs.append(("layout", "no Dockerfile in version folder"))
        return errs
    label, pins = parse_dockerfile(dockerfile.read_text())
    if label is None:
        errs.append(("label", f"missing {VERSION_LABEL} label"))
    elif "$" in label:
        errs.append(("label", f"{VERSION_LABEL}={label!r} has an unresolved variable"))
    elif norm(label) != norm(version):
        errs.append(("label", f"{VERSION_LABEL}={label!r} != folder {version!r}"))
    for pin in subject_pin_names(name):
        if pin in pins and norm(pins[pin]) != norm(version):
            errs.append(("tag", f"{pin}={pins[pin]!r} != folder {version!r}"))
    return errs


def load_allowlist(path):
    allowed = set()
    if path is None or not path.exists():
        return allowed
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            folder, kind = line.split()
            allowed.add((folder, kind))
    return allowed


def run(root, allowlist_path):
    containers = root / "containers"
    if not containers.is_dir():
        print(f"ERROR: {containers} not found", file=sys.stderr)
        return 1
    allowed = load_allowlist(allowlist_path)
    used, failures, warnings, checked = set(), [], [], 0
    for name_dir in sorted(p for p in containers.iterdir() if p.is_dir() and not p.name.startswith(".")):
        for ver_dir in sorted(p for p in name_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
            checked += 1
            key = f"{name_dir.name}/{ver_dir.name}"
            for kind, detail in check_folder(name_dir.name, ver_dir.name, ver_dir):
                msg = f"{key}: {kind}: {detail}"
                if (key, kind) in allowed:
                    used.add((key, kind))
                    warnings.append(msg)
                else:
                    failures.append(msg)
    for key, kind in sorted(allowed - used):
        failures.append(f"{key}: allowlist: stale entry '{key} {kind}' (no such violation); remove it")
    if checked == 0:
        failures.append("no containers/<name>/<version>/ folders found")
    for w in warnings:
        print(f"WARN (allow-listed) {w}")
    for f in failures:
        print(f"FAIL {f}")
    print(f"checked {checked} version folders: {len(failures)} failure(s), {len(warnings)} allow-listed")
    return 1 if failures else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=SCRIPT_DIR.parents[2])
    ap.add_argument("--allowlist", type=Path, default=SCRIPT_DIR / "dockerfile_version_allowlist.txt")
    a = ap.parse_args()
    return run(a.root, a.allowlist)


if __name__ == "__main__":
    sys.exit(main())
