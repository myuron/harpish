# harpish

[Lyren](https://github.com/lyren-lang/lyren) だけで書いた、POSIX に忠実なシェルです。Linux(x86-64)と macOS(Apple silicon)で動きます。

```sh
nix develop -c lyr build
.work/dev/app/harpish -c 'echo "$((6 * 7))"'
```

POSIX が必須としないもののうち、`fc`、行の編集、履歴はありません。`printf` の `%f` などの小数は、`PATH` にある `printf` に任せます。スクリプトが FIFO を開いて相手を待つ間は、`trap` したシグナルのコマンドは、開き終わるまで走りません。

リンクには、Linux では `/usr/bin/cc`、macOS では Xcode の Command Line Tools を使います。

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
| `app/syntax/` | 構文解析。結果の木は `tree.lyr` |
| `app/run.lyr`、`script.lyr` | 木の実行 |
| `app/expand.lyr`、`arithmetic.lyr`、`pattern.lyr`、`glob.lyr` | 単語の展開 |
| `app/redirect.lyr`、`job.lyr`、`trap.lyr` | リダイレクト、ジョブ、シグナル |
| `app/builtin.lyr` | 組み込みコマンドの呼び出し。本体は `printf.lyr` など |
| `app/shell.lyr` | シェルの状態 |
| `app/sys/` | C ライブラリの呼び出し。Lyren とシステムの間にあるのは `c.lyr` だけ |

### 大きさの上限

C の関数を呼ぶ Lyren のプログラムは、全体を1つの単位として組み立てるので、今の Lyren では大きさに上限があります。harpish はその約99%を使っています。越えると、`Separate compilation failed` や `limit steps` というエラーになります。コードを足すときは、次のことが効きます。

- 添字をたどる補助関数は、`loop` で書く。
- 複数の節を持つ関数と、文字列で分ける `match` を減らす。
- `work` などの効果に、`fail` の種類を増やさない。
