#!/usr/bin/env python3
"""端末でキーを打ち、行の編集が思ったとおりの行を作るかと、Ctrl-C でループが止まるかを調べる。

    tests/keys.py [シェル]

シェルを擬似端末で動かし、打ったあとの行を履歴のファイルで見る。POSIX は行の編集の動きを
決めていないので、yash のテストにはない。走っている途中の Ctrl-C も、そこにはない。
"""

import fcntl
import os
import pty
import re
import select
import signal
import struct
import sys
import tempfile
import termios
import time

LEFT, RIGHT, UP, DOWN = "\x1b[D", "\x1b[C", "\x1b[A", "\x1b[B"
BEFORE = ": one\n: two\n: three\n: twenty\n"

# 名前、打つキー(行ごと)、履歴に残るはずの行。前もって BEFORE が履歴にある。
CASES = [
    ("そのまま", [": plain"], [": plain"]),
    ("左へ戻って足す", [": helo" + LEFT + "l"], [": hello"]),
    ("右へ進む", [": ac" + LEFT * 2 + RIGHT + "b"], [": abc"]),
    ("行の先頭と終わり", ["x\x01: \x05y"], [": xy"]),
    ("Home、End、Delete", ["z: \x1b[H\x1b[3~\x1b[Fe"], [": e"]),
    ("別の形の Home と End", ["a\x1bOH: \x1bOFb\x1b[1~\x1b[4~c"], [": abc"]),
    ("1文字消す", [": ab\x7fc\x08d"], [": ad"]),
    ("Ctrl-D は下の文字を消す", [": abc" + LEFT * 2 + "\x04"], [": ac"]),
    ("日本語", [": 日本語だ" + LEFT + "\x7f"], [": 日本だ"]),
    ("絵文字と結合文字", [": 🐚e\u0301" + LEFT * 2 + "\x7f"], [": e\u0301"]),
    ("文字にならないバイト", [b": \xffa\x7f"], [b": \xff"]),
    ("単語を消して戻す", [": aa bb\x17\x17\x19cc"], [": aa cc"]),
    ("行を全部消す", ["abc\x15: d"], [": d"]),
    ("終わりまで消す", [": abcd" + LEFT * 2 + "\x0b"], [": ab"]),
    ("単語ごとに動く", [": aa bb cc\x1bb\x1bbX\x1bfY"], [": aa Xbb Ycc"]),
    ("Ctrl と矢印", [": aa bb\x1b[1;5D\x1b[1;5DX\x1b[1;5CY"], [": Xaa Ybb"]),
    ("Alt-D と Alt-Backspace", [": aa bb cc\x1bb\x1bd\x1b\x7f"], [": aa "]),
    ("意味のないキー", [": a\x1b[15~\x00\x1bx\x1b[?1;2c\x1b[99~b"], [": ab"]),
    ("上", [UP], [": twenty"]),
    ("上へ3つ、下へ1つ", [UP * 3 + DOWN], [": three"]),
    ("上へ行っても、打ちかけの行は残る", [": new" + UP * 2 + DOWN * 3 + "er"], [": newer"]),
    ("一番上で止まる", [UP * 9], [": one"]),
    ("呼び出して直す", [UP * 2 + "\x7f\x7f\x7f\x7f\x7fsix"], [": six"]),
    ("Ctrl-R", ["\x12tw"], [": twenty"]),
    ("Ctrl-R で次を探す", ["\x12tw\x12"], [": two"]),
    ("Ctrl-R の文字を消す", ["\x12thr\x7f\x7fw"], [": twenty"]),
    ("Ctrl-R から直しに移る", ["\x12two" + LEFT + "X"], [": twXo"]),
    ("Ctrl-R をやめる", [": mine\x12one\x07"], [": mine"]),
    ("Ctrl-R をやめると、探す前に出ていたコマンドに戻る", [UP * 2 + "\x12one\x07"], [": three"]),
    ("Ctrl-C は行を捨てる", [": lost\x03", ": kept"], [": kept"]),
    ("続きの行", ["for i in 1", "do :; don" + "e"], ["for i in 1\n\tdo :; done"]),
    ("続きの行を呼び出して直す", ["{ :", "}", UP + LEFT * 2 + "a"], ["{ :\n\t}", "{ :a\n\t}"]),
    ("まとめて貼り付ける", [": a\n: b\n: c"], [": a", ": b", ": c"]),
    ("長い行", [": " + "0123456789" * 40 + LEFT * 200 + "X"],
     [": " + "0123456789" * 20 + "X" + "0123456789" * 20]),
]

