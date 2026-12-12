{
  description = "Tieline: personal relationship intelligence graph with a capture extension and Obsidian export";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" "x86_64-darwin" "aarch64-darwin" ];
      forAll = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      packages = forAll (pkgs: rec {
        tieline = pkgs.callPackage ./nix/package.nix { };
        # Unpacked extension directory; load it via chrome://extensions or about:debugging.
        extension = pkgs.runCommand "tieline-extension-0.3.0" { nativeBuildInputs = [ pkgs.zip ]; } ''
          mkdir -p $out/share/tieline
          cp -r ${./extension} $out/share/tieline/extension
          (cd ${./extension} && zip -qr $out/share/tieline/tieline-extension.zip .)
        '';
        default = tieline;
      });

      devShells = forAll (pkgs: {
        default = pkgs.mkShell {
          packages = [
            (pkgs.python3.withPackages (ps: [ ps.pytest ]))
            pkgs.nodejs
            pkgs.ruff
          ];
          shellHook = ''export PYTHONPATH="$PWD/src''${PYTHONPATH:+:$PYTHONPATH}"'';
        };
      });

      nixosModules.default = import ./nix/module.nix self;

      checks = forAll (pkgs: {
        package = self.packages.${pkgs.system}.tieline;
      });
    };
}
