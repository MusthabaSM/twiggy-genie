"""Run just the independent offline regressions or the pre-5C agent baseline."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = (
    "constraints",
    "contracts",
    "mcp_asgi",
    "mcp_client",
    "migrations_and_vault",
    "orchestrator",
    "providers",
    "schema_conversion",
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--baseline", action="store_true", help="Select the eight existing agent modules"
    )
    args = parser.parse_args()
    tests = ROOT / "tests"
    paths = (
        [tests / f"test_agent_{name}.py" for name in BASELINE]
        if args.baseline
        else sorted(tests.glob("test_independent_agent_*.py"))
    )
    if not paths:
        parser.error("No matching regression tests found")
    env = dict(
        os.environ,
        DATABASE_URL="sqlite://",
        LLM_PROVIDER="mock",
        GEMINI_API_KEY="",
        GOOGLE_API_KEY="",
        PYTEST_ADDOPTS="",
    )
    env.pop("TWIGGY_REVIEW_TARGET", None)
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-c",
            "pyproject.toml",
            "-p",
            "no:cacheprovider",
            "-q",
            "-ra",
            "--tb=line",
            "--show-capture=no",
            *map(str, paths),
        ],
        cwd=ROOT / "backend",
        env=env,
        check=False,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