# 1回の Ctrl-C で止まるはずのループ。前もって打つ行と、ループの中身。
LOOPS = [
    ("$(…) の中の小数の printf", "", 'x=$(printf "%.1f" 1)'),
    ("引数の $(…) の中の小数の printf", "", ': "$(printf "%.1f" 1)"'),
    ("関数の $(…) の中の小数の printf", 'f() { x=$(printf "%.1f" 1); }', "f"),
    ("set +m で、パイプラインの中の小数の printf", "set +m", 'printf "%.1f" 1 | cat >/dev/null'),
    ("PS4 の $(…)", "PS4='$(printf %.1f 1) '; set -x", ":"),
    ("$(…) の中の組み込みコマンド", "", "x=$(echo a)"),
    ("$(…) の中のプログラム", "", "x=$(sleep 0.01)"),
    ("リダイレクト", "", ": >/dev/null"),
    ("開けないリダイレクト", "", "true 2>/dev/null </dev/null/none"),
    ("ディレクトリへのリダイレクト", "", "true 2>/dev/null >/"),
    # 開いている間に当たりやすいように、たくさん並べる。
    ("$(…) の中のリダイレクト", "", "x=$(/bin/cat" + " </dev/null" * 50 + ")"),
]


class Terminal:
    def __init__(self, shell, home, **more):
        self.seen = b""
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            around = {"PATH": os.environ["PATH"], "HOME": home, "TERM": "xterm", "PS1": "$ "}
            os.execve(shell, [shell], {**around, **more})

    def read(self, done):
        end = time.time() + 10
        while not done(self.seen):
            ready, _, _ = select.select([self.fd], [], [], max(0, end - time.time()))
            try:
                data = os.read(self.fd, 65536) if ready else b""
            except OSError:
                data = b""
            if not data:
                break
            self.seen += data

    # 次に打てるようになるまで待つ。プロンプトの前には、行の頭へ移るための % が出る。
    def ready(self, prompts=1):
        self.read(
            lambda seen: seen.count(b"\x1b[7m%") >= prompts and re.search(rb"\x1b\[\d+G$", seen)
        )

    def type(self, keys):
        self.seen = b""
        os.write(self.fd, keys if isinstance(keys, bytes) else keys.encode())

    # 閉じたあとの状態。終わらないシェルは止めて、None を返す。
    def status(self):
        self.read(lambda _: False)
        for _ in range(50):
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                os.close(self.fd)
                return os.waitstatus_to_exitcode(status)
            time.sleep(0.1)
        os.kill(self.pid, signal.SIGKILL)
        os.waitpid(self.pid, 0)
        return None


def start(shell, home, before=BEFORE, **more):
    path = os.path.join(home, ".harpish_history")
    with open(path, "w") as file:
        file.write(before)
    return path, Terminal(shell, home, **more)


def edited(shell, home, lines):
    path, terminal = start(shell, home)
    terminal.ready()
    for line in lines:
        data = line if isinstance(line, bytes) else line.encode()
        terminal.type(data if data.endswith(b"\x03") else data + b"\r")
        terminal.ready(1 + data.count(b"\n"))
    # 1回の Ctrl-D で終わる。
    terminal.type("\x04")
    status = terminal.status()
    with open(path, "rb") as file:
        return file.read()[len(BEFORE):], status


