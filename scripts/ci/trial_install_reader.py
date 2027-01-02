"""Trial only, never merged: py-spy, pinned with its hash, in the given folder; prints where its program lies."""
import os
import subprocess
import sys
from pathlib import Path

if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
    raise SystemExit("only on GitHub's own runners")
folder = Path(sys.argv[1])
folder.mkdir(parents=True, exist_ok=True)
requirements = folder / "requirements.txt"
requirements.write_text("py-spy==0.4.4 --hash=sha256:aaf9a921788fa48fcbc13068f8171af422eb2024888e70406a790fee3613555e\n", encoding="ascii")
subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--require-hashes", "--no-deps", "--only-binary", ":all:",
                "--target", str(folder / "package"), "-r", str(requirements)], check=True, stdout=sys.stderr, timeout=180)
print(next(folder.rglob("py-spy.exe")))
