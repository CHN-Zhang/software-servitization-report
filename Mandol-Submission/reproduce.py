"""Course submission runner. Only --api sends model requests."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
BASE = "6d7af4f004e1b311fb5c93d3e14fab90677942d8"
TESTS = ["atomic_pipeline", "l1_merge_pipeline", "l1_merge_extended", "adaptive_hybrid"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=["verify", "test", "short", "long", "ablate"])
    parser.add_argument("--api", action="store_true", help="paid full run for short/long")
    args = parser.parse_args()
    if args.api and args.task not in {"short", "long"}:
        parser.error("--api is only valid for short or long")
    if args.api and not os.getenv("DASHSCOPE_API_KEY"):
        parser.error("Set DASHSCOPE_API_KEY for a paid run.")
    env = os.environ.copy()
    env.update(PYTHONPATH=str(ROOT / "Mandol/src"), PYTHONDONTWRITEBYTECODE="1",
               HF_HUB_OFFLINE="1", PYTHONUTF8="1")
    if not args.api:
        env.pop("DASHSCOPE_API_KEY", None)

    def run(*cmd):
        subprocess.run(cmd, check=True, cwd=ROOT, env=env)

    python = sys.executable
    if args.task == "verify":
        run(python, "verification/verify.py")
        return
    if args.task == "test":
        run(python, "-c", "import faiss,pytest,sys;sys.exit(pytest.main(sys.argv[1:]))",
            "-p", "no:cacheprovider", "-q", *[f"Mandol/tests/test_{t}.py" for t in TESTS])
        return
    with tempfile.TemporaryDirectory() as tmp:
        # The unchanged experiment uses git -C Mandol archive BASE src.
        # An isolated bare repository makes src relative to the upstream tree.
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                    "GIT_COMMON_DIR", "GIT_PREFIX"):
            env.pop(key, None)
        run("git", "init", "-q", "--bare", tmp)
        env["GIT_DIR"] = tmp
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(ROOT / "baseline")
        run("git", "cat-file", "-e", BASE + "^{tree}")
        if args.task == "short":
            run(python, "mandol-coursework/final_eval.py", "--count",
                *(["120", "--api"] if args.api else ["12"]))
        elif args.task == "long":
            run(python, "mandol-coursework/final_long.py", "--api" if args.api else "--pilot")
        else:
            # Replay against a temporary copy so the published CSV stays intact.
            import csv
            import shutil
            import zipfile
            with tempfile.TemporaryDirectory() as scratch:
                work = Path(scratch)
                with zipfile.ZipFile(ROOT / "verification/run-C.zip") as archive:
                    archive.extractall(work)
                script = work / "ablate.py"
                shutil.copyfile(ROOT / "verification/ablate.py", script)
                env["PYTHONPATH"] += os.pathsep + str(ROOT / "mandol-coursework")
                subprocess.run([python, script], cwd=work, env=env, check=True)

                def rows(path):
                    with path.open(encoding="utf-8-sig", newline="") as stream:
                        return list(csv.reader(stream))

                if rows(work / "ablation.csv") != rows(ROOT / "verification/ablation.csv"):
                    raise SystemExit("Ablation results differ")
                print("Ablation matches all eight rows.")


if __name__ == "__main__":
    main()
