"""Build a hash-locked Linux Lambda ZIP without installing into the project venv.

Offline by default. --download permits public PyPI downloads into uv's cache and
an isolated target only. No SDK clients, AWS authentication or deployment calls.
"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[2]
SOURCES = (
    "safe_logging.py", "data_collection/__init__.py", "data_collection/config.py",
    "data_collection/http_capture.py", "data_collection/cloud/__init__.py",
    "data_collection/cloud/bronze.py", "data_collection/cloud/coordination.py",
    "data_collection/cloud/runtime.py", "data_collection/deployment/__init__.py",
    "data_collection/deployment/synthetic.py",
)
PLATFORMS = {"x86_64": ("x86_64-manylinux2014", 62), "arm64": ("aarch64-manylinux2014", 183)}
SERVICES = {"s3", "dynamodb", "ssm", "sqs"}
LOCK = ROOT / "infra/bronze/requirements.lock"
TEMPLATE = ROOT / "infra/bronze/template.json"


def locked_packages(text):
    """Reject loose requirements, URLs, editable sources and unhashed entries."""
    entries = re.sub(r"\\\s*\n", " ", text)
    result = {}
    for line in entries.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([a-zA-Z0-9_.-]+)==([a-zA-Z0-9_.+!-]+)(\s+--hash=sha256:[a-f0-9]{64})+", line)
        if not match:
            raise ValueError("Deployment lock must contain only exact hash-locked packages")
        result[match[1].lower().replace("_", "-")] = match[2]
    if not {"boto3", "botocore", "httpx", "pydantic", "protobuf", "gtfs-realtime-bindings"} <= result.keys():
        raise ValueError("Incomplete collector dependency lock")
    return result


def included_dependency(path):
    parts = path.parts
    if not parts or any(part in {"__pycache__", "bin", "Scripts"} for part in parts):
        return False
    if path.name in {"RECORD", "REQUESTED", "INSTALLER", "direct_url.json", "uv_cache.json", ".lock"} or path.suffix == ".pyc":
        return False  # Host-specific installer records and launchers are not runtime code.
    if parts[0] == "botocore" and len(parts) > 2 and parts[1] == "data":
        return parts[2] in SERVICES or len(parts) == 3 and not path.is_dir() and "." in parts[2]
    if parts[0] == "boto3" and len(parts) > 1 and parts[1] == "data":
        return False  # Resources API is not used; clients use botocore service data.
    return True


def validate_native(name, body, architecture):
    if name.lower().endswith((".pyd", ".dll", ".exe", ".dylib")):
        raise ValueError("Non-Linux native file in Lambda package")
    if name.endswith(".so"):
        if (body[:5] != b"\x7fELF\x02" or len(body) < 20 or body[5] != 1
                or struct.unpack_from("<H", body, 18)[0] != PLATFORMS[architecture][1]):
            raise ValueError("Native library architecture mismatch")


def create_package(dependencies, output, *, architecture="x86_64", root=ROOT):
    if architecture not in PLATFORMS:
        raise ValueError("Unsupported Lambda architecture")
    dependencies, output, root = Path(dependencies), Path(output), Path(root)
    output.mkdir(parents=True, exist_ok=False)
    files = {}
    for path in sorted(dependencies.rglob("*")):
        relative = path.relative_to(dependencies)
        if not path.is_file() or not included_dependency(relative):
            continue
        if path.is_symlink():
            raise ValueError("Dependency symlinks are not accepted")
        name = relative.as_posix()
        if relative.parts[0] in {"openai", "streamlit", "numpy", "pandas"}:
            raise ValueError("Unrelated dependency in collector package")
        body = path.read_bytes()
        validate_native(name, body, architecture)
        files[name] = body
    for name in SOURCES:
        path = root / name
        if path.is_symlink():
            raise ValueError("Source symlinks are not accepted")
        # Normalize source newlines for identical Windows/Linux checkouts.
        files[name] = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").encode()
    packages = locked_packages((root / "infra/bronze/requirements.lock").read_text())
    for package, version in packages.items():
        normalized = package.replace("-", "_")
        if not any(name.startswith(normalized + "-" + version) and name.endswith(".dist-info/METADATA") for name in files):
            raise ValueError("Installed dependency does not match lock")
    # Inspect actual wheel tags, not just a user-provided architecture label.
    native_wheels = []
    for name, body in files.items():
        if name.endswith(".dist-info/WHEEL"):
            tags = [line[5:] for line in body.decode().splitlines() if line.startswith("Tag: ")]
            if any("win" in tag or "macosx" in tag for tag in tags):
                raise ValueError("Non-Linux wheel in package")
            if any("linux" in tag for tag in tags):
                expected = "x86_64" if architecture == "x86_64" else "aarch64"
                if not all(expected in tag for tag in tags):
                    raise ValueError("Wheel architecture mismatch")
                native_wheels.append({"metadata": name, "tags": tags})
    artifact = output / "collector.zip"
    with zipfile.ZipFile(artifact, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, body in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.create_system, info.external_attr = 3, 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, body, compresslevel=9)
    unpacked = sum(map(len, files.values()))
    if unpacked >= 250 * 1024**2 or artifact.stat().st_size >= 50 * 1024**2:
        raise ValueError("Package exceeds conservative Lambda ZIP limits")
    template = json.loads((root / "infra/bronze/template.json").read_text())
    for resource in template["Resources"].values():
        if resource["Type"] == "AWS::Serverless::Function":
            resource["Properties"].update(CodeUri="collector.zip", Architectures=[architecture])
    (output / "template.json").write_text(json.dumps(template, indent=2) + "\n")
    report = {"schema_version": "1.0", "python": "3.11", "platform": PLATFORMS[architecture][0],
        "architecture": architecture, "artifact_sha256": sha256(artifact.read_bytes()).hexdigest(),
        "artifact_bytes": artifact.stat().st_size, "uncompressed_bytes": unpacked,
        "requirements_sha256": sha256((root / "infra/bronze/requirements.lock").read_bytes()).hexdigest(),
        "template_sha256": sha256((output / "template.json").read_bytes()).hexdigest(),
        "packages": packages, "native_wheels": native_wheels,
        "files": {name: sha256(body).hexdigest() for name, body in sorted(files.items())},
        "linux_execution_verified": False, "live_requests": 0}
    (output / "build.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--architecture", choices=PLATFORMS, default="x86_64")
    parser.add_argument("--output", type=Path, required=True, help="New directory under build/bronze")
    parser.add_argument("--download", action="store_true", help="Permit public PyPI wheel downloads; default is offline")
    args = parser.parse_args(argv)
    output = args.output.resolve()
    if not output.is_relative_to((ROOT / "build/bronze").resolve()) or output.exists():
        parser.error("Use a new directory inside build/bronze; existing builds are never overwritten")
    locked_packages(LOCK.read_text())
    uv = shutil.which("uv")
    if uv is None:
        parser.error("uv is required; install it explicitly before building")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".dependencies-", dir=output.parent) as directory:
        # Prevent inherited private index/proxy credentials from entering uv calls.
        env = {key: value for key, value in os.environ.items() if not key.startswith(("UV_INDEX", "UV_EXTRA_INDEX", "PIP_"))}
        command = [uv, "pip", "install", "--target", directory, "--require-hashes", "--no-deps",
            "--only-binary", ":all:", "--link-mode", "copy", "--python-version", "3.11",
            "--python-platform", PLATFORMS[args.architecture][0], "--no-config", "--no-sources",
            "--native-tls", "--default-index", "https://pypi.org/simple", "-r", str(LOCK)]
        if not args.download:
            command.append("--offline")
        subprocess.run(command, check=True, env=env)
        report = create_package(directory, output, architecture=args.architecture)
    print(json.dumps({key: report[key] for key in ("architecture", "artifact_bytes", "uncompressed_bytes", "artifact_sha256", "linux_execution_verified")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
