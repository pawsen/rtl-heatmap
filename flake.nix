{
  description = "Dev shell for a Python script using numpy + matplotlib";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = import nixpkgs { inherit system; };

        python = pkgs.python3;

        pyEnv = python.withPackages (ps: with ps; [
          numpy
          matplotlib
        ]);
      in
      {
        # `nix develop` drops you into a shell where `python` has deps available.
        devShells.default = pkgs.mkShell {
          packages = [
            pyEnv
          ];
        };

        # `nix run` will execute your script
        apps.default = {
          type = "app";
          program = "${pkgs.writeShellScriptBin "run-script" ''
            set -euo pipefail
            exec ${pyEnv}/bin/python ${./rtl-heatmap.py} "$@"
          ''}/bin/run-script";
        };
      });
}

