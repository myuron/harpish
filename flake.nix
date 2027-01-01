{
  description = "harpish の開発環境";

  # Lyren は毎日変わるので、コミットで固定する(nightly-2026-12-31.244)。
  # 上げるときは、コミット ID を書き換えて `nix flake lock` を実行する。
  inputs.lyren.url = "tarball+https://github.com/lyren-lang/lyren/archive/f77d4f5e14caac7ca4b54f7575b47b1267affd494c3089a07c9d167af5bb1850.tar.gz";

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
          # C コンパイラは要らない。Mac では、Lyren が Xcode の
          # Command Line Tools でリンクする。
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
