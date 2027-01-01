#!/usr/bin/env python3
"""harpish と、ほかのシェルの速さを比べる。

使い方は bench/README.md にある。
"""

import argparse
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

LINES = 20_000

# 名前、回数、POSIX シェルの文、fish の文。$n には回数が入る。
# どの文も最後に答えを1行書く。答えがそろわなければ、比べたことにならないので止める。
ITEMS = [
    ("起動", 1, "echo ok", "echo ok"),
    (
        "外部コマンド",
        500,
        "i=0; while [ $i -lt $n ]; do /usr/bin/env true; i=$((i + 1)); done; echo $i",
        "set i 0; while test $i -lt $n; /usr/bin/env true; set i (math $i + 1); end; echo $i",
    ),
    (
        "パイプ",
        300,
        "i=0; while [ $i -lt $n ]; do echo $i | cat >/dev/null; i=$((i + 1)); done; echo $i",
        "set i 0; while test $i -lt $n; echo $i | cat >/dev/null; set i (math $i + 1); end; echo $i",
    ),
    (
        "コマンド置換",
        1_000,
        "i=0; while [ $i -lt $n ]; do x=$(echo $i); i=$((i + 1)); done; echo $x",
        "set i 0; while test $i -lt $n; set x (echo $i); set i (math $i + 1); end; echo $x",
    ),
    (
        "計算のループ",
        100_000,
        "i=0; s=0; while [ $i -lt $n ]; do s=$((s + i * 3 % 7)); i=$((i + 1)); done; echo $s",
        "set i 0; set s 0; while test $i -lt $n; "
        "set s (math \"$s + $i * 3 % 7\"); set i (math $i + 1); end; echo $s",
    ),
    (
        "関数呼び出し",
        50_000,
        "f() { r=$1; }; i=0; while [ $i -lt $n ]; do f $i; i=$((i + 1)); done; echo $r",
        "function f; set -g r $argv[1]; end; set i 0; "
        "while test $i -lt $n; f $i; set i (math $i + 1); end; echo $r",
    ),
    (
        "文字列の切り出し",
        30_000,
        "p=/usr/local/share/doc/readme.txt; i=0; while [ $i -lt $n ]; do "
        "d=${p%/*}; b=${p##*/}; e=${b%.*}; i=$((i + 1)); done; echo $d $b $e",
        "set p /usr/local/share/doc/readme.txt; set i 0; while test $i -lt $n; "
        "set d (string replace -r '/[^/]*$' '' $p); set b (string replace -r '.*/' '' $p); "
        "set e (string replace -r '\\.[^.]*$' '' $b); set i (math $i + 1); end; echo $d $b $e",
    ),
    (
        "行の読み込み",
        LINES,
        "i=0; while IFS= read -r line; do i=$((i + 1)); done <$file; echo $i $line",
        "set i 0; while read -l line; set i (math $i + 1); end <$file; echo $i $line",
    ),
]

# 設定ファイルを読ませない。
OPTIONS = {
    "bash": ["--norc", "--noprofile"],
    "zsh": ["-f"],
    "fish": ["--no-config"],
}


def measure(command, env):
    """子を1つ走らせ、かかった時間(ミリ秒)と出力を返す。"""
    start = time.perf_counter()
    done = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    took = (time.perf_counter() - start) * 1000
    if done.returncode or done.stderr:
        sys.exit(f"{command[0]} が失敗した: {done.stderr.decode(errors='replace')}")
    return took, done.stdout.decode().strip()


def main():
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="シェルの速さを比べる")
    parser.add_argument("--harpish", default=root / ".work/dev/app/harpish", type=Path)
    parser.add_argument("--shells", default="bash,zsh,fish", help="比べる相手")
    parser.add_argument("--runs", default=10, type=int, help="1項目を走らせる回数")
    parser.add_argument("--starts", default=200, type=int, help="起動を測る回数")
    parser.add_argument("--only", help="名前にこの語を含む項目だけを測る")
    options = parser.parse_args()

    shells = {"harpish": str(options.harpish)}
    for name in filter(None, options.shells.split(",")):
        found = shutil.which(name)
        if not found:
            sys.exit(f"{name} が PATH にない")
        shells[name] = found

    print(f"| 項目 | {' | '.join(shells)} |")
    print(f"| --- |{' ---: |' * len(shells)}")
    with tempfile.TemporaryDirectory() as home:
        text = Path(home, "lines.txt")
        text.write_text("".join(f"line {k} of the file\n" for k in range(LINES)))
        # どのシェルにも同じ、小さな環境を渡す。
        env = {"PATH": os.environ["PATH"], "HOME": home, "LC_ALL": "C", "TMPDIR": home}
        for title, count, posix, fish in ITEMS:
            if options.only and options.only not in title:
                continue
            commands = {}
            for name, path in shells.items():
                body = fish if name == "fish" else posix
                body = body.replace("$n", str(count)).replace("$file", str(text))
                script = Path(home, f"{name}.script")
                script.write_text(body + "\n")
                commands[name] = [path, *OPTIONS.get(name, []), str(script)]
            times = {name: [] for name in shells}
            answers = set()
            # 順番に1回ずつ走らせ、途中で機械が遅くなっても、1つのシェルの損にしない。
            # 最初の1回は捨てる。
            for turn in range((options.starts if count == 1 else options.runs) + 1):
                for name, command in commands.items():
                    took, answer = measure(command, env)
                    answers.add(answer)
                    if turn:
                        times[name].append(took)
            if len(answers) != 1:
                sys.exit(f"{title}: 答えがそろわない: {answers}")
            label = title if count == 1 else f"{title} {count:,}回"
            row = " | ".join(f"{statistics.median(t):.1f}" for t in times.values())
            print(f"| {label} | {row} |", flush=True)


if __name__ == "__main__":
    main()
