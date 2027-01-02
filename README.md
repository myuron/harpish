<p align="center">
  <img src="assets/icon.png" alt="Harpish のアイコン。貝殻と一つになった竪琴" width="160">
</p>

<h1 align="center">Harpish</h1>

[Lyren](https://github.com/lyren-lang/lyren) だけで書いた、POSIX に忠実なシェルです。Linux(x86-64)と macOS(Apple silicon)で動きます。

```sh
nix develop -c lyr build
.work/dev/app/harpish -c 'echo "$((6 * 7))"'
```

POSIX が必須としないもののうち、行の編集(矢印キーや Ctrl-R)はありません。`printf` の `%f` などの小数は、`PATH` にある `printf` に任せます。スクリプトが FIFO を開いて相手を待つ間は、`trap` したシグナルのコマンドは、開き終わるまで走りません。

リンクには、Linux では `/usr/bin/cc`、macOS では Xcode の Command Line Tools を使います。

## 履歴

対話で打ったコマンドは `~/.harpish_history` に残り、次に起動したときも使えます。

```sh
history            # 最近の16件を番号つきで出す。fc -l と同じ
history 20         # 20番から最後まで出す
history -20        # 最後の20件を出す
history 1          # 覚えているものを全部出す
fc -s              # 直前のコマンドをもう一度走らせる
fc -s old=new make # make で始まる最後のコマンドを、old を new に変えて走らせる
fc 10 12           # 10番から12番をエディタ($FCEDIT、なければ ed)で直して走らせる
alias r='fc -s'    # こうしておくと、r や r make でもう一度走らせられる
```

`history` は POSIX にないコマンドで、zsh と同じく `fc -l` の別名です。`fc -l` の `-n`(番号なし)と `-r`(逆順)も使えます。同じ名前の関数かエイリアスを作ると、そちらが動きます。

| 変数など | 働き | 標準 |
| --- | --- | --- |
| `HISTFILE` | 残すファイル。空にするか `unset` すると、ファイルには残さない。`$ENV` のファイルの中でもできる | `~/.harpish_history` |
| `HISTSIZE` | シェルが覚えておく件数。0 なら履歴を使わない | 1000 |
| `PS1` の `!` | 次のコマンドの番号になる。`!!` は `!` になる | |
| `set -o nolog` | 関数の定義を履歴に残さない | 残す |

- ファイルは本人だけが読める権限(0600)で作る。パスワードなどを打つと、そのまま残る。
- コマンドは、走らせる前に1つずつファイルの終わりに書き足す。ほかの行は書き換えないので、複数のシェルを同時に使っても消えない。ほかのシェルのコマンドは、次に起動したときに読む。
- `fc` という文字を含むコマンドだけは、終わってから書く。エディタや再実行の `fc` は履歴に残さず、代わりに走らせたコマンドを残すため。
- 読み書きできるふつうのファイルだけを使う。ほかのものなら、ファイルなしで動く。
- ファイルは短くしない。起動時に読むのは、終わりの `HISTSIZE` × 512 バイトまで。
- 2行目からの行は、頭にタブを付けて残す。
- `-c` やスクリプトでは、履歴を読み書きしない。

## テスト

```sh
nix develop -c lyr task check         # 中の部品のテスト
nix develop -c tests/posix/run.py     # yash の POSIX テスト
```

POSIX テストの結果の読み方は [tests/posix/README.md](tests/posix/README.md) にあります。

## 中のつくり

| 場所 | 役割 |
| --- | --- |
| `app/main.lyr` | 起動と、コマンドの読み取り元の選択 |
| `app/syntax/` | 構文解析。字句と文法は `source.lyr`、結果の木は `tree.lyr` |
| `app/run.lyr` | 木の実行、リダイレクト、コマンド置換、スクリプト |
| `app/expand.lyr`、`pattern.lyr` | 単語の展開と計算、パターン |
| `app/job.lyr` | 子プロセス、ジョブ、シグナルと、そのコマンド |
| `app/builtin.lyr`、`talk.lyr` | 組み込みコマンド。`talk.lyr` は `echo`、`printf`、`test`、`read`、`getopts` |
| `app/history.lyr` | 履歴と、`fc`、`history` |
| `app/shell.lyr` | シェルの状態 |
| `app/texts.lyr`、`rows.lyr` | 文字列と、並びや表 |
| `app/sys/` | C ライブラリの呼び出し。Lyren とシステムの間にあるのは `c.lyr` だけ |

### 速くするための工夫

- `$(…)` の中が `echo`、`printf`、`test`、`pwd` など1つだけのときは、子プロセスを作らずに走らせる。パイプラインの最後でない所でも、同じようにする。変えた変数は、終わったら元に戻す。リダイレクト、前に置いた代入、中の `$(…)` があるときは、今までどおり子プロセスを作る。
- ほかのプログラムは `posix_spawn` で始める。`trap` やジョブ制御を使っているときは、`fork` する。
- `PATH` から見つけたプログラムの場所を覚える。`PATH` を変えるか、`cd` か `hash` を使うと忘れる。
- 1文字ずつではなく、変わらない部分をまとめて写す。

速さの測り方と結果は [bench/README.md](bench/README.md) にあります。

### 大きさの上限

C の関数を呼ぶ Lyren のプログラムは、全体を1つの単位として組み立てるので、今の Lyren では大きさに上限があります。Harpish はその約99%を使っています。越えると、`Separate compilation failed` や `limit steps` というエラーになります。コードを足すときは、次のことが効きます。

- シェルの状態 `shell` の項目は、コードによく出るものほど前に置く。後ろの項目ほど、型の検査に手間がかかる。
- ファイルを細かく分けない。import にも大きさがかかる。
- 添字をたどる補助関数は、`loop` で書く。
- 複数の節を持つ関数と、文字列で分ける `match` を減らす。
- `work` などの効果に、`fail` の種類を増やさない。
