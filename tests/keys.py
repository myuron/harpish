#!/usr/bin/env python3
"""端末でキーを打ち、行の編集が思ったとおりの行を作るかと、Ctrl-C でループが止まるかを調べる。

    tests/keys.py [シェル]

シェルを擬似端末で動かし、打ったあとの行を履歴のファイルで見る。Tab で補う動きも、ここで調べる。POSIX は行の編集の動きを
決めていないので、yash のテストにはない。走っている途中の Ctrl-C も、そこにはない。
"""

import fcntl
import os
import pty
import re
import select
import signal
import socket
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
    ("Ctrl-R に貼り付けて探す", ["\x12\x1b[200~tw\x1b[201~"], [": twenty"]),
    ("Ctrl-R をやめる", [": mine\x12one\x07"], [": mine"]),
    ("Ctrl-R をやめると、探す前に出ていたコマンドに戻る", [UP * 2 + "\x12one\x07"], [": three"]),
    ("Ctrl-C は行を捨てる", [": lost\x03", ": kept"], [": kept"]),
    ("続きの行", ["for i in 1", "do :; don" + "e"], ["for i in 1\n\tdo :; done"]),
    ("続きの行を呼び出して直す", ["{ :", "}", UP + LEFT * 2 + "a"], ["{ :\n\t}", "{ :a\n\t}"]),
    ("まとめて貼り付ける", [": a\n: b\n: c"], [": a", ": b", ": c"]),
    ("長い行", [": " + "0123456789" * 40 + LEFT * 200 + "X"],
     [": " + "0123456789" * 20 + "X" + "0123456789" * 20]),
]

# Tab で補うときに、いるディレクトリにあるもの。/ で終わる名前はディレクトリ。
FILES = [
    "alpha.txt", "alpine.c", "uniq.txt", "foo bar", "foo baz", "it's", "$dol", "-dash", "~home",
    "日本語.txt", "new\nline", "esc\x1b[31m", ".hidden", "plain", "run me", "sub dir/one file",
    "src/main.lyr", "tools/harptool1", "tools/harptool2", "tools/harpnotes", "many/",
    "wild[a]", "wilda", "tick`>ran`$", "fits/" + "1" * 30, "fits/" + "1" * 29 + "2",
    "do$(: >ran)", "cost\\$(: >ran)", "~root", "x:~/inner", "a:b/inner", "tools/eqprog=al",
]
PROGRAMS = ["run me", "tools/harptool1", "tools/harptool2", "tools/eqprog=al"]
STRANGE = [b"bad\xffbyte"]

