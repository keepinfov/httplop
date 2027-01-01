#!/usr/bin/env python3
"""Measure the compiled public reader; require real negative-control failures."""
import argparse
import csv
import json
import os
import resource
import signal
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
TARGETS = ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu")


def run(command, log, *, expected_statuses=(0,), environment=None):
    with log.open("wb") as stream:
        result = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT,
                                timeout=180, env=environment)
    if result.returncode not in expected_statuses:
        raise ValueError(f"command exited {result.returncode}; see {log}")
    return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=TARGETS, default=TARGETS[0])
    parser.add_argument("--profile", choices=("dev", "release"), required=True)
    parser.add_argument("--strict", action="store_true", help="require native Valgrind")
    args = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    toolchain = Path(os.environ["SLOPIUM_ROOT"]).resolve()
    compiler = Path(os.environ.get("SLOPIC", toolchain / "target/debug/slopic")).resolve()
    if not compiler.is_file():
        raise ValueError("build the checked-out compiler before running the oracle")
    cross = args.target == TARGETS[1]
    cc = shutil.which("aarch64-unknown-linux-gnu-cc" if cross else "cc")
    qemu = shutil.which("qemu-aarch64") if cross else None
    if not cc or (cross and not qemu):
        raise ValueError("missing compiler or QEMU; no cross-execution skip")
    valgrind = shutil.which("valgrind") if not cross else None
    if args.strict and not cross and not valgrind:
        raise ValueError("strict native reader checks require Valgrind")
    out = ROOT / "target/read-check" / args.target / args.profile
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(json.dumps({"status": "running"}) + "\n")
    invocation = []
    if cross:
        sysroot = subprocess.check_output([cc, "-print-sysroot"], text=True).strip()
        invocation = [qemu] + (["-L", sysroot] if sysroot else [])
    flags = ["-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", "-g",
             "-fno-omit-frame-pointer", "-fno-pie", "-no-pie",
             "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"]
    wraps = ["-Wl,--wrap=" + symbol for symbol in (
        "sl_rt_alloc", "sl_rt_free", "sl_rt_string_byte", "sl_rt_string_from_words")]
    sources = [ROOT / "tests/support/read_cost.c", toolchain / "runtime/slop_rt_core.c",
               toolchain / "runtime/slop_rt_hosted.c"]
    # Run the documented external-package example through the same dependency API.
    example_object = out / "example.o"
    command = [str(compiler), str(ROOT / "examples/main.slp"), "--source-root",
               str(ROOT / "examples"), "--dependency", f"httplop={ROOT / 'src'}",
               "--toolchain-dependency", "std", "--target", args.target,
               "--emit", "obj", "--output", str(example_object)]
    if args.profile == "release":
        command.append("--optimize")
    run(command, out / "example-compile.log")
    example = out / "example"
    run([cc, *flags, str(example_object), *map(str, sources[1:]), "-o", str(example)],
        out / "example-build.log")
    run([*invocation, str(example)], out / "example.stdout")
    if (out / "example.stdout").read_bytes() != (ROOT / "examples/read.stdout").read_bytes():
        raise ValueError(f"reader example output differs; see {out / 'example.stdout'}")

    # Compile and execute every package test, not just the measurement driver.
    package = out / "package"
    package.mkdir(exist_ok=True)
    tests_object = package / "tests.o"
    command = [str(compiler), str(ROOT / "src/main.slp"), "--source-root", str(ROOT / "src"),
               "--toolchain-dependency", "std", "--test", "--target", args.target,
               "--emit", "obj", "--output", str(tests_object)]
    if args.profile == "release":
        command.append("--optimize")
    run(command, package / "compile.log")
    tests = package / "tests"
    run([cc, *flags, str(tests_object), *map(str, sources[1:]), "-o", str(tests)],
        package / "build.log")

    def check_tests(log):
        lines = log.read_text().splitlines()
        passed = sum(line.startswith("test ") and line.endswith(" ... ok") for line in lines)
        if len(lines) != 113 or passed != 113:
            raise ValueError(f"expected all 113 package tests; see {log}")

    run([*invocation, str(tests)], package / "native.log")
    check_tests(package / "native.log")
    if not cross:
        sanitized = package / "tests.asan"
        run([cc, *flags, "-fsanitize=address,undefined", str(tests_object),
             *map(str, sources[1:]), "-o", str(sanitized)], package / "asan-build.log")
        environment = dict(os.environ, ASAN_OPTIONS="detect_leaks=1:halt_on_error=1",
                           UBSAN_OPTIONS="halt_on_error=1")
        run([str(sanitized)], package / "asan.log", environment=environment)
        check_tests(package / "asan.log")
        if valgrind:
            run([valgrind, "--quiet", "--leak-check=full", "--show-leak-kinds=all",
                 "--errors-for-leak-kinds=all", "--error-exitcode=99", str(tests)],
                package / "valgrind.log")
            check_tests(package / "valgrind.log")
    mutations = {}
    for variant in ("normal", "reparse-prefix", "reset-start"):
        directory = out / variant
        directory.mkdir(exist_ok=True)
        source = directory / "src"
        shutil.copytree(ROOT / "src", source, dirs_exist_ok=True)
        (source / "main.slp").write_bytes((ROOT / "tests/support/read_cost.slp").read_bytes())
        reader = source / "read.slp"
        text = reader.read_text()
        anchor = "(let mut index start)"
        if text.count(anchor) != 1:
            raise ValueError("reader mutation anchor changed; review the controls")
        if variant == "reparse-prefix":
            duplicate = """
  (match reader
    ((Reader :method _ :limits limits :phase _ :cursor _ :scan scan
       :payload _ :head _ :failure _)
      (match scan
        ((Scan :bytes bytes :width _ :cr _ :lines _ :base _ :line _)
          (when (> (size bytes) 0)
            (let prefix (to-string bytes))
            (let ignored (parse-request-head &prefix limits)))))))
"""
            text = text.replace(anchor, duplicate + anchor, 1)
        elif variant == "reset-start":
            text = text.replace(anchor, "(let mut index 0)", 1)
        reader.write_text(text)
        obj = directory / "reader.o"
        command = [str(compiler), str(source / "main.slp"), "--source-root", str(source),
                   "--toolchain-dependency", "std", "--freestanding", "--library",
                   "--target", args.target, "--emit", "obj", "--output", str(obj)]
        if args.profile == "release":
            command.append("--optimize")
        run(command, directory / "compile.log")
        executable = directory / "oracle"
        run([cc, *flags, str(obj), *map(str, sources), *wraps, "-o", str(executable)],
            directory / "build.log")
        expected = ((-signal.SIGABRT, 128 + signal.SIGABRT) if variant == "reparse-prefix"
                    else (101,) if variant == "reset-start" else (0,))
        log = directory / "native.csv"
        status = run([*invocation, str(executable)], log, expected_statuses=expected)
        if variant != "normal":
            reason = ("snapshots == expected_snapshots && packed == expected_packed"
                      if variant == "reparse-prefix" else "cost reader feed")
            if reason not in log.read_text(errors="replace"):
                raise ValueError(f"negative control failed for another reason; see {log}")
            mutations[variant] = status
            continue

        def check_ledger(log):
            with log.open() as stream:
                rows = list(csv.DictReader(stream))
            if len(rows) != 39:
                raise ValueError(f"expected all 39 ledger rows; see {log}")

        check_ledger(log)
        if not cross:
            executable = directory / "oracle.asan"
            run([cc, *flags, "-fsanitize=address,undefined", str(obj), *map(str, sources),
                 *wraps, "-o", str(executable)], directory / "asan-build.log")
            environment = dict(os.environ, ASAN_OPTIONS="detect_leaks=1:halt_on_error=1",
                               UBSAN_OPTIONS="halt_on_error=1")
            run([str(executable)], directory / "asan.csv", environment=environment)
            check_ledger(directory / "asan.csv")
            if valgrind:
                run([valgrind, "--quiet", "--leak-check=full", "--show-leak-kinds=all",
                     "--errors-for-leak-kinds=all", "--error-exitcode=99",
                     str(directory / "oracle")], directory / "valgrind.csv")
                check_ledger(directory / "valgrind.csv")
    result = {"status": "passed", "target": args.target, "profile": args.profile,
              "example": "passed", "package_tests": 113, "ledger_rows": 39, "negative_controls": mutations,
              "asan_ubsan_leaks": not cross,
              "valgrind": "passed" if valgrind else "not-run"}
    (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"read-check: {args.target}/{args.profile}: 113 tests, 39 rows and 2 controls passed")
    if not cross and not valgrind:
        print("read-check: Valgrind not installed; not run (use --strict to require it)")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"read-check: {error}")