def others(shell, home):
    # 走らせるコマンドには、端末をふつうの設定で渡す。
    out = os.path.join(home, "modes")
    _, terminal = start(shell, home)
    terminal.ready()
    terminal.type(f"stty -a > {out}\r")
    terminal.ready()
    terminal.type("read x; echo \"<$x>\"\r")
    terminal.read(lambda seen: seen.endswith(b"\n"))
    time.sleep(0.3)
    terminal.type("ab\x7fc\r")
    terminal.read(lambda seen: b"<ac>" in seen)
    yield "read は端末の編集を使う", b"<ac>" in terminal.seen, terminal.seen
    terminal.type("\x04")
    terminal.status()
    with open(out) as file:
        modes = file.read().replace(";", " ").split()
    yield "端末の設定を戻す", "icanon" in modes and "echo" in modes, modes

    # 編集できない端末では、端末にまかせる。
    _, terminal = start(shell, home, TERM="dumb")
    terminal.read(lambda seen: seen.endswith(b"$ "))
    terminal.type("echo helo\x7flo\r")
    terminal.read(lambda seen: b"\nhello" in seen and seen.endswith(b"$ "))
    yield "TERM=dumb", b"\nhello" in terminal.seen and b"\x1b" not in terminal.seen, terminal.seen
    terminal.type("lost\x03")
    terminal.read(lambda seen: seen.endswith(b"$ "))
    terminal.type(":\r")
    terminal.read(lambda seen: seen.endswith(b"$ "))
    terminal.type("\x04")
    status = terminal.status()
    yield "TERM=dumb でも、Ctrl-C のあと、1回の Ctrl-D で終わる", status == 0, status

    # 改行で終わらない出力を消さない。全角の文字は2桁と数える。
    _, terminal = start(shell, home)
    terminal.ready()
    terminal.type("printf foo\r")
    terminal.ready()
    yield "改行のない出力を残す", b"foo\x1b[7m%" in terminal.seen, terminal.seen
    terminal.type("日本")
    terminal.read(lambda seen: seen.endswith(b"\x1b[7G"))
    yield "全角の幅", terminal.seen.endswith(b"\x1b[7G"), terminal.seen
    terminal.type("\x15✅⭐")
    terminal.read(lambda seen: seen.endswith(b"\x1b[7G"))
    yield "絵文字の幅", terminal.seen.endswith(b"\x1b[7G"), terminal.seen
    terminal.type("\x15\x04")
    terminal.status()

    # 題名を変える列は幅を持たない。PS1 を展開すると、\\ は \ になる。
    _, terminal = start(shell, home, PS1="\x1b]0;title\x1b\\\\\x1b7\x1b8$ ")
    terminal.ready()
    yield "題名を変えるプロンプトの幅", terminal.seen.endswith(b"\x1b[3G"), terminal.seen
    # ヒアドキュメントを終わらせた Ctrl-D は、シェルを終わらせない。
    terminal.type("cat <<E\rfoo\r")
    terminal.read(lambda seen: b"foo" in seen and seen.endswith(b">  \x1b[3G"))
    terminal.type("\x04")
    terminal.ready()
    yield "ヒアドキュメントの中の Ctrl-D", b"foo" in terminal.seen, terminal.seen
    # シグナルで終わったコマンドが変えた設定は、元に戻す。
    terminal.type("sh -c 'stty raw -echo; kill -9 $$'\r")
    terminal.ready()
    terminal.type("lost\x03")
    terminal.ready()
    terminal.type(f"stty -a > {out}\r")
    terminal.ready()
    with open(out) as file:
        modes = file.read().replace(";", " ").split()
    yield "シグナルで終わったコマンドのあとの設定", "icanon" in modes and "echo" in modes, modes
    # 標準エラー出力が端末でなくなったら、編集しない。
    terminal.type(f"exec 2>{out}\r")
    terminal.read(lambda seen: seen.endswith(b"\n"))
    time.sleep(0.3)
    terminal.type("echo helo\x7flo\r")
    terminal.read(lambda seen: b"\nhello" in seen)
    yield "exec 2> のあと", b"\nhello" in terminal.seen, terminal.seen
    terminal.type("\x04")
    terminal.status()

    # 窓に入らない行は、カーソルのまわりだけを出す。
    _, terminal = start(shell, home)
    fcntl.ioctl(terminal.fd, termios.TIOCSWINSZ, struct.pack("4H", 5, 20, 0, 0))
    terminal.ready()
    text = b"$ : " + b"0123456789" * 20 + b"XY"
    terminal.type(text[2:-1])
    terminal.read(lambda seen: seen.endswith(b"X \x1b[6G"))
    terminal.type("Y")
    terminal.read(lambda seen: seen.endswith(b"XY \x1b[7G"))
    end = terminal.seen
    terminal.type("\x01")
    terminal.read(lambda seen: seen.endswith(b"\x1b[3G"))
    drawn = end, terminal.seen
    good = drawn == (
        b"\x1b[4A\r\x1b[J" + text[120:] + b" \x1b[7G",
        b"\x1b[4A\r\x1b[J" + text[:100] + b"\x1b[4A\x1b[3G",
    )
    yield "窓より長い行", good, drawn
    terminal.type("\x15\x04")
    terminal.status()


# Ctrl-C は、どの瞬間に押しても効くはずなので、ずらしながら何回も押す。
def interrupts(shell, home):
    for name, before, body in LOOPS:
        _, terminal = start(shell, home)
        terminal.ready()
        terminal.type(f"{before or ':'}\r")
        terminal.ready()
        good = True
        for i in range(15):
            terminal.type(f"while true; do {body}; done; echo no\r")
            time.sleep(0.05 + i * 0.0013)
            terminal.type("\x03")
            terminal.ready()
            # 止まれば、後ろのコマンドも走らずに、次のプロンプトが出る。
            good = terminal.seen.endswith(b"\x1b[3G") and b"\nno" not in terminal.seen
            if not good:
                break
        yield f"Ctrl-C で止まる: {name}", good, (i + 1, terminal.seen[-200:])
        os.kill(terminal.pid, signal.SIGKILL)
        os.waitpid(terminal.pid, 0)
        os.close(terminal.fd)


def main():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    shell = os.path.abspath((sys.argv[1:] or [os.path.join(here, ".work/dev/app/harpish")])[0])
    failed = 0
    with tempfile.TemporaryDirectory() as home:
        results = []
        for name, lines, expected in CASES:
            found, status = edited(shell, home, lines)
            wanted = b"".join(
                (x if isinstance(x, bytes) else x.encode()) + b"\n" for x in expected
            )
            results.append((name, found == wanted and status is not None, (found, status)))
        results += others(shell, home)
        results += interrupts(shell, home)
    for name, good, found in results:
        if not good:
            failed += 1
            print(f"red   {name}\n      {found!r}")
    print(f"{len(results)}件のうち、red は {failed}件")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
