{
  description = "Local inference client and bounded coding helpers";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/1e69be93f90631933f1b6cb823bc985c152d2575";
  outputs = { self, nixpkgs, ... }: {
    checks = nixpkgs.lib.genAttrs [ "aarch64-darwin" "x86_64-linux" ] (system:
      let pkgs = nixpkgs.legacyPackages.${system}; in {
        rust = self.packages.${system}.ask-fast;
        coordinator = pkgs.runCommand "local-ai-coordinator-tests" {
          nativeBuildInputs = [ pkgs.python3 pkgs.cargo pkgs.rustc pkgs.stdenv.cc pkgs.git ];
        } ''
          export HOME="$TMPDIR/home"
          export CARGO_HOME="$HOME/.cargo"
          export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
          mkdir -p "$HOME" "$CARGO_HOME"
          python3 -EsB -m unittest discover -s ${./tools} -v
          touch "$out"
        '';
      });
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
        local-team = pkgs.writeShellApplication {
          name = "local-team";
          runtimeInputs = [ pkgs.cargo pkgs.rustc pkgs.stdenv.cc pkgs.git ];
          text = ''
            if [[ "$#" == 1 && "$1" == "--demo" ]]; then
              exec ${pkgs.python3}/bin/python3 -EsB ${./tools}/evaluate_team.py ${ask-fast}/bin
            fi
            if [[ "$#" == 1 && "$1" == "--demo-restock" ]]; then
              exec ${pkgs.python3}/bin/python3 -EsB ${./tools}/evaluate_team.py ${ask-fast}/bin --case restock
            fi
            exec ${pkgs.python3}/bin/python3 -EsB ${./tools}/coordinator.py --bin-dir ${ask-fast}/bin "$@"
          '';
        };
        local-inspect = pkgs.writeShellApplication {
          name = "local-inspect";
          runtimeInputs = [ pkgs.git ];
          text = ''
            exec ${pkgs.python3}/bin/python3 -EsB ${./tools}/local_inspect.py --ask-fast ${ask-fast}/bin/ask-fast "$@"
          '';
        };
        default = ask-fast;
      });
  };
}
