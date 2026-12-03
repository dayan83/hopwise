"""Pin a verified local ZIP to an owner-supplied S3 version, without uploading."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]


def prepare(build_dir, *, bucket, version):
    build_dir = Path(build_dir)
    manifest = json.loads((build_dir / "build.json").read_text())
    if (not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket)
            or not isinstance(version, str) or not 1 <= len(version) <= 1024
            or version == "null" or any(ord(c) < 33 or ord(c) > 126 for c in version)):
        raise ValueError("Use a versioned private artifact bucket and an explicit version ID")
    for name, expected in (("collector.zip", manifest["artifact_sha256"]), ("template.json", manifest["template_sha256"])):
        if sha256((build_dir / name).read_bytes()).hexdigest() != expected:
            raise ValueError("Build checksum mismatch")
    template = json.loads((build_dir / "template.json").read_text())
    key = "hopwise/bronze/sha256/" + manifest["artifact_sha256"] + ".zip"
    for resource in template["Resources"].values():
        if resource["Type"] == "AWS::Serverless::Function":
            if resource["Properties"]["Architectures"] != [manifest["architecture"]]:
                raise ValueError("Build architecture mismatch")
            resource["Properties"]["CodeUri"] = {"Bucket": bucket, "Key": key, "Version": version}
    template.setdefault("Metadata", {})["ArtifactSHA256"] = manifest["artifact_sha256"]
    return template


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--artifact-bucket", required=True)
    parser.add_argument("--artifact-version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if not args.output.resolve().is_relative_to((ROOT / "build/bronze").resolve()):
        parser.error("Write the proposal under ignored build/bronze")
    try:
        template = prepare(args.build_dir, bucket=args.artifact_bucket, version=args.artifact_version)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(template, stream, indent=2)
    except (ValueError, KeyError, OSError):
        parser.exit(1, "Unable to prepare the version-pinned template; verify build checksums/version and a new output file.\n")
    print("Prepared local version-pinned template; no upload or AWS call performed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
