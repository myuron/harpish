# yash の POSIX テスト(*-p.tst)を、動かせる形にそろえる。
#
# yash は GPL なので、テストはこのリポジトリに写さず、ここで取り込む。
# テストと run-test.sh には手を入れない。
{
  stdenv,
  dash,
  yash,
  src,
}:

stdenv.mkDerivation {
  pname = "yash-posix-tests";
  version = src.shortRev or "pinned";
  inherit src;

  nativeBuildInputs = [ yash ];

  # yash 本体は組み立てない。要るのは、端末とシグナルを用意する小さな C の道具だけ。
  dontConfigure = true;
  buildPhase = ''
    runHook preBuild
    cd tests
    for tool in checkfg ptwrap resetsig; do
      $CC -O1 -o "$tool" "$tool.c"
    done

    # テストの一覧を作る。シェルが途中で止まると残りのテストは結果に出ないので、
    # 「走らなかった」と分かるように、先に全部の名前を持っておく。
    # 一覧を作るときだけ、すべてを飛ばす設定にした run-test.sh の写しを使う。
    # Nix の中では setuid を付けられないので、写しの chmod は失敗しても進む。
    sed '/^unset -v posix skip$/c\
    unset -v posix; skip=true; chmod() { command chmod "$@" || :; }
    ' run-test.sh >list-tests.sh
    grep -q '^ *unset -v posix; skip=true' list-tests.sh
    for test in *-p.tst; do
      LANG=C yash ./list-tests.sh yash "$test"
    done
    sed -n 's/^%%% SKIPPED: \([^:]*:[0-9]*\): /\1\t/p' ./*-p.trs >tests.list
    test -s tests.list
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir "$out"
    cp checkfg ptwrap resetsig run-test.sh signal.sh ./*-p.tst tests.list "$out"
    cp ../COPYING "$out"

    # テストの中で呼ばれる sh。bash は QUIT を無視するので、sh が bash だと飛ばされる
    # テストがある。どの環境でも dash にそろえる。
    mkdir "$out/bin"
    ln -s ${dash}/bin/dash "$out/bin/sh"
    runHook postInstall
  '';

  # テストは、書かれたままの形で使う。
  dontFixup = true;
}