# 名前、打つキー(行ごと)、履歴に残るはずの行。PATH には、標準のものに tools が加わる。
TAB = "\t"
COMPLETIONS = [
    ("ファイル名", [": uni" + TAB + "x"], [": uniq.txt x"]),
    ("共通の所まで", [": al" + TAB + "ine.c"], [": alpine.c"]),
    ("一覧のあと、順に入る", [": al" + TAB * 4], [": alpine.c"]),
    ("一覧のあと、最後の次は最初", [": al" + TAB * 5], [": alpha.txt"]),
    ("ディレクトリ", [": src" + TAB + TAB + "x"], [": src/main.lyr x"]),
    ("自分で付けた / と空白は、いらなければ消える", [": src" + TAB, ": src" + TAB + ";:",
     ": src" + TAB + "/x", ": uni" + TAB + " x", ": uni" + TAB + "|:"],
     [": src", ": src;:", ": src/x", ": uniq.txt x", ": uniq.txt|:"]),
    ("空白のある名前", [": foo" + TAB + "r"], [": foo\\ bar"]),
    ("引用符の中", [': "foo' + TAB + 'r"', ": 'sub" + TAB + "on" + TAB + "x"],
     [': "foo bar"', ": 'sub dir/one file' x"]),
    ("記号のある名前", [": it" + TAB + "x", ": 'it" + TAB + "x", ": \\$" + TAB + "x", ": '$" + TAB + "x"],
     [": it\\'s x", ": 'it'\\''s' x", ": \\$dol x", ": '$dol' x"]),
    ("~ と - で始まる名前", [": ./~h" + TAB + "x", ": \\~h" + TAB + "x", ": -d" + TAB + "x"],
     [": ./~home x", ": \\~home x", ": -dash x"]),
    ("日本語の名前", [": 日" + TAB + "x"], [": 日本語.txt x"]),
    ("端末を乱す文字のある名前", [": new" + TAB + "x", ": es" + TAB + "x", ': "es' + TAB + "x", ": ba" + TAB + "x"],
     [": new$'\\n'line x", ": esc$'\\033'\\[31m x", ": \"esc\"$'\\033'\"[31m\" x", ": bad$'\\377'byte x"]),
    ("補った名前の続きを補う", [": new$'\\n'li" + TAB + "x"], [": new$'\\n'line x"]),
    ("隠しファイルは、. を打ったときだけ", [": ." + TAB + "x", ": ./.h" + TAB + "x"],
     [": .hidden x", ": ./.hidden x"]),
    ("~ と変数", [": ~/.harpish_h" + TAB + "x", ": $HOME/.harpish_h" + TAB + "x",
     ': "${HOME}/.harpish_h' + TAB + "x", "d=src", ": $d/m" + TAB + "x", ": $d" + TAB + "x"],
     [": ~/.harpish_history x", ": $HOME/.harpish_history x", ': "${HOME}/.harpish_history" x',
      "d=src", ": $d/main.lyr x", ": $d/x"]),
    ("カーソルが単語の途中や手前にある", [": uni y" + LEFT * 2 + TAB + "x", ": uni" + LEFT * 2 + TAB + "x"],
     [": uniq.txt x y", ": uniq.txt x"]),
    ("コマンド名", ["harpt" + TAB + "1", ":;hist" + TAB, ": | harpt" + TAB + "2", ": && { harpt" + TAB + "1;}",
     "if harpt" + TAB + "1;then :;fi", "a=1 harpt" + TAB + "1", ">/dev/null harpt" + TAB + "1",
     ': "$(harpt' + TAB + '1)"', ": `harpt" + TAB + "1`"],
     ["harptool1", ":;history", ": | harptool2", ": && { harptool1;}", "if harptool1;then :;fi",
      "a=1 harptool1", ">/dev/null harptool1", ': "$(harptool1)"', ": `harptool1`"]),
    ("関数とエイリアス", ["myfunction() { :; }; alias myalias=:", "myf" + TAB, "mya" + TAB],
     ["myfunction() { :; }; alias myalias=:", "myfunction", "myalias"]),
    ("/ のあるコマンドは、走らせられるものだけ", ["./p" + TAB, "./r" + TAB, "tools/harp" + TAB + "1"],
     ["./p", "./run\\ me", "tools/harptool1"]),
    ("リダイレクトと代入", [": <uni" + TAB, "a=uni" + TAB, ": 2>/dev/null uni" + TAB],
     [": <uniq.txt", "a=uniq.txt", ": 2>/dev/null uniq.txt"]),
    ("続きの行", ["for i in 1", "do harpt" + TAB + "1", ": uni" + TAB, "don" + TAB],
     ["for i in 1\n\tdo harptool1\n\t: uniq.txt\n\tdone"]),
    ("続きの行に残る引用符", [': "', "uni" + TAB, '"'], [': "\n\tuni\n\t"']),
    ("ヒアドキュメント", ["{ cat <<E", "don't uni" + TAB, "E", ": uni" + TAB, "}"],
     ["{ cat <<E\n\tdon't uni\n\tE\n\t: uniq.txt\n\t}"]),
    ("行の頭の Tab は、タブを入れる", [": '", TAB + "a'"], [": '\n\t\ta'"]),
    ("コメントの中では補わない", [": # uni" + TAB], [": # uni"]),
    ("Ctrl-R のあとに補う", [": zz", "\x12zz" + TAB + " uni" + TAB + "x"], [": zz", ": zz uniq.txt x"]),
    ("パターンの文字を打ったあとは、補わない", [": wild[" + TAB + "x", ": ?ild" + TAB + "x", ": 'wild[" + TAB + "x"],
     [": wild[x", ": ?ildx", ": 'wild[a]' x"]),
    ("` の中では、特別な文字のない名前だけを補う", [": `: uni" + TAB + "`", ": `: ti" + TAB + "ck`", ": `: 'sub" + TAB + "'`"],
     [": `: uniq.txt `", ": `: tick`", ": `: 'sub'`"]),
    ("` の中で、\\ や ` のあとは補わない", [": `: \\`: 'do" + TAB + "'\\``", ': "`: \\"a uni' + TAB + '\\"`"', ": `: 'a`uni" + TAB],
     [": `: \\`: 'do'\\``", ': "`: \\"a uni\\"`"', ": `: 'a`uni"]),
    ("` の中のコメントのあと", ["{ : `: # c`", ': "do' + TAB + "x", "}"],
     ['{ : `: # c`\n\t: "do\\$(: >ran)" x\n\t}']),
    ("打った $ や \\ と、補う名前を組み合わせない",
     [': "do$' + TAB + '"', ": do$" + TAB, ': "cost\\' + TAB + 'x"', ': "cost' + TAB + "x"],
     [': "do$"', ": do$", ': "cost\\x"', ': "cost\\\\\\$(: >ran)" x']),
    ("カーソルの後ろの $ や \\ と、補う名前を組み合わせない",
     [': "do$"' + LEFT * 2 + TAB + "x", ': "cost\\' + LEFT * 2 + TAB + "\x05x\""],
     [': "dox$"', ': "cost\\x"']),
    ("' の中の $ と ` は、いつも \\ を付ける", [": 'do" + TAB + "x", ": 'ti" + TAB + "x"],
     [": 'do'\\$'(: >ran)' x", ": 'tick'\\`'>ran'\\`''\\$'' x"]),
    ("読みにくいものの後ろでは、特別な文字のない名前だけを補う",
     [': "${y:-}" uni' + TAB + "x", ': "${y:-${z}" \'do' + TAB + '}"}"', "{ cat <<E\x1b[200~\r\x1b[201~E", ": sub" + TAB + "x", "}",
      ": $(case a in a) : ;; esac) sub" + TAB + "x",
      ": $(for i do ca\x1b[200~\\\r\x1b[201~se a in a) : ;; esac; done) sub" + TAB + "x"],
     [': "${y:-}" uniq.txt x', ': "${y:-${z}" \'do}"}"', "{ cat <<E\n\tE\n\t: subx\n\t}", ": $(case a in a) : ;; esac) subx",
      ": $(for i do ca\\\n\tse a in a) : ;; esac; done) subx"]),
    ("読みやすいものの後ろでは、どの名前も補う",
     [": <\\$" + TAB + "x", ": ${1} ${10} \"${@}\" sub" + TAB + "x", "case a in", "a) : sub" + TAB + "x;; esac; : 'do" + TAB + "x"],
     [": <\\$dol x", ': ${1} ${10} "${@}" sub\\ dir/x', "case a in\n\ta) : sub\\ dir/x;; esac; : 'do'\\$'(: >ran)' x"]),
    ("~ が別の意味になる所", [": ~roo" + TAB + "x", "a=x:~/in" + TAB + "x", "a=x" + TAB + "in" + TAB],
     [": ~roox", "a=x:~/inx", "a=x:\\~/inner"]),
    ("= のあるプログラム", ["eqpr" + TAB, "'eqpr" + TAB], ["eqprog\\=al", "'eqprog=al'"]),
    ("IFS で分かれる値", ["IFS=:; v=a:b", ": $v/" + TAB + "x", ': "$v/' + TAB + "x"],
     ["IFS=:; v=a:b", ": $v/x", ': "$v/inner" x']),
    ("字下げした終わりの印", ["cat <<E", "\x1b[200~\tE\x1b[201~", "uni" + TAB, "E"], ["cat <<E\n\t\tE\n\tuni\n\tE"]),
    ("字下げできるヒアドキュメント", ["{ cat <<-E", "\x1b[200~\tE\x1b[201~", ": uni" + TAB, "}"],
     ["{ cat <<-E\n\t\tE\n\t: uniq.txt\n\t}"]),
    ("計算の << はヒアドキュメントではない", ["{ : $((1<<2))", ": uni" + TAB, "}"], ["{ : $((1<<2))\n\t: uniq.txt\n\t}"]),
    ("閉じていない $' の中では、補わない", [": $'uni" + TAB + "x'"], [": $'unix'"]),
    ("空白のある値は、引用符の中だけで補う", ["v='sub dir'", ": $v/" + TAB + "x", ': "$v/' + TAB + "x", "a=$v/" + TAB + "x"],
     ["v='sub dir'", ": $v/x", ': "$v/one file" x', "a=$v/one\\ file x"]),
    ("閉じる引用符の手前", [': "uni"' + LEFT + TAB + "x"], [': "uniq.txt" x']),
    ("自分で付けた / は、カーソルを動かすと消える", [": src" + TAB + LEFT + "x"], [": srxc"]),
    ("貼り付けた文字はキーではない", ["\x1b[200~: a\tuni\t\r  : b\x1b[201~" + "c"], [": a\tuni\t\n\t  : bc"]),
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
    # 装置と同じ道を通って、開くのに失敗する。Ctrl-C が届いた印は、失敗しても残らなければならない。
    ("ソケットへのリダイレクト", "", "true 2>/dev/null <~/socket"),
    ("相手のいない FIFO へのリダイレクト", "mkfifo ~/fifo", ": <~/fifo"),
    # いっぱいになった FIFO には書けない。シェルが両方の端を開いて、誰も読まない。
    ("詰まった FIFO への echo", "mkfifo ~/a; exec 3<>~/a", "echo " + "a" * 500 + " >&3"),
    ("詰まった FIFO への printf", "mkfifo ~/b; exec 3<>~/b", "printf %s " + "a" * 500 + " >&3"),
    ("詰まった FIFO へのエラー", "mkfifo ~/c; exec 3<>~/c", "cd /" + "a" * 200 + " 2>&3"),
    ("大きな文字列を詰まった FIFO へ", "mkfifo ~/d; exec 3<>~/d; x=$(seq 20000)", 'echo "$x" >&3'),
    ("相手のいない FIFO の .", "mkfifo ~/e", ". ~/e"),
    ("何も書かれない FIFO の .", "mkfifo ~/f; exec 3<>~/f", ". ~/f"),
    ("終わらないファイルの .", "", ". /dev/zero"),
    ("終わらない行の read", "", "read x </dev/zero"),
    ("終わらない行の read -d", "", "read -d a x </dev/zero"),
    # 開いている間に当たりやすいように、たくさん並べる。
    ("$(…) の中のリダイレクト", "", "x=$(/bin/cat" + " </dev/null" * 50 + ")"),
]


