{
  description = "harpish の開発環境";

  # Lyren は毎日変わるので、コミットで固定する(2027-01-02 の main)。
  # 上げるときは、コミット ID を書き換えて `nix flake lock` を実行し、README.md の
  # 「Lyren を上げるとき」を読む。
  inputs.lyren.url = "tarball+https://github.com/lyren-lang/lyren/archive/c2900a7dcdae8b57e79f8f5f773f95ff7cec2c5538c051203b75ff4142081680.tar.gz";

  # POSIX テストの取り込み元(yash 2.62 の3コミット後)。上げ方は tests/posix/README.md。
  inputs.yash = {
    url = "tarball+https://github.com/magicant/yash/archive/7be452fb42aa5bd6c64e06239b2c2f75d2cad387.tar.gz";
    flake = false;
  };

  outputs =
    { lyren, yash, ... }:
    let
      inherit (lyren.inputs) nixpkgs;
      # Lyren のパッケージがあるのは、この2つだけ。
      systems = [
        "x86_64-linux"
        "aarch64-darwin"
      ];
    in
    {
      devShells = nixpkgs.lib.genAttrs systems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          posix-tests = pkgs.callPackage ./nix/posix-tests.nix { src = yash; };

          # Lyren は、大きいプログラムを部品ごとに組み立ててつなぐ。C の関数を呼ぶ部品は
          # 断るので、通すように直す。わけは README.md の「Lyren を上げるとき」にある。
          #
          # Mac では、Lyren の作ったプログラムが、起動してすぐ SIGPIPE を無視する設定に
          # 変える。Linux で C の関数を呼ぶプログラムは、変えない。シェルは、起動したとき
          # の設定を見分けて子に渡すので、Mac でも変えさせない。
          lyren-tools = lyren.packages.${system}.lyren.overrideAttrs (
            old:
            {
              patches = (old.patches or [ ]) ++ [ ./nix/lyren-c-apart.patch ];
            }
            // nixpkgs.lib.optionalAttrs pkgs.stdenv.hostPlatform.isDarwin {
              postPatch = old.postPatch + ''
                substituteInPlace coda/system/macos/start.lyr \
                  --replace-fail 'match cells.load4 b tables.sends with' \
                    'match 1 + cells.load4 b tables.sends with'
              '';
            }
          );
        in
        {
          # C の関数を呼ぶプログラムを、Lyren は Linux では /usr/bin/cc で、Mac では
          # Xcode の Command Line Tools でリンクする。ここに Nix の cc を足すと、
          # /usr/bin/cc が Nix の ld を拾い、起動しないプログラムができる。
          default = pkgs.mkShellNoCC {
            packages = [
              lyren-tools

              # 動きを見比べるシェル
              pkgs.bashInteractive
              pkgs.dash

              # POSIX テストを走らせるもの。yash はテストの進行役で、手本にもなる。
              pkgs.python3
              pkgs.yash
            ];
            POSIX_TESTS = posix-tests;
          };
        }
      );
    };
}
