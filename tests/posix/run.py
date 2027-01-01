#!/usr/bin/env python3
"""yash の POSIX テストをシェルに対して走らせ、1件ずつの結果を出す。

使い方と結果の読み方は、同じ場所の README.md にある。
"""

import argparse
import collections
import concurrent.futures
import os
import pathlib
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
RECORD = ROOT / "tests/posix/passing.txt"
HARPISH = ROOT / ".work/dev/app/harpish"
RESULTS = ROOT / ".work/posix"

# いちばん長いファイルでも、数秒で終わる。
TIMEOUT = 60

# 記録にあるテストが落ちたときに、走らせ直す回数。
RETRIES = 2

# 道具が動くかを、先に yash で確かめるファイル。job-p と testtty-p は端末も使う。
SELF_CHECK = ["nop-p.tst", "simple-p.tst", "job-p.tst", "testtty-p.tst"]

# 何もしないシェル。入力を読まずに、決まった形で終わるだけ。
DO_NOTHING = ["exit 0"] + [f"echo error >&2; exit {status}" for status in (1, 2, 127)]

NOTHING_PASSES = "通ったが、何もしないシェルでも通る"

RESULT_LINE = re.compile(r"^%%% (OK|ERROR|SKIPPED)(?:\[(\w+)\])?: ([^:]+:\d+): ")