class Terminal:
    def __init__(self, shell, home, place=None, **more):
        self.seen = b""
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            if place:
                os.chdir(place)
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


def edited(shell, home, lines, **more):
    path, terminal = start(shell, home, **more)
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

    # 貼り付けの知らせは、行を打つ間だけ頼む。貼り付けた制御文字は、そのまま端末に出さない。
    _, terminal = start(shell, home)
    terminal.ready()
    yield "貼り付けを知らせてもらう", b"\x1b[?2004h" in terminal.seen, terminal.seen
    terminal.type("\x1b[200~echo \x1b[31m\x0e\x1b[201~")
    terminal.read(lambda seen: b"^N" in seen)
    good = b"echo ^[[31m^N" in terminal.seen and b"\x1b[31m" not in terminal.seen
    yield "貼り付けた制御文字を見せる", good, terminal.seen
    terminal.type("\x15echo out\r")
    terminal.ready()
    good = terminal.seen.index(b"\x1b[?2004l") < terminal.seen.rindex(b"out")
    yield "コマンドを走らせる前に、知らせを止める", good, terminal.seen
    terminal.type("\x04")
    terminal.status()
    yield "終わるときに、知らせを止める", terminal.seen.endswith(b"\x1b[?2004l\r\n"), terminal.seen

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


