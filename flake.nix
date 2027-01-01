{
  description = "harpish の開発環境";

  # Lyren は毎日変わるので、コミットで固定する(2027-01-01 の main)。
  # 上げるときは、コミット ID を書き換えて `nix flake lock` を実行する。
  inputs.lyren.url = "tarball+https://github.com/lyren-lang/lyren/archive/2b68f04acddb76b87b3536c943f3ecdaab74064a279dc2d2ca4a732233f7055b.tar.gz";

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
        in
        {
          # C の関数を呼ぶプログラムを、Lyren は Linux では /usr/bin/cc で、Mac では
          # Xcode の Command Line Tools でリンクする。ここに Nix の cc を足すと、
          # /usr/bin/cc が Nix の ld を拾い、起動しないプログラムができる。
          default = pkgs.mkShellNoCC {
            packages = [
              lyren.packages.${system}.lyren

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
