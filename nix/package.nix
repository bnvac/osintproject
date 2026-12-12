# Tieline package, shared by the flake and the non-flake (channels) entry point.
{ lib, python3Packages }:

python3Packages.buildPythonApplication {
  pname = "tieline";
  version = "0.3.0";
  pyproject = true;
  # Leave out local build artifacts: setuptools would reuse a stale build/ tree (store mtimes are equal).
  src = lib.cleanSourceWith {
    src = lib.cleanSource ../.;
    filter = path: _type:
      let name = baseNameOf path; in
      !(builtins.elem name [ "build" "dist" "node_modules" ".pytest_cache" "__pycache__" ]
        || lib.hasSuffix ".egg-info" name || lib.hasPrefix "result" name);
  };
  build-system = [ python3Packages.setuptools ];
  nativeCheckInputs = [ python3Packages.pytestCheckHook ];
  pythonImportsCheck = [ "tieline" ];
  meta = {
    description = "Personal relationship intelligence graph";
    mainProgram = "tieline";
  };
}
