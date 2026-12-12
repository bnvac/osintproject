# Non-flake entry point for channels-based NixOS configs. Builds Tieline with the system's nixpkgs:
#   imports = [ "${fetchTarball "https://github.com/bnvac/osintproject/archive/<rev>.tar.gz"}/nix/nixos.nix" ];
import ./module.nix null
