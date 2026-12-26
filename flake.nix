{
  description = "Local inference client and bounded coding helpers";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/1e69be93f90631933f1b6cb823bc985c152d2575";
  outputs = { nixpkgs, ... }: {
    packages = nixpkgs.lib.genAttrs [ "aarch64-darwin" "x86_64-linux" ] (system:
      let pkgs = nixpkgs.legacyPackages.${system}; in rec {
        ask-fast = pkgs.rustPlatform.buildRustPackage {
          pname = "ask-fast";
          version = "0.1.0";
          src = ./.;
          cargoLock.lockFile = ./Cargo.lock;
          WORKER_FMT = "${pkgs.rustfmt}/bin/rustfmt";
          WORKER_RUSTC = "${pkgs.rustc}/bin/rustc";
          WORKER_TIMEOUT = "${pkgs.coreutils}/bin/timeout";
          WORKER_DIFF = "${pkgs.diffutils}/bin/diff";
        };
        default = ask-fast;
      });
  };
}