def fill(place):
    for name in [*FILES, *STRANGE]:
        path = os.path.join(os.fsencode(place), os.fsencode(name))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not path.endswith(b"/"):
            # Mac のファイルシステムは、文字にならないバイトを名前に入れさせない。
            try:
                open(path, "w").close()
            except OSError:
                STRANGE.clear()
    for name in PROGRAMS:
        os.chmod(os.path.join(place, name), 0o755)
    for i in range(101):
        open(os.path.join(place, "many", f"file{i}"), "w").close()
    return {"place": place, "PATH": f"{place}/tools:{os.environ['PATH']}"}


# Tab で出る一覧。
def lists(shell, home, more):
    _, terminal = start(shell, home, **more)
    fcntl.ioctl(terminal.fd, termios.TIOCSWINSZ, struct.pack("4H", 12, 40, 0, 0))
    terminal.ready()

    # 途中でも書き直すので、終わりのほかに、出るはずのものも待つ。
    def typed(keys, end, part=b""):
        terminal.type(keys)
        terminal.read(lambda seen: seen.endswith(end) and part in seen)
        return terminal.seen

    seen = typed(": al\t", b"alp \x1b[8G")
    yield "1回目の Tab は、共通の所まで補う", b"\x07" not in seen and b"alpha" not in seen, seen
    seen = typed("\t", b"\x1b[1A\x1b[8G")
    yield "2回目の Tab で一覧を出す", b"\x07" in seen and b"alp\r\nalpha.txt  alpine.c" in seen, seen
    seen = typed("x", b"\x1b[9G")
    yield "打っている間、一覧は残る", b"alpx\r\nalpha.txt  alpine.c" in seen, seen
    seen = typed("\r", b"\x1b[3G", b"?2004h")
    yield "Enter で一覧を消す", b"alpx" in seen and b"alpha" not in seen, seen
    seen = typed("\x15: zzz\t", b"zzz \x1b[8G", b"\x07")
    yield "候補がないと、音だけ鳴らす", seen.count(b"\x07") == 1, seen
    seen = typed("\x15: \t", b"\x1b[5G", b"alpha")
    good = all(x in seen for x in [b"esc$'\\033'\\[31m", b"sub\\ dir/", b"run\\ me*", "日本語.txt".encode()])
    yield "一覧の印と、端末を乱す文字", good and b"\x1b[31m" not in seen and b".hidden" not in seen, seen
    typed("\x15: many/f\t", b"\x1b[14G")
    seen = typed("\t", b"\x1b[14G", b"show")
    yield "多いときは、先にきく", b"show all 101 names?" in seen and b"file100" not in seen, seen
    terminal.type("\x1b[200~x\x1b[201~")
    terminal.read(lambda seen: seen.endswith(b"many/filex \x1b[15G"))
    yield "きいている間の貼り付け", terminal.seen.endswith(b"many/filex \x1b[15G"), terminal.seen
    typed("\x7f\t", b"\x1b[14G", b"show")
    seen = typed("n", b"\x1b[14G")
    yield "n なら、出さない", b"file100" not in seen and b"show" not in seen, seen
    typed("\t", b"\x1b[14G", b"show")
    seen = typed("y", b"\x1b[14G", b"file99")
    yield "窓より長い一覧は、行の上に出す", b"\r\n\r\x1b[J$ : many/file " in seen, seen
    # 名前は2行とも1桁に並ぶ。ちょうど入る窓と、1行足りない窓。
    for rows, fits in (3, True), (2, False):
        fcntl.ioctl(terminal.fd, termios.TIOCSWINSZ, struct.pack("4H", rows, 40, 0, 0))
        typed("\x15: fits/\t", b"1 \x1b[39G")
        seen = typed("\t", b"\x1b[39G", b"2")
        above = b"\r\n\r\x1b[J$ : fits/" in seen
        yield f"{rows}行の窓の一覧", above != fits, seen
    fcntl.ioctl(terminal.fd, termios.TIOCSWINSZ, struct.pack("4H", 12, 40, 0, 0))
    typed("\x15: $(: >ran)`: >ran`\t", b"\x1b[22G", b"\x07")
    yield "打ったコマンドを走らせない", not os.path.exists(os.path.join(more["place"], "ran")), None
    terminal.type("\x15\x04")
    terminal.status()


# 補った行を走らせても、ファイルの名前の中のコマンドは走らない。
def ran(place):
    yield "補った名前はコマンドにならない", not os.path.exists(os.path.join(place, "ran")), None


# Ctrl-C は、どの瞬間に押しても効くはずなので、ずらしながら何回も押す。
def interrupts(shell, home):
    with socket.socket(socket.AF_UNIX) as one:
        one.bind(os.path.join(home, "socket"))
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
        with tempfile.TemporaryDirectory() as place:
            more = fill(place)
            for name, lines, expected in COMPLETIONS:
                if not STRANGE:
                    lines = [x for x in lines if not x.startswith(": ba")]
                    expected = [x for x in expected if not x.startswith(": bad")]
                found, status = edited(shell, home, lines, **more)
                wanted = "".join(x + "\n" for x in expected).encode()
                results.append((f"Tab: {name}", found == wanted and status is not None, (found, wanted)))
            results += ran(place)
            results += lists(shell, home, more)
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