class Suite:
    """yash から取り込んだテストと、それを走らせる道具。"""

    def __init__(self, jobs):
        self.source = pathlib.Path(os.environ["POSIX_TESTS"])
        self.yash = shutil.which("yash")
        self.jobs = jobs
        self.names = {}
        with open(self.source / "tests.list", encoding="utf-8") as lines:
            for line in lines:
                test, name = line.rstrip("\n").split("\t", 1)
                self.names[test] = name
        self.files = sorted({file_of(test) for test in self.names})

    def run(self, shell, files, keep=None):
        """files を shell で走らせ、{テスト: pass か fail か skip} を返す。

        結果が出なかったテストは、返す辞書に入らない。
        """
        results = {}
        with tempfile.TemporaryDirectory(prefix="harpish-posix-") as top:
            # Mac の一時フォルダはリンクを通るので、cd のテストのために解いておく。
            work = pathlib.Path(os.path.realpath(top)) / "tests"
            shutil.copytree(self.source, work)
            work.chmod(0o755)
            # Mac では、新しいファイルがフォルダのグループを受け継ぐ。自分の入っていない
            # グループだと setgid を付けられず、test-p.tst が始まる前に止まる。
            os.chown(work, -1, os.getgid())
            with concurrent.futures.ThreadPoolExecutor(self.jobs) as pool:
                notes = pool.map(lambda file: self.run_file(shell, work, file), files)
                for file, note in zip(files, notes):
                    log = work / file.replace(".tst", ".trs")
                    text = log.read_text("utf-8", "replace") if log.exists() else ""
                    results.update(read_results(text))
                    if note and keep:
                        print(f"  {file}: {note}", flush=True)
                    if keep:
                        keep.mkdir(parents=True, exist_ok=True)
                        (keep / log.name).write_text(text, "utf-8")
        return results

    def run_file(self, shell, work, file):
        command = ["./resetsig", self.yash, "./run-test.sh", str(shell), file]
        if "%REQUIRETTY%" in (work / file).read_text("utf-8"):
            command.insert(0, "./ptwrap")
        environment = dict(os.environ, LANG="C.UTF-8")
        environment.pop("LC_ALL", None)
        environment["PATH"] = f"{self.source / 'bin'}:{environment['PATH']}"
        environment.setdefault("LOGNAME", pwd.getpwuid(os.getuid()).pw_name)
        # 自分のグループにシグナルを送るテストがあるので、セッションを分ける。
        process = subprocess.Popen(
            command,
            cwd=work,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            status = process.wait(TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            return f"{TIMEOUT}秒で終わらないので止めた"
        return f"途中で終わった(終了コード {status})" if status else None


def file_of(test):
    return test.split(":")[0]


def read_results(text):
    results = {}
    for line in text.splitlines():
        if match := RESULT_LINE.match(line):
            kind, detail, test = match.groups()
            if kind == "SKIPPED":
                results[test] = "skip"
            elif detail == "PASSED_UNEXPECTEDLY":
                # yash が規格どおりに動かないと分かっているテスト。通るのが正しい。
                results[test] = "pass"
            elif detail == "FAILED_AS_EXPECTED":
                results[test] = "fail"
            else:
                results[test] = "pass" if kind == "OK" else "fail"
    return results


def works(suite):
    """テストの道具が動くか。動かないと全部 red になり、harpish のせいに見えてしまう。"""
    wanted = {test for test in suite.names if file_of(test) in SELF_CHECK}
    for _ in range(1 + RETRIES):
        results = suite.run(suite.yash, SELF_CHECK)
        wanted -= {test for test, result in results.items() if result == "pass"}
        if not wanted:
            return True
    print(f"テストの道具がおかしい。yash でも通らない: {' '.join(sorted(wanted))}")
    return False


def answers(shell):
    """シェルが、言われたとおりの文字と終了コードを返すか。"""
    try:
        done = subprocess.run(
            [shell], input=b"echo ready\nexit 3\n", capture_output=True, timeout=10, check=False
        )
    except subprocess.TimeoutExpired:
        return False
    return (done.stdout, done.returncode) == (b"ready\n", 3)


def judge(suite, shell, files, keep=None):
    """すべてのテストを green、red、skip のどれかに決める。red には理由を添える。"""
    raw = suite.run(shell, files, keep)
    tests = [test for test in suite.names if file_of(test) in files]
    verdicts = {test: {"pass": "green", "skip": "skip"}.get(raw.get(test), "red") for test in tests}
    reasons = {test: "走らなかった" for test in tests if test not in raw}

    def files_with(verdict):
        return sorted({file_of(test) for test in tests if verdicts[test] == verdict})

    # シェルに機能がないせいで飛ばされたテストは red。環境のせいなら、yash でも飛ばされる。
    if skipped := files_with("skip"):
        reference = suite.run(suite.yash, skipped)
        for test in tests:
            if verdicts[test] == "skip" and reference.get(test) != "skip":
                verdicts[test] = "red"
                reasons[test] = "シェルに機能がないので、テストが飛ばした"

    # 何もしないシェルでも通るテストは、ファイルの残りが全部通るまで green にしない。
    unfinished = set(files_with("red"))
    if not answers(shell):
        unfinished.update(files)
    if doubtful := [file for file in files_with("green") if file in unfinished]:
        empty = set()
        with tempfile.TemporaryDirectory(prefix="harpish-nothing-") as top:
            for number, body in enumerate(DO_NOTHING):
                nothing = pathlib.Path(top) / f"nothing{number}"
                nothing.write_text(f"#!/bin/sh\n{body}\n")
                nothing.chmod(0o755)
                results = suite.run(nothing, doubtful)
                empty.update(test for test, result in results.items() if result == "pass")
        for test in tests:
            if verdicts[test] == "green" and file_of(test) in unfinished and test in empty:
                verdicts[test] = "red"
                reasons[test] = NOTHING_PASSES

    return verdicts, reasons


def read_record():
    lines = RECORD.read_text("utf-8").splitlines()
    return {line for line in lines if line and not line.startswith("#")}


def write_record(suite, passing):
    header = [line for line in RECORD.read_text("utf-8").splitlines() if line.startswith("#")]
    order = {test: number for number, test in enumerate(suite.names)}
    lines = header + sorted(passing, key=order.__getitem__)
    RECORD.write_text("\n".join(lines) + "\n", "utf-8")


def report(suite, verdicts, reasons, keep):
    with open(keep / "results.txt", "w", encoding="utf-8") as out:
        for test, verdict in verdicts.items():
            reason = f"  ({reasons[test]})" if test in reasons else ""
            print(f"{verdict:5} {test}: {suite.names[test]}{reason}", file=out)
    count = collections.Counter(verdicts.values())
    print(f"全部で {len(verdicts)}件")
    print(f"  green {count['green']}")
    print(f"  red   {count['red']}")
    for reason, number in collections.Counter(reasons.values()).items():
        print(f"        うち {number}件は、{reason}")
    print(f"  skip  {count['skip']} (この環境では、yash でも飛ばされる)")
    print(f"1件ずつの結果: {(keep / 'results.txt').relative_to(ROOT)}")


def check(suite, verdicts, reasons, files):
    recorded = read_record()
    if unknown := sorted(recorded - set(suite.names)):
        print(f"記録にあるのに、テストの一覧にない: {' '.join(unknown)}")
        print("yash の版を変えたなら、--record で記録し直す。")
        return 1

    lost = {
        test
        for test in recorded
        if verdicts.get(test) == "red" and reasons.get(test) != NOTHING_PASSES
    }
    for attempt in range(RETRIES):
        if not lost:
            break
        print(f"記録にある {len(lost)}件が落ちたので、走らせ直す({attempt + 1}回目)")
        again = suite.run(HARPISH, sorted({file_of(test) for test in lost}))
        lost = {test for test in lost if again.get(test) != "pass"}

    new = {test for test, verdict in verdicts.items() if verdict == "green"} - recorded
    if new:
        print(f"まだ記録していない green が {len(new)}件ある。--record で記録できる。")
    for test in sorted(lost):
        print(f"通らなくなった: {test}: {suite.names[test]}")
    mine = {test for test in recorded if file_of(test) in files}
    print(f"記録 {len(mine)}件のうち、通らなくなったもの {len(lost)}件")
    if skipped := sum(verdicts[test] == "skip" for test in mine):
        print(f"  {skipped}件は、この環境では飛ばされるので確かめていない")
    return 1 if lost else 0


def main():
    parser = argparse.ArgumentParser(description="yash の POSIX テストを走らせる")
    parser.add_argument("files", nargs="*", metavar="FILE", help="走らせるファイル(例: nop-p.tst)")
    parser.add_argument("--shell", help="harpish の代わりに試すシェル(例: dash)")
    parser.add_argument("--record", action="store_true", help="green を passing.txt に記録する")
    parser.add_argument("--jobs", type=int, default=os.cpu_count(), help="同時に走らせる数")
    options = parser.parse_args()

    suite = Suite(options.jobs)
    files = sorted(set(options.files)) or suite.files
    if unknown := [file for file in files if file not in suite.files]:
        parser.error(f"そのテストはない: {' '.join(unknown)}")
    if options.shell and options.record:
        parser.error("記録できるのは harpish の結果だけ")

    if options.shell:
        shell = shutil.which(options.shell) or parser.error(f"見つからない: {options.shell}")
        shell = os.path.abspath(shell)
    else:
        subprocess.run(["lyr", "build"], cwd=ROOT, check=True)
        shell = HARPISH

    if not works(suite):
        return 2
    keep = RESULTS / pathlib.Path(shell).name
    verdicts, reasons = judge(suite, shell, files, keep)
    report(suite, verdicts, reasons, keep)

    if options.shell:
        return 0
    if options.record:
        green = {test for test, verdict in verdicts.items() if verdict == "green"}
        before = read_record()
        # 今回走らせていないテストと、この環境では飛ばされるテストの記録は残す。
        kept = {test for test in before & set(suite.names) if verdicts.get(test, "skip") == "skip"}
        after = green | kept
        write_record(suite, after)
        print(f"記録に足したもの {len(after - before)}件、外したもの {len(before - after)}件")
        return 0
    return check(suite, verdicts, reasons, files)


if __name__ == "__main__":
    sys.exit(main())
